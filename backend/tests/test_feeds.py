"""Canales de avisos de Discord (atalaya.feeds): configuración, detectores, motor, formato y entrega."""
import json
from datetime import datetime, timezone

import httpx
import pytest

from atalaya import feeds, mapsql, publish
from atalaya.db import connect
from atalaya.feeds import detectors
from atalaya.feeds.config import ConfigError
from atalaya.feeds.discord import DESC_MAX, Client, Result, render
from atalaya.feeds.engine import FeedState, Runner
from atalaya.feeds.world import WorldDay
from atalaya.ingest import ingest_snapshot, upsert_server

S = "ts1.x1.test.travian.com"
H1 = "https://discord.com/api/webhooks/123456789012345678/" + "a" * 40
H2 = "https://discord.com/api/webhooks/223456789012345678/" + "b" * 40
START = int(datetime(2026, 9, 1, tzinfo=timezone.utc).timestamp())


def _v(vid, x, y, uid, aid, pop, tid=1, name=None, player=None, tag=None):
    return mapsql.VillageRow(vid, x, y, tid, vid, name or f"v{vid}", uid, player or f"p{uid}", aid,
                             tag or {0: "", 1: "OWN", 2: "BAD"}.get(aid, f"A{aid}"), pop)


def _day(k: int) -> list:
    """Día k (1…8) de un mundo pequeño con un poco de todo."""
    farm = 90 if k == 1 else (110 if k >= 7 else 100)       # crece el día 2, se para, vuelve el 7
    rows = [
        _v(1, 5, 5, 10, 0, farm, player="Farm"),
        _v(2, 0, 0, 20, 1, 100 + 10 * k, player="Mine"),
        _v(3, 50, 50, 30, 2, 100 + 10 * k, player="Enemy"),
        _v(9, 100, 100, 1, 0, 500 + k, tid=5, player="Natars"),
        _v(7, 90, 90, 60, 2 if k < 3 else 1, 150 + k, player="Mover"),
        _v(8, -60, -60, 70, 0, 300 + k, player="Leaver"),
    ]
    # Aldea de Mine conquistada por Enemy el día 3.
    rows.append(_v(4, 2, 2, 20 if k < 3 else 30, 1 if k < 3 else 2, 200, player="Mine" if k < 3 else "Enemy"))
    # Los Natares se quedan una aldea abandonada el día 3.
    rows.append(_v(5, 120, 120, 40 if k < 3 else 1, 0, 80, tid=1 if k < 3 else 5,
                   player="Away" if k < 3 else "Natars"))
    if k >= 3:
        rows.append(_v(6, 3, 3, 50, 0, 20, name="Nueva"))       # fundación cerca de casa
    rows.append(_v(11, 3, -3, 50, 0, 10 + k, player="p50"))
    if k >= 2:
        rows.append(_v(12, 4, 4, 50, 0, 30 + k))
    if k < 4:
        rows.append(_v(13, -70, -70, 80, 2, 99, player="Quitter"))   # borra la cuenta el día 4
    return rows


def _ingest(con, upto: int, start: int = 1):
    for k in range(start, upto + 1):
        day = f"2026-10-{k:02d}"
        ingest_snapshot(con, S, day, _day(k))
        # Como en producción: el map.sql de un día se descarga ese mismo día.
        con.execute("UPDATE snapshots SET fetched_at=? WHERE server_id=? AND day=?", (day + "T03:00:00+00:00", S, day))
    con.commit()


@pytest.fixture
def con():
    c = connect(":memory:")
    upsert_server(c, S, name="Test 1", speed=1, status="active", start_ts=START,
                  info=json.dumps({"features": ["travelOverTheWorldEdge"]}))
    c.commit()
    return c


def _cfg(feeds_list, **top):
    base = {"server": S, "home": "0|0", "alliances": {"own": ["OWN"], "enemies": ["BAD"]},
            "webhooks": {"a": H1, "b": {"url": H2}}, "feeds": feeds_list}
    base.update(top)
    return feeds.load(json.dumps(base), env={})


