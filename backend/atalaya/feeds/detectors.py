"""Detectores: convierten un día del mundo en secciones de aviso (todavía sin formato de Discord).

Cada detector devuelve una lista de ``Section``. Una sección lleva elementos con una clave estable
(``key``) para no avisar dos veces de lo mismo; las secciones de resumen llevan además su propia
clave (``Section.key``) y se envían enteras una sola vez.
"""
from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Protocol

from .config import Feed, FeedsConfig
from .texts import dec, num, signed, t
from .world import WorldDay

RED, GREEN, AMBER, BLUE, GREY, PURPLE = 0xE74C3C, 0x2ECC71, 0xE8B04B, 0x3498DB, 0x95A5A6, 0x9B59B6


@dataclass
class Item:
    key: str
    text: str


@dataclass
class Section:
    title: str
    color: int = AMBER
    description: str = ""
    items: list[Item] = field(default_factory=list)
    fields: list[tuple[str, str, bool]] = field(default_factory=list)
    key: str | None = None        # clave de la sección entera (resúmenes)
    url: str | None = None
    footer: bool = True           # pie con el mundo y el día del map.sql
    max_items: int | None = None  # None: el del aviso


class State(Protocol):
    def sent_with_prefix(self, prefix: str) -> list[str]: ...
    def warn(self, msg: str) -> None: ...


def _h(s: str, n: int = 10) -> str:
    """Huella estable: hash() de Python cambia en cada proceso."""
    return hashlib.sha1(s.encode()).hexdigest()[:n]


def md(s: str | None) -> str:
    """Escapa un nombre del juego para el markdown de Discord."""
    if not s:
        return "?"
    s = str(s).replace("\\", "\\\\")
    for ch in "*_~`|>":
        s = s.replace(ch, "\\" + ch)
    return s.replace("[", "(").replace("]", ")").replace("@", "@​")


class Fmt:
    """Formato común: enlaces al juego, alianzas, números y distancias en el idioma del aviso."""

    def __init__(self, w: WorldDay, lang: str, site: str | None):
        self.w, self.lang, self.site = w, lang, site

    def coord(self, x, y) -> str:
        return f"[({x}|{y})]({self.w.base}/karte.php?x={x}&y={y})"

    def player(self, uid, bold: bool = True) -> str:
        if uid is None or uid <= 0:
            return "?"
        link = f"[{md(self.w.names.get(uid, str(uid)))}]({self.w.base}/profile/{uid})"
        return f"**{link}**" if bold else link

    def tag(self, aid) -> str:
        if not aid:
            return ""
        return f"‹{md(self.w.tags.get(aid, str(aid)))}›"

    def tag_or_none(self, aid) -> str:
        return self.tag(aid) or f"‹{t(self.lang, 'no_alliance')}›"

    def n(self, x) -> str:
        return num(self.lang, x)

    def s(self, x) -> str:
        return signed(self.lang, x)

    def dist(self, d: float | None) -> str:
        return f" · {t(self.lang, 'at', d=dec(self.lang, d))}" if d is not None else ""

    def page(self, hash_: str) -> str | None:
        return f"{self.site}#{hash_}" if self.site else None

    def ctx(self) -> dict:
        return {"u_pop": t(self.lang, "pop"), "u_vil": t(self.lang, "vil")}


def _scope(w: WorldDay, feed: Feed, cfg: FeedsConfig, xy: tuple[int, int] | None, aids: tuple[int | None, ...],
           allowed: set[int] | None) -> tuple[bool, float | None]:
    """¿Entra un suceso en el ámbito del aviso? Radio y alianzas se suman: basta con cumplir uno.
    Sin ninguno de los dos, entra todo el mundo."""
    p = feed.params
    d = w.dist(xy[0], xy[1], feed.center) if xy else None
    by_radius = p.get("radius") is not None
    by_ally = allowed is not None
    if not by_radius and not by_ally:
        return True, d
    if by_radius and d is not None and d <= p["radius"]:
        return True, d
    if by_ally and any(a in allowed for a in aids if a):
        return True, d
    return False, d


def _allowed(w: WorldDay, feed: Feed, cfg: FeedsConfig, state: State, name: str = "alliances") -> set[int] | None:
    refs = feed.params.get(name)
    if refs is None:
        return None
    for tag in w.unresolved_alliances(refs, cfg.alliances):
        state.warn(f"{feed.id}: la alianza «{tag}» no existe en {w.server}")
    return w.resolve_alliances(refs, cfg.alliances)


