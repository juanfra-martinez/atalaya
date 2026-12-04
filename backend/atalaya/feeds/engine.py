"""Motor de los canales de avisos.

En cada pasada, para cada aviso configurado:

* Los avisos diarios miran las instantáneas (``map.sql``) posteriores a la última que ya avisaron
  (``feed_state.last_day``) y las procesan en orden, hasta ``MAX_CATCHUP``. Así, si una pasada falla o
  Discord no responde, la siguiente se pone al día sin repetir nada. Un aviso nuevo empieza por la
  última instantánea (si es reciente): nunca inunda el canal con el pasado.
* Los avisos por hora (calendario, salud) se evalúan siempre.
* Cada cosa avisada deja su clave en ``feed_sent``: no se repite aunque se relance la pasada.

Un fallo pasajero (red, 5xx, 429 largo) no avanza el estado: se reintenta en la siguiente pasada.
Un fallo definitivo (webhook borrado, mensaje rechazado) se registra en ``feed_state.last_error``,
se avisa en el canal de salud si lo hay, y no bloquea los días siguientes.
"""
from __future__ import annotations

import logging
import os
import sqlite3
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Callable

from . import areas as areas_mod
from . import detectors
from .config import Feed, FeedsConfig
from .discord import Client, Message, Result, render, to_text
from .texts import t
from .world import WorldDay

log = logging.getLogger("atalaya.feeds")

MAX_CATCHUP = 3          # instantáneas pendientes que se avisan como mucho de una vez
FRESH_HOURS = 48         # un aviso nuevo solo empieza por una instantánea más reciente que esto
SENT_RETENTION_DAYS = 90


@dataclass
class FeedResult:
    feed: str
    event: str
    server: str
    webhook: str
    days: list[str] = field(default_factory=list)
    messages: int = 0
    items: int = 0
    error: str | None = None
    retry: bool = False
    note: str | None = None


class FeedState:
    """Estado guardado de un aviso en un mundo."""

    def __init__(self, con: sqlite3.Connection, feed_id: str, server: str, *, readonly: bool = False,
                 ignore_sent: bool = False):
        self.con, self.feed_id, self.server = con, feed_id, server
        self.readonly, self.ignore_sent = readonly, ignore_sent
        self.warnings: list[str] = []
        r = con.execute("SELECT * FROM feed_state WHERE feed_id=? AND server_id=?", (feed_id, server)).fetchone()
        self.row = dict(r) if r else None

    @property
    def last_day(self) -> str | None:
        return self.row["last_day"] if self.row else None

    def is_sent(self, key: str) -> bool:
        if self.ignore_sent:
            return False
        return self.con.execute("SELECT 1 FROM feed_sent WHERE feed_id=? AND key=?", (self.feed_id, key)).fetchone() is not None

    def sent_with_prefix(self, prefix: str) -> list[str]:
        return [r[0] for r in self.con.execute(
            "SELECT key FROM feed_sent WHERE feed_id=? AND key >= ? AND key < ?",
            (self.feed_id, prefix, prefix + "￿"))]

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)

    def mark(self, keys: list[str], day: str | None) -> None:
        if self.readonly or not keys:
            return
        self.con.executemany("INSERT OR IGNORE INTO feed_sent(feed_id, key, day) VALUES (?,?,?)",
                             [(self.feed_id, k, day) for k in keys])

    def save(self, *, last_day: str | None = None, ok: bool | None = None, error: str | None = None,
             sent: int = 0, now: datetime) -> None:
        if self.readonly:
            return
        stamp = now.isoformat(timespec="seconds")
        self.con.execute(
            "INSERT INTO feed_state(feed_id, server_id, last_day, last_run, last_ok, last_error, sent) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(feed_id, server_id) DO UPDATE SET "
            "last_day=COALESCE(excluded.last_day, feed_state.last_day), last_run=excluded.last_run, "
            "last_ok=COALESCE(excluded.last_ok, feed_state.last_ok), last_error=excluded.last_error, "
            "sent=feed_state.sent + excluded.sent",
            (self.feed_id, self.server, last_day, stamp, stamp if ok else None, error, sent))
        self.row = dict(self.con.execute("SELECT * FROM feed_state WHERE feed_id=? AND server_id=?",
                                         (self.feed_id, self.server)).fetchone())


