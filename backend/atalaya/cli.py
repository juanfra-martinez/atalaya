"""Línea de comandos de Atalaya.

    python -m atalaya.cli collect            # una pasada: descubrir + descargar + ingerir
    python -m atalaya.cli collect --loop     # cada ATALAYA_LOOP_MINUTES
    python -m atalaya.cli import FILE --server HOST --day YYYY-MM-DD   # ingerir un map.sql local
    python -m atalaya.cli seed-demo          # crea mundos sintéticos (sin red)
    python -m atalaya.cli export-demo OUT.json
    python -m atalaya.cli serve              # API + web en :8000
    python -m atalaya.cli prune [--vacuum]   # aplica las retenciones (versión sin servidor)
    python -m atalaya.cli export-static DIR  # JSON estáticos para GitHub Pages
    python -m atalaya.cli feeds check        # avisos de Discord (ATALAYA_DISCORD_FEEDS o --file):
    python -m atalaya.cli feeds preview      #   check · preview (qué se mandaría) · test (mensaje de prueba)
    python -m atalaya.cli feeds run          #   run (enviar lo pendiente) · status (estado de cada aviso)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import alerts, analytics, collector, feeds, mapsql, publish
from .config import settings
from .db import connect
from .ingest import ingest_snapshot, upsert_server
from .synthetic import DEMO_WORLDS, World


def seed_demo(con, history: int = 21, today: date | None = None) -> None:
    today = today or datetime.now(timezone.utc).date()
    for host, name, region, speed, age, seed, init, cap in DEMO_WORLDS:
        w = World(seed=seed, speed=speed, initial_players=init, max_players=cap)
        start = today - timedelta(days=age - 1)
        start_ts = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp())
        # Calendario simulado con los plazos de un mundo ×1 real (artefactos hacia el día 90, planos hacia el 180).
        info = {"day": today.isoformat(), "players": None, "artefacts": start_ts + round(90 / speed) * 86400,
                "plans": start_ts + round(180 / speed) * 86400, "wwLevel": 0, "tribes": [1, 2, 3, 6, 7, 4, 5],
                "features": ["vacation", "allianceBonus", "travelOverTheWorldEdge"]}
        upsert_server(con, host, name=name, region=region, speed=speed, kind="regular", status="active",
                      source="synthetic", start_ts=start_ts, info=json.dumps(info, separators=(",", ":")))
        con.commit()
        for d in range(1, age + 1):
            w.step()
            day = start + timedelta(days=d - 1)
            if age - d < history:
                ingest_snapshot(con, host, day.isoformat(), w.rows())
        logging.info("demo %s: %d días", host, age)


def export_demo(con, out: Path) -> None:
    servers = [analytics.server_overview(con, r, settings.history_days)
               for r in con.execute("SELECT * FROM servers ORDER BY region, id")]
    bundle = {"generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "servers": servers,
              "worlds": {}, "events": {}}
    for s in servers:
        bundle["worlds"][s["id"]] = analytics.world_export(con, s["id"], settings.history_days)
        bundle["events"][s["id"]] = analytics.events_export(con, s["id"], 14)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(bundle, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    print(f"{out} · {out.stat().st_size / 1e6:.2f} MB")


def feeds_cmd(a) -> int:
    """``feeds``: comprueba, previsualiza, prueba y envía los avisos de Discord. Devuelve el código de salida."""
    from .feeds import engine as feng
    from .feeds.discord import Client
    raw = Path(a.file).read_text(encoding="utf-8") if a.file else None
    try:
        cfg = feeds.load(raw)
    except feeds.ConfigError as e:
        print("La configuración de avisos tiene problemas:")
        for p in e.problems:
            print(f"  ✗ {p}")
        return 1
    only = set(a.feed or []) or None
    unknown = (only or set()) - {f.id for f in cfg.feeds}
    if unknown:
        print("Avisos desconocidos: " + ", ".join(sorted(unknown)) + ". Hay: " + ", ".join(f.id for f in cfg.feeds))
        return 1
    if a.action == "test":
        client = Client()
        try:
            res = feeds.send_test(cfg, client, set(a.webhook or []) or None)
        finally:
            client.close()
        for name, r in res.items():
            print(f"  {'✓' if r.ok else '✗'} {cfg.webhooks[name].masked}" + ("" if r.ok else f": {r.error}"))
        return 0 if all(r.ok for r in res.values()) else 1
    if not Path(a.db).exists():
        print(f"No encuentro la base {a.db} (usa --db)")
        return 1
    con = connect(a.db)
    if a.action == "check":
        print(f"Mundo por defecto: {cfg.server or '—'} · casa: {cfg.home and '(%d|%d)' % cfg.home or '—'} · idioma: {cfg.lang}")
        for g, refs in cfg.alliances.items():
            if refs:
                print(f"Grupo @{g}: {', '.join(map(str, refs))}")
        print(f"Webhooks: {', '.join(h.masked for h in cfg.webhooks.values())}")
        problems = 0
        for f in cfg.feeds:
            print(f"\n• {f.id}{'' if f.enabled else ' (desactivado)'} → #{f.webhook} · {f.server}")
            print(f"  {feeds.describe(f, cfg)}")
            srow = con.execute("SELECT last_day FROM servers WHERE id=?", (f.server,)).fetchone()
            if srow is None:
                print(f"  ✗ el mundo {f.server} no está en la base")
                problems += 1
                continue
            from .feeds.world import WorldDay
            last = con.execute("SELECT MAX(day) FROM snapshots WHERE server_id=?", (f.server,)).fetchone()[0]
            if not last:
                print("  ! el mundo aún no tiene instantáneas")
                continue
            w = WorldDay(con, f.server, last)
            for key in ("alliances", "exclude_alliances"):
                for tag in w.unresolved_alliances(f.params.get(key), cfg.alliances):
                    print(f"  ! la alianza «{tag}» no existe hoy en {f.server}")
                    problems += 1
            if f.event == "player_watch":
                _ok, missing = w.resolve_players(f.params["players"])
                for m in missing:
                    print(f"  ! el jugador «{m}» no existe en {f.server}")
                    problems += 1
        if cfg.areas:
            runner = feng.Runner(con, cfg, dry_run=True)
            found = runner.load_areas()
            if found is None:
                print("\n✗ " + runner.warnings[-1])
                problems += 1
            else:
                print(f"\nZonas de miembros ({len(found)}): "
                      + (", ".join(f"{z.coord} r{z.radius}" for z in found) or "ninguna todavía"))
                for wmsg in runner.warnings[len(cfg.warnings):]:
                    print(f"! {wmsg}")
        for wmsg in cfg.warnings:
            print(f"\n! {wmsg}")
        print("\n" + ("Todo correcto." if not problems else f"{problems} aviso(s) a revisar."))
        return 0
    if a.action == "status":
        rows = {(r["feed_id"], r["server_id"]): r for r in con.execute("SELECT * FROM feed_state")}
        for f in cfg.feeds:
            if f.per_area:
                subs = sorted(k for k in rows if k[0].startswith(f.id + "#") and k[1] == f.server)
                print(f"• {f.id}: por zonas, {len(subs)} zona(s) con estado")
                for k in subs:
                    r = rows[k]
                    print(f"    › hilo {k[0].split('#', 1)[1]}: último día {r['last_day'] or '—'} · {r['sent']} mensajes"
                          + (f" · ✗ {r['last_error']}" if r["last_error"] else ""))
                continue
            r = rows.get((f.id, f.server))
            if r is None:
                print(f"• {f.id}: aún no se ha ejecutado")
                continue
            print(f"• {f.id}: último día avisado {r['last_day'] or '—'} · {r['sent']} mensajes · "
                  f"última pasada {r['last_run']} · última correcta {r['last_ok'] or '—'}"
                  + (f"\n  ✗ {r['last_error']}" if r["last_error"] else ""))
        return 0
    preview = a.action == "preview"
    client = None if preview and not a.send else Client()
    # preview --send manda de verdad, pero no apunta nada: no cuenta como avisado.
    runner = feng.Runner(con, cfg, client=client, dry_run=preview and not a.send, replay=preview, day=a.day,
                         echo=print, record=not preview)
    try:
        results = runner.run(only)
    finally:
        if client:
            client.close()
    for r in results:
        status = "✗ " + r.error if r.error else ("—" if not r.messages else "✓")
        days = ", ".join(r.days) if r.days else ""
        print(f"[{r.feed}] {status} · {r.messages} mensajes, {r.items} elementos" + (f" · {days}" if days else "")
              + (f" · {r.note}" if r.note else ""))
    for line in feng.github_annotations(results, runner.warnings):
        print(line)
    if runner.warnings and a.action == "run":
        for wmsg in runner.warnings:
            print(f"! {wmsg}")
    return 1 if any(r.error and r.retry for r in results) else 0


def main(argv=None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # una línea por petición ahogaba el log
    ap = argparse.ArgumentParser(prog="atalaya")
    ap.add_argument("--db", default=str(settings.db_path))
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--loop", action="store_true")
    c.add_argument("--no-discover", action="store_true")
    i = sub.add_parser("import")
    i.add_argument("file")
    i.add_argument("--server", required=True)
    i.add_argument("--day", default=datetime.now(timezone.utc).date().isoformat())
    sd = sub.add_parser("seed-demo")
    sd.add_argument("--history", type=int, default=21)
    e = sub.add_parser("export-demo")
    e.add_argument("out")
    pr = sub.add_parser("prune")
    pr.add_argument("--vacuum", action="store_true")
    sub.add_parser("fingerprint")
    es = sub.add_parser("export-static")
    es.add_argument("out")
    fd = sub.add_parser("feeds", help="avisos de Discord por webhook")
    fd.add_argument("action", choices=["check", "preview", "test", "run", "status"])
    fd.add_argument("--file", help="configuración JSON (por defecto, la variable ATALAYA_DISCORD_FEEDS)")
    fd.add_argument("--feed", action="append", help="solo este aviso (id); se puede repetir")
    fd.add_argument("--webhook", action="append", help="test: solo este webhook; se puede repetir")
    fd.add_argument("--day", help="preview: día de la instantánea (YYYY-MM-DD); por defecto, la última")
    fd.add_argument("--send", action="store_true",
                    help="preview: mandar de verdad lo que se ve (sin guardar nada: no cuenta como avisado)")
    s = sub.add_parser("serve")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)
    a = ap.parse_args(argv)

    if a.cmd == "serve":
        import os
        import uvicorn
        os.environ["ATALAYA_DB"] = a.db
        settings.db_path = Path(a.db)
        uvicorn.run("atalaya.api:create_app", factory=True, host=a.host, port=a.port)
        return
    if a.cmd == "feeds":
        sys.exit(feeds_cmd(a))
    con = connect(a.db)
    if a.cmd == "collect":
        if settings.alert_rules_json:
            print(json.dumps(alerts.sync_env_rules(con, settings.alert_rules_json)))
        if a.loop:
            collector.loop(con, settings)
        else:
            res = collector.run_once(con, settings, discover_worlds=not a.no_discover)
            print(json.dumps(res, indent=1, ensure_ascii=False))
    elif a.cmd == "import":
        raw = Path(a.file).read_bytes()
        rows = mapsql.parse(raw)
        upsert_server(con, a.server, name=a.server, source="manual")
        print(ingest_snapshot(con, a.server, a.day, rows, raw=raw, retention_days=settings.village_retention_days))
    elif a.cmd == "seed-demo":
        seed_demo(con, a.history)
    elif a.cmd == "export-demo":
        export_demo(con, Path(a.out))
    elif a.cmd == "prune":
        print(json.dumps(publish.prune(con, settings)))
        alerts.redact_webhooks(con)
        feeds.prune(con)
        con.commit()
        if a.vacuum:
            publish.vacuum(con)
    elif a.cmd == "fingerprint":
        print(publish.fingerprint(con))
    elif a.cmd == "export-static":
        print(json.dumps(publish.export_static(con, Path(a.out), settings)))


if __name__ == "__main__":
    main()