# --- inactivos ---------------------------------------------------------------------------------
def inactive(w: WorldDay, feed: Feed, cfg: FeedsConfig, state: State) -> list[Section]:
    p, L = feed.params, feed.lang
    f = Fmt(w, L, cfg.site_url)
    n_days = p["days"]
    include = _allowed(w, feed, cfg, state)
    exclude = _allowed(w, feed, cfg, state, "exclude_alliances") or set()
    center = feed.center
    sort = p.get("sort") or ("distance" if center else "pop")
    rows = []
    for uid, (m, mp) in w.inactivity.items():
        if m["status"] not in ("inactive", "slowing") or "new" in m["flags"]:
            continue
        if m["streak"] < n_days or m["confidence"] < p["min_confidence"]:
            continue
        fresh = mp is None or mp["streak"] < n_days
        if p["mode"] == "new" and not fresh:
            continue
        aid, pop, vil = w.players.get(uid, (0, 0, 0))
        if pop < p["min_pop"] or (p["max_pop"] is not None and pop > p["max_pop"]):
            continue
        if p["max_villages"] is not None and vil > p["max_villages"]:
            continue
        if p["no_alliance"] and aid:
            continue
        if include is not None and aid not in include:
            continue
        if aid and aid in exclude:
            continue
        d, xy = w.nearest(uid, center)
        if p["radius"] is not None and (d is None or d > p["radius"]):
            continue
        rows.append((uid, aid, pop, vil, m, d, xy, fresh))
    key = {"distance": lambda r: (r[5] if r[5] is not None else math.inf, -r[2]),
           "pop": lambda r: (-r[2], r[5] or 0), "days": lambda r: (-r[4]["streak"], -r[2])}[sort]
    rows.sort(key=key)
    items = []
    for uid, aid, pop, vil, m, d, xy, fresh in rows:
        flags = (" ⚔️" if "attacked" in m["flags"] else "") + (" 🏚️" if "lost_village" in m["flags"] else "")
        where = (" · " + f.coord(*xy) + (f" {t(L, 'at', d=dec(L, d))}" if d is not None else "")) if xy else ""
        text = t(L, "inactive.item", new="🆕 " if fresh and p["mode"] == "daily" else "", player=f.player(uid),
                 tag=f.tag(aid), pop=f.n(pop), vil=vil, streak=(">" if m["bounded"] else "") + str(m["streak"]),
                 conf=m["confidence"], flags=flags, where=where, **f.ctx())
        items.append(Item(f"inactive:{uid}:{w.last_growth(uid)}", text))
    out = []
    near = t(L, "inactive.near", coord=f"({center[0]}|{center[1]})") if center and p["radius"] else ""
    if items:
        daily = p["mode"] == "daily"
        plain = "inactive.title1" if len(items) == 1 else "inactive.title"
        title = feed.title or (t(L, "inactive.title_daily", n=len(items)) if daily
                               else t(L, plain, n=len(items)) + near)
        desc = t(L, "inactive.desc_daily" if daily else "inactive.desc", days=n_days)
        if any("⚔️" in i.text or "🏚️" in i.text for i in items):
            desc += "\n-# " + t(L, "inactive.legend")
        out.append(Section(title=title, color=PURPLE, description=desc, items=items, url=f.page("inactives"),
                           key=f"inactive-daily:{w.day}" if daily else None))
    if p["reactivated"]:
        out += _reactivated(w, feed, f, state, include, exclude)
    return out


def _reactivated(w: WorldDay, feed: Feed, f: Fmt, state: State, include, exclude) -> list[Section]:
    L = feed.lang
    items = []
    for key in state.sent_with_prefix("inactive:"):
        try:
            _, uid_s, lg = key.split(":", 2)
            uid = int(uid_s)
        except ValueError:
            continue
        if uid not in w.inactivity:
            continue
        m, _mp = w.inactivity[uid]
        if m["streak"] >= feed.params["days"] or w.last_growth(uid) == lg:
            continue
        aid, pop, _vil = w.players.get(uid, (0, 0, 0))
        prev_pop = w.players_prev.get(uid, (0, pop, 0))[1]
        d, xy = w.nearest(uid, feed.center)
        where = (" · " + f.coord(*xy) + (f" {t(L, 'at', d=dec(L, d))}" if d is not None else "")) if xy else ""
        items.append((d if d is not None else math.inf, Item(
            f"back:{uid}:{lg}", t(L, "react.item", player=f.player(uid), tag=f.tag(aid), pop=f.n(pop),
                                  delta=f.s(pop - prev_pop), where=where, **f.ctx()))))
    if not items:
        return []
    items.sort(key=lambda x: x[0])
    return [Section(title=t(L, "react.title", n=len(items)), color=GREEN, description=t(L, "react.desc"),
                    items=[i for _, i in items], url=f.page("inactives"))]