class Recorder:
    """Cliente falso: guarda lo enviado y responde lo que se le programe."""

    def __init__(self, results=None):
        self.sent = []
        self.results = list(results or [])

    def send(self, hook, payload):
        self.sent.append((hook.name, payload))
        return self.results.pop(0) if self.results else Result(True)


def _now(day: str, hour: int = 12) -> datetime:
    return datetime.fromisoformat(day).replace(hour=hour, tzinfo=timezone.utc)


def _texts(payloads) -> str:
    out = []
    for _hook, p in payloads:
        for e in p["embeds"]:
            out.append(e["title"])
            out.append(e.get("description", ""))
            out += [f["value"] for f in e.get("fields", [])]
    return "\n".join(out)


# --- configuración -------------------------------------------------------------------------------
def test_config_defaults_and_normalisation():
    cfg = _cfg([{"event": "inactive", "webhook": "a", "radius": 20, "mention": "123456789012345678"},
                {"id": "w", "event": "world_digest", "webhook": "b"}])
    f = cfg.by_id("inactive@a")
    assert f.params["days"] == 3 and f.params["exclude_alliances"] == ["@own", "@allies"]
    assert f.center == (0, 0) and f.mention == "<@&123456789012345678>" and f.daily
    assert cfg.webhooks["b"].url == H2 and cfg.by_id("w").max_items == 20


def test_config_explains_every_problem():
    with pytest.raises(ConfigError) as e:
        feeds.load(json.dumps({
            "server": S, "webhooks": {"a": "https://example.com/hook", "b": H1}, "alliances": {"own": ["X"]},
            "feeds": [
                {"event": "inactive", "webhook": "b", "dayz": 3, "radius": 10},
                {"event": "conquest", "webhook": "c", "alliances": ["@enemigos"], "side": "both"},
                {"event": "inactve", "webhook": "b"},
                {"event": "player_watch", "webhook": "b"},
                {"id": "x", "event": "health", "webhook": "b"}, {"id": "x", "event": "calendar", "webhook": "b"},
            ]}), env={})
    text = "\n".join(e.value.problems)
    assert "webhooks.a" in text                                  # URL que no es de Discord
    assert "«dayz»" in text and "«days»" in text                 # clave mal escrita, con sugerencia
    assert "necesita un centro" in text                          # radio sin casa
    assert "«c»" in text and "@enemigos" in text and "side" in text
    assert "inactive" in text and "falta «players»" in text and "repetido" in text


def test_config_reads_env_and_rejects_bad_json():
    cfg = feeds.load(None, env={"ATALAYA_DISCORD_FEEDS": json.dumps(
        {"webhooks": {"a": H1}, "feeds": [{"event": "calendar", "webhook": "a"}]}),
        "ATALAYA_DEFAULT_SERVER": S, "ATALAYA_SITE_URL": "https://x.github.io/atalaya"})
    assert cfg.feeds[0].server == S and cfg.site_url == "https://x.github.io/atalaya/"
    with pytest.raises(ConfigError, match="línea 1"):
        feeds.load("{nope", env={})
    with pytest.raises(ConfigError, match="vacío"):
        feeds.load(None, env={})


# --- detectores --------------------------------------------------------------------------------------
class _State:
    def __init__(self, sent=()):
        self.sent = list(sent)
        self.warnings = []

    def sent_with_prefix(self, prefix):
        return [k for k in self.sent if k.startswith(prefix)]

    def warn(self, msg):
        self.warnings.append(msg)


