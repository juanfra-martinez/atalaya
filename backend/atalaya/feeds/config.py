"""Configuración de los canales de avisos de Discord.

Llega como JSON en el secreto ``ATALAYA_DISCORD_FEEDS`` (o en un fichero con ``--file``). Ejemplo mínimo::

    {
      "server": "ts7.x1.international.travian.com",
      "home": "52|32",
      "alliances": {"own": ["VIP"], "allies": [], "enemies": []},
      "webhooks": {"inactivos": "https://discord.com/api/webhooks/…"},
      "feeds": [{"event": "inactive", "webhook": "inactivos", "days": 3, "radius": 30}]
    }

La validación es estricta y explica cada problema (clave mal escrita, tipo, webhook inexistente…),
porque el secreto no se puede leer después de guardarlo y un error silencioso dejaría un canal mudo.
"""
from __future__ import annotations

import difflib
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

WEBHOOK_RE = re.compile(
    r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api(?:/v\d+)?/webhooks/(\d{5,25})/([\w-]{20,})/?$")
MENTION_RE = re.compile(r"^(?:<@&\d{5,25}>|<@!?\d{5,25}>|@here|@everyone)$")
COORD_RE = re.compile(r"^\(?\s*(-?\d{1,3})\s*[|,;/ ]\s*(-?\d{1,3})\s*\)?$")
LANGS = ("es", "en")
REQUIRED = object()

# Tipo de cada parámetro: "int", "num", "pct", "bool", "refs" (alianzas), "players", "ints",
# una tupla (una opción) o ("multi", opciones) (una lista de opciones).
EVENTS: dict[str, dict[str, tuple[Any, Any]]] = {
    "inactive": {
        "days": ("int", 3), "min_pop": ("int", 0), "max_pop": ("int", None), "min_confidence": ("pct", 60),
        "radius": ("num", None), "alliances": ("refs", None), "exclude_alliances": ("refs", ["@own", "@allies"]),
        "no_alliance": ("bool", False), "max_villages": ("int", None), "reactivated": ("bool", True),
        "mode": (("new", "daily"), "new"), "sort": (("distance", "pop", "days"), None),
    },
    "conquest": {
        "radius": ("num", None), "alliances": ("refs", None), "side": (("any", "attacker", "defender"), "any"),
        "min_pop": ("int", 0), "destroyed": ("bool", True), "deleted": ("bool", False), "natars": ("bool", False),
    },
    "settlement": {"radius": ("num", None), "alliances": ("refs", None), "exclude_alliances": ("refs", [])},
    "alliance_moves": {
        "radius": ("num", None), "alliances": ("refs", None), "min_pop": ("int", 0),
        "kinds": (("multi", ("join", "leave", "switch")), ["join", "leave", "switch"]),
    },
    "player_watch": {"players": ("players", REQUIRED), "inactive_days": ("int", 2), "quiet": ("bool", True)},
    "alliance_report": {"alliances": ("refs", ["@own"]), "inactive_days": ("int", 3), "top": ("int", 3)},
    "world_digest": {"top": ("int", 5), "alliances_top": ("int", 10)},
    "calendar": {
        "remind_days": ("ints", [7, 3, 1]), "release": ("bool", True),
        "items": (("multi", ("artefacts", "plans")), ["artefacts", "plans"]),
    },
    "health": {"stale_hours": ("int", 30)},
}
# Tipos que se calculan al llegar cada map.sql nuevo; el resto (calendar, health) se mira en cada pasada.
DAILY_EVENTS = {"inactive", "conquest", "settlement", "alliance_moves", "player_watch", "alliance_report",
                "world_digest"}
DEFAULT_MAX_ITEMS = {"inactive": 25, "conquest": 30, "settlement": 25, "alliance_moves": 30}
COMMON = {"id", "event", "webhook", "server", "title", "lang", "mention", "center", "max_items", "enabled", "note",
          "per_area"}
# Avisos que se pueden repartir por zonas de miembros ("per_area": true; ver areas.py).
AREA_EVENTS = ("inactive", "conquest", "settlement", "alliance_moves")
TOP_KEYS = {"version", "server", "home", "lang", "site_url", "username", "avatar_url", "alliances", "webhooks",
            "feeds", "areas", "$schema", "note"}


class ConfigError(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass
class Webhook:
    name: str
    url: str
    thread_id: str | None = None
    username: str | None = None
    avatar_url: str | None = None

    @property
    def masked(self) -> str:
        """Para logs y pantallas: el id del webhook sin el token (el token es lo secreto)."""
        m = WEBHOOK_RE.match(self.url)
        return f"{self.name} (…{m.group(1)[-6:]})" if m else self.name


@dataclass
class Feed:
    id: str
    event: str
    webhook: str
    server: str
    lang: str
    params: dict
    title: str | None = None
    mention: str | None = None
    center: tuple[int, int] | None = None
    max_items: int = 20
    enabled: bool = True
    per_area: bool = False          # se reparte en un aviso por zona de miembro
    thread_id: str | None = None    # hilo de la zona (avisos ya repartidos)
    base_id: str | None = None      # aviso del que sale (avisos ya repartidos)
    area: Any = None                # areas.Area (avisos ya repartidos)

    @property
    def root(self) -> str:
        return self.base_id or self.id

    @property
    def daily(self) -> bool:
        return self.event in DAILY_EVENTS


@dataclass
class AreasRegistry:
    """Dónde está el registro de zonas: un mensaje que mandó este webhook (ver areas.py)."""
    webhook: str
    message_id: str


@dataclass
class FeedsConfig:
    server: str | None
    home: tuple[int, int] | None
    lang: str
    site_url: str | None
    username: str
    avatar_url: str | None
    alliances: dict[str, list]
    webhooks: dict[str, Webhook]
    feeds: list[Feed]
    warnings: list[str] = field(default_factory=list)
    areas: AreasRegistry | None = None

    def by_id(self, fid: str) -> Feed:
        for f in self.feeds:
            if f.id == fid:
                return f
        raise KeyError(fid)


def parse_coord(v: Any) -> tuple[int, int] | None:
    if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(n, int) for n in v):
        return int(v[0]), int(v[1])
    if isinstance(v, dict) and isinstance(v.get("x"), int) and isinstance(v.get("y"), int):
        return v["x"], v["y"]
    if isinstance(v, str):
        m = COORD_RE.match(v.strip())
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


def _suggest(key: str, options) -> str:
    near = difflib.get_close_matches(key, list(options), n=1)
    return f" (¿quisiste decir «{near[0]}»?)" if near else ""


def _check_param(where: str, name: str, kind, value, groups: set[str], problems: list[str]):
    """Valida y normaliza un parámetro. Devuelve el valor normalizado (o None si no vale)."""
    bad = lambda what: problems.append(f"{where}: «{name}» debe ser {what}, no {json.dumps(value, ensure_ascii=False)}")  # noqa: E731
    if value is None:
        return None
    if kind == "bool":
        if isinstance(value, bool):
            return value
        return bad("true o false")
    if kind in ("int", "pct"):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0 or (kind == "pct" and value > 100):
            return bad("un número entero entre 0 y 100" if kind == "pct" else "un número entero ≥ 0")
        return value
    if kind == "num":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            return bad("un número > 0")
        return float(value)
    if kind == "ints":
        if not isinstance(value, list) or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in value):
            return bad("una lista de enteros ≥ 0")
        return sorted(set(value), reverse=True)
    if kind == "refs":
        if not isinstance(value, list) or not all(isinstance(r, (str, int)) and not isinstance(r, bool) for r in value):
            return bad("una lista de etiquetas de alianza, ids o grupos como \"@own\"")
        for r in value:
            if isinstance(r, str) and r.startswith("@") and r[1:] not in groups:
                problems.append(f"{where}: el grupo «{r}» no existe en \"alliances\"{_suggest(r[1:], groups)}")
        return value
    if kind == "players":
        if not isinstance(value, list) or not value or not all(isinstance(r, (str, int)) and not isinstance(r, bool) for r in value):
            return bad("una lista con nombres o ids de jugador")
        return value
    if isinstance(kind, tuple) and kind and kind[0] == "multi":
        opts = kind[1]
        if not isinstance(value, list) or not value or any(v not in opts for v in value):
            return bad("una lista con valores de " + ", ".join(opts))
        return value
    if isinstance(kind, tuple):
        if value not in kind:
            return bad("uno de " + ", ".join(kind))
        return value
    raise AssertionError(kind)