# --- conquistas y destrucciones -------------------------------------------------------------------
def conquest(w: WorldDay, feed: Feed, cfg: FeedsConfig, state: State) -> list[Section]:
    p, L = feed.params, feed.lang
    f = Fmt(w, L, cfg.site_url)
    allowed = _allowed(w, feed, cfg, state)
    own = w.resolve_alliances(["@own"], cfg.alliances)
    rows = []
    for e in w.events:
        typ = e["type"]
        if typ not in ("conquered", "destroyed"):
            continue
        deleted = typ == "destroyed" and e["uid"] in w.gone_players
        if typ == "destroyed" and not (p["deleted"] if deleted else p["destroyed"]):
            continue
        if (e["pop"] or 0) < p["min_pop"]:
            continue
        att = e["aid"] if typ == "conquered" else None
        dfn = e["aid_prev"] if typ == "conquered" else e["aid"]
        side = p["side"]
        sides = (att, dfn) if side == "any" else ((att,) if side == "attacker" else (dfn,))
        ok, d = _scope(w, feed, cfg, (e["x"], e["y"]), sides, allowed)
        if not ok:
            continue
        loss = bool(dfn and dfn in own and att not in own)
        gain = bool(att and att in own and dfn not in own)
        if typ == "conquered" and w.is_natar(e["uid"]) and not p["natars"] and not loss:
            continue  # los Natares se quedan a diario aldeas abandonadas: solo interesa si son nuestras
        village = md(w.village_names.get(e["vid"]) or e["detail"] or "")
        village = f"**{village}**" if village else ""
        if typ == "conquered":
            text = t(L, "conquest.conquered", coord=f.coord(e["x"], e["y"]), village=village, pop=f.n(e["pop"]),
                     att=f.player(e["uid"]), atag=f.tag(att), **{"def": f.player(e["uid_prev"], bold=False)},
                     dtag=f.tag(dfn), dist=f.dist(d), **f.ctx())
        else:
            text = t(L, "conquest.deleted" if deleted else "conquest.destroyed", coord=f.coord(e["x"], e["y"]),
                     village=(village + " ") if village else "", pop=f.n(e["pop"]),
                     **{"def": f.player(e["uid"], bold=False)}, dtag=f.tag(dfn), dist=f.dist(d), **f.ctx())
        rank = 0 if loss else 1 if gain else 2
        rows.append(((rank, d if d is not None else math.inf, -(e["pop"] or 0)), loss, gain,
                     Item(f"conquest:{e['vid']}:{w.day}:{typ}", text)))
    if not rows:
        return []
    rows.sort(key=lambda r: r[0])
    color = RED if any(r[1] for r in rows) else GREEN if any(r[2] for r in rows) else AMBER
    return [Section(title=feed.title or t(L, "conquest.title", n=len(rows)), color=color,
                    items=[r[3] for r in rows], url=f.page("events"))]


# --- nuevas aldeas ------------------------------------------------------------------------------------
def settlement(w: WorldDay, feed: Feed, cfg: FeedsConfig, state: State) -> list[Section]:
    L = feed.lang
    f = Fmt(w, L, cfg.site_url)
    allowed = _allowed(w, feed, cfg, state)
    exclude = _allowed(w, feed, cfg, state, "exclude_alliances") or set()
    rows = []
    for e in w.events:
        if e["type"] != "founded" or (e["aid"] and e["aid"] in exclude):
            continue
        ok, d = _scope(w, feed, cfg, (e["x"], e["y"]), (e["aid"],), allowed)
        if not ok:
            continue
        name = md(w.village_names.get(e["vid"]) or e["detail"] or "")
        rows.append((d if d is not None else math.inf, Item(
            f"founded:{e['vid']}", t(L, "settle.item", coord=f.coord(e["x"], e["y"]), village=f"**{name}**",
                                     player=f.player(e["uid"], bold=False), tag=f.tag(e["aid"]), dist=f.dist(d)))))
    if not rows:
        return []
    rows.sort(key=lambda r: r[0])
    return [Section(title=feed.title or t(L, "settle.title", n=len(rows)), color=BLUE,
                    items=[i for _, i in rows], url=f.page("events"))]