def _snapshot_days(con: sqlite3.Connection, server: str) -> list[sqlite3.Row]:
    return con.execute("SELECT day, fetched_at FROM snapshots WHERE server_id=? ORDER BY day", (server,)).fetchall()


def _fresh(fetched_at: str | None, now: datetime) -> bool:
    if not fetched_at:
        return False
    ts = datetime.fromisoformat(fetched_at)
    ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    return now - ts <= timedelta(hours=FRESH_HOURS)


def _pending(sections: list[detectors.Section], state: FeedState) -> list[detectors.Section]:
    """Quita lo ya avisado: secciones de resumen enteras, o elementos sueltos del resto."""
    out = []
    for s in sections:
        if s.key:
            if not state.is_sent(s.key):
                out.append(s)
            continue
        items = [i for i in s.items if not state.is_sent(i.key)]
        if items:
            out.append(detectors.Section(**{**s.__dict__, "items": items}))
    return out


class Runner:
    def __init__(self, con: sqlite3.Connection, cfg: FeedsConfig, *, client: Client | None = None,
                 now: datetime | None = None, dry_run: bool = False, replay: bool = False,
                 echo: Callable[[str], None] | None = None, day: str | None = None, record: bool = True,
                 areas: list[areas_mod.Area] | None = None):
        self.con, self.cfg = con, cfg
        self.record = record and not dry_run
        self.client = client
        self.now = now or datetime.now(timezone.utc)
        self.dry_run, self.replay = dry_run, replay
        self.echo = echo or (lambda s: None)
        self.day = day
        self.errors: list[tuple[str, str, str]] = []
        self.warnings: list[str] = list(cfg.warnings)
        self.areas = areas  # None: se leen del registro cuando haga falta

    def hook(self, feed: Feed):
        hook = self.cfg.webhooks[feed.webhook]
        return replace(hook, thread_id=feed.thread_id) if feed.thread_id else hook

    def load_areas(self) -> list[areas_mod.Area] | None:
        """Lee el registro de zonas con el webhook que lo mandó. None si no se puede (se avisa y se sigue)."""
        if self.areas is not None:
            return self.areas
        reg = self.cfg.areas
        if reg is None:
            return None
        client = self.client or Client()
        try:
            r, msg = client.get_message(self.cfg.webhooks[reg.webhook], reg.message_id)
        finally:
            if client is not self.client:
                client.close()
        if not r.ok or msg is None:
            self.warnings.append(f"no se pudo leer el registro de zonas ({r.error}); los avisos por zona esperan "
                                 "a la próxima pasada")
            self.areas = []  # no se reintenta en esta pasada
            return None
        found, problems = areas_mod.parse(msg)
        self.warnings += [f"registro de zonas: {p}" for p in problems]
        self.areas = found
        log.info("registro de zonas: %d zona(s)", len(found))
        return found

    # --- entrega ---------------------------------------------------------------------------
    def _deliver(self, feed: Feed, state: FeedState, sections: list[detectors.Section], w: WorldDay | None,
                 res: FeedResult, day: str | None) -> Result:
        if not self.replay:
            sections = _pending(sections, state)
        if not sections:
            return Result(True)
        hook = self.hook(feed)
        msgs: list[Message] = render(sections, feed, self.cfg, hook, world=w.name if w else None,
                                     day=w.day if w else None, fetched_at=w.snap["fetched_at"] if w and w.snap else None)
        res.items += sum(len(s.items) or 1 for s in sections)
        for msg in msgs:
            if self.dry_run:
                where = f"#{hook.name}" + (f" › {feed.area.coord} r{feed.area.radius}" if feed.area else "")
                self.echo(f"── {feed.id} → {where}" + (f" · {day}" if day else ""))
                self.echo(to_text(msg))
                res.messages += 1
                continue
            r = self.client.send(hook, msg.payload)
            if not r.ok:
                return r
            state.mark(msg.keys, day)
            res.messages += 1
        return Result(True)

    def _detect(self, feed: Feed, w: WorldDay, state: FeedState) -> list[detectors.Section]:
        fn = detectors.DETECTORS[feed.event]
        if feed.event == "calendar":
            return fn(w, feed, self.cfg, state, now=self.now)
        if feed.event == "health":
            return fn(w, feed, self.cfg, state, now=self.now, errors=self.errors, warnings=self.warnings)
        return fn(w, feed, self.cfg, state)

    # --- un aviso ---------------------------------------------------------------------------
    def run_feed(self, feed: Feed) -> FeedResult:
        hook = self.hook(feed)
        res = FeedResult(feed.id, feed.event, feed.server, hook.masked + (f" › {feed.thread_id}" if feed.thread_id else ""))
        if not self.con.execute("SELECT 1 FROM servers WHERE id=?", (feed.server,)).fetchone():
            res.note = f"el mundo {feed.server} no está en la base"
            self.warnings.append(f"{feed.id}: {res.note}")
            return res
        snaps = _snapshot_days(self.con, feed.server)
        if not snaps:
            res.note = "el mundo aún no tiene instantáneas"
            return res
        state = FeedState(self.con, feed.id, feed.server, readonly=not self.record, ignore_sent=self.replay)
        latest = snaps[-1]
        if self.day:
            latest = next((s for s in snaps if s["day"] == self.day), None)
            if latest is None:
                res.note = f"no hay instantánea del {self.day}"
                return res
        error = None
        saved = 0  # mensajes ya sumados a feed_state.sent
        try:
            if feed.daily:
                if self.replay or self.day:
                    todo = [latest["day"]]
                elif state.last_day is None:
                    todo = [latest["day"]] if _fresh(latest["fetched_at"], self.now) else []
                    if not todo:
                        state.save(last_day=latest["day"], now=self.now)
                        res.note = "empieza con la próxima instantánea"
                else:
                    todo = [s["day"] for s in snaps if s["day"] > state.last_day]
                    if len(todo) > MAX_CATCHUP:
                        res.note = f"{len(todo) - MAX_CATCHUP} instantáneas antiguas sin avisar"
                        todo = todo[-MAX_CATCHUP:]
                for day in todo:
                    w = WorldDay(self.con, feed.server, day)
                    if w.prev is None and feed.event != "world_digest":
                        state.save(last_day=day, now=self.now)  # sin día anterior no hay diferencias
                        continue
                    r = self._deliver(feed, state, self._detect(feed, w, state), w, res, day)
                    if not r.ok and r.retry:
                        error, res.retry = r.error, True
                        break
                    if not r.ok:
                        error = r.error
                    res.days.append(day)
                    state.save(last_day=day, ok=r.ok, error=r.error, sent=res.messages - saved, now=self.now)
                    saved = res.messages
                    self.con.commit()
            else:
                w = WorldDay(self.con, feed.server, snaps[-1]["day"])
                r = self._deliver(feed, state, self._detect(feed, w, state), w, res, None)
                if not r.ok:
                    error, res.retry = r.error, r.retry
        except Exception as e:  # noqa: BLE001 — un aviso roto no debe parar a los demás
            log.exception("%s: error al preparar el aviso", feed.id)
            error = f"error interno: {type(e).__name__}: {e}"
        res.error = error
        state.save(ok=error is None, error=error, sent=res.messages - saved, now=self.now)
        for wmsg in state.warnings:
            if wmsg not in self.warnings:
                self.warnings.append(wmsg)
        if error and self.record:
            self.errors.append((feed.id, feed.webhook, error))
        self.con.commit()
        return res

    def run(self, only: set[str] | None = None) -> list[FeedResult]:
        feeds = []
        for f in self.cfg.feeds:
            if not f.enabled or (only and f.id not in only):
                continue
            if f.per_area:
                found = self.load_areas()
                feeds += areas_mod.expand(f, found or [])
            else:
                feeds.append(f)
        # Salud al final: así puede contar los fallos de los demás en esta misma pasada.
        feeds.sort(key=lambda f: f.event == "health")
        return [self.run_feed(f) for f in feeds]


