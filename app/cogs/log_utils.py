"""Shared writer for the opt-in "bot action" log entries (polls posted/ended, tickets opened/
closed, giveaways started/ended, warnings issued, auto-mod punishments, scheduled messages
sent, birthday congratulations sent) - user-requested addition to the Server-Log tab
("ich möchte auch in den logs haben was auf dem bot passiert aber aktivierbar und ich will
auch sehen wann umfragen gepostet werden und alles").

Deliberately a plain module, not a Cog - this project's established convention is that cogs
never import each other (see cogs/tickets.py's own duplicated _parse_ticket_blocks() docstring
for the same reasoning), only main.py imports FROM cogs. A shared plain utility module used by
several cogs is a different thing from one cog reaching into another cog's class/instance -
same category as every cog already importing from database.py.

Unlike cogs/logging_cog.py's native Discord-event hooks (always on, can only be narrowed down
via the per-channel exclude list), these bot-action categories are OFF by default per server -
an admin has to explicitly tick them on under the Log tab's "Bot-Aktionen loggen" settings
(guild_configs key `log_bot_events`, comma-separated list of enabled categories, empty =
none enabled) - matching the user's own wording, "aktivierbar" (activatable), rather than the
existing native-event categories which have no such switch.
"""
import datetime
import json
import discord
from database import get_guild_config, db_exec

# One entry per loggable bot action. Also unioned into main.py's LOG_CATEGORIES so the
# existing per-user display filter (server_log.html's "🔍 Filter" checkboxes) covers these
# the same way it already covers the 9 native Discord-event categories.
BOT_EVENT_CATEGORIES = ("poll", "ticket", "giveaway", "warning", "automod", "scheduled",
                        "birthday", "vrclink")


# ── Mehrere Kanäle: welcher Log geht wohin ───────────────────────────────────
#
# Bis hierher hatte ein Server genau einen Log-Kanal, und dort landete alles.
# Gewünscht war, bestimmte Ereignisse in bestimmte Kanäle zu schicken ("ich
# will bestimte logs in bestimmte chats haben") - Moderationskram in #mod-log,
# Voice in #voice-log, der Rest wie bisher.
#
# Deshalb eine Liste eigener Zuordnungen in guild_configs["log_routes"], als
# JSON: [{"kanal": "123", "kategorien": ["voice", "member"]}, ...]. Was dort
# keiner Zuordnung entspricht, geht weiter in log_channel - der bleibt damit
# genau das, was er war, und eine bestehende Installation merkt von der
# Änderung nichts, solange niemand eine Zuordnung anlegt.
#
# Umgekehrt gilt: was einem eigenen Kanal zugeordnet ist, steht **nicht** mehr
# im Standardkanal. Sonst wäre die Zuordnung nur eine Kopie und der
# Standardkanal weiter die Wand aus allem, die man ja gerade aufteilen wollte.
# In der Oberfläche steht derselbe Satz dazu.
ROUTEN_KEY = "log_routes"


async def log_routen(guild_id: int) -> list[dict]:
    """Die eigenen Zuordnungen dieses Servers - leere Liste, wenn es keine gibt.

    Verträgt auch Unsinn in der Datenbank: eine kaputte Zeile wird übersprungen,
    statt den ganzen Log lahmzulegen. Ein Log, der bei einem Tippfehler in der
    Konfiguration nichts mehr schreibt, ist schlimmer als einer, der eine
    Zuordnung ignoriert.
    """
    roh = await get_guild_config(guild_id, ROUTEN_KEY) or ""
    if not roh.strip():
        return []
    try:
        daten = json.loads(roh)
    except (ValueError, TypeError):
        print(f"[log_utils] log_routes für Guild {guild_id} ist kein JSON - ignoriert")
        return []
    if not isinstance(daten, list):
        return []
    aus = []
    for eintrag in daten:
        if not isinstance(eintrag, dict):
            continue
        kanal = str(eintrag.get("kanal") or "").strip()
        kategorien = eintrag.get("kategorien")
        if not kanal.isdigit() or not isinstance(kategorien, list):
            continue
        sauber = [str(k).strip() for k in kategorien if str(k).strip()]
        if sauber:
            aus.append({"kanal": kanal, "kategorien": sauber})
    return aus