def test_inactive_new_and_reactivated(con):
    _ingest(con, 8)
    cfg = _cfg([{"event": "inactive", "webhook": "a", "radius": 30, "min_confidence": 0}])
    f = cfg.feeds[0]
    w4, w5 = WorldDay(con, S, "2026-10-04"), WorldDay(con, S, "2026-10-05")
    assert detectors.inactive(w4, f, cfg, _State()) == []          # 2 días: aún no
    (sec,) = detectors.inactive(w5, f, cfg, _State())               # cruza el umbral el día 5
    assert len(sec.items) == 1 and "Farm" in sec.items[0].text and "**3 d**" in sec.items[0].text
    assert sec.items[0].key == "inactive:10:2026-10-02" and sec.title.startswith("🎯 1 nuevo inactivo")
    assert detectors.inactive(WorldDay(con, S, "2026-10-06"), f, cfg, _State()) == []  # modo "new": una vez
    # El día 7 vuelve a crecer: se avisa porque se había avisado como inactivo.
    (back,) = detectors.inactive(WorldDay(con, S, "2026-10-07"), f, cfg, _State([sec.items[0].key]))
    assert back.items[0].key == "back:10:2026-10-02" and "+10" in back.items[0].text
    # Fuera del radio o de la población pedida no aparece.
    far = _cfg([{"event": "inactive", "webhook": "a", "radius": 2, "min_confidence": 0}])
    assert detectors.inactive(w5, far.feeds[0], far, _State()) == []
    big = _cfg([{"event": "inactive", "webhook": "a", "min_pop": 101, "min_confidence": 0}])
    assert detectors.inactive(w5, big.feeds[0], big, _State()) == []


def test_inactive_daily_mode_lists_everyone_once_per_day(con):
    _ingest(con, 6)
    cfg = _cfg([{"event": "inactive", "webhook": "a", "mode": "daily", "min_confidence": 0, "days": 3}])
    (sec,) = detectors.inactive(WorldDay(con, S, "2026-10-06"), cfg.feeds[0], cfg, _State())
    assert sec.key == "inactive-daily:2026-10-06" and any("Farm" in i.text for i in sec.items)


def test_conquest_scope_sides_and_natars(con):
    _ingest(con, 4)
    w = WorldDay(con, S, "2026-10-03")
    own = _cfg([{"event": "conquest", "webhook": "a", "alliances": ["@own"]}])
    (sec,) = detectors.conquest(w, own.feeds[0], own, _State())
    assert len(sec.items) == 1 and sec.color == detectors.RED          # perdemos (2|2)
    assert "Enemy" in sec.items[0].text and "(2|2)" in sec.items[0].text
    attack_only = _cfg([{"event": "conquest", "webhook": "a", "alliances": ["@own"], "side": "attacker"}])
    assert detectors.conquest(w, attack_only.feeds[0], attack_only, _State()) == []
    # Sin filtros: todo el mundo, pero sin la aldea que se quedan los Natares…
    world = _cfg([{"event": "conquest", "webhook": "a"}])
    (sec,) = detectors.conquest(w, world.feeds[0], world, _State())
    assert len(sec.items) == 1
    # …salvo que se pida.
    natars = _cfg([{"event": "conquest", "webhook": "a", "natars": True}])
    (sec,) = detectors.conquest(w, natars.feeds[0], natars, _State())
    assert len(sec.items) == 2
    # El día 4 Quitter borra la cuenta: no es una destrucción salvo que se pida.
    w4 = WorldDay(con, S, "2026-10-04")
    assert detectors.conquest(w4, world.feeds[0], world, _State()) == []
    deleted = _cfg([{"event": "conquest", "webhook": "a", "deleted": True}])
    (sec,) = detectors.conquest(w4, deleted.feeds[0], deleted, _State())
    assert "🗑️" in sec.items[0].text