# --- cambios de alianza ---------------------------------------------------------------------------------
MOVE_KIND = {"alliance_join": "join", "alliance_leave": "leave", "alliance_switch": "switch"}


def alliance_moves(w: WorldDay, feed: Feed, cfg: FeedsConfig, state: State) -> list[Section]:
    p, L = feed.params, feed.lang
    f = Fmt(w, L, cfg.site_url)
    allowed = _allowed(w, feed, cfg, state)
    rows = []
    for e in w.events:
        kind = MOVE_KIND.get(e["type"])
        if kind is None or kind not in p["kinds"] or (e["pop"] or 0) < p["min_pop"]:
            continue
        d, xy = w.nearest(e["uid"], feed.center)
        ok, d2 = _scope(w, feed, cfg, xy, (e["aid"], e["aid_prev"]), allowed)
        if not ok:
            continue
        text = t(L, "moves." + kind, player=f.player(e["uid"]), pop=f.n(e["pop"]), new=f.tag(e["aid"]),
                 old=f.tag(e["aid_prev"]), dist=f.dist(d2), **f.ctx())
        rows.append((-(e["pop"] or 0), Item(f"move:{e['uid']}:{w.day}", text)))
    if not rows:
        return []
    rows.sort(key=lambda r: r[0])
    return [Section(title=feed.title or t(L, "moves.title", n=len(rows)), color=BLUE,
                    items=[i for _, i in rows], url=f.page("events"))]


# --- jugadores vigilados ------------------------------------------------------------------------------
def player_watch(w: WorldDay, feed: Feed, cfg: FeedsConfig, state: State) -> list[Section]:
    p, L = feed.params, feed.lang
    f = Fmt(w, L, cfg.site_url)
    players, missing = w.resolve_players(p["players"])
    for m in missing:
        state.warn(f"{feed.id}: el jugador «{m}» no existe en {w.server}")
    n_idle = p["inactive_days"]
    items = []
    for uid in players:
        lines = []
        for e in w.events:
            typ = e["type"]
            if typ == "conquered" and e["uid"] == uid:
                lines.append(t(L, "watch.conquered", coord=f.coord(e["x"], e["y"]), who=f.player(e["uid_prev"], False)))
            elif typ == "conquered" and e["uid_prev"] == uid:
                lines.append(t(L, "watch.lost", coord=f.coord(e["x"], e["y"]), who=f.player(e["uid"], False)))
            elif e["uid"] != uid:
                continue
            elif typ == "founded":
                lines.append(t(L, "watch.founded", coord=f.coord(e["x"], e["y"])))
            elif typ == "destroyed" and uid not in w.gone_players:
                lines.append(t(L, "watch.destroyed", coord=f.coord(e["x"], e["y"])))
            elif typ in MOVE_KIND:
                lines.append(t(L, "watch.alliance", old=f.tag_or_none(e["aid_prev"]), new=f.tag_or_none(e["aid"])))
            elif typ == "player_renamed":
                lines.append(t(L, "watch.renamed", detail=md(e["detail"])))
            elif typ == "player_gone":
                lines.append(t(L, "watch.gone"))
        m, mp = w.inactivity.get(uid, (None, None))
        if m and mp:
            if m["streak"] >= n_idle > mp["streak"]:
                lines.append(t(L, "watch.inactive", n=m["streak"]))
            elif m["streak"] == 0 and mp["streak"] >= n_idle:
                lines.append(t(L, "watch.back", n=mp["streak"]))
        cur = w.players.get(uid)
        if cur is None and uid not in w.gone_players:
            lines.append(t(L, "watch.missing"))
        if p["quiet"] and not lines:
            continue
        aid, pop, vil = cur or w.players_prev.get(uid, (0, 0, 0))
        _pa, ppop, pvil = w.players_prev.get(uid, (aid, pop, vil))
        head = t(L, "watch.head", player=f.player(uid, bold=False), tag=f.tag(aid), pop=f.n(pop),
                 dpop=f.s(pop - ppop), vil=vil, dvil=f.s(vil - pvil), **f.ctx())
        items.append(Item(f"watch:{uid}:{w.day}", "\n".join([head, *lines])))
    if not items:
        return []
    return [Section(title=feed.title or t(L, "watch.title"), color=BLUE, items=items, url=f.page("watch"))]


