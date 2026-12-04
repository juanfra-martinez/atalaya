"""Lo que necesitan los avisos de un mundo en un día concreto, cargado una vez y bajo demanda."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timezone
from functools import cached_property

from ..analytics import player_inactivity
from ..geo import distance, wraps

HISTORY = 30  # instantáneas que mira el modelo de inactividad
NATARS_TRIBE = 5


def _utc_day(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


class WorldDay:
    def __init__(self, con: sqlite3.Connection, server: str, day: str):
        self.con = con
        self.server = server
        self.day = day
        self.srow = con.execute("SELECT * FROM servers WHERE id=?", (server,)).fetchone()
        if self.srow is None:
            raise KeyError(server)
        try:
            self.info = json.loads(self.srow["info"]) if self.srow["info"] else {}
        except ValueError:
            self.info = {}
        self.name = self.srow["name"] or server
        self.speed = self.srow["speed"] or 1
        self.radius = self.srow["map_radius"] or 200
        self.wrap = wraps(self.info)
        self.days = [r[0] for r in con.execute(
            "SELECT day FROM snapshots WHERE server_id=? AND day<=? ORDER BY day DESC LIMIT ?",
            (server, day, HISTORY))][::-1]
        self.prev = self.days[-2] if len(self.days) >= 2 else None
        self.snap = con.execute("SELECT * FROM snapshots WHERE server_id=? AND day=?", (server, day)).fetchone()
        self.base = f"https://{server}"

    # --- maestros --------------------------------------------------------------------------
    @cached_property
    def names(self) -> dict[int, str]:
        return {r[0]: r[1] for r in self.con.execute("SELECT uid, name FROM players WHERE server_id=?", (self.server,))}

    @cached_property
    def tribes(self) -> dict[int, int]:
        return {r[0]: r[1] for r in self.con.execute("SELECT uid, tid FROM players WHERE server_id=?", (self.server,))}

    @cached_property
    def tags(self) -> dict[int, str]:
        return {r[0]: r[1] for r in self.con.execute("SELECT aid, tag FROM alliances WHERE server_id=?", (self.server,))}

    def _players_on(self, day: str | None) -> dict[int, tuple[int, int, int]]:
        if not day:
            return {}
        return {r[0]: (r[1] or 0, r[2], r[3]) for r in self.con.execute(
            "SELECT uid, aid, pop, villages FROM player_days WHERE server_id=? AND day=?", (self.server, day))}

    @cached_property
    def players(self) -> dict[int, tuple[int, int, int]]:
        """uid -> (aid, pop, aldeas) del día."""
        return self._players_on(self.day)

    @cached_property
    def players_prev(self) -> dict[int, tuple[int, int, int]]:
        return self._players_on(self.prev)

    def _alliances_on(self, day: str | None) -> dict[int, tuple[int, int, int]]:
        if not day:
            return {}
        return {r[0]: (r[1], r[2], r[3]) for r in self.con.execute(
            "SELECT aid, pop, members, villages FROM alliance_days WHERE server_id=? AND day=?", (self.server, day))}

    @cached_property
    def alliances(self) -> dict[int, tuple[int, int, int]]:
        """aid -> (pop, miembros, aldeas) del día."""
        return self._alliances_on(self.day)

    @cached_property
    def alliances_prev(self) -> dict[int, tuple[int, int, int]]:
        return self._alliances_on(self.prev)

    @cached_property
    def villages(self) -> dict[int, list[tuple[int, int, int, str, int]]]:
        """uid -> [(x, y, vid, nombre, pop)] del día."""
        out: dict[int, list] = defaultdict(list)
        for r in self.con.execute("SELECT uid, x, y, vid, name, pop FROM villages WHERE server_id=? AND day=?",
                                  (self.server, self.day)):
            out[r[0]].append((r[1], r[2], r[3], r[4], r[5]))
        return out

    @cached_property
    def village_names(self) -> dict[int, str]:
        """vid -> nombre (también de las aldeas de ayer, para las destruidas)."""
        out = {}
        for d in (self.prev, self.day):
            if d:
                out.update({r[0]: r[1] for r in self.con.execute(
                    "SELECT vid, name FROM villages WHERE server_id=? AND day=?", (self.server, d))})
        return out

    @cached_property
    def events(self) -> list[sqlite3.Row]:
        return self.con.execute("SELECT * FROM events WHERE server_id=? AND day=? ORDER BY id",
                                (self.server, self.day)).fetchall()

    @cached_property
    def gone_players(self) -> set[int]:
        return {e["uid"] for e in self.events if e["type"] == "player_gone"}

    # --- inactividad --------------------------------------------------------------------------
    @cached_property
    def inactivity(self) -> dict[int, tuple[dict, dict | None]]:
        """uid -> (métricas del día, métricas del día anterior) con el modelo de ``analytics``."""
        if not self.days:
            return {}
        hist: dict[int, list] = defaultdict(list)
        for r in self.con.execute(
            "SELECT uid, day, pop, villages FROM player_days WHERE server_id=? AND day>=? AND day<=? ORDER BY day",
            (self.server, self.days[0], self.day)):
            hist[r[0]].append((r[1], r[2], r[3]))
        first_seen = {r[0]: r[1] for r in self.con.execute(
            "SELECT uid, first_seen FROM players WHERE server_id=?", (self.server,))}
        observed = self.con.execute("SELECT MIN(day) FROM snapshots WHERE server_id=?", (self.server,)).fetchone()[0]
        start = self.srow["start_ts"]
        age = (date.fromisoformat(self.day) - date.fromisoformat(_utc_day(start))).days if start else None
        age_prev = (date.fromisoformat(self.prev) - date.fromisoformat(_utc_day(start))).days if start and self.prev else None
        out = {}
        for uid, h in hist.items():
            if h[-1][0] != self.day or self.is_natar(uid):
                continue
            now = player_inactivity(h, first_seen.get(uid, ""), self.speed, observed, age)
            prev = player_inactivity(h[:-1], first_seen.get(uid, ""), self.speed, observed, age_prev) if len(h) > 1 else None
            out[uid] = (now, prev)
        return out

    def is_natar(self, uid: int | None) -> bool:
        return uid == 1 or (uid is not None and self.tribes.get(uid) == NATARS_TRIBE)

    def last_growth(self, uid: int) -> str:
        """Día de la última subida (o «<primer día observado» si nunca se le vio crecer)."""
        m = self.inactivity.get(uid, ({}, None))[0]
        if not m:
            return "?"
        d = date.fromordinal(date.fromisoformat(self.day).toordinal() - m["streak"]).isoformat()
        return ("<" + d) if m.get("bounded") else d

    # --- geometría y nombres -----------------------------------------------------------------
    def dist(self, x: int, y: int, center: tuple[int, int] | None) -> float | None:
        if center is None or x is None:
            return None
        return distance(center[0], center[1], x, y, self.radius, self.wrap)

    def nearest(self, uid: int, center: tuple[int, int] | None) -> tuple[float | None, tuple[int, int] | None]:
        """La aldea del jugador más cercana al centro (o la más poblada si no hay centro)."""
        vs = self.villages.get(uid) or []
        if not vs:
            return None, None
        if center is None:
            v = max(vs, key=lambda v: v[4])
            return None, (v[0], v[1])
        best = min(vs, key=lambda v: distance(center[0], center[1], v[0], v[1], self.radius, self.wrap))
        return self.dist(best[0], best[1], center), (best[0], best[1])

    def day_number(self) -> int | None:
        start = self.srow["start_ts"]
        if not start:
            return None
        return (date.fromisoformat(self.day) - date.fromisoformat(_utc_day(start))).days + 1

    def resolve_alliances(self, refs: list | None, groups: dict[str, list]) -> set[int]:
        """Etiquetas, ids y grupos (@own…) -> ids de alianza que existen hoy. Las etiquetas se buscan
        primero exactas y luego sin distinguir mayúsculas."""
        if not refs:
            return set()
        by_tag: dict[str, int] = {}
        by_tag_ci: dict[str, int] = {}
        for aid in self.alliances or self.tags:
            tag = self.tags.get(aid)
            if tag:
                by_tag.setdefault(tag, aid)
                by_tag_ci.setdefault(tag.casefold(), aid)
        out: set[int] = set()

        def add(r, depth=0):
            if isinstance(r, int):
                out.add(r)
            elif isinstance(r, str) and r.startswith("@") and depth == 0:
                for x in groups.get(r[1:], []):
                    add(x, 1)
            elif isinstance(r, str):
                aid = by_tag.get(r) or by_tag_ci.get(r.casefold())
                if aid:
                    out.add(aid)
        for r in refs:
            add(r)
        return out

    def unresolved_alliances(self, refs: list | None, groups: dict[str, list]) -> list[str]:
        missing = []
        known = {t.casefold() for t in self.tags.values() if t}
        for r in refs or []:
            items = groups.get(r[1:], []) if isinstance(r, str) and r.startswith("@") else [r]
            for x in items:
                if isinstance(x, str) and x.casefold() not in known:
                    missing.append(x)
        return missing

    def resolve_players(self, refs: list) -> tuple[dict[int, str], list]:
        by_name: dict[str, int] = {}
        for uid, n in self.names.items():
            if n:
                by_name.setdefault(n.casefold(), uid)
        out, missing = {}, []
        for r in refs:
            uid = r if isinstance(r, int) else by_name.get(str(r).casefold())
            if uid is None or uid not in self.names:
                missing.append(r)
            else:
                out[uid] = self.names[uid]
        return out, missing