def test_settlement_moves_watch_and_alliance_report(con):
    _ingest(con, 4)
    w = WorldDay(con, S, "2026-10-03")
    cfg = _cfg([{"event": "settlement", "webhook": "a", "radius": 10},
                {"event": "alliance_moves", "webhook": "a", "alliances": ["@own"]},
                {"event": "player_watch", "webhook": "b", "players": ["mine", 999]},
                {"event": "alliance_report", "webhook": "b"}])
    (st,) = detectors.settlement(w, cfg.feeds[0], cfg, _State())
    assert "Nueva" in st.items[0].text and st.items[0].key == "founded:6"
    (mv,) = detectors.alliance_moves(w, cfg.feeds[1], cfg, _State())
    assert "Mover" in mv.items[0].text and "‹BAD› → ‹OWN›" in mv.items[0].text
    state = _State()
    (pw,) = detectors.player_watch(w, cfg.feeds[2], cfg, state)
    assert "💔" in pw.items[0].text and "Enemy" in pw.items[0].text
    assert state.warnings and "999" in state.warnings[0]
    (rep,) = detectors.alliance_report(w, cfg.feeds[3], cfg, _State())
    assert rep.key.startswith("ally:1:") and "Pierde 1" in rep.description and "Mover" in rep.description
    assert rep.color == detectors.RED and [f[0] for f in rep.fields] == ["Población", "Miembros", "Aldeas", "Puesto"]


def test_world_digest_keeps_natars_apart(con):
    _ingest(con, 3)
    cfg = _cfg([{"event": "world_digest", "webhook": "a"}])
    (sec,) = detectors.world_digest(WorldDay(con, S, "2026-10-03"), cfg.feeds[0], cfg, _State())
    fields = {n: v for n, v, _ in sec.fields}
    assert "Conquistas: 1" in fields["Hoy"] and "Natares se quedan 1" in fields["Hoy"]
    assert "Natars" not in fields["📈 Más crecen"] and "Enemy" in fields["⚔️ Más conquistan"]
    assert "‹BAD› ⚔ ‹OWN›: 0–1" in fields["🔥 Frentes"] or "‹OWN› ⚔ ‹BAD›: 0–1" in fields["🔥 Frentes"]
    assert sec.title == "🌍 Test 1 · día 33" and "OWN" in sec.description


def test_calendar_reminders(con):
    _ingest(con, 2)
    ts = int(datetime(2026, 10, 20, 18, tzinfo=timezone.utc).timestamp())
    con.execute("UPDATE servers SET info=? WHERE id=?", (json.dumps({"artefacts": ts, "plans": ts + 99 * 86400}), S))
    cfg = _cfg([{"event": "calendar", "webhook": "a"}])
    w = WorldDay(con, S, "2026-10-02")
    run = lambda now: detectors.calendar(w, cfg.feeds[0], cfg, _State(), now=now)  # noqa: E731
    assert run(datetime(2026, 10, 10, tzinfo=timezone.utc)) == []                 # 10 días: ninguno
    (s7,) = run(datetime(2026, 10, 15, tzinfo=timezone.utc))                      # 5,75 días -> umbral 7
    assert s7.key == f"cal:artefacts:{ts}:7" and "faltan 6 días" in s7.title and f"<t:{ts}:R>" in s7.description
    (s1,) = run(datetime(2026, 10, 20, 2, tzinfo=timezone.utc))
    assert s1.key.endswith(":1") and "mañana" in s1.title
    (out,) = run(datetime(2026, 10, 20, 20, tzinfo=timezone.utc))
    assert out.key.endswith(":out") and "disponibles" in out.title
    assert run(datetime(2026, 10, 23, tzinfo=timezone.utc)) == []


