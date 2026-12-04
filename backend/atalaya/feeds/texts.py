"""Textos de los avisos de Discord, en español e inglés."""
from __future__ import annotations

import re

T: dict[str, dict[str, str]] = {
    "es": {
        "pop": "hab", "vil": "ald", "fields": "casillas", "days_short": "d", "no_alliance": "sin alianza",
        "more": "… y {n} más", "cont": "(sigue)", "footer": "{world} · map.sql del {day}", "at": "a {d} casillas",
        "open_site": "Abrir en Atalaya",
        # inactivos
        "inactive.title": "🎯 {n} nuevos inactivos", "inactive.title1": "🎯 1 nuevo inactivo", "inactive.title_daily": "🎯 Inactivos para atracar · {n}",
        "inactive.near": " cerca de {coord}",
        "inactive.desc": "Llevan **{days} días o más** sin crecer. Confianza de que estén inactivos entre paréntesis.",
        "inactive.desc_daily": "Llevan **{days} días o más** sin crecer. 🆕 = nuevo hoy.",
        "inactive.item": "{new}{player} {tag} · {pop} {u_pop} · {vil} {u_vil} · **{streak} d** ({conf} %){flags}{where}",
        "inactive.legend": "⚔️ le están atacando · 🏚️ ha perdido aldeas",
        "react.title": "♻️ Vuelven a crecer · {n}",
        "react.desc": "Se avisaron como inactivos y han vuelto a crecer: revisa tus listas de vacas.",
        "react.item": "{player} {tag} · {pop} {u_pop} ({delta}){where}",
        # conquistas
        "conquest.title": "🏰 Conquistas y destrucciones · {n}",
        "conquest.conquered": "🏰 {coord} {village} ({pop} {u_pop}): {att} {atag} se la quita a {def} {dtag}{dist}",
        "conquest.destroyed": "💥 {coord} {village} destruida · era de {def} {dtag} ({pop} {u_pop}){dist}",
        "conquest.deleted": "🗑️ {coord} desaparece al borrar {def} {dtag} su cuenta{dist}",
        # fundaciones
        "settle.title": "🏕️ Nuevas aldeas · {n}",
        "settle.item": "🏕️ {coord} {village} · {player} {tag}{dist}",
        # cambios de alianza
        "moves.title": "🔀 Cambios de alianza · {n}",
        "moves.join": "➕ {player} ({pop} {u_pop}) entra en {new}{dist}",
        "moves.leave": "➖ {player} ({pop} {u_pop}) deja {old}{dist}",
        "moves.switch": "🔁 {player} ({pop} {u_pop}): {old} → {new}{dist}",
        # jugadores vigilados
        "watch.title": "👁️ Jugadores vigilados",
        "watch.head": "**{player}** {tag} · {pop} {u_pop} ({dpop}) · {vil} {u_vil} ({dvil})",
        "watch.conquered": "　🏰 conquista {coord} a {who}", "watch.lost": "　💔 pierde {coord} a manos de {who}",
        "watch.founded": "　🏕️ funda {coord}", "watch.destroyed": "　💥 pierde {coord} (destruida)",
        "watch.alliance": "　🔀 {old} → {new}", "watch.renamed": "　✏️ cambia de nombre: {detail}",
        "watch.gone": "　🗑️ ha borrado la cuenta", "watch.inactive": "　💤 lleva {n} días sin crecer",
        "watch.back": "　♻️ vuelve a crecer tras {n} días parado", "watch.missing": "　❔ no aparece en el map.sql de hoy",
        # informe de alianza
        "ally.title": "🛡️ {tag} · resumen del día", "ally.pop": "Población", "ally.members": "Miembros",
        "ally.villages": "Aldeas", "ally.rank": "Puesto",
        "ally.won": "🏰 **Gana {n}**: {list}", "ally.founded": "🏕️ **Funda {n}**: {list}",
        "ally.lost": "💔 **Pierde {n}**: {list}", "ally.joined": "➕ **Entran**: {list}",
        "ally.left": "➖ **Salen**: {list}", "ally.inactive": "💤 **Nuevos inactivos ({days}+ d)**: {list}",
        "ally.top": "📈 **Más crecen**: {list}", "ally.quiet": "Sin novedades.",
        "ally.gone": "La alianza {tag} ya no aparece en el map.sql.",
        # resumen del mundo
        "digest.title": "🌍 {world} · día {n}", "digest.title_noday": "🌍 {world}",
        "digest.players": "Jugadores", "digest.villages": "Aldeas", "digest.pop": "Población",
        "digest.today": "Hoy",
        "digest.today_v": "🏰 Conquistas: {c} · 💥 Destruidas: {d} · 🏕️ Fundadas: {f}\n👤 Altas: {new} · 🗑️ Bajas: {gone}",
        "digest.growers": "📈 Más crecen", "digest.conquerors": "⚔️ Más conquistan", "digest.alliances": "🏆 Alianzas",
        "digest.natars": "🗿 Los Natares se quedan {n} aldeas (ya tienen {total})",
        "digest.wars": "🔥 Frentes", "digest.war": "{a} ⚔ {b}: {x}–{y}", "digest.none": "—",
        # calendario
        "cal.artefacts": "Artefactos", "cal.plans": "Planos de construcción",
        "cal.remind": "{emoji} {item}: faltan {d} días", "cal.remind1": "{emoji} {item}: mañana",
        "cal.remind_desc": "Salen el <t:{ts}:F> (<t:{ts}:R>).",
        "cal.release": "{emoji} ¡{item} ya disponibles!", "cal.release_desc": "Han salido <t:{ts}:R>.",
        # salud
        "health.stale": "⚠️ {world}: sin datos nuevos",
        "health.stale_desc": "El map.sql no se actualiza desde hace {h} h (el último es del {day}). Los avisos se reanudarán solos.",
        "health.errors": "⚠️ Avisos que no se han podido entregar",
        "health.error": "**{feed}** → {webhook}: {error}",
        "health.config": "⚠️ Revisa la configuración de avisos",
        # prueba
        "test.title": "✅ Atalaya conectado", "test.desc": "Este canal recibirá:", "test.none": "Ningún aviso usa este canal todavía.",
        "event.inactive": "🎯 Nuevos inactivos{near} ({days}+ días sin crecer)",
        "event.conquest": "🏰 Conquistas y destrucciones{scope}", "event.settlement": "🏕️ Nuevas aldeas{scope}",
        "event.alliance_moves": "🔀 Cambios de alianza{scope}", "event.player_watch": "👁️ Jugadores vigilados: {players}",
        "event.alliance_report": "🛡️ Resumen diario de {alliances}", "event.world_digest": "🌍 Resumen diario del mundo",
        "event.calendar": "📅 Recordatorios de artefactos y planos", "event.health": "⚠️ Avisos técnicos de Atalaya",
        "scope.radius": " a {r} casillas de {coord}", "scope.area": " en la zona de cada miembro (en su hilo)", "scope.alliances": " de {alliances}", "scope.or": " o",
    },
    "en": {
        "pop": "pop", "vil": "vil", "fields": "fields", "days_short": "d", "no_alliance": "no alliance",
        "more": "… and {n} more", "cont": "(cont.)", "footer": "{world} · map.sql {day}", "at": "{d} fields away",
        "open_site": "Open in Atalaya",
        "inactive.title": "🎯 {n} new inactive players", "inactive.title1": "🎯 1 new inactive player", "inactive.title_daily": "🎯 Inactive farms · {n}",
        "inactive.near": " near {coord}",
        "inactive.desc": "No growth for **{days} days or more**. Confidence that they are inactive in brackets.",
        "inactive.desc_daily": "No growth for **{days} days or more**. 🆕 = new today.",
        "inactive.item": "{new}{player} {tag} · {pop} {u_pop} · {vil} {u_vil} · **{streak} d** ({conf} %){flags}{where}",
        "inactive.legend": "⚔️ being attacked · 🏚️ lost villages",
        "react.title": "♻️ Growing again · {n}",
        "react.desc": "They were reported inactive and are growing again: check your farm lists.",
        "react.item": "{player} {tag} · {pop} {u_pop} ({delta}){where}",
        "conquest.title": "🏰 Conquests and destructions · {n}",
        "conquest.conquered": "🏰 {coord} {village} ({pop} {u_pop}): {att} {atag} takes it from {def} {dtag}{dist}",
        "conquest.destroyed": "💥 {coord} {village} destroyed · was {def} {dtag} ({pop} {u_pop}){dist}",
        "conquest.deleted": "🗑️ {coord} gone with the deleted account of {def} {dtag}{dist}",
        "settle.title": "🏕️ New villages · {n}",
        "settle.item": "🏕️ {coord} {village} · {player} {tag}{dist}",
        "moves.title": "🔀 Alliance changes · {n}",
        "moves.join": "➕ {player} ({pop} {u_pop}) joins {new}{dist}",
        "moves.leave": "➖ {player} ({pop} {u_pop}) leaves {old}{dist}",
        "moves.switch": "🔁 {player} ({pop} {u_pop}): {old} → {new}{dist}",
        "watch.title": "👁️ Watched players",
        "watch.head": "**{player}** {tag} · {pop} {u_pop} ({dpop}) · {vil} {u_vil} ({dvil})",
        "watch.conquered": "　🏰 conquers {coord} from {who}", "watch.lost": "　💔 loses {coord} to {who}",
        "watch.founded": "　🏕️ founds {coord}", "watch.destroyed": "　💥 loses {coord} (destroyed)",
        "watch.alliance": "　🔀 {old} → {new}", "watch.renamed": "　✏️ renamed: {detail}",
        "watch.gone": "　🗑️ deleted the account", "watch.inactive": "　💤 no growth for {n} days",
        "watch.back": "　♻️ growing again after {n} idle days", "watch.missing": "　❔ not in today's map.sql",
        "ally.title": "🛡️ {tag} · daily summary", "ally.pop": "Population", "ally.members": "Members",
        "ally.villages": "Villages", "ally.rank": "Rank",
        "ally.won": "🏰 **Conquers {n}**: {list}", "ally.founded": "🏕️ **Founds {n}**: {list}",
        "ally.lost": "💔 **Loses {n}**: {list}", "ally.joined": "➕ **Joined**: {list}",
        "ally.left": "➖ **Left**: {list}", "ally.inactive": "💤 **New inactive ({days}+ d)**: {list}",
        "ally.top": "📈 **Top growth**: {list}", "ally.quiet": "Nothing new.",
        "ally.gone": "Alliance {tag} is no longer in the map.sql.",
        "digest.title": "🌍 {world} · day {n}", "digest.title_noday": "🌍 {world}",
        "digest.players": "Players", "digest.villages": "Villages", "digest.pop": "Population",
        "digest.today": "Today",
        "digest.today_v": "🏰 Conquered: {c} · 💥 Destroyed: {d} · 🏕️ Founded: {f}\n👤 New players: {new} · 🗑️ Gone: {gone}",
        "digest.growers": "📈 Top growth", "digest.conquerors": "⚔️ Top conquerors", "digest.alliances": "🏆 Alliances",
        "digest.natars": "🗿 The Natars take {n} villages ({total} in total)",
        "digest.wars": "🔥 Fronts", "digest.war": "{a} ⚔ {b}: {x}–{y}", "digest.none": "—",
        "cal.artefacts": "Artefacts", "cal.plans": "Construction plans",
        "cal.remind": "{emoji} {item}: {d} days left", "cal.remind1": "{emoji} {item}: tomorrow",
        "cal.remind_desc": "Released on <t:{ts}:F> (<t:{ts}:R>).",
        "cal.release": "{emoji} {item} are out!", "cal.release_desc": "Released <t:{ts}:R>.",
        "health.stale": "⚠️ {world}: no new data",
        "health.stale_desc": "The map.sql has not been updated for {h} h (last one: {day}). Notifications will resume by themselves.",
        "health.errors": "⚠️ Notifications that could not be delivered",
        "health.error": "**{feed}** → {webhook}: {error}",
        "health.config": "⚠️ Check the notification settings",
        "test.title": "✅ Atalaya connected", "test.desc": "This channel will receive:", "test.none": "No notification uses this channel yet.",
        "event.inactive": "🎯 New inactive players{near} ({days}+ days without growth)",
        "event.conquest": "🏰 Conquests and destructions{scope}", "event.settlement": "🏕️ New villages{scope}",
        "event.alliance_moves": "🔀 Alliance changes{scope}", "event.player_watch": "👁️ Watched players: {players}",
        "event.alliance_report": "🛡️ Daily summary of {alliances}", "event.world_digest": "🌍 Daily world summary",
        "event.calendar": "📅 Artefact and plan reminders", "event.health": "⚠️ Atalaya technical notices",
        "scope.radius": " within {r} fields of {coord}", "scope.area": " in each member's area (in their own thread)", "scope.alliances": " involving {alliances}", "scope.or": " or",
    },
}


def t(lang: str, key: str, **kw) -> str:
    s = T.get(lang, T["es"]).get(key) or T["es"][key]
    if not kw:
        return s
    # Un hueco vacío (p. ej. un jugador sin alianza) no debe dejar espacios dobles.
    return re.sub(r"(?<=\S) {2,}(?=\S)", " ", s.format(**kw))


def num(lang: str, n: float | int | None) -> str:
    if n is None:
        return "?"
    s = f"{n:,.0f}" if isinstance(n, int) or float(n).is_integer() else f"{n:,.1f}"
    return s.replace(",", ".") if lang == "es" else s


def signed(lang: str, n: int | None) -> str:
    if n is None:
        return "?"
    return ("+" if n > 0 else "−" if n < 0 else "±") + num(lang, abs(n))


def dec(lang: str, x: float) -> str:
    s = f"{x:.1f}"
    return s.replace(".", ",") if lang == "es" else s