# --- informe diario de alianza --------------------------------------------------------------------------
def _ranks(table: dict[int, tuple]) -> dict[int, int]:
    return {aid: i + 1 for i, (aid, _v) in enumerate(sorted(table.items(), key=lambda kv: -kv[1][0]))}


def _list(L: str, xs: list[str], cap: int = 8) -> str:
    if len(xs) <= cap:
        return ", ".join(xs)
    return ", ".join(xs[:cap]) + " " + t(L, "more", n=len(xs) - cap)


def alliance_report(w: WorldDay, feed: Feed, cfg: FeedsConfig, state: State) -> list[Section]:
    p, L = feed.params, feed.lang
    f = Fmt(w, L, cfg.site_url)
    aids = _allowed(w, feed, cfg, state) or set()
    ranks, ranks_prev = _ranks(w.alliances), _ranks(w.alliances_prev)
    out = []
    for aid in sorted(aids, key=lambda a: -(w.alliances.get(a, (0,))[0])):
        tag = md(w.tags.get(aid, str(aid)))
        if aid not in w.alliances:
            out.append(Section(title=t(L, "ally.title", tag=tag), color=GREY, description=t(L, "ally.gone", tag=tag),
                               key=f"ally:{aid}:{w.day}"))
            continue
        pop, mem, vil = w.alliances[aid]
        ppop, pmem, pvil = w.alliances_prev.get(aid, (pop, mem, vil))
        pct = f" ({'+' if pop >= ppop else ''}{dec(L, 100 * (pop - ppop) / ppop)} %)" if ppop else ""
        r, rp = ranks.get(aid), ranks_prev.get(aid)
        arrow = "" if not rp or rp == r else (f" ▲{rp - r}" if r < rp else f" ▼{r - rp}")
        fields = [(t(L, "ally.pop"), f"{f.n(pop)}\n{f.s(pop - ppop)}{pct}", True),
                  (t(L, "ally.members"), f"{mem}\n{f.s(mem - pmem)}", True),
                  (t(L, "ally.villages"), f"{vil}\n{f.s(vil - pvil)}", True),
                  (t(L, "ally.rank"), f"#{r}{arrow}", True)]
        won, founded, lost, joined, left = [], [], [], [], []
        for e in w.events:
            typ = e["type"]
            if typ == "conquered" and e["aid"] == aid and e["aid_prev"] != aid:
                won.append(f"{f.coord(e['x'], e['y'])} ← {f.player(e['uid_prev'], False)}")
            elif typ == "conquered" and e["aid_prev"] == aid and e["aid"] != aid:
                lost.append(f"{f.coord(e['x'], e['y'])} → {f.player(e['uid'], False)} {f.tag(e['aid'])}".rstrip())
            elif typ == "destroyed" and e["aid"] == aid and e["uid"] not in w.gone_players:
                lost.append(f"{f.coord(e['x'], e['y'])} 💥")
            elif typ == "founded" and e["aid"] == aid:
                founded.append(f.coord(e["x"], e["y"]))
            elif typ in ("alliance_join", "alliance_switch") and e["aid"] == aid:
                joined.append(f.player(e["uid"], False))
            elif typ in ("alliance_leave", "alliance_switch") and e["aid_prev"] == aid:
                left.append(f.player(e["uid"], False) + (f" → {f.tag(e['aid'])}" if e["aid"] else ""))
            elif typ == "player_gone" and e["aid"] == aid:
                left.append(f.player(e["uid"], False) + " 🗑️")
        members = [uid for uid, (a, _p, _v) in w.players.items() if a == aid]
        idle = []
        for uid in members:
            m, mp = w.inactivity.get(uid, (None, None))
            if m and mp and m["streak"] >= p["inactive_days"] > mp["streak"]:
                idle.append(f.player(uid, False))
        growth = sorted(((w.players[u][1] - w.players_prev[u][1], u) for u in members if u in w.players_prev),
                        reverse=True)[: p["top"]]
        lines = []
        if won:
            lines.append(t(L, "ally.won", n=len(won), list=_list(L, won)))
        if founded:
            lines.append(t(L, "ally.founded", n=len(founded), list=_list(L, founded)))
        if lost:
            lines.append(t(L, "ally.lost", n=len(lost), list=_list(L, lost)))
        if joined:
            lines.append(t(L, "ally.joined", list=_list(L, joined)))
        if left:
            lines.append(t(L, "ally.left", list=_list(L, left)))
        if idle:
            lines.append(t(L, "ally.inactive", days=p["inactive_days"], list=_list(L, idle)))
        if growth and growth[0][0] > 0:
            lines.append(t(L, "ally.top", list=", ".join(f"{f.player(u, False)} {f.s(g)}" for g, u in growth if g > 0)))
        color = RED if lost else GREEN if won else BLUE
        out.append(Section(title=feed.title or t(L, "ally.title", tag=tag), color=color, fields=fields,
                           description="\n".join(lines) or t(L, "ally.quiet"), key=f"ally:{aid}:{w.day}",
                           url=f"{w.base}/alliance/{aid}"))
    return out