# --- formato ----------------------------------------------------------------------------------
def test_render_respects_discord_limits_and_covers_every_key():
    cfg = _cfg([{"event": "conquest", "webhook": "a", "max_items": 100, "mention": "<@&123456789012345678>"}])
    f = cfg.feeds[0]
    items = [detectors.Item(f"k{i}", f"línea {i} " + "x" * 180) for i in range(130)]
    sec = detectors.Section(title="T", items=items, description="intro", key="sec")
    msgs = render([sec, detectors.Section(title="Otra", key="other", fields=[("a", "b", True)])], f, cfg,
                  cfg.webhooks["a"], world="W", day="2026-10-01", fetched_at="2026-10-01T10:00:00+00:00")
    keys = [k for m in msgs for k in m.keys]
    assert sorted(keys) == sorted([f"k{i}" for i in range(130)] + ["sec", "other"])
    for m in msgs:
        p = m.payload
        assert len(p["embeds"]) <= 10
        assert sum(len(e["title"]) + len(e.get("description", "")) + len(e["footer"]["text"]) +
                   sum(len(x["name"]) + len(x["value"]) for x in e.get("fields", [])) for e in p["embeds"]) <= 6000
        assert all(len(e.get("description", "")) <= DESC_MAX for e in p["embeds"])
        assert p["allowed_mentions"] == {"parse": [], "roles": ["123456789012345678"]}
    assert msgs[0].payload["content"] == "<@&123456789012345678>" and "content" not in msgs[-1].payload
    assert "… y 30 más" in msgs[-1].payload["embeds"][-2]["description"] or \
        any("… y 30 más" in e.get("description", "") for m in msgs for e in m.payload["embeds"])


def test_names_cannot_inject_markdown_or_mentions():
    assert detectors.md("**x**_@everyone[a](b)") == "\\*\\*x\\*\\*\\_@​everyone(a)(b)"


# --- motor ----------------------------------------------------------------------------------
def test_engine_first_run_catch_up_and_no_repeats(con):
    _ingest(con, 3)
    cfg = _cfg([{"id": "c", "event": "conquest", "webhook": "a", "alliances": ["@own"]},
                {"id": "s", "event": "settlement", "webhook": "b", "radius": 10}])
    rec = Recorder()
    res = Runner(con, cfg, client=rec, now=_now("2026-10-03")).run()
    assert [r.days for r in res] == [["2026-10-03"], ["2026-10-03"]]       # aviso nuevo: solo el último día
    assert len(rec.sent) == 2 and "(2|2)" in _texts(rec.sent[:1])
    assert Runner(con, cfg, client=rec, now=_now("2026-10-03", 13)).run()[0].messages == 0   # nada nuevo
    assert len(rec.sent) == 2
    # Llegan dos días de golpe: se avisan los dos, en orden.
    _ingest(con, 5, start=4)
    res = Runner(con, cfg, client=rec, now=_now("2026-10-05")).run()
    assert res[0].days == ["2026-10-04", "2026-10-05"]
    # Ni siquiera borrando el estado del día se repite lo ya avisado (claves en feed_sent).
    con.execute("UPDATE feed_state SET last_day='2026-10-02'")
    n = len(rec.sent)
    Runner(con, cfg, client=rec, now=_now("2026-10-05", 13)).run()
    assert len(rec.sent) == n
    st = con.execute("SELECT * FROM feed_state WHERE feed_id='c'").fetchone()
    assert st["last_day"] == "2026-10-05" and st["sent"] == 1 and st["last_error"] is None


def test_engine_old_snapshot_does_not_flood(con):
    _ingest(con, 3)
    cfg = _cfg([{"id": "c", "event": "conquest", "webhook": "a"}])
    rec = Recorder()
    (r,) = Runner(con, cfg, client=rec, now=_now("2026-10-09")).run()
    assert rec.sent == [] and "próxima" in r.note
    assert con.execute("SELECT last_day FROM feed_state").fetchone()[0] == "2026-10-03"