def prune(con: sqlite3.Connection, days: int = SENT_RETENTION_DAYS) -> int:
    return con.execute("DELETE FROM feed_sent WHERE sent_at < datetime('now', ?)", (f"-{days} days",)).rowcount


def send_test(cfg: FeedsConfig, client: Client, only: set[str] | None = None) -> dict[str, Result]:
    """Manda a cada webhook un mensaje de prueba con la lista de avisos que recibirá."""
    out = {}
    for name, hook in cfg.webhooks.items():
        if only and name not in only:
            continue
        feeds = [f for f in cfg.feeds if f.webhook == name and f.enabled]
        lang = feeds[0].lang if feeds else cfg.lang
        lines = [f"• {describe(f, cfg)}" for f in feeds] or [t(lang, "test.none")]
        if cfg.areas and cfg.areas.webhook == name:
            lines.append("• 📍 " + ("registro de zonas de los miembros" if lang == "es" else "members' areas registry"))
        payload = {"username": hook.username or cfg.username, "allowed_mentions": {"parse": []},
                   "embeds": [{"title": t(lang, "test.title"), "color": 0x2ECC71,
                               "description": t(lang, "test.desc") + "\n" + "\n".join(lines),
                               "footer": {"text": ", ".join(sorted({f.server for f in feeds})) or "Atalaya"}}]}
        if hook.avatar_url or cfg.avatar_url:
            payload["avatar_url"] = hook.avatar_url or cfg.avatar_url
        out[name] = client.send(hook, payload)
    return out