def routen_aus_formular(kanaele: list[str], kategorien: list[str],
                        erlaubte_kanaele: set, erlaubte_schluessel: set) -> str:
    """Aus den Zeilen des Formulars der Wert für guild_configs["log_routes"].

    Hier und nicht in der Route in main.py, damit es sich ohne halben Bot prüfen
    lässt - und direkt neben log_routen(), das denselben Wert wieder liest.

    Kanal und Kategorien kommen paarweise in Zeilenreihenfolge (route_kanal /
    route_kat), ohne Nummern in den Feldnamen: die bekämen beim Löschen einer
    Zeile Lücken. Leer bedeutet "keine eigenen Kanäle" - dann gilt wieder
    überall der Standardkanal.
    """
    routen, schon = [], set()
    for kanal, kats in zip(kanaele, kategorien):
        kanal = str(kanal or "").strip()
        if kanal not in erlaubte_kanaele or kanal in schon:
            # Derselbe Kanal zweimal wäre zweimal dieselbe Nachricht; die erste
            # Zeile gilt. Ein Kanal, den dieser Server nicht hat, fällt weg -
            # etwa weil er zwischen Anzeigen und Speichern gelöscht wurde.
            continue
        gewaehlt = [k for k in (x.strip() for x in str(kats or "").split(","))
                    if k in erlaubte_schluessel]
        if not gewaehlt:
            continue                        # Zeile ohne Kategorie ordnet nichts zu
        schon.add(kanal)
        routen.append({"kanal": kanal, "kategorien": gewaehlt})
    return json.dumps(routen, ensure_ascii=False) if routen else ""


def passt(route: dict, category: str, sub: str = "") -> bool:
    """Ist dieses Ereignis dieser Zuordnung zugeschlagen?

    Die Art zählt ("voice"), und auch das einzelne Ereignis darunter
    ("voice.join") - so lässt sich später eines davon in einen eigenen Kanal
    legen, ohne dass hier etwas anderes werden muss.
    """
    if not category:
        return False
    kategorien = route.get("kategorien") or []
    return category in kategorien or bool(sub) and f"{category}.{sub}" in kategorien


async def log_kanaele(bot, guild_id: int, category: str = "", sub: str = "") -> list:
    """Alle Kanäle, in die dieses Ereignis gehört - in der Reihenfolge der Zuordnungen.

    Keine Zuordnung getroffen (oder gar keine angelegt): der Standardkanal.
    Keiner eingetragen: leere Liste, dann steht das Ereignis nur im Dashboard.
    """
    ziele = []
    for route in await log_routen(guild_id):
        if passt(route, category, sub) and route["kanal"] not in ziele:
            ziele.append(route["kanal"])
    if not ziele:
        standard = await get_guild_config(guild_id, "log_channel")
        if standard:
            ziele.append(str(standard))
    kanaele = []
    for kennung in ziele:
        try:
            kanal = bot.get_channel(int(kennung))
        except (ValueError, TypeError):
            kanal = None
        # Ein gelöschter Kanal ist kein Fehler, den jemand beheben müsste - die
        # Zuordnung bleibt stehen, bis sie jemand aufräumt, und wird solange
        # übersprungen.
        if kanal is not None:
            kanaele.append(kanal)
    return kanaele


async def log_senden(bot, guild_id: int, embed, category: str = "", sub: str = "",
                     woher: str = "log_utils") -> None:
    """Das Embed in jeden zuständigen Kanal - Fehler je Kanal, nicht für alle.

    Fehlt dem Bot in einem Kanal das Recht zu schreiben, dürfen die anderen
    trotzdem etwas bekommen. Vorher gab es nur einen Kanal, und damit war diese
    Unterscheidung noch keine.
    """
    for kanal in await log_kanaele(bot, guild_id, category, sub):
        try:
            await kanal.send(embed=embed)
        except Exception as e:
            print(f"[{woher}] Log-Embed ging nicht an Kanal {kanal.id}: {e!r}")


async def log_bot_event(bot, guild_id: int, icon: str, title: str, category: str, plain: str = ""):
    """Writes to server_logs (same 200-row-per-guild prune as logging_cog.py's _log()) and
    posts to the guild's configured log channel, but only if `category` is one of the
    categories this guild has explicitly enabled - a no-op otherwise, so calling this
    unconditionally from every relevant cog is cheap and safe even when nothing is enabled."""
    enabled_raw = await get_guild_config(guild_id, "log_bot_events") or ""
    enabled = {c.strip() for c in enabled_raw.split(",") if c.strip()}
    if category not in enabled:
        return

    try:
        await db_exec(
            "INSERT INTO server_logs (guild_id, icon, title, description, category) VALUES (?,?,?,?,?)",
            (str(guild_id), icon, title, plain[:300], category),
        )
        await db_exec(
            """DELETE FROM server_logs WHERE guild_id=? AND id NOT IN (
                SELECT id FROM server_logs WHERE guild_id=? ORDER BY id DESC LIMIT 200
            )""",
            (str(guild_id), str(guild_id)),
        )
    except Exception as e:
        print(f"[log_utils] server_logs insert failed for guild {guild_id} ({title!r}): {e!r}")

    embed = discord.Embed(
        title=f"{icon} {title}", description=plain[:2000] or None,
        color=0x8b5cf6, timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    # Wohin, entscheidet log_kanaele(): eigene Zuordnung, sonst Standardkanal.
    await log_senden(bot, guild_id, embed, category=category)