# --- resumen del mundo ------------------------------------------------------------------------------------
def world_digest(w: WorldDay, feed: Feed, cfg: FeedsConfig, state: State) -> list[Section]:
    p, L = feed.params, feed.lang
    f = Fmt(w, L, cfg.site_url)
    if w.snap is None:
        return []
    prev = w.con.execute("SELECT * FROM snapshots WHERE server_id=? AND day=?", (w.server, w.prev)).fetchone() if w.prev else None

    def tot(k):
        v = w.snap[k]
        return f"{f.n(v)}\n{f.s(v - prev[k])}" if prev else f.n(v)
    c = Counter(e["type"] for e in w.events if not (e["type"] == "conquered" and w.is_natar(e["uid"])))
    deleted = sum(1 for e in w.events if e["type"] == "destroyed" and e["uid"] in w.gone_players)
    fields = [(t(L, "digest.players"), tot("players"), True), (t(L, "digest.villages"), tot("villages"), True),
              (t(L, "digest.pop"), tot("population"), True),
              (t(L, "digest.today"), t(L, "digest.today_v", c=c["conquered"], d=c["destroyed"] - deleted,
                                       f=c["founded"], new=c["player_new"], gone=c["player_gone"]), False)]
    natar_conq = sum(1 for e in w.events if e["type"] == "conquered" and w.is_natar(e["uid"]))
    if natar_conq:
        natar_vil = sum(v for u, (_a, _p, v) in w.players.items() if w.is_natar(u))
        name, value, inline = fields[-1]
        fields[-1] = (name, value + "\n" + t(L, "digest.natars", n=natar_conq, total=f.n(natar_vil)), inline)
    top = p["top"]
    growth = sorted(((pop - w.players_prev[u][1], u, aid) for u, (aid, pop, _v) in w.players.items()
                     if u in w.players_prev and not w.is_natar(u)), reverse=True)[:top]
    if growth:
        fields.append((t(L, "digest.growers"), "\n".join(
            f"{i}. {f.player(u, False)} {f.tag(a)} {f.s(g)}" for i, (g, u, a) in enumerate(growth, 1)), False))
    # Las aldeas que pasan de un miembro a otro de la misma alianza no son conquistas al enemigo.
    conq = Counter(e["uid"] for e in w.events
                   if e["type"] == "conquered" and (not e["aid"] or e["aid"] != e["aid_prev"])
                   and not w.is_natar(e["uid"]))
    if conq:
        fields.append((t(L, "digest.conquerors"), "\n".join(
            f"{i}. {f.player(u, False)} {f.tag(w.players.get(u, (0,))[0])} · {n} 🏰"
            for i, (u, n) in enumerate(conq.most_common(top), 1)), False))
    wars: dict[tuple[int, int], list[int]] = defaultdict(lambda: [0, 0])
    for e in w.events:
        a, b = e["aid"], e["aid_prev"]
        if e["type"] == "conquered" and a and b and a != b:
            k = (min(a, b), max(a, b))
            wars[k][0 if a == k[0] else 1] += 1
    if wars:
        top_wars = sorted(wars.items(), key=lambda kv: -sum(kv[1]))[:5]
        fields.append((t(L, "digest.wars"), "\n".join(
            t(L, "digest.war", a=f.tag(a), b=f.tag(b), x=x, y=y) for (a, b), (x, y) in top_wars), False))
    ranks, ranks_prev = _ranks(w.alliances), _ranks(w.alliances_prev)
    rows = []
    for aid, r in sorted(ranks.items(), key=lambda kv: kv[1])[: p["alliances_top"]]:
        pop, mem, _vil = w.alliances[aid]
        ppop = w.alliances_prev.get(aid, (pop,))[0]
        rp = ranks_prev.get(aid)
        mv = "  " if not rp or rp == r else ("▲" if r < rp else "▼") + str(abs(rp - r))
        tag = (w.tags.get(aid) or "?").replace("`", "'")[:10]
        rows.append(f"{r:>2} {mv:<3} {tag:<10} {num(L, pop):>8} {signed(L, pop - ppop):>7} {mem:>3}")
    desc = ""
    if rows:
        desc = f"**{t(L, 'digest.alliances')}**\n```\n" + "\n".join(rows) + "\n```"
    n_day = w.day_number()
    title = feed.title or (t(L, "digest.title", world=md(w.name), n=n_day) if n_day
                           else t(L, "digest.title_noday", world=md(w.name)))
    return [Section(title=title, color=AMBER, description=desc, fields=fields, key=f"digest:{w.day}",
                    url=f.page("dashboard"))]