def _webhook(name: str, raw: Any, problems: list[str]) -> Webhook | None:
    where = f"webhooks.{name}"
    if isinstance(raw, str):
        raw = {"url": raw}
    if not isinstance(raw, dict):
        problems.append(f"{where}: debe ser la URL del webhook o un objeto {{\"url\": …}}")
        return None
    extra = set(raw) - {"url", "thread_id", "username", "avatar_url"}
    if extra:
        problems.append(f"{where}: claves desconocidas {sorted(extra)}")
    url = str(raw.get("url", "")).strip()
    if not WEBHOOK_RE.match(url):
        problems.append(f"{where}: no es una URL de webhook de Discord (https://discord.com/api/webhooks/<id>/<token>)")
        return None
    thread = raw.get("thread_id")
    if thread is not None and not re.fullmatch(r"\d{5,25}", str(thread)):
        problems.append(f"{where}: thread_id debe ser el id numérico del hilo o publicación del foro")
        thread = None
    return Webhook(name, url.rstrip("/"), str(thread) if thread else None, raw.get("username"), raw.get("avatar_url"))


def _mention(where: str, raw: Any, problems: list[str]) -> str | None:
    if raw in (None, ""):
        return None
    parts = str(raw).split()
    out = []
    for p in parts:
        if re.fullmatch(r"\d{5,25}", p):
            p = f"<@&{p}>"  # un id suelto es un rol
        if p == "@member":
            out.append(p)  # el miembro dueño de la zona (avisos per_area)
            continue
        if not MENTION_RE.match(p):
            problems.append(f"{where}: mención «{p}» no válida (usa <@&id_del_rol>, el id del rol, @here o @everyone)")
            continue
        out.append(p)
    return " ".join(out) or None