def test_engine_retries_transient_errors_and_reports_permanent_ones(con):
    _ingest(con, 3)
    cfg = _cfg([{"id": "c", "event": "conquest", "webhook": "a", "alliances": ["@own"]},
                {"id": "salud", "event": "health", "webhook": "b"}])
    rec = Recorder([Result(False, retry=True, error="Discord respondió 503")])
    res = Runner(con, cfg, client=rec, now=_now("2026-10-03")).run()
    assert res[0].retry and res[0].days == []
    assert con.execute("SELECT last_day FROM feed_state WHERE feed_id='c'").fetchone()[0] is None
    assert "503" in _texts([rec.sent[-1]])                         # el canal de salud lo cuenta
    rec2 = Recorder()
    Runner(con, cfg, client=rec2, now=_now("2026-10-03", 13)).run()  # la siguiente pasada lo entrega
    assert "(2|2)" in _texts(rec2.sent)
    # Un webhook borrado no bloquea: se avanza y se avisa una vez al día en salud.
    _ingest(con, 4, start=4)
    cfg = _cfg([{"id": "c", "event": "conquest", "webhook": "a", "deleted": True},   # el día 4 se borra una cuenta
                {"id": "salud", "event": "health", "webhook": "b"}])
    rec3 = Recorder([Result(False, error="el webhook ya no existe")])
    res = Runner(con, cfg, client=rec3, now=_now("2026-10-04")).run()
    assert not res[0].retry and res[0].days == ["2026-10-04"]
    assert con.execute("SELECT last_error FROM feed_state WHERE feed_id='c'").fetchone()[0] == "el webhook ya no existe"
    assert "el webhook ya no existe" in _texts([rec3.sent[-1]])


def test_engine_health_warns_when_data_is_stale(con):
    _ingest(con, 2)
    cfg = _cfg([{"id": "salud", "event": "health", "webhook": "b", "stale_hours": 30}])
    rec = Recorder()
    Runner(con, cfg, client=rec, now=datetime.now(timezone.utc).replace(year=2030)).run()
    Runner(con, cfg, client=rec, now=datetime.now(timezone.utc).replace(year=2030)).run()
    assert len(rec.sent) == 1 and "sin datos nuevos" in _texts(rec.sent)


def test_preview_and_replay_do_not_touch_state(con):
    _ingest(con, 3)
    cfg = _cfg([{"id": "c", "event": "conquest", "webhook": "a", "alliances": ["@own"]}])
    lines = []
    Runner(con, cfg, dry_run=True, replay=True, echo=lines.append, now=_now("2026-10-03")).run()
    assert any("(2|2)" in ln for ln in lines) and not any("https://" in ln for ln in lines)
    rec = Recorder()
    Runner(con, cfg, client=rec, replay=True, record=False, now=_now("2026-10-03")).run()
    assert len(rec.sent) == 1
    assert con.execute("SELECT COUNT(*) FROM feed_state").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM feed_sent").fetchone()[0] == 0


def test_state_never_stores_webhook_urls_and_changes_fingerprint(con):
    _ingest(con, 3)
    before = publish.fingerprint(con)
    cfg = _cfg([{"id": "c", "event": "conquest", "webhook": "a", "alliances": ["@own"]}])
    Runner(con, cfg, client=Recorder(), now=_now("2026-10-03")).run()
    assert publish.fingerprint(con) != before
    dump = "\n".join(con.iterdump())
    assert "discord.com" not in dump and "a" * 40 not in dump
    st = FeedState(con, "c", S)
    assert st.sent_with_prefix("conquest:") == ["conquest:4:2026-10-03:conquered"]


# --- entrega ---------------------------------------------------------------------------------
def _client(handler):
    waits = []
    return Client(httpx.Client(transport=httpx.MockTransport(handler)), sleep=waits.append), waits


def test_client_waits_on_429_and_paces_by_headers():
    calls = []

    def handler(req):
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(429, json={"retry_after": 1.5, "global": False})
        return httpx.Response(200, json={"id": "1"}, headers={"x-ratelimit-remaining": "0",
                                                               "x-ratelimit-reset-after": "2"})
    client, waits = _client(handler)
    hook = _cfg([{"event": "calendar", "webhook": "a"}]).webhooks["a"]
    assert client.send(hook, {"content": "x"}).ok
    assert waits == [1.75, 2.0] and calls[0].url.params["wait"] == "true"


