"""Mensajes de Discord: secciones -> embeds dentro de los límites de Discord, y entrega por webhook.

Límites que se respetan (https://discord.com/developers/docs/resources/message#embed-object-embed-limits):
título 256, descripción 4096, 25 campos de 1024, pie 2048, 10 embeds y 6000 caracteres por mensaje.
La entrega reintenta los 429 (con el ``retry_after`` que manda Discord) y los fallos de red o 5xx,
y distingue los errores definitivos (webhook borrado, token no válido, mensaje rechazado).
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

import httpx

from .config import Feed, FeedsConfig, Webhook
from .detectors import Section
from .texts import t

log = logging.getLogger("atalaya.feeds")

DESC_MAX = 3800        # por embed (Discord: 4096)
MSG_MAX = 5800         # por mensaje (Discord: 6000)
EMBEDS_MAX = 10


@dataclass
class Message:
    payload: dict
    keys: list[str] = field(default_factory=list)


def _size(embed: dict) -> int:
    n = len(embed.get("title", "")) + len(embed.get("description", ""))
    n += sum(len(f["name"]) + len(f["value"]) for f in embed.get("fields", []))
    return n + len((embed.get("footer") or {}).get("text", ""))


def _chunks(lines: list[str], limit: int) -> list[list[str]]:
    out: list[list[str]] = [[]]
    size = 0
    for ln in lines:
        ln = ln[: limit - 1]
        if out[-1] and size + len(ln) + 1 > limit:
            out.append([])
            size = 0
        out[-1].append(ln)
        size += len(ln) + 1
    return out


def section_embeds(sec: Section, max_items: int, lang: str, footer: str | None,
                   timestamp: str | None) -> list[tuple[dict, list[str]]]:
    """Una sección -> [(embed, claves que cubre)]. Si no cabe, sigue en varios embeds."""
    items = sec.items[:max_items]
    rest = sec.items[max_items:]
    lines = [i.text for i in items]
    if rest:
        lines.append(t(lang, "more", n=len(rest)))
    intro = sec.description.strip()
    head = len(intro) + 2 if intro else 0
    chunks = _chunks(lines, DESC_MAX - head) if lines else [[]]
    out = []
    covered = 0
    for i, chunk in enumerate(chunks):
        desc = "\n".join(chunk)
        if i == 0 and intro:
            desc = intro + ("\n\n" + desc if desc else "")
        title = sec.title if i == 0 else f"{sec.title} {t(lang, 'cont')}"
        embed: dict = {"title": title[:256], "color": sec.color}
        if desc:
            embed["description"] = desc[:4096]
        if sec.url and i == 0:
            embed["url"] = sec.url
        if i == 0 and sec.fields:
            embed["fields"] = [{"name": n[:256], "value": (v or "—")[:1024], "inline": inline}
                               for n, v, inline in sec.fields[:25]]
        if footer and sec.footer:
            embed["footer"] = {"text": footer[:2048]}
            if timestamp:
                embed["timestamp"] = timestamp
        # Los trozos conservan el orden de las líneas: las primeras len(items) son elementos.
        n_items = max(0, min(len(chunk), len(items) - covered))
        keys = [it.key for it in items[covered: covered + n_items]]
        covered += len(chunk)
        if i == len(chunks) - 1:
            keys += [it.key for it in rest]
            if sec.key:
                keys.append(sec.key)
        out.append((embed, keys))
    return out


def _allowed_mentions(mention: str | None) -> dict:
    allowed: dict = {"parse": []}
    if not mention:
        return allowed
    roles = re.findall(r"<@&(\d+)>", mention)
    users = re.findall(r"<@!?(\d+)>", mention)
    if roles:
        allowed["roles"] = roles
    if users:
        allowed["users"] = users
    if "@everyone" in mention or "@here" in mention:
        allowed["parse"] = ["everyone"]
    return allowed


def render(sections: list[Section], feed: Feed, cfg: FeedsConfig, hook: Webhook, *, world: str | None = None,
           day: str | None = None, fetched_at: str | None = None) -> list[Message]:
    """Secciones -> mensajes listos para enviar, cada uno con las claves que cubre."""
    footer = t(feed.lang, "footer", world=world, day=day) if world and day else None
    timestamp = None
    if fetched_at:
        try:
            ts = datetime.fromisoformat(fetched_at)
            timestamp = (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).isoformat()
        except ValueError:
            pass
    embeds: list[tuple[dict, list[str]]] = []
    for sec in sections:
        embeds += section_embeds(sec, sec.max_items or feed.max_items, feed.lang, footer, timestamp)
    base = {"username": hook.username or cfg.username, "allowed_mentions": _allowed_mentions(feed.mention)}
    if hook.avatar_url or cfg.avatar_url:
        base["avatar_url"] = hook.avatar_url or cfg.avatar_url
    msgs: list[Message] = []
    cur: list[dict] = []
    keys: list[str] = []
    size = 0
    for embed, ks in embeds:
        s = _size(embed)
        if cur and (len(cur) >= EMBEDS_MAX or size + s > MSG_MAX):
            msgs.append(Message({**base, "embeds": cur}, keys))
            cur, keys, size = [], [], 0
        cur.append(embed)
        keys += ks
        size += s
    if cur:
        msgs.append(Message({**base, "embeds": cur}, keys))
    if msgs and feed.mention:
        msgs[0].payload["content"] = feed.mention
    return msgs


def to_text(msg: Message) -> str:
    """Vista en texto de un mensaje (para ``feeds preview``)."""
    out = []
    if msg.payload.get("content"):
        out.append(msg.payload["content"])
    for e in msg.payload["embeds"]:
        out.append(f"■ {e['title']}")
        if e.get("description"):
            out.append(e["description"])
        for f in e.get("fields", []):
            out.append(f"  [{f['name']}] " + f["value"].replace("\n", " · "))
        if e.get("footer"):
            out.append(f"  — {e['footer']['text']}")
    text = "\n".join(out)
    # Los enlaces en markdown ocupan mucho en consola: se deja solo el texto.
    return re.sub(r"\[([^\]]*)\]\(https?://[^)]+\)", r"\1", text)


# --- entrega ---------------------------------------------------------------------------------------
@dataclass
class Result:
    ok: bool
    retry: bool = False      # fallo pasajero: se reintentará en la próxima pasada
    error: str | None = None
    status: int | None = None


def _code(r: httpx.Response) -> int | None:
    """Código de error de Discord (10003: canal o hilo desconocido, 10008: mensaje, 10015: webhook)."""
    try:
        return int(r.json().get("code"))
    except (ValueError, TypeError, AttributeError):
        return None


class Client:
    """Cliente de webhooks de Discord. Nunca escribe la URL (con el token) en el log."""

    def __init__(self, http: httpx.Client | None = None, sleep: Callable[[float], None] = time.sleep,
                 attempts: int = 5, max_wait: float = 60.0):
        self.http = http or httpx.Client(timeout=20, headers={"User-Agent": "Atalaya (github.com/juanfra-martinez/atalaya)"})
        self.sleep = sleep
        self.attempts = attempts
        self.max_wait = max_wait

    def close(self) -> None:
        self.http.close()

    def get_message(self, hook: Webhook, message_id: str) -> tuple[Result, dict | None]:
        """Lee un mensaje que mandó este mismo webhook (el registro de zonas)."""
        url = f"{hook.url}/messages/{message_id}" + (f"?thread_id={hook.thread_id}" if hook.thread_id else "")
        last = "?"
        for attempt in range(self.attempts):
            try:
                r = self.http.get(url)
            except httpx.HTTPError as e:
                last = f"error de red ({type(e).__name__})"
                self.sleep(min(2 ** attempt, 20))
                continue
            if r.status_code < 300:
                try:
                    return Result(True, status=r.status_code), r.json()
                except ValueError:
                    return Result(False, error="Discord devolvió algo que no es JSON", status=r.status_code), None
            if r.status_code == 429 or r.status_code >= 500:
                last = f"Discord respondió {r.status_code}"
                self.sleep(min(2 ** attempt, 20))
                continue
            if r.status_code == 404:
                what = "el mensaje de registro ya no existe" if _code(r) == 10008 else "el webhook ya no existe"
                return Result(False, error=what, status=404), None
            return Result(False, error=f"Discord respondió {r.status_code}", status=r.status_code), None
        return Result(False, retry=True, error=last), None

    def send(self, hook: Webhook, payload: dict) -> Result:
        url = hook.url + "?wait=true" + (f"&thread_id={hook.thread_id}" if hook.thread_id else "")
        last = "?"
        for attempt in range(self.attempts):
            try:
                r = self.http.post(url, json=payload)
            except httpx.HTTPError as e:
                last = f"error de red ({type(e).__name__})"
                self.sleep(min(2 ** attempt, 20))
                continue
            if r.status_code < 300:
                # Ritmo: si el cubo del webhook se ha vaciado, se espera a que se rellene.
                if r.headers.get("x-ratelimit-remaining") == "0":
                    self.sleep(min(float(r.headers.get("x-ratelimit-reset-after", "1") or 1), self.max_wait))
                return Result(True, status=r.status_code)
            if r.status_code == 429:
                try:
                    wait = float(r.json().get("retry_after", 1))
                except ValueError:
                    wait = float(r.headers.get("retry-after", "2") or 2)
                if wait > self.max_wait:
                    return Result(False, retry=True, error=f"Discord pide esperar {int(wait)} s (límite de envíos)", status=429)
                log.info("%s: límite de Discord, espero %.1f s", hook.masked, wait)
                self.sleep(wait + 0.25)
                last = "límite de envíos de Discord"
                continue
            if r.status_code >= 500:
                last = f"Discord respondió {r.status_code}"
                self.sleep(min(2 ** attempt, 20))
                continue
            if r.status_code == 404:
                if hook.thread_id and _code(r) == 10003:
                    return Result(False, error=f"el hilo {hook.thread_id} ya no existe (¿se borró?)", status=404)
                return Result(False, error="el webhook ya no existe (¿se borró o se cambió de canal?)", status=404)
            if r.status_code in (401, 403):
                return Result(False, error="Discord no acepta el token del webhook", status=r.status_code)
            body = r.text[:300].replace(hook.url, "<webhook>")
            return Result(False, error=f"Discord rechazó el mensaje ({r.status_code}): {body}", status=r.status_code)
        return Result(False, retry=True, error=last)
