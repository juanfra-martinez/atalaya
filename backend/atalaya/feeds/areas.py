"""Zonas de los miembros: cada miembro elige su aldea y su radio, y recibe los avisos de su zona en su hilo.

Las zonas no van en la configuración (cambian cuando quiera cada miembro): las apunta el bot del servidor
en un **registro**, un mensaje fijado que manda el propio webhook de Atalaya (en #bot-log). Atalaya lo lee
en cada pasada con ese mismo webhook (un webhook puede leer sus propios mensajes): no hacen falta ni
credenciales del bot ni del servidor. El registro es texto, una zona por línea, en el contenido o en la
descripción de los embeds (mejor dentro de un bloque de código)::

    atalaya-areas v1
    <id del hilo> <x> <y> <radio> [<id del miembro>]

Las líneas que no tienen esa forma se ignoran (títulos, explicaciones). Los avisos con ``"per_area": true``
se reparten: uno por zona, con su centro y su radio, al hilo de esa zona del canal de su webhook.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .config import Feed

MARKER = "atalaya-areas v1"
LINE_RE = re.compile(r"^\s*(\d{15,25})\s+(-?\d{1,3})\s+(-?\d{1,3})\s+(\d{1,3})(?:\s+(\d{15,25}))?\s*$")
MAX_RADIUS = 100
MAX_AREAS = 200


@dataclass(frozen=True)
class Area:
    thread_id: str
    x: int
    y: int
    radius: int
    user_id: str | None = None

    @property
    def coord(self) -> str:
        return f"({self.x}|{self.y})"


def parse(message: dict) -> tuple[list[Area], list[str]]:
    """Mensaje de Discord (JSON) -> zonas, y lo que no se ha podido leer."""
    texts = [message.get("content") or ""]
    texts += [e.get("description") or "" for e in message.get("embeds") or []]
    lines = [ln for t in texts for ln in t.splitlines()]
    if not any(MARKER in ln for ln in lines):
        return [], [f"el mensaje de registro de zonas no lleva la marca «{MARKER}»"]
    out: dict[str, Area] = {}
    problems: list[str] = []
    for ln in lines:
        m = LINE_RE.match(ln)
        if not m:
            continue
        thread, x, y, r, user = m.groups()
        x, y, r = int(x), int(y), int(r)
        if not (-400 <= x <= 400 and -400 <= y <= 400) or not 1 <= r <= MAX_RADIUS:
            problems.append(f"zona del hilo {thread}: coordenadas o radio fuera de rango")
            continue
        out[thread] = Area(thread, x, y, r, user)  # si se repite un hilo, manda la última línea
    areas = list(out.values())
    if len(areas) > MAX_AREAS:
        problems.append(f"hay {len(areas)} zonas; solo se atienden las {MAX_AREAS} primeras")
        areas = areas[:MAX_AREAS]
    return areas, problems


def render(areas: list[Area], title: str = "📍 Atalaya · areas") -> dict:
    """Zonas -> contenido del mensaje de registro (lo usa el bot; aquí sirve de referencia y para pruebas)."""
    body = "\n".join(f"{a.thread_id} {a.x} {a.y} {a.radius}" + (f" {a.user_id}" if a.user_id else "") for a in areas)
    return {"content": title, "embeds": [{"description": f"```\n{MARKER}\n{body}\n```"}]}


def expand(feed: Feed, areas: list[Area]) -> list[Feed]:
    """Un aviso ``per_area`` -> un aviso por zona, con su propio estado (``id#hilo``)."""
    out = []
    for a in areas:
        params = {**feed.params, "radius": a.radius}
        mention = feed.mention
        if mention and "@member" in mention:
            mention = mention.replace("@member", f"<@{a.user_id}>" if a.user_id else "").strip() or None
        out.append(replace(feed, id=f"{feed.id}#{a.thread_id}", params=params, center=(a.x, a.y),
                           thread_id=a.thread_id, mention=mention, per_area=False, base_id=feed.id, area=a))
    return out