def test_client_classifies_errors_and_hides_the_token():
    hook = feeds.load(json.dumps({"server": S, "webhooks": {"f": {"url": H1, "thread_id": "987654321"}},
                                  "feeds": [{"event": "calendar", "webhook": "f"}]}), env={}).webhooks["f"]
    gone, _ = _client(lambda req: httpx.Response(404, json={"code": 10015}))
    r = gone.send(hook, {})
    assert not r.ok and not r.retry and "no existe" in r.error
    flaky, waits = _client(lambda req: httpx.Response(502))
    r = flaky.send(hook, {})
    assert r.retry and len(waits) == 5
    bad, _ = _client(lambda req: httpx.Response(400, text=f"bad {H1}"))
    r = bad.send(hook, {})
    assert not r.retry and H1 not in r.error and "400" in r.error
    seen = []
    ok, _ = _client(lambda req: seen.append(req) or httpx.Response(204))
    ok.send(hook, {})
    assert seen[0].url.params["thread_id"] == "987654321"


def test_cli_check_and_preview(tmp_path, capsys, monkeypatch):
    from atalaya import cli
    db = tmp_path / "a.db"
    c = connect(db)
    upsert_server(c, S, name="Test 1", speed=1, status="active", start_ts=START)
    c.commit()
    for k in (1, 2, 3):
        ingest_snapshot(c, S, f"2026-10-0{k}", _day(k))
    c.close()
    conf = tmp_path / "feeds.json"
    conf.write_text(json.dumps({"server": S, "home": "0|0", "alliances": {"own": ["OWN", "NOPE"]},
                                "webhooks": {"a": H1}, "feeds": [{"event": "conquest", "webhook": "a",
                                                                  "alliances": ["@own"]}]}), encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        cli.main(["--db", str(db), "feeds", "check", "--file", str(conf)])
    out = capsys.readouterr().out
    assert e.value.code == 0 and "«NOPE» no existe" in out and "a 0" not in out
    with pytest.raises(SystemExit):
        cli.main(["--db", str(db), "feeds", "preview", "--file", str(conf)])
    out = capsys.readouterr().out
    assert "(2|2)" in out and H1 not in out
    conf.write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        cli.main(["--db", str(db), "feeds", "check", "--file", str(conf)])
    assert e.value.code == 1


# --- zonas de los miembros ---------------------------------------------------------------------------
T1, T2 = "1111111111111111111", "2222222222222222222"
U1 = "3333333333333333333"


class AreaRecorder(Recorder):
    """Recorder que además sirve el mensaje de registro de zonas y apunta a qué hilo va cada envío."""

    def __init__(self, message=None, error=None):
        super().__init__()
        self.message, self.error, self.reads, self.threads = message, error, 0, []

    def get_message(self, hook, message_id):
        self.reads += 1
        if self.error:
            return Result(False, error=self.error), None
        return Result(True), self.message

    def send(self, hook, payload):
        self.threads.append(hook.thread_id)
        return super().send(hook, payload)


def _area_cfg(**feed):
    return _cfg([{"id": "zona", "event": "settlement", "webhook": "a", "per_area": True, **feed},
                 {"id": "salud", "event": "health", "webhook": "b"}],
                areas={"webhook": "b", "message_id": "4444444444444444444"})


def test_areas_registry_parse_and_render():
    msg = feeds.areas.render([feeds.areas.Area(T1, 3, 3, 5, U1), feeds.areas.Area(T2, -60, -60, 20)])
    found, problems = feeds.areas.parse(msg)
    assert found == [feeds.areas.Area(T1, 3, 3, 5, U1), feeds.areas.Area(T2, -60, -60, 20)] and problems == []
    found, problems = feeds.areas.parse({"content": "hola", "embeds": []})
    assert found == [] and "marca" in problems[0]
    found, problems = feeds.areas.parse({"content": f"atalaya-areas v1\n{T1} 900 0 5\n{T2} 1 1 5\n{T2} 2 2 7"})
    assert found == [feeds.areas.Area(T2, 2, 2, 7)] and "fuera de rango" in problems[0]


def test_areas_config_validation():
    cfg = _area_cfg(mention="@member")
    assert cfg.areas.webhook == "b" and cfg.feeds[0].per_area and "webhooks sin" not in " ".join(cfg.warnings)
    with pytest.raises(ConfigError) as e:
        _cfg([{"event": "world_digest", "webhook": "a", "per_area": True},
              {"event": "conquest", "webhook": "a", "mention": "@member"}])
    text = "\n".join(e.value.problems)
    assert "per_area solo vale" in text and 'necesita "areas"' in text and "@member" in text
    with pytest.raises(ConfigError) as e:
        _cfg([{"event": "calendar", "webhook": "a"}], areas={"webhook": "zz", "message_id": "1"})
    assert "areas" in e.value.problems[0]


def test_per_area_feeds_go_to_each_thread_with_their_own_centre(con):
    _ingest(con, 3)
    reg = feeds.areas.render([feeds.areas.Area(T1, 3, 3, 2, U1), feeds.areas.Area(T2, -60, -60, 5)])
    cfg = _area_cfg(mention="@member")
    rec = AreaRecorder(reg)
    res = Runner(con, cfg, client=rec, now=_now("2026-10-03")).run()
    assert rec.reads == 1                                        # una lectura por pasada
    assert [r.feed for r in res][:2] == [f"zona#{T1}", f"zona#{T2}"]
    # La aldea nueva (3|3) solo entra en la zona de T1; T2 está lejos y no recibe nada.
    assert rec.threads == [T1] and "Nueva" in _texts(rec.sent)
    assert rec.sent[0][1]["content"] == f"<@{U1}>" and rec.sent[0][1]["allowed_mentions"]["users"] == [U1]
    states = {r[0] for r in con.execute("SELECT feed_id FROM feed_state")}
    assert {f"zona#{T1}", f"zona#{T2}"} <= states
    # Sin repetir en la pasada siguiente; una zona nueva empieza sin arrastrar el pasado.
    rec2 = AreaRecorder(feeds.areas.render([feeds.areas.Area(T1, 3, 3, 2, U1),
                                            feeds.areas.Area("5555555555555555555", 3, 3, 9)]))
    Runner(con, cfg, client=rec2, now=_now("2026-10-03", 13)).run()
    assert rec2.threads == ["5555555555555555555"]               # la zona nueva sí ve lo de hoy, una vez


def test_unreadable_registry_holds_area_feeds_and_warns(con):
    _ingest(con, 3)
    cfg = _area_cfg()
    rec = AreaRecorder(error="el mensaje de registro ya no existe")
    res = Runner(con, cfg, client=rec, now=_now("2026-10-03")).run()
    assert [r.feed for r in res] == ["salud"] and rec.reads == 1
    assert "registro de zonas" in _texts(rec.sent) and "ya no existe" in _texts(rec.sent)
    # Cuando el registro vuelve, la zona se pone al día.
    rec2 = AreaRecorder(feeds.areas.render([feeds.areas.Area(T1, 3, 3, 2)]))
    Runner(con, cfg, client=rec2, now=_now("2026-10-03", 13)).run()
    assert rec2.threads == [T1]


def test_client_reads_registry_and_names_a_deleted_thread():
    hook = feeds.load(json.dumps({"server": S, "webhooks": {"f": H1},
                                  "feeds": [{"event": "calendar", "webhook": "f"}]}), env={}).webhooks["f"]
    seen = []
    ok, _ = _client(lambda req: seen.append(req) or httpx.Response(200, json={"content": "x"}))
    r, msg = ok.get_message(hook, "4444444444444444444")
    assert r.ok and msg == {"content": "x"} and seen[0].url.path.endswith("/messages/4444444444444444444")
    gone, _ = _client(lambda req: httpx.Response(404, json={"code": 10008}))
    r, msg = gone.get_message(hook, "1")
    assert not r.ok and msg is None and "registro" in r.error
    from dataclasses import replace
    thread_gone, _ = _client(lambda req: httpx.Response(404, json={"code": 10003}))
    r = thread_gone.send(replace(hook, thread_id=T1), {})
    assert not r.ok and "hilo" in r.error