def describe(feed: Feed, cfg: FeedsConfig) -> str:
    """Una línea que explica qué hace un aviso, en su idioma."""
    p, L = feed.params, feed.lang

    def refs(xs) -> str:
        names = []
        for r in xs or []:
            if isinstance(r, str) and r.startswith("@"):
                names.append("/".join(map(str, cfg.alliances.get(r[1:], []))))   # un grupo vacío no suma nada
            else:
                names.append(str(r))
        return ", ".join(n for n in names if n) or "—"

    def scope() -> str:
        if feed.per_area:
            return t(L, "scope.area")
        parts = []
        if p.get("radius") and feed.center:
            parts.append(t(L, "scope.radius", r=int(p["radius"]), coord=f"({feed.center[0]}|{feed.center[1]})"))
        if p.get("alliances"):
            parts.append(t(L, "scope.alliances", alliances=refs(p["alliances"])))
        return t(L, "scope.or").join(parts)

    if feed.event == "inactive":
        near = t(L, "scope.radius", r=int(p["radius"]), coord=f"({feed.center[0]}|{feed.center[1]})") if p.get("radius") and feed.center else ""
        if feed.per_area:
            near = t(L, "scope.area")
        return t(L, "event.inactive", near=near, days=p["days"])
    if feed.event in ("conquest", "settlement", "alliance_moves"):
        return t(L, "event." + feed.event, scope=scope())
    if feed.event == "player_watch":
        return t(L, "event.player_watch", players=", ".join(map(str, p["players"])))
    if feed.event == "alliance_report":
        return t(L, "event.alliance_report", alliances=refs(p["alliances"]))
    return t(L, "event." + feed.event)


def github_annotations(results: list[FeedResult], warnings: list[str]) -> list[str]:
    """Líneas ``::warning::`` para que los problemas se vean en la página de la ejecución de Actions."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return []
    out = [f"::warning title=Aviso {r.feed}::{r.error}" for r in results if r.error]
    out += [f"::warning title=Configuración de avisos::{w}" for w in warnings]
    return out