def feed_id(event: str, webhook: str) -> str:
    return f"{event}@{webhook}"


def load(raw: str | dict | None = None, *, env: dict | None = None) -> FeedsConfig:
    """Lee y valida la configuración. Lanza ``ConfigError`` con todos los problemas a la vez."""
    env = os.environ if env is None else env
    if raw is None:
        raw = env.get("ATALAYA_DISCORD_FEEDS", "")
    if isinstance(raw, str):
        if not raw.strip():
            raise ConfigError(["No hay configuración de avisos (ATALAYA_DISCORD_FEEDS vacío)"])
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ConfigError([f"JSON no válido en la línea {e.lineno}, columna {e.colno}: {e.msg}"]) from None
    else:
        data = raw
    problems: list[str] = []
    if not isinstance(data, dict):
        raise ConfigError(["La configuración debe ser un objeto JSON {…}"])
    for k in set(data) - TOP_KEYS:
        problems.append(f"clave desconocida «{k}»{_suggest(k, TOP_KEYS)}")
    if data.get("version", 1) != 1:
        problems.append("version: solo existe la 1")

    server = data.get("server") or env.get("ATALAYA_DEFAULT_SERVER") or None
    home = None
    if data.get("home") is not None:
        home = parse_coord(data["home"])
        if home is None:
            problems.append('home: usa "x|y", por ejemplo "52|32"')
    lang = data.get("lang", "es")
    if lang not in LANGS:
        problems.append(f"lang: {lang!r} no está disponible ({', '.join(LANGS)})")
        lang = "es"
    site = data.get("site_url") or env.get("ATALAYA_SITE_URL") or None
    if site and not re.match(r"^https?://", site):
        problems.append("site_url debe empezar por https://")
        site = None

    groups_raw = data.get("alliances") or {}
    alliances: dict[str, list] = {"own": [], "allies": [], "enemies": []}
    if not isinstance(groups_raw, dict):
        problems.append('alliances: debe ser un objeto como {"own": ["TAG"], "enemies": ["TAG2"]}')
    else:
        for g, refs in groups_raw.items():
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", g):
                problems.append(f"alliances: nombre de grupo no válido «{g}»")
                continue
            if not isinstance(refs, list) or not all(isinstance(r, (str, int)) and not isinstance(r, bool) for r in refs):
                problems.append(f"alliances.{g}: debe ser una lista de etiquetas o ids de alianza")
                continue
            alliances[g] = refs
    groups = set(alliances)

    webhooks: dict[str, Webhook] = {}
    wraw = data.get("webhooks")
    if not isinstance(wraw, dict) or not wraw:
        problems.append('webhooks: falta, o está vacío (un objeto {"nombre": "https://discord.com/api/webhooks/…"})')
    else:
        for name, w in wraw.items():
            if not re.fullmatch(r"[\w.-]{1,40}", name):
                problems.append(f"webhooks: nombre no válido «{name}» (letras, números, - _ .)")
                continue
            hook = _webhook(name, w, problems)
            if hook:
                webhooks[name] = hook

    areas = None
    araw = data.get("areas")
    if araw is not None:
        if not isinstance(araw, dict) or set(araw) - {"webhook", "message_id", "note"}:
            problems.append('areas: debe ser {"webhook": "<webhook que mandó el registro>", "message_id": "<id del mensaje>"}')
        elif araw.get("webhook") not in webhooks:
            problems.append(f'areas: el webhook «{araw.get("webhook")}» no está en "webhooks"')
        elif not re.fullmatch(r"\d{15,25}", str(araw.get("message_id", ""))):
            problems.append("areas: message_id debe ser el id numérico del mensaje de registro")
        else:
            areas = AreasRegistry(str(araw["webhook"]), str(araw["message_id"]))

    feeds: list[Feed] = []
    fraw = data.get("feeds")
    if not isinstance(fraw, list) or not fraw:
        problems.append("feeds: falta, o está vacía (una lista de avisos)")
        fraw = []
    seen: set[str] = set()
    for i, f in enumerate(fraw):
        where = f"feeds[{i}]"
        if not isinstance(f, dict):
            problems.append(f"{where}: debe ser un objeto")
            continue
        event = f.get("event")
        if event not in EVENTS:
            problems.append(f"{where}: «event» debe ser uno de {', '.join(EVENTS)}"
                            + (_suggest(str(event), EVENTS) if event else ""))
            continue
        where = f"{where} ({f.get('id') or event})"
        spec = EVENTS[event]
        for k in set(f) - COMMON - set(spec):
            problems.append(f"{where}: clave desconocida «{k}»{_suggest(k, COMMON | set(spec))}")
        hook = f.get("webhook")
        if hook not in webhooks:
            if hook in (wraw or {}):
                pass  # ya se avisó del webhook roto
            else:
                problems.append(f"{where}: el webhook «{hook}» no está en \"webhooks\"{_suggest(str(hook), webhooks)}")
        fid = str(f.get("id") or feed_id(event, str(hook)))
        if not re.fullmatch(r"[\w.@:-]{1,64}", fid):
            problems.append(f"{where}: id no válido «{fid}» (letras, números, - _ . @ :)")
        if fid in seen:
            problems.append(f"{where}: el id «{fid}» está repetido; pon un \"id\" distinto a cada aviso")
        seen.add(fid)
        params = {}
        for name, (kind, default) in spec.items():
            if name in f:
                params[name] = _check_param(where, name, kind, f[name], groups, problems)
            elif default is REQUIRED:
                problems.append(f"{where}: falta «{name}»")
            else:
                params[name] = list(default) if isinstance(default, list) else default
        center = home
        if f.get("center") is not None:
            center = parse_coord(f["center"])
            if center is None:
                problems.append(f'{where}: center: usa "x|y"')
        per_area = f.get("per_area", False)
        if not isinstance(per_area, bool):
            problems.append(f"{where}: per_area debe ser true o false")
            per_area = False
        if per_area:
            if event not in AREA_EVENTS:
                problems.append(f"{where}: per_area solo vale para {', '.join(AREA_EVENTS)}")
            if araw is None:
                problems.append(f'{where}: per_area necesita "areas" arriba (dónde está el registro de zonas)')
            if hook in webhooks and webhooks[hook].thread_id:
                problems.append(f"{where}: con per_area, el webhook no puede llevar thread_id (cada zona va a su hilo)")
            if center is None:
                center = (0, 0)  # lo pone cada zona
        if params.get("radius") and center is None:
            problems.append(f'{where}: «radius» necesita un centro: añade "home" arriba o "center" al aviso')
        if event == "inactive" and params.get("sort") == "distance" and center is None:
            problems.append(f'{where}: sort "distance" necesita "home" o "center"')
        flang = f.get("lang", lang)
        if flang not in LANGS:
            problems.append(f"{where}: lang {flang!r} no está disponible ({', '.join(LANGS)})")
            flang = lang
        max_items = f.get("max_items", DEFAULT_MAX_ITEMS.get(event, 20))
        if isinstance(max_items, bool) or not isinstance(max_items, int) or not 1 <= max_items <= 100:
            problems.append(f"{where}: max_items debe estar entre 1 y 100")
            max_items = 20
        fserver = f.get("server") or server
        if not fserver:
            problems.append(f'{where}: no sé de qué mundo avisar: añade "server" (p. ej. "ts7.x1.international.travian.com")')
        enabled = f.get("enabled", True)
        if not isinstance(enabled, bool):
            problems.append(f"{where}: enabled debe ser true o false")
            enabled = True
        feeds.append(Feed(id=fid, event=event, webhook=str(hook), server=str(fserver or ""), lang=flang,
                          params=params, title=f.get("title"), mention=_mention(where, f.get("mention"), problems),
                          center=center, max_items=max_items, enabled=enabled, per_area=per_area))
        if feeds[-1].mention and "@member" in feeds[-1].mention and not per_area:
            problems.append(f"{where}: «@member» solo tiene sentido con per_area (es el dueño de cada zona)")
    if problems:
        raise ConfigError(problems)
    cfg = FeedsConfig(server=server, home=home, lang=lang, site_url=site.rstrip("/") + "/" if site else None,
                      username=str(data.get("username") or "Atalaya")[:80], avatar_url=data.get("avatar_url"),
                      alliances=alliances, webhooks=webhooks, feeds=feeds, areas=areas)
    unused = set(webhooks) - {f.webhook for f in feeds} - ({areas.webhook} if areas else set())
    if unused:
        cfg.warnings.append(f"webhooks sin ningún aviso: {', '.join(sorted(unused))}")
    return cfg