# --- calendario (cada pasada) -----------------------------------------------------------------------------
CAL_EMOJI = {"artefacts": "🏺", "plans": "📜"}


def calendar(w: WorldDay, feed: Feed, cfg: FeedsConfig, state: State, now: datetime | None = None) -> list[Section]:
    p, L = feed.params, feed.lang
    now_ts = (now or datetime.now(timezone.utc)).timestamp()
    out = []
    for item in p["items"]:
        ts = w.info.get(item)
        if not isinstance(ts, (int, float)) or ts <= 0:
            continue
        ts = int(ts)
        left = ts - now_ts
        name = t(L, "cal." + item)
        if left > 0:
            crossed = [d for d in p["remind_days"] if d > 0 and left <= d * 86400]
            if not crossed:
                continue
            step = min(crossed)
            days = max(1, math.ceil(left / 86400))
            title = t(L, "cal.remind1" if days == 1 else "cal.remind", emoji=CAL_EMOJI[item], item=name, d=days)
            out.append(Section(title=title, color=PURPLE, description=t(L, "cal.remind_desc", ts=ts),
                               key=f"cal:{item}:{ts}:{step}", footer=False))
        elif p["release"] and -left < 86400:
            out.append(Section(title=t(L, "cal.release", emoji=CAL_EMOJI[item], item=name), color=PURPLE,
                               description=t(L, "cal.release_desc", ts=ts), key=f"cal:{item}:{ts}:out", footer=False))
    return out


# --- salud del servicio (cada pasada) --------------------------------------------------------------------
def health(w: WorldDay, feed: Feed, cfg: FeedsConfig, state: State, now: datetime | None = None,
           errors: list[tuple[str, str, str]] | None = None, warnings: list[str] | None = None) -> list[Section]:
    L = feed.lang
    now = now or datetime.now(timezone.utc)
    out = []
    if w.snap is not None:
        fetched = datetime.fromisoformat(w.snap["fetched_at"])
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        hours = (now - fetched).total_seconds() / 3600
        if hours > feed.params["stale_hours"]:
            out.append(Section(title=t(L, "health.stale", world=md(w.name)), color=RED,
                               description=t(L, "health.stale_desc", h=int(hours), day=w.day),
                               key=f"stale:{w.server}:{w.day}", footer=False))
    today = now.date().isoformat()
    if errors:
        items = [Item(f"err:{fid}:{today}:{_h(err, 8)}",
                      t(L, "health.error", feed=md(fid), webhook=md(hook), error=md(err)))
                 for fid, hook, err in errors]
        out.append(Section(title=t(L, "health.errors"), color=RED, items=items, footer=False))
    if warnings:
        items = [Item(f"cfg:{_h(msg)}", "• " + md(msg)) for msg in warnings]
        out.append(Section(title=t(L, "health.config"), color=AMBER, items=items, footer=False))
    return out


Detector = Callable[..., list[Section]]
DETECTORS: dict[str, Detector] = {
    "inactive": inactive, "conquest": conquest, "settlement": settlement, "alliance_moves": alliance_moves,
    "player_watch": player_watch, "alliance_report": alliance_report, "world_digest": world_digest,
    "calendar": calendar, "health": health,
}
