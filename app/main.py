"""Phobos Bot - dashboard + web server (FastAPI) and the Discord bot process itself.

Everything below is grouped under "# ── Section Name ──" header comments, in the order
listed here - search for one (e.g. "── AMP Gameserver") to jump straight to it instead of
scrolling. Route groups generally follow the shape: GET page -> POST save/add -> POST edit ->
POST delete, mirroring the dashboard tab they belong to.

  Discord Bot                 - BotManager (multi-token registry), per-token connect/reconnect
                                loop, run_bot() startup
  Web UI                      - shared Jinja filters (dt/dtlocal/js/jsraw/log_bar_class), the
                                global error handler, and the core auth/guild-access helpers
                                (session, auth_redirect, admin_redirect, _guild_access,
                                _guild_list) used by nearly every route below
  Auth                        - login, 2FA verification, logout
  Profile                     - own-account settings: password, language, timezone, avatar,
                                2FA
  Backup / Restore            - full/per-user/per-guild JSON export + import
                                (_BACKUP_FEATURE_TABLES/_BACKUP_TBL_INSERT list every table a
                                guild backup covers - add new feature tables there)
  Password Reset              - forgot-password email flow
  Dashboard                   - the "/" home page (recent mod actions, guild overview)
  Settings                    - Discord bot token, default app name/avatar
  Bot Design                  - bot name/avatar editor (per guild if multi-token, else global)
  Bot Info                    - status/uptime/system-stats page
  Update Check                - GitHub-version polling + the git/Docker or Android in-app
                                updater
  Invite / Self-Registration  - admin invite links, self-service signup via a code
  AMP Gameserver              - CubeCoders AMP connection + per-instance custom Discord
                                commands
  Free Stuff                  - free-game/deal channel config (Epic/Steam/GOG/...)
  Auto-Delete                 - scheduled message deletion per channel
  Scheduled Messages          - one-off messages sent at a future time
  Discord Events              - native Discord scheduled events + reminders + recurrence
  Temp Voice                  - auto-created temporary voice channels
  Notifications               - Twitch live-stream alerts
  SMTP Settings               - outgoing mail config (used for password resets)
  Token Management            - add/rename/enable/disable Discord bot tokens
  User Email                  - per-user email address (admin-set, used for password resets)
  Servers List                - the "/servers" overview page
  Leaderboard                 - standalone "/leaderboard" page + its XP-curve helper
  Server Config               - the big per-guild "/servers/{id}" page: gathers every tab's
                                data for the GET route, plus the generic multi-tab save route
  Auto-Kick reminders         - reminder DMs sent before the auto-kick tab's kick delay fires
  Auto-Mod word-list presets  - reusable "+"-button word categories for the banned-words field
  Level roles                 - level-threshold -> role assignments
  Level rewards               - level-threshold -> free-text prize announcements
  Reset a member's XP         - dashboard XP wipe for one member
  Ticket Panels               - ticket panel CRUD, publish/unpublish, block-parsing helpers
                                shared with Embed Posts below
  Embed Posts                 - standalone multi-block embed messages, editable after posting
  Server User Access          - grant/revoke one moderator's access to one specific guild
  Reaction Roles              - reaction-role message CRUD
  Custom Commands             - admin-defined "!trigger" -> response text
  Giveaways                   - start/end/reroll a giveaway from the dashboard
  Warnings                    - clear a member's warnings
  API                         - small JSON endpoints used by the dashboard's own JS
  Startup                     - app init, static asset routes, uvicorn entrypoint
"""
from __future__ import annotations

import asyncio
import base64
import calendar
import datetime
import email.mime.text
import io
import json as _djson
import math
import os
import traceback
from contextvars import ContextVar
try:
    from zoneinfo import ZoneInfo
except ImportError:
    # Chaquopy (Android) bundles Python 3.8, which predates the stdlib zoneinfo module (3.9+).
    # pytz is used instead there - pure Python, no native build needed, and it ships the full
    # IANA tz database inside the package itself (there's no system tzdata to fall back on
    # under Android, unlike Docker/Termux).
    from pytz import timezone as ZoneInfo
import platform
import re
import hashlib
import secrets
import uuid
import shutil
import smtplib
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import List, Optional

from PIL import Image

# Wie viele Bildpunkte ein hochgeladenes Bild hoechstens haben darf, bevor Pillow abbricht.
# Ohne das gilt Pillows Standard, und der WARNT bei 89 Megapixeln bloss - abgebrochen wird
# erst beim Doppelten. Ein PNG, das 178 Megapixel ankuendigt, ist als Datei ein paar Kilobyte
# gross und belegt beim Entpacken ueber ein halbes Gigabyte Arbeitsspeicher. 50 Megapixel sind
# immer noch ein Bild von 7000 x 7000 Punkten - mehr braucht weder eine Willkommenskarte noch
# ein Discord-Anhang.
Image.MAX_IMAGE_PIXELS = 50_000_000

# Obergrenze fuer hochgeladene Bilder in Bytes. Sie landen base64-kodiert in guild_configs und
# damit in jedem Backup - ohne Grenze traegt eine einzige 200-MB-Datei jeden Export mit sich.
MAX_BILD_UPLOAD = 8 * 1024 * 1024

# Und fuer Backup-Dateien. Grosszuegig, weil ein Backup die eingebetteten Bilder base64-kodiert
# mitfuehrt - aber nicht unbegrenzt: Dashboard und Bot teilen sich einen Prozess, eine einzige
# zu grosse Datei nimmt also nicht nur die Weboberflaeche mit, sondern auch die Discord-Seite.
MAX_BACKUP_UPLOAD = 64 * 1024 * 1024

import aiohttp
import aiosqlite
import bcrypt
import discord
try:
    import psutil
except ImportError:
    # No prebuilt Android wheel and no C toolchain available under Chaquopy - the rest of the
    # bot doesn't need it, only get_system_stats() below (the Bot-Info dashboard page) does.
    psutil = None
from cogs.tickets import (OpenTicketView as _TicketView,
                          close_ticket_channel as _close_ticket_channel,
                          panel_optionen as _panel_optionen,
                          tt as _tt)
from cogs.leveling import xp_for_level as _xp_for_level, cumulative_xp_for_level as _cumulative_xp_for_level
from cogs.welcome import (_make_card as _welcome_make_card, fill as _welcome_fill,
                          KARTE_BREITE as _KARTE_BREITE, KARTE_HOEHE as _KARTE_HOEHE)
from cogs.polls import (
    build_poll_embed as _build_poll_embed, PollView as _PollView,
    DEFAULT_BAR_COLOR as _DEFAULT_BAR_COLOR,
    MAX_SPALTENBREITE as MAX_BILD_BREITE,
    _render_combined_poll_image as _poll_bild_bauen,
    _bestes_layout as _poll_bestes_layout,
)
from cogs.ratings import (
    build_ratings_embed as _build_ratings_embed, RatingsListView as _RatingsListView,
    refresh_posted_list as _refresh_ratings_list,
)
from cogs.log_utils import log_bot_event as _log_bot_event, BOT_EVENT_CATEGORIES
from i18n import get_tr, meldung as _meldung
from befehlstexte import befehl_en
import uvicorn
from discord.ext import commands
from discord import app_commands
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
import markupsafe
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware

PROCESS_START = datetime.datetime.utcnow()

from database import (
    DB_PATH, init_db, get_config, set_config,
    get_guild_config, set_guild_config, get_all_guild_config,
    db_rows, db_one, db_exec, db_exec_rowcount, db_insert, log_mod_action,
    set_guild_name, guild_names_list,
    role_rule_actions, normalize_reaction_emoji, parse_command_triggers,
    DEFAULT_BIRTHDAY_TRIGGERS, DEFAULT_BIRTHDAY_DELETE_WORDS,
    DEFAULT_BIRTHDAY_REPLY_SAVED, DEFAULT_BIRTHDAY_REPLY_DELETED,
    DEFAULT_BIRTHDAY_REPLY_ERROR, DEFAULT_TEMPVOICE_PANEL_TITLE,
    DEFAULT_TEMPVOICE_PANEL_TEXT, DEFAULT_TEMPVOICE_LABELS, parse_panel_labels,
    DEFAULT_VRC_NICKNAME_FORMAT, vrc_nickname, VRC_ACCOUNT_KEY,
    vrc_accounts_list, vrc_account_for_guild, vrc_account_name,
    vrc_standard_konto,
    DEFAULT_VRC_PANEL_TITLE, DEFAULT_VRC_PANEL_TEXT, DEFAULT_VRC_PANEL_BUTTON,
    DEFAULT_VRC_INSTANCE_MESSAGE, DEFAULT_VRC_INSTANCE_BUTTON,
    DEFAULT_VRC_INSTANCE_CLOSED, DEFAULT_VRC_INSTANCE_TITLE,
    DEFAULT_VRC_INSTANCE_CLOSED_TITLE, DEFAULT_VRC_INSTANCE_COUNT_LABEL,
    DEFAULT_VRC_INSTANCE_FOOTER, DEFAULT_VRC_INSTANCE_LOCKED,
    DEFAULT_VRC_INSTANCE_LOCKED_TITLE,
    VRC_TOKEN_TTL_MINUTES, VRC_STATE_UNVERIFIED, VRC_STATE_PENDING, VRC_STATE_APPROVED,
    vrc_verify_code,
    # Was der Bot sagt, wenn ein Server nichts eigenes geschrieben hat - nach Sprache. Die
    # DEFAULT_*-Konstanten darueber bleiben das Deutsch daraus und werden weiter gebraucht.
    bot_text, bot_labels, bot_worte, bot_sprachen, bot_lang,
)
import totp
# Plugins: Pakete aus Einstellungen, die man exportieren und weitergeben kann. Unter
# eigenem Namen eingebunden, weil "plugins" als Wort in Routen und Variablen zu oft
# vorkommt - plugin_mod zeigt beim Lesen sofort auf das Modul.
import plugins as plugin_mod

VERSION = (Path(__file__).parent / "VERSION").read_text().strip()
# Defaults to the Docker container path - override via PHOBOS_DATA_DIR for non-Docker setups
# (e.g. running directly under Termux on Android, where /app/data doesn't exist/isn't writable).
DATA_DIR = Path(os.environ.get("PHOBOS_DATA_DIR", "/app/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
# Set by PhobosService.kt before starting Python - distinguishes the Android/Chaquopy build
# from Termux (both use PHOBOS_DATA_DIR/PHOBOS_DB_PATH) since only Android needs the
# APK-download update flow instead of the git-based one (no /repo, no git, no docker there).
IS_ANDROID = os.environ.get("PHOBOS_PLATFORM") == "android"
SECRET_KEY_PATH = DATA_DIR / "secret.key"
AVATARS_DIR = DATA_DIR / "avatars"

# Von hier an landet jedes print() des Projekts zusaetzlich in data/logs/phobos.log -
# weitergereicht, nicht abgefangen, Docker sieht alles unveraendert. Direkt hinter
# DATA_DIR, damit auch die Zeilen beim Hochfahren schon mitgeschrieben werden.
import logbuch as _logbuch
_logbuch.einrichten(DATA_DIR)


# How long a dashboard session cookie may live. Starlette's own default, stated here because
# the session table's cleanup has to agree with it - a row kept shorter than the cookie would
# sign people out early, longer would keep dead handles around forever.
SESSION_MAX_AGE = 14 * 24 * 60 * 60


def _looks_hashed(value: str) -> bool:
    """Ob dieser Wert aussieht wie ein gespeicherter Hash - 64 Hex-Zeichen.

    Klingt nach Kleinkram, ist aber der Punkt, an dem die ganze Massnahme sonst kippt: die
    Rueckfaelle unten akzeptieren waehrend der Umstellung auch noch den ROHEN Wert aus einer
    alten Zeile. Wer ein Backup liest, findet dort den Hash - und koennte ihn einfach als
    Token einreichen, woraufhin der Rueckfall ihn gegen genau dieselbe Zeile pruefen und
    durchwinken wuerde. Der eigene Test hat das aufgedeckt, bevor es je lief.

    Ein echtes Geheimnis aus secrets.token_urlsafe() ist Base64 und enthaelt praktisch immer
    Zeichen ausserhalb von [0-9a-f] oder hat eine andere Laenge; ein Treffer waere
    astronomisch unwahrscheinlich und kostet dann nur einen neuen Link.
    """
    value = value or ""
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value.lower())


def _token_pair(raw: str) -> tuple:
    """(Hash, Rohwert) fuer eine Abfrage mit "IN (?,?)" - der Rohwert wird unterdrueckt, wenn
    er wie ein Hash aussieht, damit der Umstellungs-Rueckfall nicht zum Einfallstor wird."""
    digest = _token_hash(raw)
    return (digest, digest if _looks_hashed(raw) else raw)


def _token_hash(raw: str) -> str:
    """Der Speicher-Wert fuer ein zufaellig erzeugtes Geheimnis, das nur VERGLICHEN wird.

    Betrifft drei Sorten: Passwort-Reset-Token, Einladungscodes und die Sitzungs-Handles.
    Keiner davon wird je zurueckgelesen - der Bot prueft nur, ob ein hereingereichter Wert
    dazu passt. Also gehoert er gehasht statt gespeichert, und damit ist "wer die Datenbank
    liest, uebernimmt Konten" fuer diese drei erledigt, ohne dass irgendwo ein Schluessel
    verwaltet oder verloren werden koennte.

    Ohne Salt und ohne Streckung, und das ist hier richtig: die Werte kommen aus
    secrets.token_urlsafe() mit 128 bis 256 Bit Zufall. Da gibt es nichts zu raten und keine
    Liste vorberechneter Hashes, gegen die ein Salt schuetzen muesste - anders als bei
    Passwoertern, die Menschen sich ausdenken und die deshalb weiterhin ueber bcrypt laufen.
    """
    import hashlib
    return hashlib.sha256((raw or "").encode()).hexdigest()


def _cookie_secure() -> bool:
    """Whether the session cookie gets the Secure flag (and HSTS gets sent).

    Off unless PHOBOS_COOKIE_SECURE says otherwise, and deliberately NOT guessed from the
    configured address. A Secure cookie is simply dropped by the browser over plain HTTP: guess
    this wrong in the "on" direction and every already-running installation locks its own
    admins out at the next restart, with nothing in the interface to explain why. An existing
    server must not need re-doing because of a security patch, so this one waits to be asked.

    Turn it on with one line in docker-compose once the dashboard is reached over HTTPS:
        environment:
          - PHOBOS_COOKIE_SECURE=1

    Decided once at startup, because Starlette's session middleware takes it at construction.
    """
    return os.environ.get("PHOBOS_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on")


COOKIE_SECURE = _cookie_secure()


def load_secret_key() -> str:
    if SECRET_KEY_PATH.exists():
        return SECRET_KEY_PATH.read_text().strip()
    key = secrets.token_hex(32)
    SECRET_KEY_PATH.write_text(key)
    return key


SECRET_KEY = load_secret_key()


def _docker_api(method: str, path: str) -> tuple:
    """Kleinster denkbarer Zugriff auf die Docker-Schnittstelle ueber den Unix-Socket.

    Existiert nur noch fuer den Uebergang, siehe _neu_erstellen_noetig(). Ist der Socket
    nicht eingehaengt - der Normalfall seit v1.18.23 -, kommt hier nie jemand an."""
    import socket as _s
    try:
        sock = _s.socket(_s.AF_UNIX, _s.SOCK_STREAM)
        sock.settimeout(5)
        sock.connect("/var/run/docker.sock")
        req = f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        sock.sendall(req.encode())
        data = b""
        while True:
            chunk = sock.recv(32768)
            if not chunk:
                break
            data += chunk
        sock.close()
        idx = data.find(b"\r\n\r\n")
        code = int(data.split(b" ", 2)[1]) if b" " in data else 0
        return code, data[idx + 4:] if idx != -1 else b""
    except Exception:
        return 0, b""


def _get_compose_dir():
    """Das Arbeitsverzeichnis des compose-Projekts auf dem WIRT, aus den eigenen Labels.

    Wird fuer den einmaligen Neuaufbau gebraucht: "docker compose up -d" laeuft zwar hier
    drin, spricht aber mit dem Docker des Wirts - und der sucht die Dateien unter seinem
    eigenen Pfad, nicht unter /repo."""
    if not os.path.exists("/var/run/docker.sock"):
        return None
    try:
        code, body = _docker_api("GET", f"/v1.43/containers/{os.environ.get('HOSTNAME', '')}/json")
        if code == 200:
            labels = (_djson.loads(body).get("Config") or {}).get("Labels") or {}
            return labels.get("com.docker.compose.project.working_dir")
    except Exception:
        pass
    return None


def _neu_erstellen_noetig() -> bool:
    """Haengt der Socket noch im Container, obwohl die compose-Datei ihn nicht mehr nennt?

    Dann stammt der laufende Container noch aus der Zeit davor. Ein Neustart aendert daran
    nichts - Docker uebernimmt geaenderte Einbindungen erst, wenn der Container NEU ERSTELLT
    wird. Ohne diesen Schritt bliebe der Socket eingehaengt, bis jemand von Hand
    "docker compose up -d" tippt; und genau das ist der Zugang, der hier wegsoll.

    Einmalig: danach ist der Socket fort, os.path.exists schlaegt fehl, und der ganze Pfad
    wird nie wieder betreten."""
    if not os.path.exists("/var/run/docker.sock"):
        return False
    try:
        with open("/repo/docker-compose.yml", encoding="utf-8") as f:
            return "docker.sock" not in f.read()
    except OSError:
        return False


def hash_pw(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_pw(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode(), hashed.encode())


# ── Discord Bot ───────────────────────────────────────────────────────────────

COGS = [
    "cogs.moderation",
    "cogs.leveling",
    "cogs.welcome",
    "cogs.automod",
    "cogs.reaction_roles",
    "cogs.logging_cog",
    "cogs.custom_commands",
    "cogs.tickets",
    "cogs.giveaways",
    "cogs.notifications",
    "cogs.freestuff",
    "cogs.auto_delete",
    "cogs.auto_thread",
    "cogs.vrc_link",
    "cogs.profile",
    "cogs.temp_voice",
    "cogs.scheduler",
    "cogs.birthday",
    "cogs.amp",
    "cogs.auto_kick",
    "cogs.role_rules",
    "cogs.polls",
    "cogs.ratings",
]


class BotManager:
    """Aggregates multiple discord.py Bot instances behind a shared API."""

    def __init__(self):
        self._bots: dict[int, commands.Bot] = {}

    def _ready_bots(self) -> list:
        return [b for b in self._bots.values() if b.is_ready()]

    def _bot_for_guild(self, guild_id: int):
        for b in self._bots.values():
            if b.get_guild(guild_id):
                return b
        return None

    @property
    def guilds(self) -> list:
        seen: set[int] = set()
        result = []
        for b in self._bots.values():
            for g in b.guilds:
                if g.id not in seen:
                    seen.add(g.id)
                    result.append(g)
        return result

    def get_guild(self, guild_id: int):
        for b in self._bots.values():
            g = b.get_guild(guild_id)
            if g:
                return g
        return None

    def get_channel(self, channel_id: int):
        for b in self._bots.values():
            c = b.get_channel(channel_id)
            if c:
                return c
        return None

    def is_ready(self) -> bool:
        return any(b.is_ready() for b in self._bots.values())

    @property
    def latency(self) -> float:
        ready = self._ready_bots()
        if not ready:
            return float("inf")
        return sum(b.latency for b in ready) / len(ready)

    @property
    def user(self):
        for b in self._ready_bots():
            return b.user
        return None

    @property
    def application_id(self):
        for b in self._ready_bots():
            return b.application_id
        return None

    @property
    def cogs(self) -> dict:
        result: dict = {}
        for b in self._bots.values():
            result.update(b.cogs)
        return result


bot = BotManager()

# Warum ein Bot gerade NICHT verbunden ist, je Token-ID: (Textschluessel, Detail).
# Ohne das stand im Dashboard bei jeder Stoerung dieselbe Zeile - "Bot offline, zuerst Token
# eintragen" -, auch wenn laengst einer eingetragen war und Discord ihn nur ablehnte. Die
# Meldung schickte damit in die falsche Richtung; der wirkliche Grund stand allein im
# Protokoll. Leer heisst: verbunden, oder noch nie versucht.
BOT_FEHLER: dict = {}


class BefehlsUebersetzer(app_commands.Translator):
    """Liefert Namen und Beschreibungen der Slash-Befehle auf Englisch.

    Gefragt wird fuer jede Sprache, die Discord kennt; beantwortet wird nur Englisch. Fuer
    alles andere kommt None zurueck - dann zeigt Discord den Standardtext, und der ist
    deutsch. Ein Franzose sieht also Deutsch, nicht Kauderwelsch.

    Massgeblich ist die Client-Sprache der PERSON, nicht `bot_lang` des Servers: die
    Befehlsliste gehoert zur Oberflaeche dessen, der sie aufklappt. Ein Deutscher auf einem
    englischen Server sieht weiter Deutsch.
    """

    async def translate(self, string, locale, context):
        if not str(getattr(locale, "value", locale)).startswith("en"):
            return None
        return befehl_en(string.message)


async def _run_single_bot(token_id: int, token: str):
    """Runs one bot instance. Auto-reconnects after unexpected disconnects (e.g. a
    discord.py gateway hiccup) as long as the token stays enabled - only an invalid
    token or an explicit disable/delete stops the retry loop for good."""
    while True:
        intents = discord.Intents.all()
        instance = commands.Bot(command_prefix="!", intents=intents)

        # Which guilds already got their copy of the global commands this process. on_ready
        # fires again after every gateway reconnect, and re-syncing every guild each time
        # would spend Discord's per-guild command budget on nothing.
        synced_guilds: set[int] = set()

        async def _sync_guild(guild: discord.Guild) -> None:
            """Publish the global commands to one guild, so they are usable immediately.

            A global sync alone is not enough in practice: Discord propagates global commands
            lazily and a newly added one stays invisible for up to an hour - which is exactly
            what a user hit here ("das klapt immernoch nicht", with /vrc-link missing from the
            command list). A guild-scoped sync takes effect at once.

            copy_global_to() MERGES into whatever guild commands the tree already holds, so
            the per-instance AMP commands are kept rather than replaced (checked against
            discord.py 2.3.2's own source, not assumed) - and cogs/amp.py copies the globals
            back in after it clears a guild, so whichever of the two runs last is fine.

            Failures are per guild on purpose: a server that invited the bot without the
            applications.commands scope answers 403 here, and that must not cost every OTHER
            server its commands.
            """
            if guild.id in synced_guilds:
                return
            try:
                instance.tree.copy_global_to(guild=guild)
                await instance.tree.sync(guild=guild)
                synced_guilds.add(guild.id)
            except discord.Forbidden:
                print(f"[Token-ID {token_id}] Keine Befehls-Rechte auf {guild.name} "
                      f"({guild.id}) - der Bot wurde ohne 'applications.commands' eingeladen.")
            except Exception as e:
                print(f"[Token-ID {token_id}] Befehls-Sync für Guild {guild.id} fehlgeschlagen: {e}")

        # Ob die globale Liste in diesem Prozess schon geleert wurde. on_ready feuert nach
        # jedem Verbindungsabbruch erneut, und zweimal dasselbe zu loeschen ist nur ein
        # Aufruf an Discord mehr.
        global_geleert = {"ok": False}

        async def _globale_leeren() -> None:
            """Loescht die GLOBALE Befehlsliste bei Discord - angemeldet wird nur je Server.

            Vorher wurde beides gemacht: global anmelden UND zusaetzlich in jeden Server
            kopieren. Solange beide Fassungen gleich aussehen, zeigt Discord nur eine. Nach
            einem Update aber ist die Server-Kopie sofort aktuell und die globale noch bis
            zu einer Stunde alt - und dann steht derselbe Befehl zweimal in der Liste, die
            alte Fassung antwortet mit "this command is outdated".
            Gemeldet am 17.11.2026 an /inspect, betrifft aber jeden geaenderten Befehl.

            Die Server-Kopien bleiben, weil sie sofort greifen; die globale Liste wird leer.
            Dazu wird der Baum kurz geleert, die leere Liste geschickt und der Baum danach
            wieder gefuellt - die Befehle muessen IM Baum bleiben, denn copy_global_to()
            kopiert genau sie in jeden Server. Das Wiederauffuellen steht in finally: wenn
            der Aufruf an Discord scheitert, darf der Bot nicht ohne Befehle dastehen.

            Folge, die man wissen muss: in Direktnachrichten gibt es die Befehle dann nicht
            mehr. Alle Befehle dieses Projekts beziehen sich ohnehin auf einen Server.
            """
            if global_geleert["ok"]:
                return
            try:
                vorhanden = await instance.tree.fetch_commands()
            except Exception as e:
                print(f"[Token-ID {token_id}] Globale Befehlsliste nicht lesbar: {e}")
                return
            global_geleert["ok"] = True
            if not vorhanden:
                return
            merken = list(instance.tree.get_commands())
            instance.tree.clear_commands(guild=None)
            try:
                await instance.tree.sync()
                print(f"[Token-ID {token_id}] {len(vorhanden)} globale Befehle entfernt - "
                      f"angemeldet wird je Server, damit nichts doppelt erscheint.")
            except Exception as e:
                print(f"[Token-ID {token_id}] Globale Befehle liessen sich nicht "
                      f"entfernen: {e}")
            finally:
                for befehl in merken:
                    try:
                        instance.tree.add_command(befehl)
                    except Exception:
                        pass

        @instance.event
        async def on_ready():
            # Vor jedem Abgleich: was Discord bekommt, wird beim Zusammenbauen uebersetzt.
            # Danach gesetzt waere es wirkungslos, bis zum naechsten Sync.
            try:
                await instance.tree.set_translator(BefehlsUebersetzer())
            except Exception as e:
                print(f"[Token-ID {token_id}] Uebersetzer fuer Befehle nicht gesetzt: {e}")
            await _globale_leeren()
            for guild in list(instance.guilds):
                await _sync_guild(guild)
                # Servernamen dauerhaft merken (siehe database.set_guild_name) - rein additiv,
                # ein Fehler hier darf den Start nie aufhalten.
                try:
                    await set_guild_name(guild.id, guild.name, guild.member_count or 0, token_id)
                except Exception:
                    pass
            BOT_FEHLER.pop(token_id, None)
            print(f"Phobos v{VERSION} online als {instance.user} [ID {token_id}]")

        @instance.event
        async def on_guild_join(guild: discord.Guild):
            """A server added after startup gets the same treatment - on_ready has long since
            run by then, so without this its members would wait out Discord's global
            propagation before any command of this bot worked for them."""
            await _sync_guild(guild)
            try:
                await set_guild_name(guild.id, guild.name, guild.member_count or 0, token_id)
            except Exception:
                pass

        bot._bots[token_id] = instance
        login_failed = False
        try:
            async with instance:
                for cog in COGS:
                    try:
                        # Die Kooperations-Anfrage haengt am Bot statt im Cog: die Cogs
                        # importieren main.py bewusst nie (sie werden VON hier geladen, ein
                        # Rueckimport waere ein Kreis), brauchen aber dieselbe Pruefung auf
                        # oeffentliche Adressen wie die Weboberflaeche. Also durchgereicht.
                        instance.coop_ask = coop_frage_partner
                        await instance.load_extension(cog)
                    except Exception as e:
                        print(f"[Token-ID {token_id}] Fehler beim Laden von {cog}: {e}")
                await instance.start(token)
        except discord.errors.LoginFailure:
            print(f"[Token-ID {token_id}] ❌ Ungültiger Token – Bot wird übersprungen.")
            BOT_FEHLER[token_id] = ("bot_err_token", "")
            login_failed = True
        except discord.errors.PrivilegedIntentsRequired:
            # Eigener Zweig, weil das als einziger Fall eine Einstellung AUSSERHALB dieser
            # Installation ist: der Token stimmt, die Anwendung im Developer Portal hat die
            # drei Haken nicht. Im allgemeinen Zweig darunter stand dafuer nur Discords
            # englischer Fliesstext im Protokoll, und im Dashboard gar nichts.
            print(f"[Token-ID {token_id}] ❌ Privilegierte Intents sind im Developer Portal "
                  f"nicht aktiviert.")
            BOT_FEHLER[token_id] = ("bot_err_intents", "")
        except Exception as e:
            print(f"[Token-ID {token_id}] ❌ Bot-Fehler: {e}")
            BOT_FEHLER[token_id] = ("bot_err_other", str(e)[:300])
        finally:
            bot._bots.pop(token_id, None)

        if login_failed:
            return

        if token_id:
            row = await db_one("SELECT enabled FROM bot_tokens WHERE id=?", (token_id,))
            if not row or not row.get("enabled", 1):
                return  # deaktiviert/gelöscht - absichtlich beendet, nicht neu verbinden

        print(f"[Token-ID {token_id}] 🔄 Verbindung verloren, versuche in 10s erneut zu verbinden…")
        await asyncio.sleep(10)


async def _stop_bot(token_id: int):
    instance = bot._bots.get(token_id)
    if instance:
        await instance.close()


async def _start_bot_by_id(token_id: int):
    row = await db_one("SELECT id, token FROM bot_tokens WHERE id=? AND enabled=1", (token_id,))
    if row:
        await _run_single_bot(row["id"], row["token"])


async def run_bot():
    print("Warte auf Discord Tokens...")
    while True:
        tokens = await db_rows("SELECT id, token FROM bot_tokens WHERE enabled=1")
        if not tokens:
            legacy = await get_config("discord_token")
            if legacy:
                tokens = [{"id": 0, "token": legacy}]
        if tokens:
            break
        await asyncio.sleep(5)
    await asyncio.gather(*[
        asyncio.create_task(_run_single_bot(t["id"], t["token"])) for t in tokens
    ])


# ── Web UI ────────────────────────────────────────────────────────────────────

_request_tz: ContextVar[ZoneInfo] = ContextVar("request_tz", default=ZoneInfo("Europe/Berlin"))


def _aware(dt_naive: datetime.datetime, tz) -> datetime.datetime:
    """Attach a timezone to a naive datetime - correctly for both zoneinfo.ZoneInfo and pytz
    (the Android fallback). Plain .replace(tzinfo=pytz_tz) gives wrong UTC offsets; pytz needs
    .localize() instead. zoneinfo.ZoneInfo has no .localize, so this only branches under pytz."""
    return tz.localize(dt_naive) if hasattr(tz, "localize") else dt_naive.replace(tzinfo=tz)


def _add_recurrence_interval(dt: datetime.datetime, recurrence: str) -> datetime.datetime:
    """Advances a (timezone-aware) datetime by one event_series recurrence step. "monthly"
    clamps the day to the target month's actual length (Jan 31 + 1 month -> Feb 28/29, not an
    invalid Mar 3 rollover) instead of using a fixed day count, since months vary in length.
    Duplicated (not imported) in cogs/scheduler.py, which is the actual caller - matches this
    project's established pattern of small self-contained helpers over cross-module imports
    between main.py and dynamically-loaded cogs (see e.g. _parse_ticket_blocks)."""
    if recurrence == "daily":
        return dt + datetime.timedelta(days=1)
    if recurrence == "weekly":
        return dt + datetime.timedelta(days=7)
    if recurrence == "monthly":
        month = dt.month + 1
        year = dt.year + (month - 1) // 12
        month = (month - 1) % 12 + 1
        day = min(dt.day, calendar.monthrange(year, month)[1])
        return dt.replace(year=year, month=month, day=day)
    return dt


def _fmt_dt(value) -> str:
    if not value:
        return ""
    try:
        s = str(value).replace(" ", "T")
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(_request_tz.get()).strftime("%d.%m.%Y %H:%M")
    except Exception:
        return str(value)[:16]


def _fmt_dt_local(value) -> str:
    """Format for <input type=datetime-local> value= (YYYY-MM-DDTHH:MM), in the request's timezone."""
    if not value:
        return ""
    try:
        s = str(value).replace(" ", "T")
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(_request_tz.get()).strftime("%Y-%m-%dT%H:%M")
    except Exception:
        return ""


class TZMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        try:
            tz_str = request.session.get("user_tz", "Europe/Berlin")
        except Exception:
            tz_str = "Europe/Berlin"
        try:
            token = _request_tz.set(ZoneInfo(tz_str))
        except Exception:
            token = _request_tz.set(ZoneInfo("Europe/Berlin"))
        response = await call_next(request)
        _request_tz.reset(token)
        return response


class NoCacheMiddleware(BaseHTTPMiddleware):
    """Stamps every response with Cache-Control: no-store so the browser never serves a stale
    page after a deploy - requested after this bit repeatedly during this session (a JS/HTML
    bug that had already been fixed in the code kept appearing to persist because the browser
    was still showing the previous version). No static file mount exists in this app (avatars
    etc. are served through their own dynamic routes, not StaticFiles), so there's nothing here
    that would actually benefit from caching in the first place.

    Belt-and-suspenders update after a real incident ("der einladungs link war aufeinmal mit dem
    profil von mir drin und er hatte kein pw" - a moderator's browser, on a completely different
    device, landed straight in the ADMIN's already-logged-in session with no login prompt at
    all): every response here carries a Set-Cookie for the session, and per RFC 7234 a
    RFC-compliant shared cache must never store a response with Set-Cookie unless the response
    is explicitly marked cacheable - `no-store` alone already covers that, but plenty of real-
    world reverse-proxy/CDN cache configs don't correctly implement that nuance and cache
    anyway if told to via their own force-cache rules. Added `private` (explicitly forbids
    shared/proxy caches, not just browsers), `no-cache` (forces revalidation even where a cache
    insists on keeping a copy), and the legacy `Pragma`/`Expires` pair some older or oddly
    configured proxies still key off instead of Cache-Control. None of this can force a
    misconfigured proxy to behave - that's a server-side infra setting only the operator can
    fix (disable caching for this specific proxy host/domain) - but it closes every header-level
    loophole this app itself could still be leaving open."""
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        # Vary: Cookie sagt einem Zwischenspeicher, dass diese Antwort an einem Cookie
        # haengt - zwei Anfragen mit verschiedenen Cookies sind also NICHT dieselbe
        # Antwort. Ohne diese Zeile darf ein Proxy eine gespeicherte Seite fuer alle
        # halten, und genau so landet die Ansicht einer Person beim naechsten Besucher.
        # Das ist nicht dasselbe wie no-store: manche Caches ignorieren no-store, lesen
        # aber Vary - deshalb beides.
        vorhanden = [t.strip() for t in (response.headers.get("Vary") or "").split(",")
                     if t.strip()]
        if not any(t.lower() == "cookie" for t in vorhanden):
            vorhanden.append("Cookie")
        response.headers["Vary"] = ", ".join(vorhanden)
        return response


class SitzungsCookieMiddleware(BaseHTTPMiddleware):
    """Haengt das Sitzungs-Cookie nur an die Antworten, bei denen sich wirklich etwas aendert.

    Starlette haengt es an JEDE Antwort, solange die Sitzung nicht leer ist - an jede Seite,
    jedes Bild, jede Hintergrundabfrage. Damit traegt jede einzelne Antwort einen vollwertigen
    Anmeldeausweis bei sich. Wer eine davon aufbewahrt und einem anderen Besucher vorsetzt,
    gibt die Anmeldung mit weiter, und der sitzt dann ohne Passwort im fremden Konto. Genau
    das ist hier zweimal passiert: "der einladungs link war aufeinmal mit dem profil von mir
    drin und er hatte kein pw", und ein zweites Mal direkt nach einer Registrierung ueber
    einen Einladungslink. Die Kopfzeilen oben (no-store, private, Vary) sagen jedem
    Zwischenspeicher, dass er das nicht tun darf - aber sagen heisst nicht verhindern.

    Deshalb hier die andere Richtung: was nicht mitgeschickt wird, kann auch nicht
    weitergegeben werden. Verglichen wird der Nutzteil des Cookies (vor dem ersten Punkt
    steht die Sitzung selbst, danach Zeitstempel und Signatur). Ist er derselbe wie der, der
    hereinkam, hat sich an der Sitzung nichts geaendert und die Zeile fliegt raus. Uebrig
    bleiben die Antworten, bei denen es wirklich um das Cookie geht: die Anmeldung, das
    Abmelden, ein Sprachwechsel. Eine normale Seite traegt gar keinen Ausweis mehr.

    Nebenwirkung, bewusst in Kauf genommen: das Cookie wird nicht mehr bei jedem Aufruf
    verlaengert, eine Sitzung endet also 14 Tage nach der Anmeldung statt 14 Tage nach dem
    letzten Klick. Das kostet im schlimmsten Fall eine Anmeldung - die Alternative waere,
    regelmaessig doch wieder einen Ausweis in eine beliebige Antwort zu legen.
    """
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        try:
            herein = (request.cookies.get("phobos_session") or "").split(".")[0]
            if not herein:
                return response
            raus = response.headers.getlist("set-cookie")
            if not raus:
                return response
            behalten, entfernt = [], False
            for satz in raus:
                if satz.startswith("phobos_session="):
                    wert = satz.split("=", 1)[1].split(";", 1)[0]
                    if wert.split(".")[0] == herein:
                        entfernt = True
                        continue
                behalten.append(satz)
            if entfernt:
                del response.headers["set-cookie"]
                for satz in behalten:
                    response.headers.append("set-cookie", satz)
        except Exception as e:
            # An dieser Pruefung darf keine Antwort scheitern: im Zweifel geht das Cookie
            # mit, so wie vorher auch.
            print(f"[sitzung] Cookie-Pruefung fehlgeschlagen: {e}")
        return response


async def _current_session_epoch() -> str:
    """A global, admin-bumpable counter (config table) that every session carries a snapshot
    of at login time - SessionValidityMiddleware compares the two on each request, so bumping
    this instantly logs out every session everywhere (see /admin/logout-all), without needing
    to touch secret.key or restart the process. Requested after a live incident where a
    moderator's browser, on a different device, ended up inside the admin's already-logged-in
    session (most likely a caching reverse proxy replaying a cached Set-Cookie response) -
    rotating secret.key + restarting was the only way to kill every session at the time; this
    gives the admin an instant, in-dashboard equivalent for that specific emergency."""
    return await get_config("session_epoch") or "0"


# The public address the dashboard is actually being reached at, learned from logged-in
# requests. The invite link in the user administration builds itself from
# window.location.origin - whatever address the admin has open - and that is what people
# expect here too. The bot cannot do the same directly: it builds its links inside Discord,
# where there is no browser to ask. So the web half remembers the address and the bot reads
# it back. An explicitly configured base_url always wins over this.
#
# Only recorded from requests that carry a valid dashboard session: Host and X-Forwarded-Host
# are client-supplied, and a stranger hitting the public member page must not be able to
# decide what address everybody else's links point at.
_detected_base: str = ""


def _request_origin(request: Request) -> str:
    """scheme://host of THIS request, as the browser sees it - "" if it cannot be told.

    X-Forwarded-Proto/Host come first because this normally runs behind a reverse proxy, where
    the connection the app itself sees is plain http on an internal name. Only the first value
    of a comma-separated chain is used; the rest were added by whatever sat further out.
    """
    headers = request.headers
    proto = (headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower() \
        or (request.url.scheme or "").lower()
    host = (headers.get("x-forwarded-host") or headers.get("host") or "").split(",")[0].strip()
    if proto not in ("http", "https") or not host or "/" in host or " " in host:
        return ""
    return f"{proto}://{host}"


async def _remember_base_url(request: Request) -> None:
    """Store the dashboard's address, but only when it actually changed."""
    global _detected_base
    origin = _request_origin(request)
    if not origin or origin == _detected_base:
        return
    _detected_base = origin
    try:
        await set_config("detected_base_url", origin)
    except Exception as e:
        print(f"[base_url] konnte die erkannte Adresse nicht speichern: {e}")


async def link_base_url() -> str:
    """The address member-facing links are built on, without a trailing slash.

    A configured base_url wins; otherwise the address the dashboard was last opened at. Empty
    only before anybody has ever logged in on a fresh install.
    """
    base = (await get_config("base_url") or "").strip()
    if not base:
        base = (await get_config("detected_base_url") or "").strip()
    return base.rstrip("/")


async def _session_alive(sid: str) -> bool:
    """Ob dieses Sitzungs-Handle noch gilt - und stellt eine alte Zeile dabei still um.

    Gespeichert wird nur noch der Hash. Wer die Datenbankdatei erbeutet - ein Backup, ein
    Abzug - kann daraus kein gueltiges Handle mehr ablesen. Das zaehlt, weil der
    Sitzungsschluessel in derselben Ordnerstruktur liegt: mit beidem zusammen liesse sich
    sonst ein Cookie faelschen UND ein passendes Handle nachschlagen.

    Der Rueckfall auf den rohen Wert ist ausdruecklich KEINE dauerhafte Schwaeche, sondern die
    Umstellung: wer beim Update angemeldet war, hat eine Zeile im alten Format. Die wird beim
    naechsten Seitenaufruf auf den Hash umgeschrieben, statt die Sitzung wegzuwerfen - es soll
    niemand nach einem Update ploetzlich vor dem Login stehen. Nach einmal Durchlaufen gibt es
    keine alten Zeilen mehr.
    """
    digest = _token_hash(sid)
    if await db_one("SELECT sid FROM user_sessions WHERE sid=?", (digest,)):
        return True
    if _looks_hashed(sid):
        # Sieht der eingereichte Wert selbst wie ein gespeicherter Hash aus, ist er kein
        # Altbestand, sondern jemand, der ihn irgendwo abgelesen hat. Kein Rueckfall.
        return False
    alt = await db_one("SELECT sid FROM user_sessions WHERE sid=?", (sid,))
    if not alt:
        return False
    try:
        await db_exec("UPDATE user_sessions SET sid=? WHERE sid=?", (digest, sid))
    except Exception as e:
        # Schlaegt das Umschreiben fehl, bleibt die Zeile im alten Format stehen und wird beim
        # naechsten Aufruf erneut versucht. Die Sitzung darf daran nicht scheitern.
        print(f"[session] Umstellung eines alten Sitzungs-Handles fehlgeschlagen: {e}")
    return True


def _geraet_hash(request: Request) -> str:
    """Erkennungsmerkmal des Browsers, dem ein Sitzungs-Handle ausgestellt wurde.

    Nur die Browserkennung, nichts weiter. Accept-Language waere mehr Unterscheidungskraft,
    schicken manche Browser aber bei Hintergrundabfragen anders als bei einer Seite - und ein
    Merkmal, das sich im Normalbetrieb aendert, wirft Leute aus ihrer eigenen Sitzung. Das
    waere der teurere Fehler.
    """
    import hashlib
    return hashlib.sha256(
        ("ua:" + (request.headers.get("user-agent") or "")).encode()).hexdigest()


def _ort_zeit_jung(wert: str, sekunden: int = 900) -> bool:
    """Ob dieser Zeitstempel so frisch ist, dass beide Seiten gleichzeitig unterwegs sind."""
    try:
        alter = datetime.datetime.utcnow() - datetime.datetime.fromisoformat(wert)
        return 0 <= alter.total_seconds() <= sekunden
    except Exception:
        return False


async def _sitzung_kappen(digest: str, uid, grund: str) -> None:
    """Legt ein Sitzungs-Handle still - fuer beide Seiten - und sagt dem Konto, warum.

    Die Zeile wird geloescht, nicht nur die eine Anfrage abgewiesen. Ist ein Ausweis einmal
    bei zwei Browsern angekommen, ist nicht zu entscheiden, welcher der richtige ist; dann
    muessen beide neu anmelden. Die Besitzerin merkt das sofort - und das ist beabsichtigt:
    eine Sitzung, die zwei Leute benutzen, soll nicht leise weiterlaufen.
    """
    try:
        await db_exec("DELETE FROM user_sessions WHERE sid=?", (digest,))
    except Exception as e:
        print(f"[sitzung] Stilllegen fehlgeschlagen: {e}")
    print(f"[sitzung] Handle von Benutzer {uid} stillgelegt - {grund}")
    try:
        user = await db_one("SELECT * FROM users WHERE id=?", (uid,))
        if user:
            await _warn_mail(user, f"geteilt:{uid}",
                             f"{_app_name}: Deine Anmeldung wurde beendet", [
                f"Hallo {user.get('display_name') or user['username']},",
                "",
                "deine Anmeldung ist gerade von zwei verschiedenen Stellen benutzt worden "
                f"({grund}). Das kann nicht beides du sein, also wurde sie beendet — du "
                "musst dich einmal neu anmelden.",
                "",
                "Passiert das wiederholt, liegt es fast immer an einem Zwischenspeicher "
                "(Proxy, CDN) vor dem Dashboard, der fertige Seiten weitergibt. Der muss "
                "für diese Adresse abgeschaltet werden.",
            ])
    except Exception as e:
        print(f"[sitzung] Meldung ueber ein stillgelegtes Handle fehlgeschlagen: {e}")


async def _sitzung_geraet_ok(request: Request, sid: str, uid) -> bool:
    """Darf dieses Sitzungs-Handle von DIESEM Browser an DIESEM Anschluss benutzt werden?

    Zweite Lage hinter SitzungsCookieMiddleware. Dort geht das Cookie nicht mehr mit jeder
    Antwort mit - ganz weg ist es aber nicht: die Antwort auf die Anmeldung selbst traegt es,
    und die kann genauso in einem Zwischenspeicher landen. Ein Ausweis, der trotzdem bei
    einem Fremden ankommt, soll dort nichts wert sein.

    Zwei Merkmale, verschieden streng:

    - **Browser** (hart): ein anderer Browser als der, dem das Handle ausgestellt wurde, ist
      ein anderes Geraet. Eigene Sitzungen wechseln ihre Browserkennung nicht; nur ein
      Browser-Update tut das, und das kostet eine Neuanmeldung.
    - **Anschluss** (nur im Wechsel): ein Wechsel allein beweist nichts - Privatanschluesse
      bekommen nachts eine neue Adresse, Handys wechseln zwischen WLAN und Funk. Verglichen
      wird deshalb das Netz (/24 bzw. /64) und gekappt wird erst, wenn zwei Netze einander
      innerhalb einer Viertelstunde abloesen: hin und zurueck heisst zwei Leute gleichzeitig,
      eine Zwangstrennung geht nie zurueck.

    Alte Sitzungen tragen noch kein Merkmal. Die bekommen eines, statt dass sie wegfliegen -
    nach einem Update soll niemand vor dem Login stehen.
    """
    digest = _token_hash(sid)
    zeile = await db_one(
        "SELECT geraet, ort, ort_vor, ort_zeit FROM user_sessions WHERE sid=?", (digest,))
    if not zeile:
        # Entweder gibt es die Zeile nicht (darueber hat _session_alive schon entschieden)
        # oder die Spalten fehlen noch. Beides ist kein Grund, jemanden auszusperren.
        return True
    geraet = _geraet_hash(request)
    ort = _ort_hash(_login_client(request))
    jetzt = datetime.datetime.utcnow().isoformat()
    bekannt = zeile.get("geraet") or ""
    if not bekannt:
        try:
            await db_exec("UPDATE user_sessions SET geraet=?, ort=?, ort_zeit=? WHERE sid=?",
                          (geraet, ort, jetzt, digest))
        except Exception as e:
            print(f"[sitzung] Merkmal einer Altsitzung nicht nachgetragen: {e}")
        return True
    if bekannt != geraet:
        await _sitzung_kappen(digest, uid, "ein anderer Browser")
        return False
    ort_alt = zeile.get("ort") or ""
    if ort_alt and ort != ort_alt:
        if (zeile.get("ort_vor") or "") == ort and _ort_zeit_jung(zeile.get("ort_zeit") or ""):
            await _sitzung_kappen(digest, uid, "zwei Anschluesse im Wechsel")
            return False
        try:
            await db_exec(
                "UPDATE user_sessions SET ort_vor=?, ort=?, ort_zeit=? WHERE sid=?",
                (ort_alt, ort, jetzt, digest))
        except Exception as e:
            print(f"[sitzung] Anschlusswechsel nicht vermerkt: {e}")
    return True


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Die Kopfzeilen, die jede Antwort tragen sollte.

    Absichtlich KEINE vollstaendige Content-Security-Policy: das Dashboard lebt von inline
    geschriebenem JavaScript und inline Styles, und eine Richtlinie ohne 'unsafe-inline' wuerde
    jede Seite auf einen Schlag funktionsunfaehig machen. Was hier steht, ist der Teil, der
    sofort wirkt und nichts kaputt macht - frame-ancestors deckt dasselbe ab wie
    X-Frame-Options und wird von neueren Browsern bevorzugt gelesen.

    HSTS nur bei gesicherten Cookies, also wenn die Installation ueber HTTPS laeuft: ueber
    einfaches HTTP ignorieren Browser die Zeile ohnehin, und sie versehentlich zu setzen waere
    die eine Kopfzeile, die man nicht mehr zurueknehmen kann.
    """
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        headers = response.headers
        # SAMEORIGIN, nicht DENY: das blockiert das Einbetten durch eine fremde Seite - also
        # den Clickjacking-Weg - laesst aber eine eigene Startseite auf demselben Host in
        # Ruhe. DENY haette so einen Aufbau ohne Vorwarnung kaputtgemacht, und eine
        # Sicherheitsverbesserung darf keinen laufenden Server zerlegen. Die
        # Mitglieder-Seiten setzen fuer sich weiterhin DENY; setdefault laesst das stehen.
        headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        headers.setdefault("Content-Security-Policy", "frame-ancestors 'self'")
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if COOKIE_SECURE:
            headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response


class SessionValidityMiddleware(BaseHTTPMiddleware):
    """Re-checks role/active status from the DB on every request — otherwise a
    deactivated or demoted user keeps full access for the rest of their
    (up to 14 day) session cookie lifetime. Also enforces the global session_epoch (see
    _current_session_epoch) so an admin's "log everyone out" action takes effect immediately,
    on the very next request of every session - including the admin's own, once their own
    next request comes in (the request that triggers the bump itself has already passed this
    check earlier in the same dispatch chain, so it isn't cut off mid-action)."""
    async def dispatch(self, request: Request, call_next):
        try:
            uid = request.session.get("user_id")
        except Exception:
            uid = None
        if uid:
            row = await db_one("SELECT role, active FROM users WHERE id=?", (uid,))
            if not row or not row.get("active", 1):
                request.session.clear()
            elif request.session.get("session_epoch") != await _current_session_epoch():
                request.session.clear()
            elif row["role"] != request.session.get("role"):
                request.session["role"] = row["role"]
            if request.session.get("user_id"):
                # The handle issued at login has to still exist, or this cookie belongs to a
                # session somebody signed out of. Sessions from before this existed carry no
                # sid at all - those are accepted once and then quietly given one, so an
                # update does not throw everybody out; from their next login on they are
                # revocable like any other.
                sid = request.session.get("sid")
                if sid:
                    if not await _session_alive(sid):
                        request.session.clear()
                    elif not await _sitzung_geraet_ok(request, sid, uid):
                        request.session.clear()
                else:
                    try:
                        sid = secrets.token_urlsafe(24)
                        now = datetime.datetime.utcnow().isoformat()
                        await db_exec(
                            "INSERT INTO user_sessions (sid, user_id, created_at, last_seen) "
                            "VALUES (?,?,?,?)", (_token_hash(sid), uid, now, now))
                        # Das Merkmal gleich hier, nicht erst beim naechsten Aufruf: sonst
                        # traegt es der ein, der als Naechster vorbeikommt - und das muss
                        # nicht der sein, dem die Sitzung gehoert.
                        await db_exec(
                            "UPDATE user_sessions SET geraet=?, ort=?, ort_zeit=? WHERE sid=?",
                            (_geraet_hash(request), _ort_hash(_login_client(request)), now,
                             _token_hash(sid)))
                        request.session["sid"] = sid
                    except Exception as e:
                        print(f"[session] Nachrüsten einer Altsitzung fehlgeschlagen: {e}")
            if request.session.get("user_id"):
                # Re-read rather than reusing `uid`: the branches above clear the session for a
                # deactivated user or a stale epoch, and those requests must not count as a
                # logged-in sighting of this address.
                await _remember_base_url(request)
        return await call_next(request)


web = FastAPI()


# Wieviel Platz ein Update mindestens braucht. Ein git fetch legt die neuen Objekte erst
# einmal zusaetzlich ab, bevor es aufraeumt - mit zu wenig Platz bricht es mittendrin ab
# und laesst halb geschriebene Objekte liegen.
MIN_PLATZ_UPDATE = 200 * 1024 * 1024


def _platz_frei(pfad: str = "/repo") -> tuple:
    """(frei, gesamt) in Bytes - oder (None, None), wenn es sich nicht ermitteln laesst.

    Faellt auf das Datenverzeichnis zurueck: unter Android gibt es kein /repo.
    """
    for kandidat in (pfad, str(DATA_DIR), "/"):
        try:
            nutzung = shutil.disk_usage(kandidat)
            return nutzung.free, nutzung.total
        except Exception:
            continue
    return None, None


def _groesse(zahl) -> str:
    """Bytes als Zahl, die man vorlesen kann."""
    if zahl is None:
        return "?"
    for einheit in ("B", "KB", "MB", "GB", "TB"):
        if zahl < 1024 or einheit == "TB":
            return f"{zahl:.0f} {einheit}" if einheit == "B" else f"{zahl:.1f} {einheit}"
        zahl /= 1024.0


def _ist_platzmangel(fehler) -> bool:
    """Steckt hinter diesem Fehler eine volle Platte?

    Drei Wege, auf denen das ankommt: der Betriebssystemfehler ENOSPC, SQLites eigener
    Satz ("database or disk is full"), und der Text, den git auf stderr schreibt. Ohne
    diese Erkennung steht am Ende ueberall nur "Internal Server Error" oder "exit 128" -
    und niemand kommt darauf, dass schlicht die Platte voll ist.
    """
    import errno as _errno
    if isinstance(fehler, OSError) and fehler.errno == _errno.ENOSPC:
        return True
    text = str(fehler).lower()
    return ("no space left" in text
            or "disk is full" in text
            or "database or disk is full" in text
            or "disk full" in text)


# Was auf dem Bildschirm steht, wenn der Platz ausgegangen ist. Keine Vertroestung: der
# Satz nennt die Ursache und das, was dagegen hilft - alles andere waere eine Anzeige,
# die ein Problem beschreibt und nichts aendert.
_PLATZ_VOLL_HTML = """<!DOCTYPE html>
<html lang="de"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Kein Speicherplatz</title>
<style>
  body {{ background:#0f1117; color:#e2e8f0; font-family:system-ui,sans-serif;
         display:flex; align-items:center; justify-content:center;
         min-height:100vh; margin:0; padding:1.5rem; }}
  .k {{ max-width:34rem; background:#161925; border:1px solid #2a2f45;
       border-radius:0.75rem; padding:1.5rem 1.75rem; }}
  h1 {{ font-size:1.15rem; margin:0 0 0.75rem; }}
  p {{ line-height:1.6; margin:0 0 0.75rem; color:#cbd5e1; font-size:0.95rem; }}
  code {{ background:#0f1117; padding:0.15rem 0.4rem; border-radius:0.3rem;
         font-size:0.85rem; }}
  .z {{ color:#94a3b8; font-size:0.85rem; margin-top:1rem; }}
</style></head><body><div class="k">
<h1>💾 Der Speicherplatz reicht nicht</h1>
<p>Die Festplatte des Servers ist voll. Der Bot konnte nicht speichern — deshalb
diese Seite statt der eigentlichen.</p>
<p>Frei: <strong>{frei}</strong> von {gesamt}</p>
<p>Platz schaffen, dann geht es ohne weiteres Zutun weiter. Meist sind es die
Container-Protokolle:</p>
<p><code>docker system df</code> &nbsp; <code>journalctl --vacuum-size=200M</code></p>
<p class="z">Solange kein Platz da ist, kann auch die Datenbank nichts schreiben.</p>
</div></body></html>"""


@web.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    # A per-request exception here doesn't crash the whole process, so PhobosService's
    # crash.log mechanism (Android's only way to see errors without adb/logcat) never sees it -
    # write the same kind of traceback file for these too, so a plain "Internal Server Error" in
    # the browser is diagnosable the same way a full process crash already is.
    try:
        _pfad = DATA_DIR / "web_errors.log"
        # Deckel, bevor geschrieben wird. Diese Datei wuchs bisher unbegrenzt - und
        # ausgerechnet dann am schnellsten, wenn es ohnehin eng wird: geht etwas
        # grundsaetzlich schief (volle Platte, kaputte Datenbank), erzeugt jeder einzelne
        # Seitenaufruf einen Fehler und jeder Fehler eine vollstaendige Rueckverfolgung.
        # Sie schaukelt sich also genau in der Lage auf, in der sie helfen soll.
        #
        # Umbenennen statt loeschen: die letzte volle Runde bleibt als .1 erhalten, damit
        # der erste Fehler - der interessanteste - nicht von den tausend Folgefehlern
        # verdraengt wird.
        try:
            if _pfad.exists() and _pfad.stat().st_size > 5 * 1024 * 1024:
                _pfad.replace(_pfad.with_suffix(".log.1"))
        except Exception:
            pass
        with open(_pfad, "a", encoding="utf-8") as f:
            f.write(f"\n=== {datetime.datetime.now()}  {request.method} {request.url.path} ===\n")
            f.write(traceback.format_exc())
    except Exception:
        pass
    # Eine volle Platte sieht an jeder Stelle anders aus - beim Speichern von
    # Zugangsdaten, beim Schreiben einer Sitzung, beim Anlegen einer Datei - und kommt
    # bisher ueberall als nacktes "Internal Server Error" an. Der haeufigste Grund fuer
    # einen 500 auf einer selbst gehosteten Installation, und der am leichtesten zu
    # behebende, sobald er dasteht.
    if _ist_platzmangel(exc):
        frei, gesamt = _platz_frei()
        return HTMLResponse(
            _PLATZ_VOLL_HTML.format(frei=_groesse(frei), gesamt=_groesse(gesamt)),
            status_code=507)      # 507 Insufficient Storage
    return Response("Internal Server Error", status_code=500)


# TZMiddleware/SessionValidityMiddleware added first → inner (run after SessionMiddleware populates session)
web.add_middleware(TZMiddleware)
web.add_middleware(SessionValidityMiddleware)
web.add_middleware(SessionMiddleware, secret_key=SECRET_KEY, session_cookie="phobos_session",
                   max_age=SESSION_MAX_AGE, https_only=COOKIE_SECURE, same_site="lax")
# Muss AUSSERHALB von SessionMiddleware liegen, also hier danach stehen: nur von aussen ist
# das Set-Cookie zu sehen, das die Sitzung gerade angehaengt hat.
web.add_middleware(SitzungsCookieMiddleware)
web.add_middleware(SecurityHeadersMiddleware)
web.add_middleware(NoCacheMiddleware)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
def _ping_roles(guild) -> set:
    """Die Rollen-IDs, die auf diesem Server als Ping-Ziel taugen. @everyone bleibt aussen
    vor - die pingt ohnehin jeden, und genau davor sollen die Schalter schuetzen."""
    return {str(r.id) for r in guild.roles if not r.is_default()} if guild else set()


def _js_attr(value) -> str:
    """JSON-encode value for embedding as a JS string literal inside a double-quoted HTML
    attribute (e.g. onclick="fn({{ value | js }})"). Safe regardless of Jinja autoescape,
    since the result is HTML-attribute-escaped here and marked safe."""
    encoded = _djson.dumps("" if value is None else str(value))
    escaped = encoded.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
    return markupsafe.Markup(escaped)


def _js_raw(value) -> str:
    """JSON-encode value for embedding as a JS string literal inside a <script> element's
    text content (e.g. const X = {{ value | jsraw }};). Do NOT use inside HTML attributes -
    entities are not decoded in <script> content, so no HTML-escaping is applied here."""
    encoded = _djson.dumps("" if value is None else str(value))
    return markupsafe.Markup(encoded.replace("</", "<\\/"))


templates.env.filters["dt"] = _fmt_dt
templates.env.filters["dtlocal"] = _fmt_dt_local
templates.env.filters["js"] = _js_attr
templates.env.filters["jsraw"] = _js_raw

def _log_bar_class(icon: str) -> str:
    _map = {
        "📥": "bar-green", "✅": "bar-green", "🔊": "bar-green", "📁": "bar-green",
        "🎉": "bar-green", "🏆": "bar-green",
        "📤": "bar-red",   "🔨": "bar-red",   "🔇": "bar-red",   "🗑️": "bar-red",
        "🛡️": "bar-red",
        "✏️": "bar-yellow", "🔀": "bar-amber",
        "⏱️": "bar-amber",  "⚠️": "bar-amber",
        "🏷️": "bar-blue",   "🗳️": "bar-blue",  "🎫": "bar-blue", "📨": "bar-blue",
        "💎": "bar-pink",   "🎂": "bar-pink",
    }
    for k, v in _map.items():
        if icon and k in icon:
            return v
    return "bar-gray"

templates.env.filters["log_bar_class"] = _log_bar_class

_app_name: str = "Phobos Bot"

def _set_app_name(name: str):
    global _app_name
    _app_name = name or "Phobos Bot"
    templates.env.globals["app_name"] = _app_name

_set_app_name("Phobos Bot")

# Die Meldungen nach dem Speichern kommen aus den Umleitungen und sind dort deutsch - keine
# der 448 Stellen kennt die Sprache der Sitzung. Uebersetzt wird deshalb hier, beim
# Anzeigen: die Vorlagen rufen meldung(success, lang) auf.
templates.env.globals["meldung"] = _meldung
templates.env.globals["phobos_version"] = VERSION


ACTION_COLORS = {
    "ban": "#ef4444", "kick": "#f97316", "timeout": "#eab308",
    "warn": "#3b82f6", "unban": "#22c55e", "clear": "#8b5cf6",
    "automod:warn": "#94a3b8", "automod:timeout": "#94a3b8",
    "automod:kick": "#94a3b8", "automod:ban": "#94a3b8",
}


def session(request: Request) -> dict:
    lang = request.session.get("lang", "de")
    uid = request.session.get("user_id")
    return {
        "username": request.session.get("username"),
        "display_name": request.session.get("display_name") or request.session.get("username"),
        "role": request.session.get("role"),
        "user_id": uid,
        "version": VERSION,
        "lang": lang,
        "user_tz": request.session.get("user_tz", "Europe/Berlin"),
        "tr": get_tr(lang),
        "has_avatar": bool(uid and (AVATARS_DIR / f"{uid}.jpg").exists()),
        "sidebar_collapsed": request.session.get("sidebar_collapsed", False),
        "nav_settings_open": request.session.get("nav_settings_open", False),
    }


async def _sitzungen_beenden(user_id, ausser_sid: str = "") -> int:
    """Wirft alle angemeldeten Sitzungen dieses Kontos raus. Gibt zurueck, wie viele.

    Gehoert an jede Stelle, die ein Passwort setzt. Ein Passwortwechsel ist fast immer eine
    Reaktion: jemand fuerchtet, dass ein anderer mitliest. Genau dann muss die Sitzung dieses
    anderen enden - sonst aendert der Wechsel nur, womit man sich neu anmeldet, und der
    Eindringling bleibt sitzen, bis seine Sitzung von selbst verfaellt.

    `ausser_sid` laesst genau eine Sitzung stehen: wer sein eigenes Passwort im Profil aendert,
    soll nicht im selben Moment vor dem Login stehen. Beim Zuruecksetzen per Link und beim
    Setzen durch eine Administratorin bleibt nichts stehen.
    """
    try:
        if ausser_sid:
            behalten = _token_pair(ausser_sid)
            rows = await db_rows(
                "SELECT sid FROM user_sessions WHERE user_id=? AND sid NOT IN (?,?)",
                (user_id, *behalten))
            await db_exec(
                "DELETE FROM user_sessions WHERE user_id=? AND sid NOT IN (?,?)",
                (user_id, *behalten))
        else:
            rows = await db_rows("SELECT sid FROM user_sessions WHERE user_id=?", (user_id,))
            await db_exec("DELETE FROM user_sessions WHERE user_id=?", (user_id,))
        return len(rows)
    except Exception as e:
        print(f"[session] konnte die Sitzungen von {user_id} nicht beenden: {e}")
        return 0


def auth_redirect(request: Request) -> Optional[RedirectResponse]:
    if not request.session.get("user_id"):
        return RedirectResponse("/login", status_code=302)
    return None


def admin_redirect(request: Request) -> Optional[RedirectResponse]:
    r = auth_redirect(request)
    if r:
        return r
    if request.session.get("role") != "admin":
        return RedirectResponse("/", status_code=302)
    return None


def _bot_fehler_anzeige() -> dict:
    """Ein Grund, aus dem gerade kein Bot verbunden ist - fuer die Leiste im Dashboard.

    Mehrere Tokens koennen gleichzeitig scheitern; die Leiste hat Platz fuer eine Zeile,
    also wird einer gezeigt. Leer heisst "kein Grund bekannt" - dann bleibt es bei der
    allgemeinen Zeile, statt einen zu erfinden.
    """
    for tid, eintrag in BOT_FEHLER.items():
        schluessel, detail = eintrag
        return {"key": schluessel, "detail": detail, "token_id": tid}
    return {}


async def _token_configured() -> bool:
    if await db_rows("SELECT id FROM bot_tokens WHERE enabled=1 LIMIT 1"):
        return True
    return bool(await get_config("discord_token"))


async def _token_guild_ids(user_id: int) -> set[str]:
    """Guild IDs reachable via bot tokens assigned to this user."""
    token_rows = await db_rows(
        "SELECT t.id FROM bot_tokens t "
        "JOIN bot_token_users tu ON tu.token_id=t.id "
        "WHERE tu.user_id=? AND t.enabled=1",
        (user_id,),
    )
    ids: set[str] = set()
    for tr in token_rows:
        token_bot = bot._bots.get(tr["id"])
        if token_bot:
            for g in token_bot.guilds:
                ids.add(str(g.id))
    return ids


async def _guild_list(request: Request) -> list:
    all_guilds = [
        {"id": str(g.id), "name": g.name, "members": g.member_count,
         "icon": str(g.icon.url) if g.icon else None}
        for g in bot.guilds
    ]
    if request.session.get("role") == "admin":
        return all_guilds
    user_id = request.session.get("user_id")
    # Master-Moderatoren duerfen auf jeden Server (siehe _guild_access) - ohne diese Zeile
    # stuenden sie vor einer leeren Liste und kaemen nur ueber eingetippte Adressen hinein.
    if await _ist_master_moderator(user_id):
        return all_guilds
    perms = await db_rows(
        "SELECT guild_id FROM user_guild_permissions WHERE user_id=?", (user_id,)
    )
    allowed = {p["guild_id"] for p in perms}
    allowed |= await _token_guild_ids(user_id)
    return [g for g in all_guilds if g["id"] in allowed]


async def _ist_master_moderator(uid) -> bool:
    """Moderator, der ohne Einzelfreigabe auf jeden Server darf."""
    if not uid:
        return False
    row = await db_one("SELECT role, alle_server FROM users WHERE id=?", (uid,))
    return bool(row and row["role"] == "moderator" and row["alle_server"])


async def _guild_access(request: Request, guild_id) -> bool:
    if request.session.get("role") == "admin":
        return True
    uid = request.session.get("user_id")
    # Master-Moderator: dieselben Rechte wie ein freigegebener Moderator, nur eben auf
    # jedem Server - gedacht fuer jemanden, der ueberall mithilft, ohne dass jede neue
    # Gilde erst einzeln freigeschaltet werden muss.
    if await _ist_master_moderator(uid):
        return True
    row = await db_one(
        "SELECT 1 FROM user_guild_permissions WHERE user_id=? AND guild_id=?",
        (uid, str(guild_id)),
    )
    if row:
        return True
    return str(guild_id) in await _token_guild_ids(uid)


async def _ist_server_admin(request: Request, guild_id) -> bool:
    """Darf dieser Betrachter DIESEN Server verwalten wie eine Administratorin?

    Wahr fuer die globalen Admins und fuer Moderatoren, deren Freigabe fuer genau diesen
    Server das Haekchen traegt. Das Recht reicht nie weiter als bis zum Serverrand: die
    Benutzerverwaltung, die Einstellungen, das Bot-Token und die Updates bleiben dem
    globalen Admin vorbehalten, und auch die Reiterliste (allowed_tabs) gilt weiter.
    """
    if request.session.get("role") == "admin":
        return True
    row = await db_one(
        "SELECT is_admin FROM user_guild_permissions WHERE user_id=? AND guild_id=?",
        (request.session.get("user_id"), str(guild_id)),
    )
    return bool(row and row["is_admin"])


# ── Auth ──────────────────────────────────────────────────────────────────────

@web.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, error: str = "", success: str = ""):
    if request.session.get("user_id"):
        return RedirectResponse("/", status_code=302)
    return templates.TemplateResponse("login.html", {
        "request": request, "error": error, "success": success, "version": VERSION,
    })


async def _ziel_nach_anmeldung(user: dict) -> str:
    """Wohin nach einer erfolgreichen Anmeldung.

    Normalerweise auf die Startseite. Solange die Erst-Einrichtung laeuft (siehe
    _setup_phase) stattdessen direkt dorthin - sonst landet dort niemand, weil man nicht
    weiss, dass es die Seite gibt. Nach der Einrichtung nie wieder: niemand soll beim
    Anmelden aus seiner Arbeit gerissen werden.
    """
    if (user or {}).get("role") != "admin":
        return "/"
    try:
        if await _setup_phase():
            return "/setup"
    except Exception as e:
        print(f"[setup] Ziel nach der Anmeldung nicht bestimmbar: {e}")
    return "/"


async def _complete_login(request: Request, user: dict) -> None:
    request.session["user_id"] = user["id"]
    request.session["username"] = user["username"]
    request.session["display_name"] = user.get("display_name") or ""
    request.session["role"] = user["role"]
    request.session["lang"] = user.get("language") or "de"
    user_tz = user.get("timezone") or await get_config("timezone") or "Europe/Berlin"
    request.session["user_tz"] = user_tz
    request.session["sidebar_collapsed"] = bool(user.get("sidebar_collapsed"))
    request.session["nav_settings_open"] = bool(user.get("nav_settings_open"))
    request.session["session_epoch"] = await _current_session_epoch()
    # A handle for THIS login, checked against user_sessions on every request. It is what
    # makes signing out mean something: the cookie alone cannot be taken back once it exists,
    # the row can. See the migration in database.py for the full reasoning.
    sid = secrets.token_urlsafe(24)
    now = datetime.datetime.utcnow().isoformat()
    request.session["sid"] = sid
    await db_exec("INSERT INTO user_sessions (sid, user_id, created_at, last_seen) "
                  "VALUES (?,?,?,?)", (_token_hash(sid), user["id"], now, now))
    # Browser und Anschluss gleich mit festhalten, siehe _sitzung_geraet_ok. Getrennt und in
    # einem eigenen try: an einer fehlenden Spalte - eine Installation, deren Migration noch
    # nicht durch ist - darf keine Anmeldung scheitern.
    try:
        await db_exec("UPDATE user_sessions SET geraet=?, ort=?, ort_zeit=? WHERE sid=?",
                      (_geraet_hash(request), _ort_hash(_login_client(request)), now,
                       _token_hash(sid)))
    except Exception as e:
        print(f"[sitzung] Merkmal der neuen Sitzung nicht gespeichert: {e}")

    # Hier laeuft JEDE erfolgreiche Anmeldung durch, auch die mit zweitem Faktor - deshalb
    # sitzt die Meldung ueber eine unbekannte Adresse an dieser Stelle und nicht in
    # login_submit, wo der 2FA-Weg sie umgehen wuerde.
    # Vollstaendig abgesichert: an einer Meldung darf keine Anmeldung scheitern. Ohne das
    # haette schon eine fehlende Tabelle (Migration noch nicht gelaufen) oder eine kurz
    # gesperrte Datenbankdatei jeden ausgesperrt, der sich anmelden will.
    try:
        ip = _login_client(request)
        if not await _ort_bekannt(user["id"], ip):
            # Welche Webseite gemeint ist: die Dashboard-Adresse. Sie unterscheidet mehrere
            # Installationen, wo der App-Name (im Betreff) gleich sein kann. Fehlt sie (nie
            # geöffnet / nicht konfiguriert), tritt der App-Name an ihre Stelle.
            webseite = (await link_base_url()) or _app_name
            await _warn_mail(user, f"neu:{user['id']}",
                             f"{_app_name}: Anmeldung von einer neuen Adresse", [
                f"Hallo {user.get('display_name') or user['username']},",
                "",
                "gerade hat sich jemand bei deinem Konto angemeldet — von einer Adresse, "
                "von der aus das noch nie passiert ist:",
                "",
                f"    Webseite: {webseite}",
                f"    Konto:    {user['username']}",
                f"    Adresse:  {ip}",
                f"    Zeit:     {_fmt_dt(now)}",
                "",
                "Warst du das, ist alles in Ordnung — diese Meldung kommt pro Adresse nur "
                "einmal. Warst du es nicht, ändere sofort dein Passwort und schalte die "
                "Zwei-Faktor-Anmeldung ein.",
            ])
    except Exception as e:
        print(f"[warn-mail] Ortspruefung fehlgeschlagen: {e}")
    # Sessions older than the cookie can possibly live are dead weight; clearing them here
    # costs one statement per login instead of a background task.
    try:
        cutoff = (datetime.datetime.utcnow()
                  - datetime.timedelta(seconds=SESSION_MAX_AGE)).isoformat()
        await db_exec("DELETE FROM user_sessions WHERE created_at < ?", (cutoff,))
    except Exception as e:
        print(f"[session] Aufräumen alter Sitzungen fehlgeschlagen: {e}")


def _totp_lock_remaining_minutes(user: dict) -> int:
    """Minutes left on an active TOTP lockout, or 0 if not locked."""
    locked_until = user.get("totp_locked_until")
    if not locked_until:
        return 0
    try:
        lock_dt = datetime.datetime.fromisoformat(locked_until)
    except ValueError:
        return 0
    remaining_seconds = (lock_dt - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
    if remaining_seconds <= 0:
        return 0
    return math.ceil(remaining_seconds / 60)


# ── Bremse für Anmeldeversuche ───────────────────────────────────────────────
# Until now a password could be guessed as often as anybody liked; an external test walked
# through a wordlist at nine tries in two and a half seconds and was never once refused. The
# lockout that already existed applied only to the SECOND step (the 2FA code), which never
# comes into play while the password itself is still wrong.
#
# Counted per (address, username) pair rather than per username alone, on purpose: a lockout
# keyed on the username would hand anybody on the internet a way to lock the admin out of
# their own dashboard. A second, looser count per address stops one host from spraying many
# usernames instead.
#
# Honest about its limits: the address comes from X-Forwarded-For, which the client can put
# anything into. Somebody willing to rotate that header gets around this. It stops the attack
# that was actually demonstrated - and a proxy-level limit or fail2ban is the answer to the
# determined version, not application code.
_LOGIN_MAX_PER_USER = 3          # Fehlversuche je Adresse UND Benutzername
_LOGIN_MAX_PER_IP = 20           # Fehlversuche je Adresse über alle Benutzernamen
_LOGIN_LOCK_SECONDS = 60 * 60    # eine Stunde
_LOGIN_WINDOW_SECONDS = 15 * 60  # so lange zählt ein Fehlversuch mit
_LOGIN_TRACK_MAX = 5000          # darüber fliegt die älteste Hälfte raus
# key -> [Anzahl, erster Fehlversuch (monotonic), gesperrt bis (monotonic)]
_login_fails: dict[str, list] = {}

# Ein echter bcrypt-Hash, gegen den bei unbekanntem Benutzernamen geprueft wird, damit die
# Antwort genauso lange braucht. Einmal beim Start erzeugt statt fest eingetragen: ein
# eingebauter Hash waere in jeder Kopie dieses Projekts derselbe und damit ein verlaesslicher
# Anhaltspunkt, dass hier genau diese Software laeuft.
_DUMMY_PW_HASH = bcrypt.hashpw(secrets.token_bytes(16), bcrypt.gensalt()).decode()


def _login_client(request: Request) -> str:
    """The address this attempt comes from, as far as it can be told behind a proxy."""
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if fwd:
        return fwd[:64]
    return (request.client.host if request.client else "?")[:64]


def _login_keys(request: Request, username: str) -> list:
    ip = _login_client(request)
    return [f"ip:{ip}", f"user:{ip}|{(username or '').strip().lower()[:64]}"]


def _login_locked_seconds(request: Request, username: str) -> int:
    """Seconds left on an active lockout for this attempt, or 0."""
    now = time.monotonic()
    worst = 0
    for key in _login_keys(request, username):
        entry = _login_fails.get(key)
        if entry and entry[2] > now:
            worst = max(worst, int(entry[2] - now))
    return worst


def _login_note_failure(request: Request, username: str) -> None:
    now = time.monotonic()
    if len(_login_fails) >= _LOGIN_TRACK_MAX:
        for stale, _ in sorted(_login_fails.items(), key=lambda kv: kv[1][1])[:_LOGIN_TRACK_MAX // 2]:
            _login_fails.pop(stale, None)
    for key, limit in zip(_login_keys(request, username),
                          (_LOGIN_MAX_PER_IP, _LOGIN_MAX_PER_USER)):
        entry = _login_fails.get(key)
        # A run of failures that has gone quiet for the whole window starts over - otherwise a
        # forgotten password months ago would still count against somebody today.
        if not entry or now - entry[1] > _LOGIN_WINDOW_SECONDS:
            entry = [0, now, 0.0]
        entry[0] += 1
        if entry[0] >= limit:
            entry[2] = now + _LOGIN_LOCK_SECONDS
            entry[0] = 0
            entry[1] = now
        _login_fails[key] = entry


def _login_note_success(request: Request, username: str) -> None:
    """A correct password clears that pair's count - but NOT the per-address one, so one
    working account cannot be used to keep guessing at the others from the same host."""
    _login_fails.pop(_login_keys(request, username)[1], None)


# ── Warn-Mails bei Anmeldevorgaengen ─────────────────────────────────────────
# Gedrosselt im Speicher: ein Angriff auf ein Konto wuerde sonst eine Mailflut ausloesen und
# die Warnung selbst zur Belaestigung machen (und im Spam landen). Nach einem Neustart faengt
# die Drosselung neu an - verschmerzbar, der Fall ist selten.
_WARN_SPERRE_MINUTEN = 60
# Die Meldung ueber eine neue Adresse bekommt eine eigene, laengere Bremse: wechselt das
# Netz eines Anschlusses doch einmal taeglich, bleibt es bei einer Mail statt vierundzwanzig.
_WARN_SPERRE_ORT_MINUTEN = 24 * 60
_warn_zuletzt: dict[str, float] = {}


def _warn_zu_frueh(schluessel: str) -> bool:
    jetzt = time.monotonic()
    minuten = (_WARN_SPERRE_ORT_MINUTEN if schluessel.startswith("neu:")
               else _WARN_SPERRE_MINUTEN)
    letzte = _warn_zuletzt.get(schluessel)
    if letzte and jetzt - letzte < minuten * 60:
        return True
    if len(_warn_zuletzt) > 2000:
        for alt, _ in sorted(_warn_zuletzt.items(), key=lambda kv: kv[1])[:1000]:
            _warn_zuletzt.pop(alt, None)
    _warn_zuletzt[schluessel] = jetzt
    return False


async def _warn_mail(user: dict, schluessel: str, betreff: str, zeilen: list) -> None:
    """Schickt eine Sicherheitsmeldung an das Konto - oder eben nicht.

    Stillschweigend uebersprungen, wenn kein SMTP eingerichtet ist, das Konto keine Adresse
    hinterlegt hat oder die Meldungen dort abgeschaltet sind. Ein Fehler beim Versand wird
    protokolliert, aber nie weitergereicht: eine Anmeldung darf nicht daran scheitern, dass
    der Mailserver gerade zickt.

    Die Drosselung sitzt bewusst HIER und nicht beim Aufrufer, und zwar hinter allen
    Bedingungen: wer sie vorher abfragt, verbraucht die Stunde auch dann, wenn gar nichts
    verschickt wurde - und die naechste, echte Meldung bliebe aus, obwohl nie eine ankam.
    """
    try:
        adresse = (user or {}).get("email") or ""
        if not adresse or not (user or {}).get("warn_mails", 1):
            return
        if not await smtp_bereit():
            return
        if _warn_zu_frueh(schluessel):
            return
        text = "\n".join(zeilen) + (
            "\n\nDiese Meldung lässt sich im Dashboard unter Profil abschalten."
        )
        await _send_mail(adresse, betreff, text)
    except Exception as e:
        print(f"[warn-mail] fehlgeschlagen: {e}")


def _ort_netz(ip: str) -> str:
    """Das Netz hinter einer Adresse - nicht die Adresse selbst.

    Sonst waere die Meldung ueber eine "neue Adresse" wertlos: ein Privatanschluss bekommt
    bei der naechtlichen Zwangstrennung eine andere IPv4, und unter IPv6 wechselt jedes
    Geraet seine Adresse von sich aus staendig (Privacy Extensions) - es kaeme bei jeder
    Anmeldung eine Warnung, und zwar ueber den Anschluss, an dem man selbst sitzt.

    Das Netz bleibt dabei in aller Regel gleich: /64 ist unter IPv6 genau der Teil, den der
    Anbieter vergibt und den die Privacy Extensions nicht anfassen. Unter IPv4 ist /24 ein
    Kompromiss - es faengt den Wechsel innerhalb eines Anbieter-Pools, nicht jeden.
    """
    roh = (ip or "?").strip()
    try:
        import ipaddress
        adresse = ipaddress.ip_address(roh)
        praefix = 64 if adresse.version == 6 else 24
        return str(ipaddress.ip_network(f"{roh}/{praefix}", strict=False))
    except ValueError:
        return roh


def _ort_hash(ip: str) -> str:
    """Erkennungsmerkmal eines Netzes, ohne die Adresse selbst zu speichern."""
    import hashlib
    return hashlib.sha256(("ort:" + _ort_netz(ip)).encode()).hexdigest()


async def _ort_bekannt(user_id, ip: str) -> bool:
    """War dieses Konto von dieser Adresse schon einmal erfolgreich angemeldet?

    Merkt sich den Ort dabei gleich. Beim allerersten Login eines Kontos gilt die Adresse
    als bekannt - sonst bekaeme jeder neue Nutzer sofort eine Warnung ueber sich selbst.
    """
    h = _ort_hash(ip)
    treffer = await db_one(
        "SELECT 1 FROM login_orte WHERE user_id=? AND ip_hash=?", (user_id, h))
    schon_welche = await db_one(
        "SELECT 1 FROM login_orte WHERE user_id=? LIMIT 1", (user_id,))
    jetzt = datetime.datetime.utcnow().isoformat()
    if treffer:
        await db_exec("UPDATE login_orte SET zuletzt=? WHERE user_id=? AND ip_hash=?",
                      (jetzt, user_id, h))
        return True
    await db_exec(
        "INSERT OR IGNORE INTO login_orte (user_id, ip_hash, zuerst, zuletzt) "
        "VALUES (?,?,?,?)", (user_id, h, jetzt, jetzt))
    return not schon_welche


@web.post("/login")
async def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    locked = _login_locked_seconds(request, username)
    if locked:
        minutes = max(1, math.ceil(locked / 60))
        return RedirectResponse(
            f"/login?error=Zu+viele+Fehlversuche+–+bitte+in+{minutes}+Minute(n)+erneut+versuchen",
            status_code=302,
        )
    user = await db_one("SELECT * FROM users WHERE username=?", (username.strip(),))
    if not user:
        # Gegen ein unbekanntes Konto wird trotzdem geprueft. Ohne das lief bcrypt nur bei
        # existierenden Namen, und der Unterschied war messbar - ein externer Test las daraus
        # 227 ms gegen 14 ms ab und konnte so Benutzernamen erraten, ohne angemeldet zu sein.
        # Dieselbe Arbeit in beiden Faellen macht die Antwortzeit nichtssagend.
        verify_pw(password, _DUMMY_PW_HASH)
        _login_note_failure(request, username)
        return RedirectResponse("/login?error=Ungültige+Zugangsdaten", status_code=302)
    if not verify_pw(password, user["password_hash"]):
        _login_note_failure(request, username)
        # Erst wenn die Fehlversuche das Konto tatsaechlich dichtgemacht haben, geht eine
        # Meldung raus - bei jedem einzelnen Versuch waere die Warnung bei einem Angriff
        # selbst die Belaestigung und landete im Spam.
        if _login_locked_seconds(request, username):
            await _warn_mail(user, f"sperre:{user['id']}",
                             f"{_app_name}: Anmeldeversuche an deinem Konto", [
                f"Hallo {user.get('display_name') or user['username']},",
                "",
                "jemand hat dreimal hintereinander ein falsches Passwort für dein Konto "
                "eingegeben. Die Anmeldung ist deshalb eine Stunde lang gesperrt:",
                "",
                f"    Konto:   {user['username']}",
                f"    Adresse: {_login_client(request)}",
                f"    Zeit:    {_fmt_dt(datetime.datetime.utcnow().isoformat())}",
                "",
                "Warst du das selbst, warte einfach die Sperre ab. Warst du es nicht, "
                "sollte dein Passwort geändert werden — und die Zwei-Faktor-Anmeldung an.",
                "",
                "Weitere Meldungen dieser Art folgen frühestens in einer Stunde.",
            ])
        return RedirectResponse("/login?error=Ungültige+Zugangsdaten", status_code=302)
    if not user.get("active", 1):
        # Counted too: a deactivated account is still a valid username, and leaving this path
        # free would keep a working oracle for "does this name exist" wide open.
        _login_note_failure(request, username)
        return RedirectResponse("/login?error=Dein+Konto+ist+deaktiviert", status_code=302)
    _login_note_success(request, username)
    if user.get("totp_enabled"):
        remaining = _totp_lock_remaining_minutes(user)
        if remaining:
            return RedirectResponse(
                f"/login?error=Zu+viele+Fehlversuche+–+bitte+in+{remaining}+Minute(n)+erneut+versuchen",
                status_code=302,
            )
        request.session["pending_2fa_user_id"] = user["id"]
        return RedirectResponse("/login/2fa", status_code=302)
    await _complete_login(request, user)
    return RedirectResponse(await _ziel_nach_anmeldung(user), status_code=302)


@web.get("/login/2fa", response_class=HTMLResponse)
async def login_2fa_page(request: Request, error: str = ""):
    if not request.session.get("pending_2fa_user_id"):
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse("login_2fa.html", {
        "request": request, "error": error, "version": VERSION,
    })


@web.post("/login/2fa")
async def login_2fa_submit(request: Request, code: str = Form(...)):
    uid = request.session.get("pending_2fa_user_id")
    if not uid:
        return RedirectResponse("/login", status_code=302)
    user = await db_one("SELECT * FROM users WHERE id=?", (uid,))
    if not user or not user.get("totp_enabled"):
        request.session.pop("pending_2fa_user_id", None)
        return RedirectResponse("/login", status_code=302)

    remaining = _totp_lock_remaining_minutes(user)
    if remaining:
        request.session.pop("pending_2fa_user_id", None)
        return RedirectResponse(
            f"/login?error=Zu+viele+Fehlversuche+–+bitte+in+{remaining}+Minute(n)+erneut+versuchen",
            status_code=302,
        )

    code = code.strip()
    ok = totp.verify_totp(user["totp_secret"], code)
    if not ok:
        backup_rows = await db_rows(
            "SELECT * FROM totp_backup_codes WHERE user_id=? AND used=0", (uid,)
        )
        for row in backup_rows:
            if verify_pw(code.lower(), row["code_hash"]):
                await db_exec("UPDATE totp_backup_codes SET used=1 WHERE id=?", (row["id"],))
                ok = True
                break

    if not ok:
        fail_count = (user.get("totp_fail_count") or 0) + 1
        if fail_count >= 5:
            lock_until = (
                datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=15)
            ).isoformat()
            await db_exec(
                "UPDATE users SET totp_fail_count=0, totp_locked_until=? WHERE id=?",
                (lock_until, uid),
            )
            request.session.pop("pending_2fa_user_id", None)
            return RedirectResponse(
                "/login?error=Zu+viele+Fehlversuche+–+bitte+in+15+Minute(n)+erneut+versuchen",
                status_code=302,
            )
        await db_exec("UPDATE users SET totp_fail_count=? WHERE id=?", (fail_count, uid))
        return RedirectResponse("/login/2fa?error=Ungültiger+Code", status_code=302)

    if user.get("totp_fail_count"):
        await db_exec("UPDATE users SET totp_fail_count=0, totp_locked_until=NULL WHERE id=?", (uid,))
    request.session.pop("pending_2fa_user_id", None)
    await _complete_login(request, user)
    return RedirectResponse(await _ziel_nach_anmeldung(user), status_code=302)


@web.get("/logout")
async def logout(request: Request):
    """Signing out ends this login for good, not just in this browser.

    Clearing the session only rewrites the cookie of whoever is asking. Deleting the row is
    what makes a copy of that same cookie - taken from a shared machine, a backup, a proxy
    log - stop working at the same moment. Other devices of the same user keep their own
    sessions; each login has its own handle.
    """
    sid = request.session.get("sid")
    if sid:
        try:
            await db_exec("DELETE FROM user_sessions WHERE sid IN (?,?)", _token_pair(sid))
        except Exception as e:
            print(f"[session] Abmelden konnte die Sitzung nicht löschen: {e}")
    request.session.clear()
    return RedirectResponse("/login", status_code=302)


def _safe_back(request: Request, default: str = "/") -> str:
    """Where to send somebody back to, taken from the Referer but never off this site.

    The Referer is whatever the browser was told to send, so an attacker can put their own
    address in it. Handing that straight to a redirect turned this route into an open
    redirect - and one that needs no login at all, which makes it a ready-made first hop for
    a phishing link that starts on a domain the victim trusts. Reported by an external test
    and confirmed here.

    Only a path on this same site survives: no scheme, no host, and no "//evil.example" - a
    leading double slash is a protocol-relative URL and leaves the site just as thoroughly as
    "https://" does.
    """
    ref = request.headers.get("referer", "") or ""
    try:
        parsed = urllib.parse.urlparse(ref)
    except ValueError:
        return default
    if parsed.scheme or parsed.netloc:
        # Absolute address: only allowed when it points back at the host this request came in
        # on, so a normal browser Referer keeps working behind a reverse proxy.
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "")
        host = host.split(",")[0].strip()
        if not host or parsed.netloc != host:
            return default
    path = parsed.path or "/"
    if not path.startswith("/") or path.startswith("//"):
        return default
    return path + (f"?{parsed.query}" if parsed.query else "")


@web.post("/settings/language")
async def set_language(request: Request, lang: str = Form("de"), next: str = Form("")):
    if lang not in ("de", "en"):
        lang = "de"
    request.session["lang"] = lang
    uid = request.session.get("user_id")
    if uid:
        await db_exec("UPDATE users SET language=? WHERE id=?", (lang, uid))
    # Der Weg zurueck kommt sonst aus dem Referer - und den schickt nicht jeder Browser mit.
    # Im Einrichtungsassistenten waere das Ergebnis: Sprache gewaehlt, Assistent weg,
    # Dashboard da. Deshalb darf genau dieses eine Ziel ausdruecklich mitgegeben werden.
    if next == "/setup":
        return RedirectResponse("/setup", status_code=302)
    return RedirectResponse(_safe_back(request), status_code=302)


# ── Profile ───────────────────────────────────────────────────────────────────

TZONES = [
    "Europe/Berlin", "Europe/Vienna", "Europe/Zurich", "Europe/London",
    "Europe/Paris", "Europe/Amsterdam", "Europe/Brussels", "Europe/Warsaw",
    "Europe/Bucharest", "Europe/Helsinki", "Europe/Moscow",
    "America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles",
    "America/Toronto", "America/Sao_Paulo",
    "Asia/Tokyo", "Asia/Shanghai", "Asia/Kolkata", "Asia/Dubai",
    "Australia/Sydney", "Pacific/Auckland", "UTC",
]


@web.get("/profile", response_class=HTMLResponse)
async def profile_page(request: Request, success: str = "", error: str = ""):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    user = await db_one("SELECT * FROM users WHERE id=?", (uid,))
    token_set = await _token_configured()
    return templates.TemplateResponse("profile.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": token_set,
        "active": "profile", "user": user, "tzones": TZONES,
        "success": success, "error": error,
        "email_offen": (await db_one("SELECT neue_email FROM email_changes WHERE user_id=?",
                                     (request.session.get("user_id"),)) or {}).get("neue_email", ""),
        "smtp_bereit": await smtp_bereit(),
    })


@web.post("/profile/info")
async def profile_info_save(
    request: Request,
    display_name: str = Form(""),
    position: str = Form(""),
    email: str = Form(""),
):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    neue = email.strip()

    # Name und Position gehen immer durch - nur die Adresse braucht einen Nachweis.
    await db_exec(
        "UPDATE users SET display_name=?, position=? WHERE id=?",
        (display_name.strip(), position.strip(), uid),
    )
    request.session["display_name"] = display_name.strip()

    bisher = await db_one("SELECT email FROM users WHERE id=?", (uid,))
    alt_adresse = (bisher["email"] if bisher else "") or ""
    if neue == alt_adresse:
        await db_exec("DELETE FROM email_changes WHERE user_id=?", (uid,))
        return RedirectResponse("/profile?success=Profil+gespeichert", status_code=302)

    if not neue:
        # Adresse loeschen braucht keinen Nachweis - es geht nichts verloren, an das man
        # nicht mehr herankaeme.
        await db_exec("UPDATE users SET email='' WHERE id=?", (uid,))
        await db_exec("DELETE FROM email_changes WHERE user_id=?", (uid,))
        return RedirectResponse("/profile?success=Profil+gespeichert", status_code=302)

    if not await smtp_bereit():
        # Ohne Postversand laesst sich nichts bestaetigen. Dann wie bisher uebernehmen -
        # eine Adresse, die man nicht eintragen kann, hilft niemandem -, aber sagen, dass
        # sie ungeprueft ist.
        await db_exec("UPDATE users SET email=? WHERE id=?", (neue, uid))
        await db_exec("DELETE FROM email_changes WHERE user_id=?", (uid,))
        return RedirectResponse("/profile?success=Adresse+ohne+Prüfung+übernommen",
                                status_code=302)

    code = f"{secrets.randbelow(1000000):06d}"
    try:
        await _send_email_code(neue, code)
    except Exception as e:
        print(f"[profil] Bestätigungscode an {neue!r} nicht zustellbar: {e}")
        return RedirectResponse("/profile?error=Code+konnte+nicht+gesendet+werden",
                                status_code=302)
    await db_exec(
        "INSERT OR REPLACE INTO email_changes (user_id, neue_email, code_hash, versuche, "
        "expires_at) VALUES (?,?,?,0,?)",
        (uid, neue, hash_pw(code),
         (datetime.datetime.utcnow() + datetime.timedelta(minutes=30)).isoformat()),
    )
    return RedirectResponse("/profile?success=Bestätigungscode+verschickt", status_code=302)


@web.post("/profile/email/bestaetigen")
async def profile_email_bestaetigen(request: Request, code: str = Form("")):
    """Nimmt den Code aus der Mail entgegen und uebernimmt die Adresse."""
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    offen = await db_one("SELECT * FROM email_changes WHERE user_id=?", (uid,))
    if not offen:
        return RedirectResponse("/profile", status_code=302)
    try:
        abgelaufen = datetime.datetime.fromisoformat(offen["expires_at"]) < datetime.datetime.utcnow()
    except (ValueError, TypeError):
        abgelaufen = True
    if abgelaufen:
        await db_exec("DELETE FROM email_changes WHERE user_id=?", (uid,))
        return RedirectResponse("/profile?error=Code+abgelaufen", status_code=302)
    if not verify_pw(code.strip(), offen["code_hash"]):
        # Begrenzt, damit ein sechsstelliger Code nicht durchprobiert werden kann.
        # Beim fuenften Fehlversuch gleich verwerfen, sonst steht der Kasten weiter
        # da und nimmt Eingaben an, die nie mehr greifen.
        if offen["versuche"] + 1 >= 5:
            await db_exec("DELETE FROM email_changes WHERE user_id=?", (uid,))
            return RedirectResponse("/profile?error=Zu+viele+Versuche", status_code=302)
        await db_exec("UPDATE email_changes SET versuche=versuche+1 WHERE user_id=?", (uid,))
        return RedirectResponse("/profile?error=Falscher+Code", status_code=302)

    await db_exec("UPDATE users SET email=? WHERE id=?", (offen["neue_email"], uid))
    await db_exec("DELETE FROM email_changes WHERE user_id=?", (uid,))
    return RedirectResponse("/profile?success=E-Mail-Adresse+bestätigt", status_code=302)


@web.post("/profile/email/abbrechen")
async def profile_email_abbrechen(request: Request):
    """Verwirft eine ausstehende Adressaenderung."""
    if r := auth_redirect(request): return r
    await db_exec("DELETE FROM email_changes WHERE user_id=?", (request.session.get("user_id"),))
    return RedirectResponse("/profile?success=Änderung+verworfen", status_code=302)


@web.post("/profile/preferences")
async def profile_prefs_save(
    request: Request,
    lang: str = Form("de"),
    timezone: str = Form("Europe/Berlin"),
    warn_mails: str = Form(""),
):
    if r := auth_redirect(request): return r
    if lang not in ("de", "en"):
        lang = "de"
    try:
        ZoneInfo(timezone)
    except Exception:
        timezone = "Europe/Berlin"
    uid = request.session.get("user_id")
    await db_exec("UPDATE users SET language=?, timezone=?, warn_mails=? WHERE id=?",
                  (lang, timezone, 1 if warn_mails else 0, uid))
    request.session["lang"] = lang
    request.session["user_tz"] = timezone
    return RedirectResponse("/profile?success=Einstellungen+gespeichert", status_code=302)


@web.post("/profile/ui-state")
async def profile_ui_state_save(
    request: Request,
    sidebar_collapsed: str = Form(None),
    nav_settings_open: str = Form(None),
):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    if sidebar_collapsed is not None:
        val = sidebar_collapsed == "1"
        await db_exec("UPDATE users SET sidebar_collapsed=? WHERE id=?", (int(val), uid))
        request.session["sidebar_collapsed"] = val
    if nav_settings_open is not None:
        val = nav_settings_open == "1"
        await db_exec("UPDATE users SET nav_settings_open=? WHERE id=?", (int(val), uid))
        request.session["nav_settings_open"] = val
    return JSONResponse({"ok": True})


@web.post("/profile/password")
async def profile_password_save(
    request: Request,
    pw_current: str = Form(...),
    pw_new: str = Form(...),
    pw_confirm: str = Form(...),
):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    user = await db_one("SELECT * FROM users WHERE id=?", (uid,))
    if not user or not verify_pw(pw_current, user["password_hash"]):
        return RedirectResponse("/profile?error=Aktuelles+Passwort+falsch", status_code=302)
    if pw_new != pw_confirm:
        return RedirectResponse("/profile?error=Passwörter+stimmen+nicht+überein", status_code=302)
    if len(pw_new) < 6:
        return RedirectResponse("/profile?error=Passwort+zu+kurz+(min.+6+Zeichen)", status_code=302)
    await db_exec("UPDATE users SET password_hash=? WHERE id=?", (hash_pw(pw_new), uid))
    weg = await _sitzungen_beenden(uid, request.session.get("sid", ""))
    hinweis = "Passwort+geändert"
    if weg:
        hinweis += f",+{weg}+andere+Anmeldung(en)+beendet"
    return RedirectResponse(f"/profile?success={hinweis}", status_code=302)


@web.get("/profile/2fa/setup", response_class=HTMLResponse)
async def profile_2fa_setup_page(request: Request, error: str = ""):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    user = await db_one("SELECT * FROM users WHERE id=?", (uid,))
    if not user:
        return RedirectResponse("/login", status_code=302)
    if user.get("totp_enabled"):
        return RedirectResponse("/profile", status_code=302)
    secret = request.session.get("pending_totp_secret")
    if not secret:
        secret = totp.generate_secret()
        request.session["pending_totp_secret"] = secret
    uri = totp.provisioning_uri(secret, user["username"])
    return templates.TemplateResponse("profile_2fa_setup.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": await _token_configured(),
        "active": "profile", "secret": secret, "qr": totp.qr_data_uri(uri), "error": error,
    })


@web.post("/profile/2fa/setup")
async def profile_2fa_setup_confirm(request: Request, code: str = Form(...)):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    secret = request.session.get("pending_totp_secret")
    if not secret:
        return RedirectResponse("/profile/2fa/setup", status_code=302)
    if not totp.verify_totp(secret, code):
        return RedirectResponse("/profile/2fa/setup?error=Ungültiger+Code", status_code=302)

    codes = await _regenerate_backup_codes(uid)
    return templates.TemplateResponse("profile_2fa_backup_codes.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": await _token_configured(),
        "active": "profile", "codes": codes, "noch_nicht_aktiv": True,
        **await _zettel_kopf(),
    })


@web.post("/profile/2fa/aktivieren")
async def profile_2fa_aktivieren(request: Request):
    """Schaltet 2FA scharf - nachdem die Backup-Codes angezeigt und bestaetigt wurden."""
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    secret = request.session.get("pending_totp_secret")
    if not secret:
        # Kein Vorgang offen: entweder laengst erledigt oder die Sitzung ist weitergezogen.
        return RedirectResponse("/profile", status_code=302)
    await db_exec(
        "UPDATE users SET totp_secret=?, totp_enabled=1, totp_fail_count=0, "
        "totp_locked_until=NULL WHERE id=?",
        (secret, uid),
    )
    request.session.pop("pending_totp_secret", None)
    return RedirectResponse("/profile?success=Zwei-Faktor-Authentifizierung+aktiv",
                            status_code=302)


async def _zettel_kopf() -> dict:
    """Was oben auf dem Ausdruck der Backup-Codes steht.

    Ohne Namen und Adresse ist so ein Zettel wertlos: wer zwei Installationen betreibt,
    hat sonst zwei Blaetter mit acht Codes und keine Ahnung, welches wohin gehoert.
    """
    return {
        "zettel_adresse": await link_base_url(),
        "zettel_datum": datetime.datetime.now(_request_tz.get()).strftime("%d.%m.%Y %H:%M"),
    }


async def _regenerate_backup_codes(uid: int) -> list[str]:
    await db_exec("DELETE FROM totp_backup_codes WHERE user_id=?", (uid,))
    codes = totp.generate_backup_codes()
    for c in codes:
        await db_exec(
            "INSERT INTO totp_backup_codes (user_id, code_hash) VALUES (?,?)",
            (uid, hash_pw(c)),
        )
    return codes


@web.post("/profile/2fa/backup-codes/regenerate")
async def profile_2fa_backup_codes_regenerate(request: Request, password: str = Form(...)):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    user = await db_one("SELECT * FROM users WHERE id=?", (uid,))
    if not user or not user.get("totp_enabled"):
        return RedirectResponse("/profile", status_code=302)
    if not verify_pw(password, user["password_hash"]):
        return RedirectResponse("/profile?error=Passwort+falsch", status_code=302)
    codes = await _regenerate_backup_codes(uid)
    return templates.TemplateResponse("profile_2fa_backup_codes.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": await _token_configured(),
        "active": "profile", "codes": codes,
        **await _zettel_kopf(),
    })


@web.post("/profile/2fa/disable")
async def profile_2fa_disable(request: Request, password: str = Form(...)):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    user = await db_one("SELECT * FROM users WHERE id=?", (uid,))
    if not user or not verify_pw(password, user["password_hash"]):
        return RedirectResponse("/profile?error=Passwort+falsch", status_code=302)
    await db_exec(
        "UPDATE users SET totp_secret=NULL, totp_enabled=0, totp_fail_count=0, totp_locked_until=NULL WHERE id=?",
        (uid,),
    )
    await db_exec("DELETE FROM totp_backup_codes WHERE user_id=?", (uid,))
    return RedirectResponse("/profile?success=Zwei-Faktor-Authentifizierung+deaktiviert", status_code=302)


@web.post("/profile/delete")
async def profile_delete(
    request: Request,
    pw1: str = Form(...),
    pw2: str = Form(...),
):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    user = await db_one("SELECT * FROM users WHERE id=?", (uid,))
    if not user:
        return RedirectResponse("/login", status_code=302)
    if pw1 != pw2:
        return RedirectResponse("/profile?error=Passwörter+stimmen+nicht+überein", status_code=302)
    if not verify_pw(pw1, user["password_hash"]):
        return RedirectResponse("/profile?error=Passwort+falsch", status_code=302)
    # Prevent deleting last admin
    if user["role"] == "admin":
        admin_count = await db_one("SELECT COUNT(*) as c FROM users WHERE role='admin'")
        if (admin_count or {}).get("c", 0) <= 1:
            return RedirectResponse("/profile?error=Du+bist+der+letzte+Admin+–+Konto+kann+nicht+gelöscht+werden", status_code=302)
    await db_exec("DELETE FROM users WHERE id=?", (uid,))
    request.session.clear()
    return RedirectResponse("/login", status_code=302)


@web.get("/avatar/{user_id}")
async def avatar_serve(request: Request, user_id: int):
    if r := auth_redirect(request): return r
    path = AVATARS_DIR / f"{user_id}.jpg"
    if not path.exists():
        raise HTTPException(status_code=404)
    return FileResponse(str(path), media_type="image/jpeg")


@web.post("/profile/avatar")
async def profile_avatar_upload(request: Request, avatar: UploadFile = File(...)):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    data = await avatar.read()
    if len(data) > 2 * 1024 * 1024:
        return RedirectResponse("/profile?error=Datei+zu+groß+(max.+2+MB)", status_code=302)
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
        img.thumbnail((256, 256), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        AVATARS_DIR.mkdir(parents=True, exist_ok=True)
        (AVATARS_DIR / f"{uid}.jpg").write_bytes(buf.getvalue())
    except Exception:
        return RedirectResponse("/profile?error=Ungültiges+Bildformat", status_code=302)
    return RedirectResponse("/profile?success=Profilbild+gespeichert", status_code=302)


@web.post("/profile/avatar/delete")
async def profile_avatar_delete(request: Request):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    path = AVATARS_DIR / f"{uid}.jpg"
    if path.exists():
        path.unlink()
    return RedirectResponse("/profile?success=Profilbild+gelöscht", status_code=302)


# ── Backup / Restore ───────────────────────────────────────────────────────────

_BACKUP_FEATURE_TABLES = [
    "reaction_roles", "custom_commands", "auto_delete_channels", "vrc_links",
    "temp_voice_config", "notifications", "freestuff_channels",
    "birthdays", "warnings", "ticket_panels",
    # Added later than the others - level_roles/level_rewards/automod_word_presets predate
    # ticket_panels being added to this list (v1.7.0) but were never added themselves, meaning
    # a full backup+restore silently dropped every configured level role, level reward, and
    # custom Auto-Mod word-list category with no indication anything was lost.
    "level_roles", "level_rewards", "automod_word_presets",
    # Same gap, same fix, for the AMP gameserver connection (added to the project well after
    # these tables were first audited for this list - never went back and added it). A full or
    # per-server backup/restore silently dropped the entire AMP connection (URL, credentials,
    # command channel) AND every custom per-instance Discord command name, with zero indication
    # anything was lost - particularly relevant for the server-backup feature specifically, since
    # its whole purpose is transferring a server's configuration onto another guild (e.g. the
    # planned hosting model, see phobos_hosting_business_model memory).
    "amp_configs", "amp_instance_commands",
    # Same gap, same fix, for Embed-Nachrichten posts - never added when the feature shipped.
    "embed_posts",
    # Role Rules, added at the same time the feature itself shipped this time (see the entries
    # above for what happens when this step gets forgotten).
    "role_rules",
    # Same gap as level_roles/amp_configs/embed_posts before them, found by diffing this list
    # against every table that actually carries a guild_id: the ⭐ Bewertungen items are pure
    # configuration (what can be rated) and were silently dropped by every backup since the
    # feature shipped. rating_votes stays out on purpose - those are members' answers, the
    # same "live event, not reusable configuration" line drawn at giveaways and polls.
    "rating_items",
    # Auto-Thread, added with the feature itself.
    "auto_thread_channels",
]

# Recurring 🗓️ Events are NOT in the list above even though they are configuration: their
# reminder templates (event_series_reminders) reference a series by its AUTOINCREMENT id, and a
# restore assigns fresh ids - the generic insert loop would leave every reminder pointing at
# whatever series happens to now hold its old id, on a different server. They get their own
# parent-then-children restore further down instead, which is also the only place that can
# clear last_discord_event_id (see there).

# Shared between the full-backup restore (/admin/backup/restore) and the per-server restore
# (/servers/{guild_id}/backup/restore) - was previously defined inline inside backup_restore()
# only, duplicating it for the new per-server path would have let the two drift out of sync.
def _rehome_role_rule(row: dict, new_guild_id: str) -> dict:
    """Point a restored CrossVerification rule's SELF-references at the guild it is being
    restored onto.

    The per-server restore replaces every row's guild_id with the target guild, but a role rule
    also carries the guild its ACTIONS apply to - in action_guild_id and in each block of
    `actions`. Those were restored verbatim, so a rule that acted on its own server ("wer hier
    Rolle A hat, bekommt hier Rolle B") came back still naming the server it was exported FROM:
    restoring a backup onto a second server then silently rewrote members' roles on the
    ORIGINAL one. Anything that pointed at a genuinely DIFFERENT server stays untouched - that
    is a deliberate cross-server link, not a self-reference, and rewriting it would destroy the
    very thing the rule was built for.
    """
    original_guild_id = str(row.get("guild_id") or "")
    if not original_guild_id or original_guild_id == new_guild_id:
        return row
    out = dict(row)
    if str(out.get("action_guild_id") or "") == original_guild_id:
        out["action_guild_id"] = new_guild_id
    try:
        blocks = _djson.loads(out.get("actions") or "[]")
    except (ValueError, TypeError):
        return out
    if not isinstance(blocks, list):
        return out
    changed = False
    for block in blocks:
        if isinstance(block, dict) and str(block.get("guild_id") or "") == original_guild_id:
            block["guild_id"] = new_guild_id
            changed = True
    if changed:
        out["actions"] = _djson.dumps(blocks)
    return out


_BACKUP_TBL_INSERT = {
    # A plain "OR IGNORE" never actually triggered here - reaction_roles had no unique index
    # to ignore against, so restoring the same (or an overlapping) backup more than once
    # silently piled up duplicate rows every time (confirmed live). database.py now backfills
    # a UNIQUE(guild_id,message_id,emoji) index (deduplicating any pre-existing rows first) -
    # this upserts on that instead, matching the semantics of the app-level dedup that
    # rr_add/rr_remove already apply for a live INSERT/UPDATE (v1.7.6).
    "reaction_roles":
        "INSERT INTO reaction_roles (guild_id,channel_id,message_id,emoji,role_id) VALUES (:guild_id,:channel_id,:message_id,:emoji,:role_id) "
        "ON CONFLICT(guild_id,message_id,emoji) DO UPDATE SET channel_id=excluded.channel_id, role_id=excluded.role_id",
    "custom_commands":
        "INSERT INTO custom_commands (guild_id,trigger,response) VALUES (:guild_id,:trigger,:response) ON CONFLICT(guild_id,trigger) DO UPDATE SET response=excluded.response",
    "auto_delete_channels":
        "INSERT INTO auto_delete_channels (guild_id,channel_id,delay_seconds) VALUES (:guild_id,:channel_id,:delay_seconds) ON CONFLICT(guild_id,channel_id) DO UPDATE SET delay_seconds=excluded.delay_seconds",
    # The links themselves travel with a server backup: they are configuration in every sense
    # that matters here - a moderator approved each one by hand, and losing them means every
    # member has to ask again.
    # verified_at and the VRChat id travel along: the member proved ownership once, and a
    # server changing hands is no reason to make everybody paste a code onto their profile again.
    "vrc_links":
        "INSERT INTO vrc_links (guild_id,user_id,vrchat_name,vrc_user_id,status,requested_at,"
        "decided_at,decided_by,note,verified_at) "
        "VALUES (:guild_id,:user_id,:vrchat_name,:vrc_user_id,:status,:requested_at,"
        ":decided_at,:decided_by,:note,:verified_at) "
        "ON CONFLICT(guild_id,user_id) DO UPDATE SET vrchat_name=excluded.vrchat_name, "
        "vrc_user_id=excluded.vrc_user_id, status=excluded.status, verified_at=excluded.verified_at",
    "auto_thread_channels":
        "INSERT INTO auto_thread_channels (guild_id,channel_id,name_template,archive_minutes,skip_bots,require_attachment,starter_message) "
        "VALUES (:guild_id,:channel_id,:name_template,:archive_minutes,:skip_bots,:require_attachment,:starter_message) "
        "ON CONFLICT(guild_id,channel_id) DO UPDATE SET name_template=excluded.name_template, "
        "archive_minutes=excluded.archive_minutes, skip_bots=excluded.skip_bots, "
        "require_attachment=excluded.require_attachment, starter_message=excluded.starter_message",
    "temp_voice_config":
        "INSERT INTO temp_voice_config (guild_id,trigger_channel_id,category_id,name_template,user_limit,panel_enabled,panel_title,panel_text,panel_labels) VALUES (:guild_id,:trigger_channel_id,:category_id,:name_template,:user_limit,:panel_enabled,:panel_title,:panel_text,:panel_labels) ON CONFLICT(guild_id,trigger_channel_id) DO UPDATE SET category_id=excluded.category_id,name_template=excluded.name_template,user_limit=excluded.user_limit,panel_enabled=excluded.panel_enabled,panel_title=excluded.panel_title,panel_text=excluded.panel_text,panel_labels=excluded.panel_labels",
    "scheduled_messages":
        "INSERT OR IGNORE INTO scheduled_messages (guild_id,channel_id,message,send_at,sent) VALUES (:guild_id,:channel_id,:message,:send_at,:sent)",
    "notifications":
        "INSERT OR IGNORE INTO notifications (guild_id,platform,discord_channel_id,target,target_name,last_id,live,custom_message) VALUES (:guild_id,:platform,:discord_channel_id,:target,:target_name,:last_id,0,:custom_message)",
    "freestuff_channels":
        "INSERT INTO freestuff_channels (guild_id,channel_id,platforms,deal_max_price,deal_min_discount,deal_channel_id,deal_platforms,ping_role_id,ping_enabled,deal_ping_role_id,deal_ping_enabled) VALUES (:guild_id,:channel_id,:platforms,:deal_max_price,:deal_min_discount,:deal_channel_id,:deal_platforms,:ping_role_id,:ping_enabled,:deal_ping_role_id,:deal_ping_enabled) ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id,platforms=excluded.platforms,deal_max_price=excluded.deal_max_price,deal_min_discount=excluded.deal_min_discount,deal_channel_id=excluded.deal_channel_id,deal_platforms=excluded.deal_platforms,ping_role_id=excluded.ping_role_id,ping_enabled=excluded.ping_enabled,deal_ping_role_id=excluded.deal_ping_role_id,deal_ping_enabled=excluded.deal_ping_enabled",
    "birthdays":
        "INSERT OR REPLACE INTO birthdays (user_id,guild_id,birthday) VALUES (:user_id,:guild_id,:birthday)",
    "warnings":
        "INSERT OR IGNORE INTO warnings (user_id,guild_id,moderator_id,reason,timestamp) VALUES (:user_id,:guild_id,:moderator_id,:reason,:timestamp)",
    # status/channel_id/message_id are deliberately NOT restored (left at their table
    # defaults: 'draft' / '' / '') - a backed-up "published" panel could easily point at
    # a Discord message that no longer exists by the time it's restored (channel/message
    # deleted, days or weeks later). Same safety principle as notifications' live=0
    # above: every restored panel comes back as an unpublished draft the admin has to
    # consciously re-publish, rather than risk the bot creating tickets around a message
    # that was never actually re-created.
    "ticket_panels":
        "INSERT INTO ticket_panels (guild_id,name,description,ticket_message,button_label,emoji,support_role_id,category_id) "
        "VALUES (:guild_id,:name,:description,:ticket_message,:button_label,:emoji,:support_role_id,:category_id)",
    "level_roles":
        "INSERT OR IGNORE INTO level_roles (guild_id,level,role_id) VALUES (:guild_id,:level,:role_id)",
    "level_rewards":
        "INSERT OR IGNORE INTO level_rewards (guild_id,level,reward) VALUES (:guild_id,:level,:reward)",
    "automod_word_presets":
        "INSERT INTO automod_word_presets (guild_id,label,words) VALUES (:guild_id,:label,:words)",
    # Credentials ARE included here, deliberately - the same precedent as bot_tokens (the actual
    # Discord bot secret token) above, which is already backed up in full. This project's backup
    # system is a self-hosted admin tool, not a multi-tenant SaaS with per-tenant secrecy
    # boundaries - discord_token/smtp_pass are the ones explicitly excluded elsewhere, and that's
    # for a different reason (single global values meant to be set fresh per install), not a
    # blanket "never back up secrets" rule.
    "amp_configs":
        "INSERT INTO amp_configs (guild_id,label,url,username,password,command_channel_id) "
        "VALUES (:guild_id,:label,:url,:username,:password,:command_channel_id) "
        "ON CONFLICT(guild_id) DO UPDATE SET label=excluded.label, url=excluded.url, "
        "username=excluded.username, password=excluded.password, command_channel_id=excluded.command_channel_id",
    # `prefix` is hardcoded to '' rather than read from the row (same "extra unused dict keys are
    # harmless" pattern already used above for e.g. notifications' `live`) - it's a dead column
    # kept only for schema compatibility (see database.py's migration comment), always ''.
    "amp_instance_commands":
        "INSERT INTO amp_instance_commands (guild_id,instance_id,prefix,start_name,stop_name,restart_name) "
        "VALUES (:guild_id,:instance_id,'',:start_name,:stop_name,:restart_name) "
        "ON CONFLICT(guild_id,instance_id) DO UPDATE SET start_name=excluded.start_name, "
        "stop_name=excluded.stop_name, restart_name=excluded.restart_name",
    # message_id is deliberately NOT restored (left at its table default '') - same reasoning
    # as ticket_panels above: a backed-up post could easily point at a Discord message that no
    # longer exists by restore time. embed_post_update() already knows how to (re)post fresh
    # for a row with an empty message_id, so the very next edit through the dashboard puts a
    # real message behind it instead of silently saving content with nothing live in Discord.
    "embed_posts":
        "INSERT INTO embed_posts (guild_id,name,channel_id,content,image_url,footer_text,image_data,image_filename) "
        "VALUES (:guild_id,:name,:channel_id,:content,:image_url,:footer_text,:image_data,:image_filename)",
    # action_role_meta rides along deliberately: it is the ONLY thing that lets a restored rule
    # still mean something once its role ids no longer resolve - cogs/role_rules.py recreates
    # (or re-links by name) the action roles from this snapshot. Dropping it here would make a
    # restore look successful while leaving every rule permanently inert.
    # image_data (a base64 blob) rides along like it does for embed_posts - without it a
    # restored item loses its picture and there is no way to get it back from the file.
    "rating_items":
        "INSERT INTO rating_items (guild_id,label,url,recommended,created_at,image_url,image_data,image_filename) "
        "VALUES (:guild_id,:label,:url,:recommended,:created_at,:image_url,:image_data,:image_filename)",
    "role_rules":
        "INSERT INTO role_rules (guild_id,name,match_type,match_role_ids,action,action_guild_id,action_role_ids,action_role_meta,actions,priority,enabled,dm_text,dm_enabled,revoke_on_loss) "
        "VALUES (:guild_id,:name,:match_type,:match_role_ids,:action,:action_guild_id,:action_role_ids,:action_role_meta,:actions,:priority,:enabled,:dm_text,:dm_enabled,:revoke_on_loss)",
}


async def _build_user_backup(target_user_id: int, exported_by: str) -> dict:
    user = await db_one("SELECT * FROM users WHERE id=?", (target_user_id,))
    if not user:
        return {}
    token_links = await db_rows(
        "SELECT token_id FROM bot_token_users WHERE user_id=?", (target_user_id,)
    )
    token_ids = [r["token_id"] for r in token_links]
    tokens = []
    for tid in token_ids:
        t = await db_one("SELECT * FROM bot_tokens WHERE id=?", (tid,))
        if t:
            tokens.append(t)
    scheduled = []
    data: dict = {
        "meta": {
            "version": "1.0", "type": "user",
            "app_version": VERSION,
            "exported_at": datetime.datetime.utcnow().isoformat(),
            "exported_by": exported_by,
            "username": user["username"],
        },
        "user": dict(user),
        "bot_tokens": tokens,
        "bot_token_users": await db_rows(
            "SELECT * FROM bot_token_users WHERE user_id=?", (target_user_id,)
        ),
        "user_guild_permissions": await db_rows(
            "SELECT * FROM user_guild_permissions WHERE user_id=?", (target_user_id,)
        ),
        "scheduled_messages": scheduled,
    }
    return data


async def _event_series_for_backup(guild_id: str | None) -> list[dict]:
    """Event series with their reminder templates nested inside each series.

    Nested rather than exported as a second flat table because event_series_reminders links to
    its series by AUTOINCREMENT id: a restore hands out fresh ids, so a flat list could only be
    reattached by guessing. See _restore_event_series() for the other half.
    """
    where, params = ("WHERE guild_id=?", (guild_id,)) if guild_id else ("", ())
    series = await db_rows(f"SELECT * FROM event_series {where}", params)
    for row in series:
        row["reminders"] = await db_rows(
            "SELECT offset_minutes, message FROM event_series_reminders WHERE series_id=?",
            (row["id"],),
        )
    return series


async def _restore_event_series(db, series_rows, guild_id_override: str | None) -> bool:
    """Insert each series, then its reminders under the id the insert just produced.

    last_discord_event_id is deliberately NOT restored: it names the Discord event object the
    SOURCE server created. Carried over verbatim, the scheduler would try to update an event
    on a server this installation may not even serve - the same trap a restored role rule's
    action_guild_id used to fall into (see _rehome_role_rule).
    """
    restored_any = False
    for row in series_rows or []:
        try:
            reminders = row.get("reminders") or []
            cur = await db.execute(
                "INSERT INTO event_series (guild_id, name, description, entity_type, channel_id, "
                "location, duration_minutes, announce_channel_id, notify_end, recurrence, "
                "next_start_at, last_discord_event_id, active, paused) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,'',?,?)",
                (guild_id_override or row.get("guild_id"), row.get("name"), row.get("description", ""),
                 row.get("entity_type"), row.get("channel_id", ""), row.get("location", ""),
                 row.get("duration_minutes"), row.get("announce_channel_id", ""),
                 row.get("notify_end", 0), row.get("recurrence"), row.get("next_start_at"),
                 row.get("active", 1), row.get("paused", 0)),
            )
            new_id = cur.lastrowid
            for rem in reminders:
                if not isinstance(rem, dict):
                    continue
                await db.execute(
                    "INSERT INTO event_series_reminders (series_id, offset_minutes, message) VALUES (?,?,?)",
                    (new_id, rem.get("offset_minutes"), rem.get("message", "")),
                )
            restored_any = True
        except Exception:
            # Per-row isolation, same as every other row in the restore loops.
            continue
    return restored_any


# ══════════════════════════════════════════════════════════════════════════════════════
#  Backups: Kennung, laufende Nummer, und kein zweites Mal aus Versehen
#
#  Gemeldet am 18.11.2026: "ausversehen 3 mal das selbe backup eingespielt". Das
#  Einspielen LEGT AN - es gleicht nicht ab. Dieselbe Datei dreimal heisst dreimal
#  dieselben Reaction Roles, Befehle und Panels, und auffallen tut es erst danach.
#
#  Zwei Teile dagegen: jede exportierte Datei traegt eine Kennung, und wer eine Kennung
#  schon eingespielt hat, bekommt sie nicht ein zweites Mal durch - ausser er sagt
#  ausdruecklich, dass er genau das will.
# ══════════════════════════════════════════════════════════════════════════════════════

async def _backup_nummer(bereich: str) -> int:
    """Die naechste laufende Nummer fuer diesen Bereich ("full" oder "guild:123").

    Je Bereich gezaehlt und nicht global: "das siebte Backup DIESES Servers" ist die
    Angabe, die jemandem etwas sagt, wenn er zwei Dateien nebeneinander liegen hat.
    """
    try:
        await db_exec(
            "INSERT INTO backup_nummern (bereich, nummer) VALUES (?, 0) "
            "ON CONFLICT(bereich) DO NOTHING", (bereich,))
        await db_exec("UPDATE backup_nummern SET nummer=nummer+1 WHERE bereich=?", (bereich,))
        zeile = await db_one("SELECT nummer FROM backup_nummern WHERE bereich=?", (bereich,))
        return int(zeile["nummer"]) if zeile else 1
    except Exception:
        # Ein Zaehler, der klemmt, darf kein Backup verhindern - das waere die weit
        # schlimmere Richtung. Dann gibt es dieses eine Mal eben keine Nummer.
        return 0


def _backup_kennung(roh: bytes, meta: dict) -> str:
    """Woran man diese Backup-DATEI wiedererkennt.

    Zwei Wege, weil es zwei Sorten Dateien gibt: neue tragen ihre Kennung im Kopf, aeltere
    nicht. Fuer die aelteren tut es der Fingerabdruck der Datei selbst - dieselbe Datei
    nochmal hochzuladen faellt damit genauso auf, und genau das war der gemeldete Fall.
    """
    k = str(meta.get("kennung") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{16,64}", k):
        return k
    return "sha:" + hashlib.sha256(roh).hexdigest()


async def _backup_schon_da(kennung: str, guild_id="") -> Optional[dict]:
    """Wurde genau diese Datei auf genau diesem Server schon eingespielt?

    Auf einem ANDEREN Server ist dieselbe Datei kein Versehen, sondern der Zweck des
    Server-Backups - dort wird nichts doppelt, dort entsteht es zum ersten Mal.
    """
    try:
        return await db_one(
            "SELECT nummer, datei, eingespielt, von FROM backup_einspielungen "
            "WHERE kennung=? AND guild_id=?", (kennung, str(guild_id or "")))
    except Exception:
        return None


async def _backup_vermerken(kennung: str, art: str, guild_id, meta: dict,
                            datei: str, von: str) -> None:
    try:
        await db_exec(
            "INSERT INTO backup_einspielungen (kennung, guild_id, art, nummer, datei, "
            "eingespielt, von) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(kennung, guild_id) DO UPDATE SET "
            "eingespielt=excluded.eingespielt, von=excluded.von",
            (kennung, str(guild_id or ""), art, str(meta.get("nummer") or ""),
             (datei or "")[:200], datetime.datetime.utcnow().isoformat(), von))
    except Exception as e:
        print(f"[backup] Einspielung liess sich nicht vermerken: {e}")


def _backup_doppelt_text(alt: dict) -> str:
    """Der Satz, den jemand bekommt, der dieselbe Datei ein zweites Mal hochlaedt."""
    wann = (alt.get("eingespielt") or "")[:16].replace("T", " um ")
    wer = alt.get("von") or "jemandem"
    nummer = f" (Nr. {alt['nummer']})" if alt.get("nummer") else ""
    return (f"Dieses Backup{nummer} wurde am {wann} von {wer} schon einmal eingespielt. "
            f"Einspielen legt Einträge AN, es gleicht nicht ab — ein zweites Mal gäbe alles "
            f"doppelt. Wenn du es trotzdem willst, setze den Haken „auch wenn es schon "
            f"eingespielt wurde“.")


async def _build_full_backup(exported_by: str) -> dict:
    scheduled = await db_rows("SELECT * FROM scheduled_messages WHERE sent=0")
    data: dict = {
        "meta": {
            "version": "1.0", "type": "full",
            "app_version": VERSION,
            "exported_at": datetime.datetime.utcnow().isoformat(),
            "exported_by": exported_by,
            # Woran diese eine Datei wiedererkannt wird, und die wievielte sie ist.
            "kennung": uuid.uuid4().hex,
            "nummer": await _backup_nummer("full"),
        },
        "users": await db_rows("SELECT * FROM users"),
        "bot_tokens": await db_rows("SELECT * FROM bot_tokens"),
        "bot_token_users": await db_rows("SELECT * FROM bot_token_users"),
        "user_guild_permissions": await db_rows("SELECT * FROM user_guild_permissions"),
        "guild_configs": await db_rows("SELECT * FROM guild_configs"),
        "scheduled_messages": scheduled,
        "config": await db_rows(
            "SELECT * FROM config WHERE key NOT IN ('discord_token','smtp_pass')"
        ),
    }
    for tbl in _BACKUP_FEATURE_TABLES:
        data[tbl] = await db_rows(f"SELECT * FROM {tbl}")
    data["event_series"] = await _event_series_for_backup(None)
    return data


async def _build_guild_backup(guild_id: int, exported_by: str, include_secrets: bool = False) -> dict:
    """Exports just one Discord server's own configuration - no dashboard users, tokens, or
    other guilds' data. Meant to be portable: a restore can target ANY guild the admin
    chooses, not just the one this was exported from, so guild_id is deliberately NOT baked
    into the export as anything other than informational metadata.

    Nothing in here is tied to the bot token the source server runs on, so the file can be
    restored into an entirely different installation - which is the point: handing one of
    several Discord servers over to someone else means handing them its settings.

    include_secrets=False (the default) blanks the AMP panel credentials - see below.
    """
    guild = bot.get_guild(guild_id)
    gid_str = str(guild_id)
    data: dict = {
        "meta": {
            "version": "1.0", "type": "guild",
            "app_version": VERSION,
            "exported_at": datetime.datetime.utcnow().isoformat(),
            "exported_by": exported_by,
            "source_guild_id": gid_str,
            "source_guild_name": guild.name if guild else None,
            # Siehe _backup_kennung: die Kennung macht dieselbe Datei beim zweiten
            # Einspielen erkennbar, die Nummer macht zwei Dateien unterscheidbar.
            "kennung": uuid.uuid4().hex,
            "nummer": await _backup_nummer(f"guild:{gid_str}"),
        },
        "guild_configs": await db_rows(
            "SELECT key, value FROM guild_configs WHERE guild_id=?", (guild_id,)
        ),
        "scheduled_messages": await db_rows(
            "SELECT * FROM scheduled_messages WHERE guild_id=? AND sent=0", (gid_str,)
        ),
    }
    for tbl in _BACKUP_FEATURE_TABLES:
        data[tbl] = await db_rows(f"SELECT * FROM {tbl} WHERE guild_id=?", (gid_str,))
    data["event_series"] = await _event_series_for_backup(gid_str)
    if not include_secrets:
        # The AMP panel's username/password are the one genuinely secret thing a server config
        # holds, and this export exists to be HANDED TO SOMEBODY ELSE. Blanked unless the admin
        # explicitly ticks the box - moving your own server between your own installations is
        # the only case where passing them along is what you want.
        for row in data.get("amp_configs", []):
            row["password"] = ""
            row["username"] = ""
    data["meta"]["includes_secrets"] = bool(include_secrets)
    return data


def _json_dl(data: dict, filename: str, password: str = "") -> Response:
    """Ein Backup zum Herunterladen - auf Wunsch mit Passwort verschlüsselt.

    Ohne Passwort passiert genau das, was schon immer passiert ist: eine lesbare JSON-Datei.
    Das bleibt der Standard, damit vorhandene Abläufe und Lesezeichen weiterlaufen.

    Mit Passwort verlässt die Datei den Server unlesbar. Das ist der eine Ort, an dem der Bot
    etwas gegen ein abhandengekommenes Backup tun kann: auf der Maschine selbst muss er seine
    Zugangsdaten im Klartext zurückbekommen, in der Kopie nicht. Vergisst jemand das Passwort,
    ist nur diese Datei verloren - auf dem Server bleibt alles, wie es war.
    """
    if password:
        from backup_crypto import encrypt
        content = encrypt(data, password)
        filename = filename.replace(".json", ".enc.json")
    else:
        content = _djson.dumps(data, ensure_ascii=False, indent=2)
    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


async def _backup_payload(raw: bytes, password: str) -> dict:
    """Den Inhalt einer hochgeladenen Backup-Datei holen, verschlüsselt oder nicht.

    Eine Datei von früher wird unverändert wie bisher gelesen - erkannt wird nur, was sich
    ausdrücklich als verschlüsseltes Phobos-Backup ausweist. Wirft ValueError mit einem Text,
    der dem Menschen davor sagt, was los ist.
    """
    from backup_crypto import is_encrypted, decrypt, BackupCryptoError
    if is_encrypted(raw):
        try:
            return decrypt(raw, password)
        except BackupCryptoError as e:
            raise ValueError(str(e))
    data = _djson.loads(raw)
    if not isinstance(data, dict):
        # Gültiges JSON, das kein Objekt ist (eine nackte Liste, Zahl, null ...) - json.loads()
        # nimmt das an, aber der Aufrufer greift gleich darauf zu wie auf ein Wörterbuch.
        raise ValueError("not a JSON object")
    return data


@web.get("/backup/export")
async def backup_export_own_get(request: Request):
    """Der alte Weg ohne Passwort - bleibt, damit Lesezeichen und Abläufe weiterlaufen."""
    return await backup_export_own(request, "")


@web.post("/backup/export")
async def backup_export_own(request: Request, password: str = Form("")):
    if r := auth_redirect(request): return r
    uid = request.session.get("user_id")
    uname = request.session.get("username", "user")
    data = await _build_user_backup(uid, uname)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    return _json_dl(data, f"backup_{uname}_{ts}.json", password)


@web.get("/admin/backup/user/{user_id}")
async def backup_export_user_get(request: Request, user_id: int):
    return await backup_export_user(request, user_id, "")


@web.post("/admin/backup/user/{user_id}")
async def backup_export_user(request: Request, user_id: int, password: str = Form("")):
    if r := admin_redirect(request): return r
    by = request.session.get("username", "admin")
    data = await _build_user_backup(user_id, by)
    if not data:
        return RedirectResponse("/users?error=Benutzer+nicht+gefunden", status_code=302)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    uname = data["meta"]["username"]
    return _json_dl(data, f"backup_{uname}_{ts}.json", password)


@web.get("/admin/backup/all")
async def backup_export_all_get(request: Request):
    return await backup_export_all(request, "")


@web.post("/admin/backup/all")
async def backup_export_all(request: Request, password: str = Form("")):
    if r := admin_redirect(request): return r
    by = request.session.get("username", "admin")
    data = await _build_full_backup(by)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    nr = f"nr{int(data['meta'].get('nummer') or 0):04d}_"
    return _json_dl(data, f"backup_full_{nr}{ts}.json", password)


@web.post("/admin/backup/restore")
async def backup_restore(request: Request, backup_file: UploadFile = File(...),
                         password: str = Form(""), nochmal: str = Form("")):
    if r := admin_redirect(request): return r
    try:
        raw = await backup_file.read()
        if len(raw) > MAX_BACKUP_UPLOAD:
            raise ValueError(f"Backup-Datei zu groß (max. {MAX_BACKUP_UPLOAD // (1024*1024)} MB)")
        data = await _backup_payload(raw, password)
    except ValueError as e:
        # Beim verschlüsselten Backup sagt der Text, was los ist - falsches Passwort oder
        # veränderte Datei. Bei einer kaputten Klartext-Datei die bisherige Meldung.
        # Ein Fehler, den der Mensch davor beheben kann, bekommt seinen Grund gesagt -
        # falsches Passwort oder veraenderte Datei. Alles andere bleibt bei der bisherigen
        # Meldung. Kein erneutes raise: das hier IST schon der Fehlerzweig, ein raise daraus
        # faengt das except darunter nicht mehr und landete als Serverfehler beim Nutzer.
        grund = str(e)
        if grund == "not a JSON object":
            return RedirectResponse("/users?error=Ungültige+Backup-Datei+(kein+gültiges+JSON)",
                                    status_code=302)
        return RedirectResponse(f"/users?error={urllib.parse.quote_plus(grund[:160])}",
                                status_code=302)
    except Exception:
        return RedirectResponse("/users?error=Ungültige+Backup-Datei+(kein+gültiges+JSON)", status_code=302)

    meta = data.get("meta", {})
    if not meta.get("version"):
        return RedirectResponse("/users?error=Kein+gültiges+Phobos-Backup", status_code=302)

    # Dieselbe Datei ein zweites Mal? Dann erst fragen. Siehe _backup_kennung.
    kennung = _backup_kennung(raw, meta)
    if nochmal != "1":
        if alt := await _backup_schon_da(kennung):
            return RedirectResponse(
                f"/users?error={urllib.parse.quote_plus(_backup_doppelt_text(alt))}",
                status_code=302)

    restored: list[str] = []

    async with aiosqlite.connect(DB_PATH) as db:

        # 2. Users — build old_id → new_id map
        users_list = data.get("users", [])
        if "user" in data:
            users_list = [data["user"]]
        old_uid_map: dict[int, int] = {}

        for u in users_list:
            old_id = u.get("id")
            try:
                ex = await db.execute("SELECT id FROM users WHERE username=?", (u["username"],))
                ex = await ex.fetchone()
                if ex:
                    # alle_server gehoert zur Rolle: wird die uebernommen, muss auch der
                    # Rang mit, sonst kaeme ein Master-Moderator still als
                    # Server-Moderator zurueck. Nur Moderatoren koennen es tragen.
                    await db.execute(
                        "UPDATE users SET display_name=?,position=?,email=?,role=?,language=?,timezone=?,alle_server=? WHERE username=?",
                        (u.get("display_name",""), u.get("position",""), u.get("email",""),
                         u.get("role","moderator"), u.get("language","de"), u.get("timezone",""),
                         1 if (u.get("alle_server") and u.get("role") != "admin") else 0,
                         u["username"]),
                    )
                    new_id = ex[0]
                else:
                    cur = await db.execute(
                        "INSERT INTO users (username,password_hash,role,email,display_name,position,language,timezone,alle_server) VALUES (?,?,?,?,?,?,?,?,?)",
                        (u["username"], u.get("password_hash",""), u.get("role","moderator"),
                         u.get("email",""), u.get("display_name",""), u.get("position",""),
                         u.get("language","de"), u.get("timezone",""),
                         1 if (u.get("alle_server") and u.get("role") != "admin") else 0),
                    )
                    new_id = cur.lastrowid
                if old_id is not None:
                    old_uid_map[old_id] = new_id
            except Exception:
                pass
        if users_list:
            restored.append("Benutzer")

        # 3. Bot tokens — old_id → new_id map
        old_tid_map: dict[int, int] = {}
        for t in data.get("bot_tokens", []):
            old_id = t.get("id")
            try:
                ex = await db.execute("SELECT id FROM bot_tokens WHERE token=?", (t["token"],))
                ex = await ex.fetchone()
                if ex:
                    new_id = ex[0]
                else:
                    cur = await db.execute(
                        "INSERT INTO bot_tokens (label,token,enabled) VALUES (?,?,?)",
                        (t.get("label","Bot"), t["token"], t.get("enabled",1)),
                    )
                    new_id = cur.lastrowid
                if old_id is not None:
                    old_tid_map[old_id] = new_id
            except Exception:
                pass
        if data.get("bot_tokens"):
            restored.append("Bot-Tokens")

        # 4. bot_token_users
        for btu in data.get("bot_token_users", []):
            old_t = btu.get("token_id")
            old_u = btu.get("user_id")
            new_t = old_tid_map.get(old_t, old_t)
            new_u = old_uid_map.get(old_u, old_u)
            try:
                await db.execute(
                    "INSERT OR IGNORE INTO bot_token_users (token_id,user_id) VALUES (?,?)",
                    (new_t, new_u),
                )
            except Exception:
                pass

        # 5. user_guild_permissions
        for p in data.get("user_guild_permissions", []):
            old_u = p.get("user_id")
            if old_u not in old_uid_map:
                # Eine Freigabe, zu der in dieser Sicherung kein Konto steht. Frueher wurde
                # dann die alte Nummer direkt eingetragen - in der Zielinstallation gehoert
                # die aber jemand anderem, der damit stillschweigend Zugriff auf einen
                # fremden Server bekaeme, seit es Server-Admins gibt sogar mit Adminrecht.
                continue
            new_u = old_uid_map[old_u]
            try:
                # Beides mit uebernehmen: eine leere Reiterliste heisst UNBESCHRAENKT,
                # ein eingeschraenkter Moderator kaeme sonst mit mehr Rechten zurueck,
                # als er vor der Sicherung hatte.
                await db.execute(
                    "INSERT OR IGNORE INTO user_guild_permissions "
                    "(user_id,guild_id,is_admin,allowed_tabs) VALUES (?,?,?,?)",
                    (new_u, p["guild_id"], p.get("is_admin", 0) or 0,
                     p.get("allowed_tabs") or ""),
                )
            except Exception:
                pass

        # 6. Guild configs
        for gc in data.get("guild_configs", []):
            try:
                await db.execute(
                    "INSERT INTO guild_configs (guild_id,key,value) VALUES (?,?,?) "
                    "ON CONFLICT(guild_id,key) DO UPDATE SET value=excluded.value",
                    (gc["guild_id"], gc["key"], gc["value"]),
                )
            except Exception:
                pass
        if data.get("guild_configs"):
            restored.append("Server-Konfiguration")

        # 7. Feature tables
        _restored_presets_guilds: set = set()
        _restored_amp_cmd_guilds: set = set()
        for tbl, sql in _BACKUP_TBL_INSERT.items():
            rows = data.get(tbl, [])
            for row in rows:
                try:
                    # A backup taken before ticket_message existed as its own field won't have
                    # the key at all - the named-parameter INSERT below would otherwise raise
                    # (missing :ticket_message) and silently drop the WHOLE panel, not just the
                    # new field. Same one-time fallback as the DB migration itself: default it
                    # to the panel's existing description instead of losing the row.
                    if tbl == "ticket_panels" and "ticket_message" not in row:
                        row = {**row, "ticket_message": row.get("description", "")}
                    # Exactly the same trap as ticket_message above, for CrossVerification's
                    # role snapshot: a backup taken before action_role_meta existed has no such
                    # key, and the named-parameter INSERT would raise on the missing parameter -
                    # dropping the ENTIRE rule, not just the snapshot. An empty snapshot only
                    # costs the auto-create ability until the rule is saved once through the
                    # dashboard (which refreshes it); losing the rule outright costs everything.
                    if tbl == "role_rules":
                        # Same trap for both columns a pre-existing backup cannot know about.
                        row = {"action_role_meta": "", "actions": "", "dm_text": "", "dm_enabled": 0, "revoke_on_loss": 0, **row}
                    # Ditto for the VRC-Link columns: a backup taken before the ownership check
                    # existed has neither key, and the named-parameter INSERT would drop the
                    # whole link rather than just the missing field.
                    if tbl == "vrc_links":
                        row = {"vrc_user_id": "", "verified_at": "", **row}
                    if tbl == "freestuff_channels":
                        row = {"ping_role_id": "", "ping_enabled": 1,
                               "deal_ping_role_id": "", "deal_ping_enabled": 1, **row}
                    if tbl == "notifications":
                        row = {"ping_role_id": "", "ping_enabled": 1, **row}
                    if tbl == "temp_voice_config":
                        row = {"panel_enabled": 0, "panel_title": "", "panel_text": "",
                               "panel_labels": "", **row}
                    await db.execute(sql, row)
                except Exception:
                    pass
            if rows:
                restored.append(tbl.replace("_", " ").title())
            if tbl == "automod_word_presets" and rows:
                # Unlike the insert loop just above (each row already wrapped in its own
                # try/except), this re-iterates the same list without that protection - a
                # malformed row (not a dict, or missing "guild_id") would otherwise raise here
                # even though the actual insert for that row already failed harmlessly above.
                for row in rows:
                    try:
                        _restored_presets_guilds.add(row["guild_id"])
                    except (TypeError, KeyError):
                        pass
            if tbl == "amp_instance_commands" and rows:
                # Same re-iteration-without-protection caveat as automod_word_presets above -
                # rows already validated by the insert loop, this just collects which guilds to
                # resync afterward. Restored DB rows alone don't make Discord aware of anything -
                # they need an explicit tree.sync(guild=...) call, which resync_guild_commands()
                # does, same as every other write path that touches this table (the dashboard
                # save route, amp_delete_web). Without this, on_ready()'s own auto-resync
                # wouldn't help either: it only fires resync_guild_commands() when
                # ensure_default_commands() actually inserts something NEW - a restored row
                # that already exists for its instance_id means nothing "changed" from its
                # point of view, so the recovered commands would otherwise sit inert in the DB
                # forever, invisible in Discord, until an admin happened to manually re-save
                # that exact instance's command names.
                for row in rows:
                    try:
                        _restored_amp_cmd_guilds.add(row["guild_id"])
                    except (TypeError, KeyError):
                        pass

        # 8. Global config (full backup only, skip sensitive keys)
        _skip_cfg = {"discord_token", "smtp_pass", "secret_key"}
        for row in data.get("config", []):
            if row.get("key") in _skip_cfg:
                continue
            try:
                await db.execute(
                    "INSERT INTO config (key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (row["key"], row["value"]),
                )
            except Exception:
                pass

        # Same dedicated parent-then-children restore as the per-server path, but keeping each
        # series' own guild_id - a full backup restores an entire installation, it does not
        # move anything onto a different server.
        if await _restore_event_series(db, data.get("event_series"), None):
            restored.append("Events")

        await db.commit()

    # auto_delete_channels rows written above bypass the AutoDelete cog's in-memory
    # self._configs cache - without this, a restored config would silently stay inactive
    # until the next bot reconnect (same reload the save/edit/delete routes already trigger).
    if "auto_delete_channels" in data:
        await _reload_auto_delete()
    if "auto_thread_channels" in data:
        # Same reason as the auto_delete reload right above: rows written straight into the
        # table bypass the cog's in-memory config, which would otherwise only pick them up on
        # the next bot restart.
        await _reload_auto_thread()

    # Run after the restore transaction above has committed (set_guild_config opens its own
    # connection and commits independently - calling it from inside the still-open `db` block
    # would race against that uncommitted transaction). Without this, a guild that's never
    # opened its Auto-Mod tab before would get the 4 hardcoded starter presets seeded alongside
    # these just-restored ones the first time an admin visits it - server_config()'s seeding
    # check only looks at whether this flag is set, not whether the table already has rows.
    for gid in _restored_presets_guilds:
        await set_guild_config(int(gid), "automod_presets_seeded", "1")

    for gid in _restored_amp_cmd_guilds:
        try:
            guild_bot = bot._bot_for_guild(int(gid))
            amp_cog = guild_bot.cogs.get("AMP") if guild_bot else None
            if amp_cog:
                await amp_cog.resync_guild_commands(int(gid))
        except Exception:
            pass  # best-effort, same as every other post-restore reload here

    # Erst vermerken, wenn es wirklich durch ist: eine Datei, deren Einspielen unterwegs
    # abgebrochen ist, soll man noch einmal versuchen koennen, ohne den Haken zu setzen.
    await _backup_vermerken(kennung, "full", "", meta,
                            getattr(backup_file, "filename", ""),
                            request.session.get("username", "admin"))
    summary = ", ".join(restored) if restored else "Nichts"
    return RedirectResponse(
        f"/users?success=Backup+eingespielt:+{urllib.parse.quote(summary)}", status_code=302
    )


@web.get("/servers/{guild_id}/backup")
async def server_backup_export_get(request: Request, guild_id: int, include_secrets: str = ""):
    return await server_backup_export(request, guild_id, include_secrets, "")


@web.post("/servers/{guild_id}/backup")
async def server_backup_export(request: Request, guild_id: int,
                               include_secrets: str = Form(""), password: str = Form("")):
    if r := admin_redirect(request): return r
    by = request.session.get("username", "admin")
    data = await _build_guild_backup(guild_id, by, include_secrets == "1")
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    guild = bot.get_guild(guild_id)
    # Sanitized for use in a filename - a guild name can contain characters (/, quotes, emoji)
    # that would be awkward or invalid in one, unlike the guild_id fallback which is already
    # filename-safe on its own.
    name_part = re.sub(r"[^\w\-]+", "_", guild.name).strip("_") if guild else str(guild_id)
    # Die laufende Nummer steht im Dateinamen, damit zwei Backups desselben Servers im
    # Download-Ordner auseinanderzuhalten sind - "(1)", das der Browser anhaengt, sagt nur
    # etwas ueber die Reihenfolge des Herunterladens, nichts ueber die Datei.
    nr = f"nr{int(data['meta'].get('nummer') or 0):04d}_"
    return _json_dl(data, f"backup_server_{name_part or guild_id}_{nr}{ts}.json", password)


@web.post("/servers/{guild_id}/backup/restore")
async def server_backup_restore(request: Request, guild_id: int,
                                backup_file: UploadFile = File(...),
                                password: str = Form(""), nochmal: str = Form("")):
    if r := admin_redirect(request): return r
    try:
        raw = await backup_file.read()
        if len(raw) > MAX_BACKUP_UPLOAD:
            raise ValueError(f"Backup-Datei zu groß (max. {MAX_BACKUP_UPLOAD // (1024*1024)} MB)")
        data = await _backup_payload(raw, password)
    except ValueError as e:
        # Siehe backup_restore(): kein raise aus dem Fehlerzweig heraus.
        grund = str(e)
        if grund == "not a JSON object":
            return RedirectResponse(
                f"/servers/{guild_id}?tab=config&error=Ungültige+Backup-Datei+(kein+gültiges+JSON)",
                status_code=302)
        return RedirectResponse(
            f"/servers/{guild_id}?tab=config&error={urllib.parse.quote_plus(grund[:160])}",
            status_code=302)
    except Exception:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=config&error=Ungültige+Backup-Datei+(kein+gültiges+JSON)",
            status_code=302,
        )

    meta = data.get("meta", {})
    if meta.get("type") != "guild":
        # Deliberately strict, not just "does it have a version" like the full-backup restore
        # above - a full/user-type backup's feature-table rows span EVERY guild on the whole
        # platform mixed together with no per-row grouping. Restoring one of those here would
        # silently rewrite the guild_id on ALL of them to this one target guild, merging every
        # other server's tickets/reaction-roles/etc. into it.
        return RedirectResponse(
            f"/servers/{guild_id}?tab=config&error=Das+ist+kein+Server-Backup+(falscher+Typ)",
            status_code=302,
        )

    # Dieselbe Datei ein zweites Mal auf DIESEN Server? Erst fragen - der gemeldete Fall.
    kennung = _backup_kennung(raw, meta)
    if nochmal != "1":
        if alt := await _backup_schon_da(kennung, guild_id):
            return RedirectResponse(
                f"/servers/{guild_id}?tab=config"
                f"&error={urllib.parse.quote_plus(_backup_doppelt_text(alt))}",
                status_code=302)

    gid_str = str(guild_id)
    restored: list[str] = []
    restored_presets = False
    restored_amp_cmds = False

    async with aiosqlite.connect(DB_PATH) as db:
        for gc in data.get("guild_configs", []):
            try:
                await db.execute(
                    "INSERT INTO guild_configs (guild_id,key,value) VALUES (?,?,?) "
                    "ON CONFLICT(guild_id,key) DO UPDATE SET value=excluded.value",
                    (guild_id, gc["key"], gc["value"]),
                )
            except Exception:
                pass
        if data.get("guild_configs"):
            restored.append("Server-Konfiguration")

        # Freely portable to any target guild (per explicit product decision) - every row's own
        # guild_id from the export is intentionally ignored and overwritten with the URL's
        # guild_id instead, rather than trusting whatever the file says. Reuses the exact same
        # INSERT statements as the full-backup restore (_BACKUP_TBL_INSERT) so the two restore
        # paths can't drift apart on how a given table is handled.
        for tbl, sql in _BACKUP_TBL_INSERT.items():
            rows = data.get(tbl, [])
            for row in rows:
                try:
                    # The dict-spread has to be inside this try, not before it - a malformed
                    # backup file with a non-object entry in this list (a bare string/number)
                    # would otherwise raise an unhandled TypeError right here ({**row, ...}
                    # requires a mapping) instead of just skipping that one bad row like every
                    # other malformed-row case in this loop already does.
                    merged = {**row, "guild_id": gid_str}
                    if tbl == "ticket_panels" and "ticket_message" not in row:
                        # Same pre-ticket_message backup fallback as the full-backup restore
                        # path above - default to the existing description instead of losing
                        # the whole panel to a missing named parameter.
                        merged["ticket_message"] = row.get("description", "")
                    if tbl == "role_rules":
                        # Same fallback as the full-backup path for older backups.
                        merged = {"action_role_meta": "", "actions": "", "dm_text": "", "dm_enabled": 0, "revoke_on_loss": 0, **merged}
                        # Self-references have to be rehomed BEFORE guild_id is lost - see
                        # _rehome_role_rule(); `row` still carries the exported guild id.
                        #
                        # These three lines sat one block further down, under the
                        # temp_voice_config branch, so they never ran for the table they were
                        # written for: a per-server restore left every self-referencing rule
                        # still naming the server it was exported FROM. Restoring a backup onto
                        # a second server then rewrote members' roles on the ORIGINAL one -
                        # precisely the failure _rehome_role_rule() exists to prevent, and
                        # precisely the situation this backup feature was asked for ("wenn man
                        # einen von 10 discord server einen anderen übergeben will").
                        merged = _rehome_role_rule({**merged, "guild_id": row.get("guild_id")}, gid_str)
                        merged["guild_id"] = gid_str
                    if tbl == "temp_voice_config":
                        merged = {"panel_enabled": 0, "panel_title": "", "panel_text": "",
                                  "panel_labels": "", **merged}
                    if tbl == "vrc_links":
                        # Same older-backup fallback as the full-backup path above.
                        merged = {"vrc_user_id": "", "verified_at": "", **merged}
                    if tbl == "freestuff_channels":
                        merged = {"ping_role_id": "", "ping_enabled": 1,
                                  "deal_ping_role_id": "", "deal_ping_enabled": 1, **merged}
                    if tbl == "notifications":
                        merged = {"ping_role_id": "", "ping_enabled": 1, **merged}
                    await db.execute(sql, merged)
                except Exception:
                    pass
            if rows:
                restored.append(tbl.replace("_", " ").title())
            if tbl == "automod_word_presets" and rows:
                restored_presets = True
            if tbl == "amp_instance_commands" and rows:
                restored_amp_cmds = True

        # Recurring events keep their own restore: their reminder templates hang off an
        # autoincrement id that only exists once the series row has been inserted.
        # gid_str, not the exported guild id: this restore path deliberately re-homes every
        # row onto the guild in the URL, exactly like the generic loop above does.
        if await _restore_event_series(db, data.get("event_series"), gid_str):
            restored.append("Events")

        await db.commit()

    if "auto_delete_channels" in data:
        await _reload_auto_delete()
    if "auto_thread_channels" in data:
        # Same reason as the auto_delete reload right above: rows written straight into the
        # table bypass the cog's in-memory config, which would otherwise only pick them up on
        # the next bot restart.
        await _reload_auto_thread()
    if restored_presets:
        # Same fix as the full-backup restore above - without it, this guild would get the 4
        # hardcoded starter presets seeded alongside these just-restored ones the first time
        # its Auto-Mod tab is opened, if it's never been opened before.
        await set_guild_config(guild_id, "automod_presets_seeded", "1")
    if restored_amp_cmds:
        # Same reasoning as the full-backup restore above - restored rows alone don't register
        # anything with Discord, they need an explicit guild-command resync.
        try:
            guild_bot = bot._bot_for_guild(guild_id)
            amp_cog = guild_bot.cogs.get("AMP") if guild_bot else None
            if amp_cog:
                await amp_cog.resync_guild_commands(guild_id)
        except Exception:
            pass

    await _backup_vermerken(kennung, "guild", guild_id, meta,
                            getattr(backup_file, "filename", ""),
                            request.session.get("username", "admin"))
    summary = ", ".join(restored) if restored else "Nichts"
    return RedirectResponse(
        f"/servers/{guild_id}?tab=config&success=Server-Backup+eingespielt:+{urllib.parse.quote(summary)}",
        status_code=302,
    )


# ── Password Reset ─────────────────────────────────────────────────────────────

async def _send_mail(to_addr: str, betreff: str, text: str) -> None:
    """Verschickt eine schlichte Textmail ueber den eingerichteten SMTP-Zugang.

    Die gemeinsame Grundlage fuer alle Mails dieses Projekts - vorher trug jede Stelle ihre
    eigene Kopie derselben zwanzig Zeilen. Wirft ValueError, wenn kein Zugang eingerichtet
    ist; alles andere kommt unveraendert von smtplib.
    """
    host = await get_config("smtp_host") or ""
    try:
        port = int(str(await get_config("smtp_port") or 587).strip())
    except (ValueError, TypeError):
        port = 587
    # Ueberall strippen, damit hier dieselbe Antwort herauskommt wie bei smtp_bereit() -
    # sonst gilt ein Passwort aus drei Leerzeichen an der einen Stelle als gesetzt und an
    # der anderen nicht, und die Seite verspricht Post, die nie rausgeht.
    host = host.strip()
    user = (await get_config("smtp_user") or "").strip()
    pw = (await get_config("smtp_pass") or "").strip()
    frm = (await get_config("smtp_from") or "").strip() or user
    if not host or not user or not pw:
        raise ValueError("SMTP nicht konfiguriert")

    def _send():
        msg = email.mime.text.MIMEText(text, "plain", "utf-8")
        msg["Subject"] = betreff
        msg["From"] = frm
        msg["To"] = to_addr
        # Port 465 spricht von der ersten Zeile an verschluesselt - dort gibt es kein
        # STARTTLS, der Befehl laeuft ins Leere und die Verbindung scheitert. Genau diesen
        # Port verlangen aber viele eigene Mailserver und mehrere Anbieter (Strato, 1&1),
        # und die Portpruefung beim Speichern laesst ihn durch. Fuer 587 und alles andere
        # bleibt es beim bisherigen Weg: im Klartext verbinden, dann auf TLS hochstufen.
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=20) as srv:
                srv.login(user, pw)
                srv.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=20) as srv:
                srv.ehlo()
                srv.starttls()
                srv.login(user, pw)
                srv.send_message(msg)

    await asyncio.get_event_loop().run_in_executor(None, _send)


async def smtp_bereit() -> bool:
    """Kann ueberhaupt Post rausgehen?

    Dieselbe Bedingung, an der _send_mail() scheitern wuerde - nur vorher gefragt, damit die
    Seite es sagen kann, statt eine Mail zu versprechen, die nie ankommt.

    Das Passwort gehoert ausdruecklich dazu: _send_mail meldet sich immer mit
    login(user, pw) an. Fehlt es, scheiterte der Versand erst dort - das Dashboard haette
    aber laengst "geht" gesagt, das Formular zum Zuruecksetzen angeboten und jemanden auf
    Post warten lassen, die nie kommt. Genau der Fall, den der Hinweis verhindern soll.
    """
    # Nacheinander statt in einem all(...)-Ausdruck: ein Generator mit await darin ist ein
    # asynchroner Generator, und den kann all() nicht durchlaufen - es gaebe einen TypeError
    # statt einer Antwort.
    for schluessel in ("smtp_host", "smtp_user", "smtp_pass"):
        if not (await get_config(schluessel) or "").strip():
            return False
    return True


async def _send_email_code(to_addr: str, code: str):
    """Schickt den Bestaetigungscode an die NEUE Adresse.

    Genau darin liegt der Sinn: ankommen kann er nur, wenn die Adresse stimmt. Ein Vertipper
    traegt sonst eine Adresse ein, an die niemand herankommt - und wer sein Passwort
    vergisst, kommt nie wieder ins Konto."""
    await _send_mail(
        to_addr,
        f"{_app_name}: Bestätigungscode",
        f"Hallo,\n\ndein Bestätigungscode lautet:\n\n    {code}\n\n"
        f"Gib ihn im Dashboard ein, damit diese Adresse übernommen wird.\n"
        f"Der Code ist 30 Minuten gültig. Hast du das nicht veranlasst, ignoriere diese "
        f"Nachricht — ohne den Code ändert sich nichts.\n\n{_app_name}",
    )


async def _send_reset_email(to_addr: str, reset_url: str):
    """Schickt den Link zum Zuruecksetzen des Passworts."""
    await _send_mail(
        to_addr,
        f"{_app_name} – Passwort zurücksetzen",
        f"Hallo,\n\nKlicke diesen Link um dein Passwort zurückzusetzen:\n{reset_url}\n\n"
        f"Der Link ist 1 Stunde gültig.\n\n{_app_name}",
    )


@web.get("/forgot-password", response_class=HTMLResponse)
async def forgot_pw_page(request: Request, error: str = "", success: str = ""):
    if request.session.get("user_id"):
        return RedirectResponse("/", status_code=302)
    return templates.TemplateResponse("forgot_password.html", {
        "request": request, "error": error, "success": success, "version": VERSION,
        "smtp_bereit": await smtp_bereit(),
    })


RESET_SPERRE_MINUTEN = 60
RESET_VERSUCHE = 3


def _reset_sperre_minuten(user) -> int:
    """Wie viele Minuten das Konto am Reset-Weg noch gesperrt ist (0 = offen)."""
    bis = (user or {}).get("reset_locked_until")
    if not bis:
        return 0
    try:
        dt = datetime.datetime.fromisoformat(bis)
    except (ValueError, TypeError):
        return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    rest = (dt - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
    return max(0, int(rest // 60) + 1) if rest > 0 else 0


async def _reset_mail_schicken(user) -> Optional[str]:
    """Legt den Token an und schickt den Link. Gibt einen Fehlertext zurueck, sonst None."""
    token = secrets.token_urlsafe(32)
    expires = (datetime.datetime.utcnow() + datetime.timedelta(hours=1)).isoformat()
    await db_exec(
        "INSERT OR REPLACE INTO password_reset_tokens (token,user_id,expires_at) VALUES (?,?,?)",
        (_token_hash(token), user["id"], expires),
    )
    # link_base_url() statt get_config("base_url"): das ausdrueckliche Feld auf der
    # E-Mail-Seite ist auf fast jeder Installation leer, und dann stand in der Mail
    # "/reset-password?token=..." - ein Pfad ohne Adresse, den niemand anklicken kann.
    # Dieselbe Funktion baut laengst die Links fuer Zettel, VRC-Link und Kooperationen
    # und faellt dafuer auf die Adresse zurueck, unter der das Dashboard zuletzt offen
    # war; nur diese Stelle hier war beim Umbau uebrig geblieben.
    base = await link_base_url()
    if not base:
        # Ohne Adresse waere die Mail wertlos. Dann lieber hier abbrechen und es sagen,
        # als jemanden auf Post warten zu lassen, mit der er nichts anfangen kann.
        return ("Keine Adresse für den Link bekannt: bitte unter Einstellungen → E-Mail "
                "die Basis-Adresse eintragen")
    reset_url = f"{base}/reset-password?token={token}"
    try:
        await _send_reset_email(user["email"], reset_url)
    except Exception as e:
        return str(e)
    return None


# Immer dieselbe Antwort, egal ob die Adresse bekannt ist - sonst laesst sich an dieser
# Maske durchprobieren, wer hier ein Konto hat.
_RESET_NEUTRAL = ("/forgot-password?success="
                  "Falls+diese+E-Mail+registriert+ist+wurde+ein+Link+gesendet")


@web.post("/forgot-password")
async def forgot_pw_submit(request: Request, email_addr: str = Form(...)):
    user = await db_one("SELECT * FROM users WHERE email=?", (email_addr.strip(),))
    if user and user.get("email"):
        if user.get("totp_enabled"):
            # Wer das Postfach uebernommen hat, soll damit allein noch nicht ins Konto
            # kommen: vor der Mail steht derselbe zweite Faktor wie vor der Anmeldung.
            request.session["pending_reset_user_id"] = user["id"]
            return RedirectResponse("/forgot-password/2fa", status_code=302)
        if fehler := await _reset_mail_schicken(user):
            return RedirectResponse(
                f"/forgot-password?error={urllib.parse.quote(fehler)}", status_code=302)
    return RedirectResponse(_RESET_NEUTRAL, status_code=302)


@web.get("/forgot-password/2fa", response_class=HTMLResponse)
async def forgot_pw_2fa_page(request: Request, error: str = ""):
    uid = request.session.get("pending_reset_user_id")
    if not uid:
        return RedirectResponse("/forgot-password", status_code=302)
    user = await db_one("SELECT * FROM users WHERE id=?", (uid,))
    gesperrt = _reset_sperre_minuten(user)
    return templates.TemplateResponse("forgot_password_2fa.html", {
        "request": request, "error": error, "version": VERSION,
        "gesperrt": gesperrt, "versuche": RESET_VERSUCHE,
        "uebrig": max(0, RESET_VERSUCHE - ((user or {}).get("reset_fail_count") or 0)),
    })


@web.post("/forgot-password/2fa")
async def forgot_pw_2fa_submit(request: Request, code: str = Form(""), quelle: str = Form("app")):
    uid = request.session.get("pending_reset_user_id")
    if not uid:
        return RedirectResponse("/forgot-password", status_code=302)
    user = await db_one("SELECT * FROM users WHERE id=?", (uid,))
    if not user or not user.get("totp_enabled"):
        request.session.pop("pending_reset_user_id", None)
        return RedirectResponse(_RESET_NEUTRAL, status_code=302)

    if _reset_sperre_minuten(user):
        return RedirectResponse("/forgot-password/2fa", status_code=302)

    code = code.strip()
    ok = False
    if quelle == "backup":
        # Nur die Backup-Codes pruefen, weil genau das ausgewaehlt wurde. Ein verbrauchter
        # Code ist danach weg - auch wenn die Mail nie gelesen wird.
        for row in await db_rows(
                "SELECT * FROM totp_backup_codes WHERE user_id=? AND used=0", (uid,)):
            if verify_pw(code.lower(), row["code_hash"]):
                await db_exec("UPDATE totp_backup_codes SET used=1 WHERE id=?", (row["id"],))
                ok = True
                break
    else:
        ok = bool(code) and totp.verify_totp(user["totp_secret"], code)

    if not ok:
        fehlversuche = (user.get("reset_fail_count") or 0) + 1
        if fehlversuche >= RESET_VERSUCHE:
            bis = (datetime.datetime.now(datetime.timezone.utc)
                   + datetime.timedelta(minutes=RESET_SPERRE_MINUTEN)).isoformat()
            await db_exec(
                "UPDATE users SET reset_fail_count=0, reset_locked_until=? WHERE id=?",
                (bis, uid))
        else:
            await db_exec("UPDATE users SET reset_fail_count=? WHERE id=?", (fehlversuche, uid))
        return RedirectResponse("/forgot-password/2fa?error=1", status_code=302)

    await db_exec(
        "UPDATE users SET reset_fail_count=0, reset_locked_until=NULL WHERE id=?", (uid,))
    request.session.pop("pending_reset_user_id", None)
    if fehler := await _reset_mail_schicken(user):
        return RedirectResponse(
            f"/forgot-password?error={urllib.parse.quote(fehler)}", status_code=302)
    return RedirectResponse(_RESET_NEUTRAL, status_code=302)


@web.get("/reset-password", response_class=HTMLResponse)
async def reset_pw_page(request: Request, token: str = "", error: str = ""):
    if not token:
        return RedirectResponse("/login", status_code=302)
    row = await db_one(
        "SELECT user_id FROM password_reset_tokens WHERE token IN (?,?) AND expires_at > ?",
        # Der gehashte Wert zuerst, der rohe als Rueckfall: ein Link, der beim Update schon
        # unterwegs war, soll weiter funktionieren. Solche Zeilen sind nach einer Stunde
        # ohnehin weg, danach greift nur noch der Hash.
        (*_token_pair(token), datetime.datetime.utcnow().isoformat()),
    )
    if not row:
        return RedirectResponse("/login?error=Link+ungültig+oder+abgelaufen", status_code=302)
    return templates.TemplateResponse("reset_password.html", {
        "request": request, "token": token, "error": error, "version": VERSION,
    })


@web.post("/reset-password")
async def reset_pw_submit(request: Request, token: str = Form(...), password: str = Form(...), password2: str = Form(...)):
    if password != password2:
        return RedirectResponse(f"/reset-password?token={token}&error=Passwörter+stimmen+nicht+überein", status_code=302)
    if len(password) < 6:
        return RedirectResponse(f"/reset-password?token={token}&error=Mindestens+6+Zeichen", status_code=302)
    row = await db_one(
        "SELECT user_id FROM password_reset_tokens WHERE token IN (?,?) AND expires_at > ?",
        # Der gehashte Wert zuerst, der rohe als Rueckfall: ein Link, der beim Update schon
        # unterwegs war, soll weiter funktionieren. Solche Zeilen sind nach einer Stunde
        # ohnehin weg, danach greift nur noch der Hash.
        (*_token_pair(token), datetime.datetime.utcnow().isoformat()),
    )
    if not row:
        return RedirectResponse("/login?error=Link+ungültig+oder+abgelaufen", status_code=302)
    await db_exec("UPDATE users SET password_hash=? WHERE id=?", (hash_pw(password), row["user_id"]))
    await _sitzungen_beenden(row["user_id"])
    await db_exec("DELETE FROM password_reset_tokens WHERE token IN (?,?)", _token_pair(token))
    return RedirectResponse("/login?success=Passwort+erfolgreich+geändert", status_code=302)


# ── Dashboard ─────────────────────────────────────────────────────────────────

@web.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, error: str = ""):
    if r := auth_redirect(request): return r
    is_admin = request.session.get("role") == "admin"
    guilds = await _guild_list(request)
    total_members = sum((g["members"] or 0) for g in guilds)
    if is_admin:
        actions = await db_rows("SELECT * FROM mod_actions ORDER BY timestamp DESC LIMIT 15")
        stats = {r["action"]: r["count"] for r in await db_rows(
            "SELECT action, COUNT(*) as count FROM mod_actions GROUP BY action"
        )}
    else:
        gids = tuple(int(g["id"]) for g in guilds)
        if gids:
            ph = ",".join("?" * len(gids))
            actions = await db_rows(
                f"SELECT * FROM mod_actions WHERE guild_id IN ({ph}) ORDER BY timestamp DESC LIMIT 15", gids
            )
            stats = {r["action"]: r["count"] for r in await db_rows(
                f"SELECT action, COUNT(*) as count FROM mod_actions WHERE guild_id IN ({ph}) GROUP BY action", gids
            )}
        else:
            actions, stats = [], {}
    token_set = await _token_configured()
    delta = datetime.datetime.utcnow() - PROCESS_START
    h, rem = divmod(int(delta.total_seconds()), 3600)
    uptime_str = f"{h}h {rem // 60}m" if h else f"{rem // 60}m"
    local_hour = datetime.datetime.now(_request_tz.get()).hour
    return templates.TemplateResponse("index.html", {
        **session(request), "request": request,
        "actions": actions, "stats": stats, "colors": ACTION_COLORS,
        "token_set": token_set, "guilds": guilds, "active": "dashboard",
        "bot_online": bot.is_ready(), "is_android": IS_ANDROID,
        "uptime_str": uptime_str,
        "total_members": total_members,
        "local_hour": local_hour,
        "error": error,
    })


# ── Settings ──────────────────────────────────────────────────────────────────

@web.get("/settings/logs", response_class=HTMLResponse)
async def logs_page(request: Request, error: str = "", success: str = ""):
    """Das Protokoll des Bots, sein Platzbedarf und der Rest auf der Platte.

    Gebaut nach dem 02.11.2026: die Platte des Servers war voll, der Bot konnte nichts
    mehr speichern, und auf der Oberflaeche stand nur "Internal Server Error". Gesucht
    wurde daraufhin im Code - der Zustand, um den es ging, war von aussen nirgends zu
    sehen. Hier steht er, zusammen mit dem Knopf, der etwas daran aendert.
    """
    if r := auth_redirect(request): return r
    # Admin-only wie die uebrigen Einstellungen: im Protokoll stehen Namen, Kennungen
    # und Fehlertexte aus allen Servern dieser Installation.
    if r := admin_redirect(request): return r
    return templates.TemplateResponse("logs.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request),
        "active": "logs",
        "stand": _logbuch.stand(),
        "zeilen": _logbuch.zeilen(300),
        "error": error, "success": success,
    })


@web.post("/settings/logs/clear")
async def logs_clear(request: Request):
    """Das Protokoll wegwerfen - und zwar wirklich, nicht nur die Anzeige."""
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    vorher = _logbuch.groesse()
    if _logbuch.leeren():
        # Die erste Zeile im frischen Protokoll sagt, warum es leer ist. Sonst steht
        # spaeter jemand davor und haelt es fuer einen Ausfall.
        print(f"[Protokoll] von {request.session.get('username') or '?'} geleert "
              f"({_logbuch.menschlich(vorher)} freigegeben)")
        return RedirectResponse(
            "/settings/logs?success=" + urllib.parse.quote_plus(
                f"Protokoll geleert — {_logbuch.menschlich(vorher)} freigegeben"),
            status_code=303)
    return RedirectResponse(
        "/settings/logs?error=" + urllib.parse.quote_plus(
            "Das Protokoll liess sich nicht leeren — fehlende Rechte auf dem "
            "Datenverzeichnis?"),
        status_code=303)


@web.get("/settings/logs/download")
async def logs_download(request: Request):
    """Das Protokoll als Datei - zum Weitergeben, ohne es abzutippen."""
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    pfad = _logbuch.datei()
    if not pfad or not pfad.exists():
        return RedirectResponse("/settings/logs?error=Kein+Protokoll+vorhanden",
                                status_code=303)
    return FileResponse(str(pfad), filename="phobos.log", media_type="text/plain")


@web.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, saved: bool = False, error: str = "", success: str = ""):
    if r := auth_redirect(request): return r
    token = await get_config("discord_token")
    masked = ("•" * 40 + token[-6:]) if token else None
    all_users = (
        await db_rows("SELECT id, username, role, created_at FROM users ORDER BY created_at")
        if request.session.get("role") == "admin" else []
    )
    current_tz = await get_config("timezone") or "Europe/Berlin"
    smtp_host = await get_config("smtp_host") or ""
    smtp_port = await get_config("smtp_port") or "587"
    smtp_user = await get_config("smtp_user") or ""
    smtp_from = await get_config("smtp_from") or ""
    base_url  = await get_config("base_url") or ""
    twitch_client_id = await get_config("twitch_client_id") or ""
    return templates.TemplateResponse("settings.html", {
        **session(request), "request": request,
        "masked": masked, "saved": saved, "token_set": bool(token),
        "users": all_users, "error": error, "success": success,
        "guilds": await _guild_list(request), "active": "settings",
        "current_tz": current_tz,
        "smtp_host": smtp_host, "smtp_port": smtp_port,
        "smtp_user": smtp_user, "smtp_from": smtp_from, "base_url": base_url,
        "twitch_client_id": twitch_client_id,
    })


@web.post("/settings")
async def settings_save(request: Request, token: str = Form(...)):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    if token.strip():
        await set_config("discord_token", token.strip())
    return RedirectResponse("/settings?saved=true", status_code=303)


@web.post("/settings/timezone")
async def settings_timezone_save(request: Request, timezone: str = Form(...)):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    try:
        ZoneInfo(timezone)
    except Exception:
        return RedirectResponse("/settings?error=Ungültige+Zeitzone", status_code=302)
    await set_config("timezone", timezone)
    return RedirectResponse("/settings?success=Zeitzone+gespeichert", status_code=302)


@web.post("/settings/app-name")
async def settings_app_name_save(request: Request, app_name: str = Form(...)):
    if r := admin_redirect(request): return r
    name = app_name.strip()[:64] or "Phobos Bot"
    await set_config("app_name", name)
    _set_app_name(name)
    return RedirectResponse("/settings?success=App-Name+gespeichert", status_code=302)


def _kontosperren(user: dict) -> list:
    """Welche Sperren fuer dieses Konto GERADE gelten - leere Liste, wenn keine.

    Es gibt zwei, und beide haengen am Konto: der zweite Faktor beim Anmelden (fuenf
    Fehlversuche, 15 Minuten) und der zweite Faktor beim Zuruecksetzen des Passworts (drei
    Fehlversuche, eine Stunde). Wer nur die eine kennt, sieht "nicht gesperrt" bei jemandem,
    der trotzdem nicht hereinkommt - deshalb stehen hier beide.

    Die abgelaufene Sperre faellt von selbst heraus: beide Hilfsfunktionen geben 0 zurueck,
    sobald der Zeitpunkt vorbei ist. In der Datenbank steht der alte Wert dann zwar noch,
    aber er gilt nicht mehr, und die Liste soll zeigen, was gilt.
    """
    sperren = []
    if minuten := _reset_sperre_minuten(user):
        sperren.append({"art": "reset", "minuten": minuten,
                        "bis": user.get("reset_locked_until") or ""})
    if minuten := _totp_lock_remaining_minutes(user):
        sperren.append({"art": "login", "minuten": minuten,
                        "bis": user.get("totp_locked_until") or ""})
    return sperren


@web.get("/users", response_class=HTMLResponse)
async def users_page(request: Request, error: str = "", success: str = ""):
    if r := admin_redirect(request): return r
    all_users = await db_rows("SELECT id, username, role, email, created_at, active, "
                              "alle_server, reset_locked_until, reset_fail_count, "
                              "totp_locked_until, totp_fail_count FROM users "
                              "ORDER BY created_at")
    for u in all_users:
        u["sperren"] = _kontosperren(u)
    token_set = await _token_configured()
    admin_count = sum(1 for u in all_users if u["role"] == "admin")
    all_guilds = [{"id": str(g.id), "name": g.name} for g in bot.guilds]
    perm_rows = await db_rows("SELECT user_id, guild_id FROM user_guild_permissions")
    user_perms: dict[int, set] = {}
    for p in perm_rows:
        user_perms.setdefault(p["user_id"], set()).add(str(p["guild_id"]))
    return templates.TemplateResponse("users.html", {
        **session(request), "request": request,
        "users": all_users, "error": error, "success": success,
        "guilds": await _guild_list(request), "token_set": token_set, "active": "users",
        "admin_count": admin_count,
        "all_guilds": all_guilds,
        "user_perms": user_perms,
    })


@web.post("/users/create")
async def users_create(request: Request, username: str = Form(...), password: str = Form(...), role: str = Form(...), next: str = "/users"):
    if r := admin_redirect(request): return r
    dest = next if next in ("/users", "/settings") else "/users"
    if len(password) < 6:
        return RedirectResponse(f"{dest}?error=Passwort+mindestens+6+Zeichen", status_code=302)
    try:
        await db_exec(
            "INSERT INTO users (username,password_hash,role) VALUES (?,?,?)",
            (username.strip(), hash_pw(password), role),
        )
    except Exception:
        return RedirectResponse(f"{dest}?error=Benutzername+bereits+vergeben", status_code=302)
    return RedirectResponse(f"{dest}?success=Benutzer+erstellt", status_code=302)


# ── Einrichtung ───────────────────────────────────────────────────────────────
# Gebaut, nachdem eine uebergebene Installation reihum an jeder Huerde haengen blieb: Token
# war drin, der Bot blieb offline, und nichts sagte warum. Das Formular fuer das Backup sitzt
# auf der Serverseite - die es ohne Verbindung gar nicht gibt. Dazu zwei Dinge, an die bei
# einer frischen Installation niemand von selbst denkt: 'admin/admin' bleibt gueltig, und ohne
# Basis-Adresse verschickt der Bot Links ohne Domain.
#
# Bewusst eine Pruefliste und kein Ablauf, der durchschleust: Schritt 3 haengt oft an einer
# anderen Person (nur wem die Discord-Anwendung gehoert, kann die Intents freigeben). Man muss
# die Seite verlassen, spaeter wiederkommen und sehen koennen, was inzwischen gruen wurde.
# Jeder Schritt prueft den echten Zustand; was sich nicht messen laesst (Bot-Design, Backup),
# bekommt einen Haken, den man selbst setzt.
_STD_ADMIN_CACHE: dict = {"at": 0.0, "wert": None}


async def _standard_admin_aktiv() -> bool:
    """Gilt beim Konto 'admin' noch das mitgelieferte Passwort 'admin'?

    Eine frische Installation legt es an, damit ueberhaupt jemand hineinkommt - und bis jetzt
    erinnerte nichts daran, es wieder loszuwerden. Die Pruefung kostet einen bcrypt-Durchlauf,
    deshalb eine Minute gemerkt: an ihr haengt die Leiste, die auf jeder Seite nachfragt.
    """
    jetzt = time.monotonic()
    if _STD_ADMIN_CACHE["wert"] is not None and jetzt - _STD_ADMIN_CACHE["at"] < 60:
        return bool(_STD_ADMIN_CACHE["wert"])
    try:
        row = await db_one("SELECT password_hash FROM users WHERE username='admin'")
        wert = bool(row and verify_pw("admin", row["password_hash"]))
    except Exception as e:
        print(f"[setup] Standard-Admin nicht pruefbar: {e}")
        wert = False
    _STD_ADMIN_CACHE.update({"at": jetzt, "wert": wert})
    return wert


async def _token_angenommen(token: str) -> bool:
    """Nimmt Discord diesen Token an? Eine einzige Abfrage, bevor er gespeichert wird.

    Im Assistenten muss der Fehler dort stehen, wo man ihn beheben kann - im Eingabefeld.
    Ohne diese Frage waere der Weg: speichern, weiterblaettern, und drei Schritte spaeter
    steht "versucht zu verbinden", waehrend in Wahrheit ein Zeichen fehlt.

    Nur eine klare Ablehnung (401) zaehlt. Ist Discord gar nicht erreichbar, wird der Token
    angenommen - sonst koennte man bei einer Stoerung ueberhaupt keinen mehr eintragen, und
    der Verbindungsschritt sagt ohnehin, was danach passiert.
    """
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
            async with s.get("https://discord.com/api/v10/users/@me",
                             headers={"Authorization": f"Bot {token}"}) as r:
                if r.status == 401:
                    return False
                return True
    except Exception as e:
        print(f"[setup] Token nicht pruefbar ({e}) - wird trotzdem gespeichert")
        return True


async def _setup_phase() -> bool:
    """Laeuft die Erst-Einrichtung noch?

    Die Einrichtung soll genau einmal auftauchen: beim ersten Start, solange das
    mitgelieferte Konto 'admin' noch gilt. Eine Installation, die laengst laeuft, darf nie
    wieder eine Einrichtungsleiste bekommen - verschwindet dort einmal ein Token, ist das ein
    Vorfall und keine Einrichtung, und eine Leiste, die zum Einrichten auffordert, schickt
    genau in die falsche Richtung.

    Deshalb wird beim allerersten Nachsehen einmal entschieden und in die Konfiguration
    geschrieben; danach wird nur noch von dort gelesen. Auf einer bestehenden Installation
    faellt die Entscheidung also auf "nein" - dort gilt 'admin'/'admin' schon lange nicht
    mehr. Erst wenn jeder Schritt erledigt ist, wird die Phase geschlossen (in _setup_offen).
    """
    wert = await get_config("setup_phase")
    if wert not in ("0", "1"):
        wert = "1" if await _standard_admin_aktiv() else "0"
        await set_config("setup_phase", wert)
        print(f"[setup] Erst-Einrichtung: {'laeuft' if wert == '1' else 'nicht noetig'}")
    return wert == "1"


async def _setup_haken(key: str) -> bool:
    """Ein Schritt, den nur der Mensch davor als erledigt erklaeren kann."""
    return (await get_config(f"setup_ok_{key}") or "") == "1"


async def _setup_schritte(request: Request) -> list:
    """Die Einrichtung als Liste - jeder Schritt mit seinem echten Zustand.

    Reihenfolge ist Absicht und nicht beliebig: ohne eigenes Konto meldet man sich noch als
    'admin' an, ohne Token verbindet nichts, ohne Verbindung gibt es weder Design noch
    Einladung, und ohne Server kein Backup.
    """
    tr = get_tr(request.session.get("lang", "de"))
    token_da = await _token_configured()
    verbunden = bot.is_ready()
    fehler = _bot_fehler_anzeige()
    guilds = bot.guilds if verbunden else []
    basis = await link_base_url()

    grund_verbindung = ""
    if not verbunden:
        if not token_da:
            grund_verbindung = tr["setup_v_kein_token"]
        elif fehler.get("key"):
            grund_verbindung = tr.get(fehler["key"], "")
            if fehler.get("detail"):
                grund_verbindung += " " + fehler["detail"]
        else:
            grund_verbindung = tr["setup_v_wartet"]

    erste_gilde = str(guilds[0].id) if guilds else ""
    # Schritt 1 hat zwei Gesichter. Der Normalfall: man sitzt selbst im mitgelieferten
    # 'admin' - dann wird dieselbe Zeile auf den eigenen Namen umgeschrieben. Der seltene
    # Fall: es gibt schon ein eigenes Konto, 'admin' steht aber noch daneben - dann ist
    # nichts umzubenennen, die alte Zeile muss weg.
    std_admin = await _standard_admin_aktiv()
    admin_zeile = await db_one("SELECT id FROM users WHERE username='admin'") if std_admin else None
    selbst = bool(admin_zeile) and admin_zeile["id"] == request.session.get("user_id")
    schritte = [
        {"key": "profil", "titel": tr["setup_s_profil"],
         "text": tr["setup_t_profil_fremd"] if (std_admin and not selbst)
                 else tr["setup_t_profil"],
         "fertig": not std_admin, "pflicht": True,
         "formular": "profil" if selbst else None, "entfernen": std_admin and not selbst},
        # Der Token wird im Fenster selbst eingetragen, nicht auf der Token-Seite: ein
        # Einrichtungsschritt, der einen woanders hinschickt, ist keiner.
        {"key": "token", "titel": tr["setup_s_token"], "text": tr["setup_t_token"],
         "fertig": token_da, "pflicht": True,
         "formular": None if token_da else "token"},
        {"key": "verbindung", "titel": tr["setup_s_verbindung"],
         "text": tr["setup_t_verbindung"], "fertig": verbunden, "pflicht": True,
         "grund": grund_verbindung, "ziel": "/settings/tokens", "knopf": tr["setup_k_hilfe"]},
        {"key": "design", "titel": tr["setup_s_design"], "text": tr["setup_t_design"],
         "fertig": await _setup_haken("design"), "pflicht": False, "braucht": verbunden,
         "ziel": "/bot/design", "knopf": tr["setup_k_design"], "haken": True},
        {"key": "server", "titel": tr["setup_s_server"], "text": tr["setup_t_server"],
         "fertig": bool(guilds), "pflicht": True, "braucht": verbunden,
         "ziel": "/servers", "knopf": tr["setup_k_server"]},
        {"key": "backup", "titel": tr["setup_s_backup"], "text": tr["setup_t_backup"],
         "fertig": await _setup_haken("backup"), "pflicht": False, "braucht": bool(guilds),
         "ziel": f"/servers/{erste_gilde}?tab=config" if erste_gilde else "/servers",
         "knopf": tr["setup_k_backup"], "haken": True, "frage": True},
        {"key": "adresse", "titel": tr["setup_s_adresse"], "text": tr["setup_t_adresse"],
         "fertig": bool(basis), "pflicht": True,
         "ziel": "/settings", "knopf": tr["setup_k_adresse"]},
        {"key": "smtp", "titel": tr["setup_s_smtp"], "text": tr["setup_t_smtp"],
         "fertig": await smtp_bereit() or await _setup_haken("smtp"), "pflicht": False,
         "ziel": "/settings/smtp", "knopf": tr["setup_k_smtp"], "haken": True},
        {"key": "sprache", "titel": tr["setup_s_sprache"], "text": tr["setup_t_sprache"],
         "fertig": await _setup_haken("sprache"), "pflicht": False,
         "ziel": "/profile", "knopf": tr["setup_k_sprache"], "haken": True},
    ]
    # "braucht" heisst: der Schritt davor fehlt noch. Dann steht der Schritt zwar da - man
    # soll sehen, was kommt -, aber ohne Knopf, der ins Leere fuehrt.
    for s in schritte:
        s["gesperrt"] = not s["fertig"] and not s.get("braucht", True)
    return schritte


async def _setup_offen(request: Request) -> int:
    """Wieviele Pflichtschritte noch offen sind. Fuer die Leiste im Kopf.

    Ausserhalb der Erst-Einrichtung immer 0 - und sobald wirklich jeder Schritt erledigt ist
    (auch die selbst gesetzten Haken), wird die Phase geschlossen. Die Pflichtschritte allein
    genuegen dafuer nicht: sonst verschwaende der Eintrag in der Leiste, bevor man bei Design,
    Backup, E-Mail und Sprache ueberhaupt vorbeigekommen ist.
    """
    try:
        if not await _setup_phase():
            return 0
        schritte = await _setup_schritte(request)
        if all(s["fertig"] for s in schritte):
            await set_config("setup_phase", "0")
            print("[setup] Erst-Einrichtung abgeschlossen")
            return 0
        return sum(1 for s in schritte if s["pflicht"] and not s["fertig"])
    except Exception as e:
        print(f"[setup] Zustand nicht ermittelbar: {e}")
        return 0


@web.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request, error: str = "", success: str = "",
                     schritt: int = 0):
    if r := admin_redirect(request): return r
    schritte = await _setup_schritte(request)
    # 'offen' entscheidet auch darueber, ob das Fenster ein Kreuz bekommt. Ausserhalb der
    # Erst-Einrichtung muss es eines haben: wem spaeter einmal der Token abhanden kommt, der
    # ruft hier vielleicht nach, und ein Fenster ohne Ausweg waere dann eine Falle - die
    # laufende Installation ist ja laengst eingerichtet.
    phase = await _setup_phase()
    offen = sum(1 for s in schritte if s["pflicht"] and not s["fertig"]) if phase else 0
    # Wo der Assistent aufschlaegt. Seite 0 ist das Willkommen, 1..n die Schritte, n+1 das
    # Ende. Hat noch niemand irgendetwas erledigt, faengt er vorne an; kommt man nach einem
    # gespeicherten Schritt zurueck, steht er beim naechsten offenen - sonst muesste man sich
    # jedes Mal wieder durchklicken.
    # Das Willkommen kommt, solange Schritt 1 offen ist - das ist das verlaessliche Zeichen
    # fuer "zum ersten Mal hier". An "noch gar nichts erledigt" darf es nicht haengen: die
    # Basis-Adresse erkennt sich oft von selbst, und dann waere das Willkommen nie zu sehen.
    erste_offen = next((i for i, s in enumerate(schritte, 1) if not s["fertig"]), len(schritte) + 1)
    start = 0 if not schritte[0]["fertig"] else erste_offen
    # Kommt eine Meldung von einem bestimmten Schritt zurueck (abgelehnter Token), gehoert
    # sie an genau diesen - sonst stuende der Fehler ueber einer anderen Frage.
    # n+1 ist die Abschlussseite - ein uebersprungener letzter Schritt landet dort.
    if 1 <= schritt <= len(schritte) + 1:
        start = schritt
    # Beenden darf, wer sein eigenes Konto eingerichtet hat - Schritt 1. Alles andere
    # laesst sich nachholen, das nicht: solange 'admin'/'admin' gilt, fuehrt der Ausgang
    # auf ein Dashboard, in das jeder hineinkommt, der dieses Projekt kennt. Ausserhalb
    # der Erst-Einrichtung gibt es den Knopf immer (dort ist nichts einzurichten).
    darf_zu = (not phase) or schritte[0]["fertig"]
    return templates.TemplateResponse("setup.html", {
        **session(request), "request": request, "active": "setup",
        "schritte": schritte, "error": error, "success": success, "offen": offen,
        "start": start, "darf_zu": darf_zu,
    })


@web.get("/api/setup-offen")
async def api_setup_offen(request: Request):
    """Fuer die Leiste im Kopf. Nur fuer Admins - ein Moderator kann keinen dieser Schritte
    ausfuehren, und die Zahl waere fuer ihn nur ein Schild ohne Tuer."""
    if request.session.get("role") != "admin":
        return JSONResponse({"offen": 0, "phase": False})
    offen = await _setup_offen(request)
    # phase sagt der Seitenleiste, ob der Eintrag "Einrichtung" ueberhaupt gezeigt wird.
    # Auch das laeuft ueber diese Abfrage und nicht ueber den Vorlagenkontext - sonst muesste
    # es jede Route mitgeben, und die eine, die es vergisst, laesst den Eintrag verschwinden.
    return JSONResponse({"offen": offen, "phase": await _setup_phase()})


@web.post("/setup/profil")
async def setup_profil(request: Request, username: str = Form(...), password: str = Form(...),
                       pw_confirm: str = Form(...), email_addr: str = Form("")):
    """Macht aus dem mitgelieferten 'admin' das eigene Konto - dieselbe Zeile, neuer Name.

    Zuerst stand hier: zweites Konto anlegen, 'admin' abschalten, neu anmelden. Umbenennen ist
    besser. An der Zeile haengen Freigaben, Token-Zuordnungen und die laufende Sitzung; bleibt
    die Nummer dieselbe, bleibt all das gueltig, es liegt keine zweite Zeile herum, die
    niemand mehr braucht, und man muss sich nicht abmelden, um bei Schritt 2 weiterzumachen.
    Der Rang ist schon 'admin' - das Konto bleibt also das Admin-Konto, nur eben unter dem
    eigenen Namen.

    Fremde Sitzungen auf diesem Konto enden trotzdem, die eigene nicht: wer 'admin'/'admin'
    kannte, sass vielleicht schon drin, und ein neues Passwort allein wirft ihn nicht raus.
    """
    if r := admin_redirect(request): return r
    name = username.strip()
    if len(name) < 3:
        return RedirectResponse("/setup?schritt=1&error=Benutzername+mindestens+3+Zeichen",
                                status_code=302)
    if name.lower() == "admin":
        return RedirectResponse("/setup?schritt=1&error=Bitte+einen+anderen+Namen+als+admin",
                                status_code=302)
    if len(password) < 6:
        return RedirectResponse("/setup?schritt=1&error=Passwort+mindestens+6+Zeichen", status_code=302)
    if password != pw_confirm:
        return RedirectResponse("/setup?schritt=1&error=Passwörter+stimmen+nicht+überein",
                                status_code=302)

    zeile = await db_one("SELECT id FROM users WHERE username='admin'")
    if not zeile:
        return RedirectResponse("/setup?schritt=1&error=Das+Konto+admin+gibt+es+nicht+mehr",
                                status_code=302)
    if zeile["id"] != request.session.get("user_id"):
        # Man sitzt in einem anderen Konto: dann ist hier nichts umzubenennen, sondern das
        # alte 'admin' zu entfernen - dafuer gibt es /setup/admin-entfernen.
        return RedirectResponse("/setup?schritt=1&error=Dafür+musst+du+als+admin+angemeldet+sein",
                                status_code=302)
    belegt = await db_one("SELECT id FROM users WHERE lower(username)=? AND id!=?",
                          (name.lower(), zeile["id"]))
    if belegt:
        return RedirectResponse("/setup?schritt=1&error=Benutzername+bereits+vergeben", status_code=302)
    try:
        if email_addr.strip():
            await db_exec("UPDATE users SET username=?, password_hash=?, email=? WHERE id=?",
                          (name, hash_pw(password), email_addr.strip(), zeile["id"]))
        else:
            await db_exec("UPDATE users SET username=?, password_hash=? WHERE id=?",
                          (name, hash_pw(password), zeile["id"]))
    except Exception as e:
        print(f"[setup] Konto liess sich nicht umbenennen: {e}")
        return RedirectResponse("/setup?schritt=1&error=Benutzername+bereits+vergeben", status_code=302)

    await _sitzungen_beenden(zeile["id"], ausser_sid=request.session.get("sid", ""))
    request.session["username"] = name
    _STD_ADMIN_CACHE.update({"at": 0.0, "wert": None})
    print(f"[setup] Konto 'admin' heisst jetzt '{name}'")
    return RedirectResponse("/setup?success=Konto+übernommen", status_code=302)


@web.post("/setup/admin-entfernen")
async def setup_admin_entfernen(request: Request):
    """Entfernt das mitgelieferte 'admin', wenn man schon ein eigenes Konto hat.

    Der seltene Weg: jemand hat sich sein Konto von Hand angelegt und 'admin' steht noch
    daneben - mit dem Passwort, das jeder kennt. Umbenennen geht dann nicht mehr, also weg
    damit. Was an Rechten an der Zeile hing, geht mit ihr (dieselbe Begruendung wie bei
    /users/delete): liegengebliebene Zuordnungen bekaemen beim Einspielen einer Sicherung
    wieder einen Besitzer.
    """
    if r := admin_redirect(request): return r
    zeile = await db_one("SELECT id FROM users WHERE username='admin'")
    if not zeile:
        return RedirectResponse("/setup", status_code=302)
    if zeile["id"] == request.session.get("user_id"):
        return RedirectResponse("/setup?schritt=1&error=Das+ist+dein+eigenes+Konto", status_code=302)
    try:
        await _sitzungen_beenden(zeile["id"])
        await db_exec("DELETE FROM user_guild_permissions WHERE user_id=?", (zeile["id"],))
        await db_exec("DELETE FROM bot_token_users WHERE user_id=?", (zeile["id"],))
        await db_exec("DELETE FROM users WHERE id=?", (zeile["id"],))
        print("[setup] mitgeliefertes Konto 'admin' entfernt")
    except Exception as e:
        print(f"[setup] 'admin' liess sich nicht entfernen: {e}")
        return RedirectResponse("/setup?schritt=1&error=Konto+konnte+nicht+entfernt+werden",
                                status_code=302)
    _STD_ADMIN_CACHE.update({"at": 0.0, "wert": None})
    return RedirectResponse("/setup?schritt=1&success=Konto+admin+entfernt", status_code=302)


@web.post("/setup/haken/{key}")
async def setup_haken_setzen(request: Request, key: str, zurueck: str = Form(""),
                             seite: str = Form("")):
    """Haken an einem Schritt, der sich nicht messen laesst - oder der uebersprungen wird.

    'seite' ist die Nummer des Schrittes, von dem der Knopf kam. Ohne sie faengt der
    Assistent danach beim ersten offenen Schritt an - und wer bei Schritt 8 "Ueberspringen"
    drueckt, landete dann bei Schritt 3. Uebersprungen heisst: weiter, nicht zurueck.
    """
    if r := admin_redirect(request): return r
    if key not in ("design", "backup", "smtp", "sprache"):
        return RedirectResponse("/setup", status_code=302)
    await set_config(f"setup_ok_{key}", "0" if zurueck else "1")
    nr = int(seite) if seite.isdigit() else 0
    if not nr:
        return RedirectResponse("/setup", status_code=302)
    # Haken weg: beim Schritt bleiben. Haken gesetzt: der naechste ist dran.
    return RedirectResponse(f"/setup?schritt={nr if zurueck else nr + 1}", status_code=302)


@web.post("/users/role/{user_id}")
async def users_role(request: Request, user_id: int, role: str = Form(...),
                     next: str = Form("/users"), rang: str = Form("")):
    """Setzt den Rang eines Kontos.

    Vier Stufen, aus zwei Fragen zusammengesetzt - wie weit (alle Server oder nur die
    freigegebenen) und wie hoch (Admin oder Moderator):

        master_admin  role='admin'                     alles, auch Einstellungen und Token
        master_mod    role='moderator', alle_server=1  Moderator auf jedem Server
        server        role='moderator', alle_server=0  nur freigegebene Server

    Ob jemand auf einem freigegebenen Server Admin oder Moderator ist, haengt an der
    Freigabe selbst (user_guild_permissions.is_admin) und wird dort eingestellt - das
    kann je Server verschieden sein und gehoert deshalb nicht ans Konto.

    `rang` ist der neue Weg, `role` bleibt fuer die alten Knoepfe bestehen.
    """
    if r := admin_redirect(request): return r
    dest = next if (next == "/users" or next.startswith("/servers/")) else "/users"
    sep = "&" if "?" in dest else "?"
    if rang:
        if rang not in ("master_admin", "master_mod", "server"):
            return RedirectResponse(f"{dest}{sep}error=Ungültiger+Rang", status_code=302)
        role = "admin" if rang == "master_admin" else "moderator"
    if role not in ("admin", "moderator"):
        return RedirectResponse(f"{dest}{sep}error=Ungültige+Rolle", status_code=302)
    if role == "moderator":
        other_admins = await db_one(
            "SELECT COUNT(*) as c FROM users WHERE role='admin' AND id!=?", (user_id,)
        )
        if not other_admins or other_admins.get("c", 0) == 0:
            return RedirectResponse(f"{dest}{sep}error=Letzter+Admin+kann+nicht+herabgestuft+werden", status_code=302)
    if role == "admin":
        # Ein Admin ist nie "nur auf manchen Servern" - das Flag waere dort ohne Wirkung
        # und tauchte beim Herabstufen stillschweigend wieder auf.
        alle = 0
    elif rang:
        alle = 1 if rang == "master_mod" else 0
    else:
        # Aufruf ohne Rang (die aelteren Knoepfe schicken nur role): dann ist ueber die
        # Reichweite nichts gesagt worden, also bleibt sie, wie sie war. Sonst kippte
        # jeder solche Aufruf einen Master-Moderator still auf "nur freigegebene Server".
        vorher = await db_one("SELECT alle_server FROM users WHERE id=?", (user_id,))
        alle = (vorher or {}).get("alle_server", 0) or 0
    await db_exec("UPDATE users SET role=?, alle_server=? WHERE id=?", (role, alle, user_id))
    return RedirectResponse(f"{dest}{sep}success=Rolle+geändert", status_code=302)


@web.post("/users/delete/{user_id}")
async def users_delete(request: Request, user_id: int, next: str = "/users"):
    if r := admin_redirect(request): return r
    dest = next if next in ("/users", "/settings") else "/users"
    is_self = user_id == request.session.get("user_id")
    if is_self:
        other_admins = await db_one(
            "SELECT COUNT(*) as c FROM users WHERE role='admin' AND id!=?", (user_id,)
        )
        if not other_admins or other_admins.get("c", 0) == 0:
            return RedirectResponse(f"{dest}?error=Letzter+Admin+kann+nicht+gelöscht+werden", status_code=302)
    # Was an Rechten am Konto hing, geht mit ihm. Bleiben die Zeilen liegen, sind sie
    # nicht nur Muell: beim Einspielen einer Sicherung werden sie wieder jemandem
    # zugeordnet - siehe die Zuordnung in _restore_backup.
    await db_exec("DELETE FROM user_guild_permissions WHERE user_id=?", (user_id,))
    await db_exec("DELETE FROM bot_token_users WHERE user_id=?", (user_id,))
    await db_exec("DELETE FROM users WHERE id=?", (user_id,))
    if is_self:
        request.session.clear()
        return RedirectResponse("/login?success=Konto+gelöscht", status_code=302)
    return RedirectResponse(f"{dest}?success=Benutzer+gelöscht", status_code=302)


@web.post("/users/{user_id}/guilds")
async def users_guilds_save(request: Request, user_id: int):
    if r := admin_redirect(request): return r
    form = await request.form()
    guild_ids = form.getlist("guild_ids")
    valid_ids = {str(g.id) for g in bot.guilds}
    # An der Freigabe haengen zwei Einstellungen, die hier gar nicht zur Debatte stehen:
    # ob jemand auf diesem Server Admin ist, und welche Reiter er sieht. Diese Liste
    # entscheidet nur ueber das OB - also vorher merken und fuer die Server, die bleiben,
    # wieder einsetzen. Ohne das verlor ein Haken auf "Server-Admin" (und jede
    # Reitereinschraenkung) beim naechsten Speichern dieser Liste stillschweigend.
    vorher = {
        r["guild_id"]: (r["is_admin"], r["allowed_tabs"])
        for r in await db_rows(
            "SELECT guild_id, is_admin, allowed_tabs FROM user_guild_permissions "
            "WHERE user_id=?", (user_id,))
    }
    await db_exec("DELETE FROM user_guild_permissions WHERE user_id=?", (user_id,))
    for gid in guild_ids:
        if gid in valid_ids:
            is_admin, tabs = vorher.get(gid, (0, ""))
            await db_exec(
                "INSERT OR IGNORE INTO user_guild_permissions "
                "(user_id, guild_id, is_admin, allowed_tabs) VALUES (?,?,?,?)",
                (user_id, gid, is_admin, tabs or ""),
            )
    return RedirectResponse("/users?success=Serverrechte+gespeichert", status_code=302)


@web.post("/users/{user_id}/set-password")
async def users_set_password(request: Request, user_id: int, new_pw: str = Form(...)):
    if r := admin_redirect(request): return r
    if len(new_pw) < 6:
        return RedirectResponse("/users?error=Passwort+mindestens+6+Zeichen", status_code=302)
    await db_exec("UPDATE users SET password_hash=? WHERE id=?", (hash_pw(new_pw), user_id))
    weg = await _sitzungen_beenden(user_id)
    hinweis = "Passwort+geändert"
    if weg:
        hinweis += f",+{weg}+Anmeldung(en)+beendet"
    return RedirectResponse(f"/users?success={hinweis}", status_code=302)


@web.post("/users/{user_id}/unlock")
async def users_unlock(request: Request, user_id: int):
    """Beide Sperren eines Kontos sofort aufheben.

    Der Weg ueber das Warten gibt es weiterhin; das hier ist der Weg fuer den Fall, dass
    jemand sich vertippt hat und nicht eine Stunde lang ausgesperrt bleiben soll. Die
    Fehlerzaehler gehen mit auf null - sonst steht derjenige nach einem einzigen weiteren
    Vertipper sofort wieder vor derselben Sperre.
    """
    if r := admin_redirect(request): return r
    user = await db_one("SELECT * FROM users WHERE id=?", (user_id,))
    if not user:
        return RedirectResponse("/users?error=Benutzer+nicht+gefunden", status_code=302)
    if not _kontosperren(user):
        return RedirectResponse("/users?error=Für+dieses+Konto+gilt+keine+Sperre",
                                status_code=302)
    await db_exec(
        "UPDATE users SET reset_fail_count=0, reset_locked_until=NULL, "
        "totp_fail_count=0, totp_locked_until=NULL WHERE id=?", (user_id,))
    # Im Protokoll, weil hier jemand eine Schutzmassnahme von Hand abraeumt: wer das war
    # und fuer wen, gehoert festgehalten.
    print(f"[users] Sperre für '{user['username']}' (id {user_id}) aufgehoben von "
          f"'{request.session.get('username')}'")
    return RedirectResponse("/users?success=Sperre+aufgehoben", status_code=302)


@web.post("/users/{user_id}/toggle-active")
async def users_toggle_active(request: Request, user_id: int):
    if r := admin_redirect(request): return r
    if user_id == request.session.get("user_id"):
        return RedirectResponse("/users?error=Eigenes+Konto+kann+nicht+deaktiviert+werden", status_code=302)
    user = await db_one("SELECT active FROM users WHERE id=?", (user_id,))
    if not user:
        return RedirectResponse("/users?error=Benutzer+nicht+gefunden", status_code=302)
    new_active = 0 if user.get("active", 1) else 1
    await db_exec("UPDATE users SET active=? WHERE id=?", (new_active, user_id))
    return RedirectResponse(f"/users?success={'Konto+aktiviert' if new_active else 'Konto+deaktiviert'}", status_code=302)


def _cgroup_ram() -> tuple[int, int | None] | None:
    """Return (used_bytes, limit_bytes) from THIS container's own cgroup memory accounting, or
    None if the cgroup files aren't readable at all (not running in a container, or some other
    reason). limit_bytes is None when the container has no memory limit configured (cgroup v2's
    "max" / v1's near-2**63 no-limit sentinel) - used_bytes is still returned in that case,
    since cgroups track actual usage independently of whether a cap is set. Confirmed live: a
    container with no configured memory limit (`docker inspect` showing HostConfig.Memory=0)
    still has a perfectly readable, meaningful memory.current - discarding it just because
    there's no memory.max to divide it by (the previous behavior here) meant get_system_stats()
    fell all the way back to psutil's HOST-wide numbers, which look identical across every
    container running on the same machine regardless of each one's actual own footprint."""
    NO_LIMIT = 2 ** 62
    # cgroups v2 (modern Docker / systemd)
    try:
        raw_limit = Path("/sys/fs/cgroup/memory.max").read_text().strip()
        used = int(Path("/sys/fs/cgroup/memory.current").read_text().strip())
        limit = None if raw_limit == "max" else int(raw_limit)
        if limit is None or 0 < limit < NO_LIMIT:
            return used, limit
    except Exception:
        pass
    # cgroups v1 (older Docker)
    try:
        limit = int(Path("/sys/fs/cgroup/memory/memory.limit_in_bytes").read_text().strip())
        used  = int(Path("/sys/fs/cgroup/memory/memory.usage_in_bytes").read_text().strip())
        if 0 < limit < NO_LIMIT:
            return used, limit
        if limit >= NO_LIMIT:
            return used, None
    except Exception:
        pass
    return None


def _proc_stats():
    """Fallback for get_system_stats() when psutil isn't available (Android/Chaquopy has no
    prebuilt wheel and no C toolchain to build it) - reads the same /proc files psutil itself
    reads on Linux under the hood, so this is genuine system data, not an approximation. Returns
    None if /proc isn't readable (SELinux policy on some Android builds/versions could plausibly
    block even these aggregate, no-other-app-info files - degrades to the 0-fallback if so)."""
    try:
        meminfo = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            meminfo[key] = int(rest.strip().split()[0])  # value is in kB
        total_kb = meminfo["MemTotal"]
        # MemAvailable is the modern, accurate "how much can actually be freed for use" figure
        # (kernel 3.14+) - MemFree alone undercounts reclaimable cache/buffers as "used".
        avail_kb = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
        used_kb = total_kb - avail_kb

        def _cpu_sample():
            fields = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
            nums = [int(x) for x in fields]
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)  # idle + iowait
            return sum(nums), idle

        total1, idle1 = _cpu_sample()
        time.sleep(0.1)
        total2, idle2 = _cpu_sample()
        total_delta = total2 - total1
        cpu_pct = round((1 - (idle2 - idle1) / total_delta) * 100, 1) if total_delta > 0 else 0

        rss_kb = 0
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                rss_kb = int(line.split()[1])
                break

        return {
            "cpu": cpu_pct,
            "ram_used": used_kb // 1024,
            "ram_total": total_kb // 1024,
            "ram_pct": round(used_kb / total_kb * 100, 1) if total_kb else 0,
            "proc_ram": rss_kb // 1024,
        }
    except Exception:
        return None


def _os_display_string() -> str:
    # platform.system()/release() report the LINUX KERNEL underneath Android (e.g. "Linux
    # 3.18.19"), which is technically accurate but reads like some ancient generic Linux distro
    # rather than "this is a phone" - confusing on the Bot-Info page (confirmed live: exactly
    # this confusion, on exactly this device). Chaquopy exposes the real Android APIs via its
    # `java` bridge module (not importable outside Chaquopy, hence the local import + IS_ANDROID
    # gate) - android.os.Build.VERSION.RELEASE is the actual Android version string ("6.0" etc.).
    if IS_ANDROID:
        try:
            from java import jclass
            version = jclass("android.os.Build$VERSION").RELEASE
            return f"Android {version}"
        except Exception:
            return "Android"
    return f"{platform.system()} {platform.release()}"


def get_system_stats() -> dict:
    uptime = datetime.datetime.utcnow() - PROCESS_START
    h, rem = divmod(int(uptime.total_seconds()), 3600)
    m, s = divmod(rem, 60)

    # 0 rather than None for all four - the template does numeric comparisons/min() on these
    # (e.g. `{% if stats.cpu > 80 %}`) that would raise on None instead of just rendering "0%".
    cpu = ram_used = ram_total = ram_pct = proc_ram = 0
    if psutil:
        proc = psutil.Process()
        cg = _cgroup_ram()
        if cg:
            used, limit = cg
            ram_used = used // (1024 ** 2)
            if limit is not None:
                ram_total = limit // (1024 ** 2)
                ram_pct   = round(used / limit * 100, 1)
            else:
                # No memory limit configured for this container - the host's total is the
                # practical ceiling, but ram_used stays THIS container's own actual usage
                # (not the host's aggregate, which would look identical for every container
                # on the same machine regardless of what each one is actually doing).
                vm = psutil.virtual_memory()
                ram_total = vm.total // (1024 ** 2)
                ram_pct   = round(used / vm.total * 100, 1) if vm.total else 0
        else:
            vm = psutil.virtual_memory()
            ram_used  = vm.used  // (1024 ** 2)
            ram_total = vm.total // (1024 ** 2)
            # vm.percent and vm.used use different internal definitions of "used" memory
            # (percent factors in reclaimable cache/buffers differently) - they can disagree
            # by a percentage point or more on a real host, looking inconsistent side by side
            # on the same card. Deriving the percentage from the exact same used/total shown
            # here keeps the bar and the numbers in agreement.
            ram_pct   = round(vm.used / vm.total * 100, 1) if vm.total else 0
        cpu = psutil.cpu_percent(interval=0.1)
        proc_ram = proc.memory_info().rss // (1024 ** 2)
    else:
        fallback = _proc_stats()
        if fallback:
            cpu, ram_used, ram_total, ram_pct, proc_ram = (
                fallback["cpu"], fallback["ram_used"], fallback["ram_total"],
                fallback["ram_pct"], fallback["proc_ram"],
            )

    return {
        "cpu": cpu,
        "ram_used": ram_used,
        "ram_total": ram_total,
        "ram_pct": ram_pct,
        "proc_ram": proc_ram,
        "uptime": f"{h}h {m}m {s}s",
        "latency": round(bot.latency * 1000, 1) if bot.is_ready() else None,
        "guild_count": len(bot.guilds),
        "member_count": sum(g.member_count or 0 for g in bot.guilds),
        "hostname": platform.node(),
        "os": _os_display_string(),
        "python": platform.python_version(),
    }


def get_invite_url() -> str:
    cid = bot.application_id or (bot.user.id if bot.user else None)
    if cid:
        return (f"https://discord.com/api/oauth2/authorize"
                f"?client_id={cid}&permissions=8&scope=bot%20applications.commands")
    return ""


# ── Bot Design ────────────────────────────────────────────────────────────────

def _avatar_data_uri(content: bytes) -> str:
    """Discord nimmt das SERVER-Profilbild nur als Data-URI entgegen, nicht als rohe Bytes wie
    beim Kontobild. Der Typ muss stimmen, sonst kommt 400 zurueck - also aus den ersten Bytes
    lesen statt dem Dateinamen zu glauben (der kann alles behaupten)."""
    if content[:8] == b"\x89PNG\r\n\x1a\n":
        mime = "image/png"
    elif content[:3] == b"\xff\xd8\xff":
        mime = "image/jpeg"
    elif content[:6] in (b"GIF87a", b"GIF89a"):
        mime = "image/gif"
    elif content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise ValueError("Unbekanntes Bildformat")
    return f"data:{mime};base64," + base64.b64encode(content).decode("ascii")


async def _set_guild_avatar(instance, guild_id: int, data_uri: Optional[str]) -> None:
    """Das Profilbild NUR auf diesem einen Server setzen (data_uri=None nimmt es wieder weg,
    dann gilt dort wieder das Kontobild).

    Warum zu Fuss und nicht ueber discord.py: die hier gebuendelte 2.3.2 ist von 2023, ihr
    Member.edit() kennt nur nick/mute/deafen/roles/voice_channel/timed_out_until - kein
    avatar. Die Discord-API kann es inzwischen sehr wohl: "Modify Current Member"
    (PATCH /guilds/{id}/members/@me) nimmt nick, avatar, banner und bio. Ob Discord das auch
    BOTS erlaubt oder nur Nitro-Konten, steht nirgends - der Aufruf sagt es. Deshalb faengt
    der Aufrufer HTTPException ab und zeigt Discords Antwort im Klartext an, statt sie zu
    verschlucken."""
    from discord.http import Route
    route = Route("PATCH", "/guilds/{guild_id}/members/@me", guild_id=guild_id)
    await instance.http.request(route, json={"avatar": data_uri})


@web.get("/bot/design", response_class=HTMLResponse)
async def bot_design_page(request: Request, guild_id: str = "", success: str = "", error: str = ""):
    if r := auth_redirect(request): return r
    # Ohne diese Pruefung reicht ein getippter guild_id in der Adresszeile, um Name, Bild und
    # Spitzname eines fremden Servers zu sehen - und ueber "andere_server" gleich die Namen
    # aller weiteren Server, auf denen dieses Bot-Konto laeuft.
    if guild_id and not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    token_set = await _token_configured()
    try:
        target = bot._bot_for_guild(int(guild_id)) if guild_id else None
    except (ValueError, TypeError):
        target = None
    if target is None:
        ready = bot._ready_bots()
        target = ready[0] if ready else None
    current_name = target.user.name if target and target.user else None
    current_avatar = str(target.user.display_avatar.url) if target and target.user else None
    bot_online = target is not None and target.is_ready()
    # Traegt der Bot auf DIESEM Server ein eigenes Bild? display_avatar wuerde es zwar
    # mitliefern, aber nur guild_avatar verraet, ob es wirklich ein Server-Bild ist - und
    # genau davon haengt ab, ob der Zuruecksetzen-Knopf ueberhaupt etwas zu tun haette.
    hat_server_avatar = False
    # Auf WIE VIELEN Servern laeuft dieses Bot-Konto? Davon haengt alles ab: bedient der
    # Token nur diesen einen Server, ist sein Kontoname ohnehin nur hier zu sehen, und die
    # Warnung "das gilt ueberall" waere schlicht falsch - genau das wurde gemeldet ("dieser
    # design ist nur führ diesen dc"). Erst wenn sich mehrere Server ein Konto teilen, wird
    # der Unterschied zwischen Kontoname und Spitzname ueberhaupt zum Thema.
    andere_server = []
    if target:
        try:
            andere_server = [g.name for g in target.guilds if str(g.id) != str(guild_id)]
        except Exception:
            andere_server = []
    # Der Name auf DIESEM Server. Ein Spitzname gilt nur hier - gebraucht wird er aber nur,
    # wenn das Konto auch anderswo auftaucht.
    current_nick = None
    if target and guild_id:
        try:
            g = target.get_guild(int(guild_id))
            current_nick = g.me.nick if g and g.me else None
            if g and g.me and g.me.guild_avatar:
                current_avatar = str(g.me.guild_avatar.url)
                hat_server_avatar = True
        except (ValueError, TypeError, AttributeError):
            current_nick = None
    return templates.TemplateResponse("bot_design.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": token_set,
        "active": "bot_design_" + guild_id if guild_id else "bot_design",
        "success": success, "error": error,
        "current_name": current_name, "current_avatar": current_avatar,
        "current_nick": current_nick,
        "hat_server_avatar": hat_server_avatar,
        "andere_server": andere_server,
        "bot_online": bot_online, "guild_id": guild_id,
        "enabled_features": await _get_enabled_features(guild_id) if guild_id else None,
        "user_allowed_tabs": await _viewer_allowed_tabs(request, guild_id) if guild_id else None,
        "plugin_nav": await _plugin_nav(guild_id) if guild_id else None,
    })


@web.post("/bot/design")
async def bot_design_save(
    request: Request,
    bot_name: str = Form(""),
    bot_nick: str = Form(""),
    guild_id: str = Form(""),
    avatar_reset: str = Form(""),
    avatar: UploadFile = File(None),
):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    try:
        target = bot._bot_for_guild(int(guild_id)) if guild_id else None
    except (ValueError, TypeError):
        target = None
    if target is None:
        ready = bot._ready_bots()
        target = ready[0] if ready else None
    redirect_base = f"/bot/design?guild_id={guild_id}&" if guild_id else "/bot/design?"
    if not target or not target.is_ready():
        return RedirectResponse(f"{redirect_base}error=Bot+ist+offline", status_code=302)
    try:
        geaendert = False
        # Zuerst der Spitzname: der gilt nur auf DIESEM Server und wirkt sofort, ohne dass
        # Discord irgendetwas an anderen Servern anfasst. Ein leeres Feld setzt ihn zurueck,
        # dann heisst der Bot dort wieder wie sein Konto.
        if guild_id:
            g = target.get_guild(int(guild_id))
            if g and g.me:
                gewuenscht = bot_nick.strip()[:32] or None
                if gewuenscht != g.me.nick:
                    await g.me.edit(nick=gewuenscht)
                    geaendert = True

        kwargs = {}
        if bot_name.strip() and bot_name.strip() != target.user.name:
            kwargs["username"] = bot_name.strip()

        # Das Bild folgt derselben Trennung wie der Name: teilt sich das Konto mehrere
        # Server, gehoert das Bild an die MITGLIEDSCHAFT (gilt nur hier, wie der Spitzname);
        # haengt der Token nur an diesem einen Server, ans KONTO (gilt ueberall, wie der
        # Kontoname - und ist dort ohnehin nur hier zu sehen).
        nur_hier = bool(guild_id and target.guilds and len(target.guilds) > 1)
        # Zuruecksetzen haengt NICHT an nur_hier: verlaesst der Bot die anderen Server, bleibt
        # ein einmal gesetztes Server-Bild trotzdem liegen. Die Seite bietet den Haken dann
        # weiter an (sie fragt guild_avatar ab), und er muss auch etwas tun.
        if avatar_reset and guild_id:
            await _set_guild_avatar(target, int(guild_id), None)
            geaendert = True
        elif avatar and avatar.filename:
            content = await avatar.read()
            if content:
                # Dieselbe Grenze wie bei jedem anderen Bild-Upload im Dashboard. Ohne sie
                # liest der Server die Datei vollstaendig ein und blaeht sie als Data-URI noch
                # um ein Drittel auf - auf Android ist das Schluss.
                if len(content) > MAX_BILD_UPLOAD:
                    raise ValueError(f"Bild zu groß (max. {MAX_BILD_UPLOAD // (1024*1024)} MB)")
                if nur_hier:
                    await _set_guild_avatar(target, int(guild_id), _avatar_data_uri(content))
                    geaendert = True
                else:
                    kwargs["avatar"] = content
        if kwargs:
            await target.user.edit(**kwargs)
            geaendert = True
        if not geaendert:
            return RedirectResponse(f"{redirect_base}error=Keine+Änderungen", status_code=302)
    except (discord.HTTPException, OSError, ValueError) as e:
        return RedirectResponse(f"{redirect_base}error={urllib.parse.quote(str(e)[:80])}", status_code=302)
    return RedirectResponse(f"{redirect_base}success=Gespeichert", status_code=302)


# ── Bot Info ──────────────────────────────────────────────────────────────────

@web.get("/bot/info", response_class=HTMLResponse)
async def bot_info_page(request: Request):
    if r := auth_redirect(request): return r
    token_set = await _token_configured()
    return templates.TemplateResponse("bot_info.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": token_set,
        "active": "bot_info", "stats": get_system_stats(),
        "bot_online": bot.is_ready(), "version": VERSION,
        "bot_name": bot.user.name if bot.user else "—",
        "bot_id": str(bot.user.id) if bot.user else "—",
    })


@web.get("/bot/info/stats")
async def bot_info_stats(request: Request):
    if r := auth_redirect(request): return r
    return JSONResponse(get_system_stats())


# ── Update Check ──────────────────────────────────────────────────────────────

_UPDATE_CACHE: dict = {"latest": None, "at": None, "fehler": "", "fehler_at": None}
# The GitHub Contents API is used instead of raw.githubusercontent.com because the latter
# sits behind a CDN that caches responses for up to 5 minutes REGARDLESS of query strings
# (a cache-busting ?t=... param does not defeat it, verified directly) - with this project's
# frequent version bumps, the update check could stay stuck on a stale VERSION for minutes
# after every single push. The Contents API caches for only 60s and reflects new commits fast.
def _github_kopf_fest() -> dict:
    """Die Kopfzeilen fuer eine Anfrage an GitHub.

    Eine Stelle statt drei - vorher baute jeder der drei Abrufe seine eigene zusammen.
    Angemeldet wird nicht: das Repo ist oeffentlich, zum Lesen braucht es nichts. GitHub
    laesst unangemeldet 60 Abfragen je Stunde und Adresse zu, dieses Dashboard kommt auf
    etwa 30.
    """
    return {"Accept": "application/vnd.github.v3+json", "User-Agent": "phobos-bot"}


_GITHUB_VERSION_URL = "https://api.github.com/repos/LucyWolf/phobos-bot/contents/app/VERSION?ref=main"
# Zwei Zweige im selben Repo: "stable" ist main, "beta" der Vorablauf. Der Kanal steht in
# der globalen Konfiguration, nicht je Server - es geht um die Installation selbst.
UPDATE_KANAELE = {"stable": "main", "beta": "beta"}
_GITHUB_VERSION_TPL = "https://api.github.com/repos/LucyWolf/phobos-bot/contents/app/VERSION?ref={ref}"
_GITHUB_TAGS_URL = "https://api.github.com/repos/LucyWolf/phobos-bot/tags?per_page=100"
# Auf Android kommt das Update NICHT aus dem Git-Zweig, sondern als fertige APK aus dem
# Release. Beides kann auseinanderlaufen: der Zweig ist Minuten nach einem Commit neu, die
# APK erst nach einem Build. Wer gegen den Zweig prueft, verspricht ein Update, das die APK
# gar nicht liefert - gemeldet als "der ladet alles, fragt ob er installieren soll, mache
# ich, dann sieht man dass nix passiert ist". Android prueft deshalb gegen diese Datei, die
# neben der APK im selben Release liegt und ihre Version traegt.
_ANDROID_VERSION_URL = (
    "https://github.com/LucyWolf/phobos-bot/releases/download/android-debug/version.txt"
)


async def update_kanal() -> str:
    """Welchem Zweig diese Installation folgt. Ohne Eintrag der stabile."""
    wert = (await get_config("update_kanal") or "").strip().lower()
    return wert if wert in UPDATE_KANAELE else "stable"


def _ver_tuple(v: str):
    try:
        return tuple(int(x) for x in v.strip().split("."))
    except Exception:
        return (0,)


async def check_latest_version(force: bool = False) -> str | None:
    now = datetime.datetime.utcnow()
    cached_at = _UPDATE_CACHE["at"]
    if not force and cached_at and (now - cached_at).total_seconds() < 300:
        return _UPDATE_CACHE["latest"]
    # Nach einem abgewiesenen Versuch eine Weile Ruhe geben: GitHub laesst ohne Anmeldung
    # 60 Abfragen je Stunde und IP zu, und weiteres Anklopfen verlaengert die Sperre nur.
    letzter_fehler = _UPDATE_CACHE.get("fehler_at")
    if not force and letzter_fehler and (now - letzter_fehler).total_seconds() < 1800:
        return _UPDATE_CACHE["latest"]
    try:
        ref = UPDATE_KANAELE.get(await update_kanal(), "main")

        kopf = _github_kopf_fest()

        def _fetch():
            if IS_ANDROID:
                # Die Version der veroeffentlichten APK, nicht die des Zweigs.
                req = urllib.request.Request(_ANDROID_VERSION_URL,
                                             headers={"User-Agent": "phobos-bot"})
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.read().decode().strip()
            req = urllib.request.Request(_GITHUB_VERSION_TPL.format(ref=ref), headers=kopf)
            with urllib.request.urlopen(req, timeout=5) as r:
                data = _djson.loads(r.read().decode())
            return base64.b64decode(data["content"]).decode().strip()
        latest = await asyncio.get_event_loop().run_in_executor(None, _fetch)
        _UPDATE_CACHE["latest"] = latest
        _UPDATE_CACHE["at"] = now
        _UPDATE_CACHE["fehler"] = ""
        _UPDATE_CACHE["fehler_at"] = None
        return latest
    except Exception as e:
        # Den alten Wert weiter zeigen, aber nicht so tun, als sei er frisch: GitHub
        # begrenzt Abfragen ohne Anmeldung auf 60 in der Stunde, und dann stand hier
        # stillschweigend eine veraltete Zahl.
        _UPDATE_CACHE["fehler"] = str(e)[:120]
        _UPDATE_CACHE["fehler_at"] = now
        return _UPDATE_CACHE.get("latest")


@web.get("/api/version")
async def api_version(request: Request, force: int = 0):
    if not session(request).get("username"):
        return JSONResponse({"current": VERSION, "latest": None, "update_available": False})
    latest = await check_latest_version(force=bool(force))
    update_available = bool(latest and _ver_tuple(latest) > _ver_tuple(VERSION))
    checked_at = _UPDATE_CACHE["at"].strftime("%H:%M:%S") if _UPDATE_CACHE["at"] else None
    return JSONResponse({
        "current": VERSION,
        "latest": latest,
        "update_available": update_available,
        "checked_at": checked_at,
        # Damit auf der Seite steht, WOHER die Zahl kommt - sonst sieht man einer "1.17.76"
        # nicht an, ob sie aus dem stabilen Zweig oder aus der Beta stammt.
        "kanal": await update_kanal(),
        "fehler": _UPDATE_CACHE.get("fehler") or "",
    })


@web.get("/api/wer-ist-da")
async def api_wer_ist_da(request: Request, seite: str = ""):
    """Wer ist in DIESEM Augenblick angemeldet - fuer den Abgleich im Browser.

    Jede Seite traegt im Kopf, fuer wen sie erzeugt wurde. Kommt sie aus einem
    Zwischenspeicher, gehoert sie jemand anderem als dem, der sie gerade ansieht - und
    genau das faellt hier auf: die Seite nennt einen Namen, diese Antwort einen anderen.

    Die Antwort selbst darf nie aus einem Cache kommen, sonst prueft sich der Fehler mit
    sich selbst. NoCacheMiddleware setzt no-store und Vary auf jede Antwort, und der
    Browser haengt zusaetzlich einen Einmalwert an die Adresse.

    Es wird nur die Nummer zurueckgegeben, nicht der Name: die Antwort soll nichts
    verraten, was auf der Seite nicht ohnehin steht.
    """
    uid = request.session.get("user_id")
    ist = "" if uid is None else str(uid)
    if seite and seite != ist:
        # Ins Protokoll, denn das ist der Beweis: ohne ihn bleibt es eine Vermutung
        # ueber den Proxy, und niemand kann sagen, ob es noch passiert.
        print(f"[cache] Eine Seite für Benutzer {seite} wurde an "
              f"{'Benutzer ' + ist if ist else 'einen Abgemeldeten'} ausgeliefert "
              f"(Adresse {_login_client(request)}). Ein Zwischenspeicher vor dem "
              f"Dashboard gibt fremde Seiten weiter.")
    return JSONResponse({"u": ist})


@web.get("/ping")
async def ping():
    return JSONResponse({"ok": True})


# ── Invite / Self-Registration ─────────────────────────────────────────────────

@web.get("/admin/invite/generate")
async def admin_invite_generate(request: Request):
    if r := admin_redirect(request): return r
    code = secrets.token_urlsafe(16)
    expires_at = (datetime.datetime.utcnow() + datetime.timedelta(minutes=5)).isoformat()
    await db_exec("DELETE FROM invite_codes")
    await db_exec("INSERT INTO invite_codes (code, expires_at) VALUES (?, ?)",
                  (_token_hash(code), expires_at))
    return JSONResponse({"code": code, "expires_at": expires_at})


@web.post("/admin/invite/revoke")
async def admin_invite_revoke(request: Request):
    if r := admin_redirect(request): return r
    await db_exec("DELETE FROM invite_codes WHERE used=0")
    return JSONResponse({"ok": True})


@web.post("/admin/logout-all")
async def admin_logout_all(request: Request):
    """User-requested ("mach führ den admin ein all logaut buton unter benutzer") after a live
    incident where a moderator's session ended up pointing at the admin's own account - see
    _current_session_epoch. Bumping the global epoch signs out every OTHER session on its next
    request; this clicking admin's own session is cleared explicitly right here instead of
    relying on that same indirect mechanism - a real browser follows the redirect below
    immediately, so leaving it to "their next request" would have them bounce through /users
    for a single unseen instant before landing on /login anyway (confirmed live: the automatic
    redirect-follow already IS that next request) - explicit is clearer than relying on that
    coincidence, and redirecting straight to /login here (with the success message) avoids the
    pointless bounce through a page they can no longer see."""
    if r := admin_redirect(request): return r
    await set_config("session_epoch", secrets.token_urlsafe(8))
    request.session.clear()
    return RedirectResponse("/login?success=Alle+angemeldeten+Sitzungen+wurden+beendet+–+bitte+erneut+einloggen", status_code=302)


@web.get("/register", response_class=HTMLResponse)
async def register_page(request: Request, code: str = "", error: str = ""):
    if not code:
        return RedirectResponse("/login", status_code=302)
    inv = await db_one("SELECT * FROM invite_codes WHERE code IN (?,?) AND used=0",
                       _token_pair(code))
    if not inv:
        return templates.TemplateResponse("register.html", {
            "request": request, "code": code,
            "error": "Ungültiger oder bereits verwendeter Einladungscode.",
            "valid": False,
        })
    if datetime.datetime.utcnow() > datetime.datetime.fromisoformat(inv["expires_at"]):
        return templates.TemplateResponse("register.html", {
            "request": request, "code": code,
            "error": "Einladungscode ist abgelaufen (5 Minuten).",
            "valid": False,
        })
    return templates.TemplateResponse("register.html", {
        "request": request, "code": code, "error": error, "valid": True,
    })


@web.post("/register")
async def register_submit(
    request: Request,
    code: str = Form(...),
    username: str = Form(...),
    email_addr: str = Form(...),
    password: str = Form(...),
    pw_confirm: str = Form(...),
):
    inv = await db_one("SELECT * FROM invite_codes WHERE code IN (?,?) AND used=0",
                       _token_pair(code))
    if not inv or datetime.datetime.utcnow() > datetime.datetime.fromisoformat(inv["expires_at"]):
        return templates.TemplateResponse("register.html", {
            "request": request, "code": code,
            "error": "Code ungültig oder abgelaufen.", "valid": False,
        })
    if len(username.strip()) < 3:
        return templates.TemplateResponse("register.html", {
            "request": request, "code": code, "valid": True,
            "error": "Benutzername muss mindestens 3 Zeichen lang sein.",
        })
    if not email_addr.strip() or "@" not in email_addr:
        return templates.TemplateResponse("register.html", {
            "request": request, "code": code, "valid": True,
            "error": "Bitte eine gültige E-Mail-Adresse eingeben.",
        })
    if len(password) < 6:
        return templates.TemplateResponse("register.html", {
            "request": request, "code": code, "valid": True,
            "error": "Passwort muss mindestens 6 Zeichen lang sein.",
        })
    if password != pw_confirm:
        return templates.TemplateResponse("register.html", {
            "request": request, "code": code, "valid": True,
            "error": "Passwörter stimmen nicht überein.",
        })
    try:
        await db_exec(
            "INSERT INTO users (username, password_hash, role, email) VALUES (?, ?, ?, ?)",
            (username.strip(), hash_pw(password), "moderator", email_addr.strip()),
        )
    except Exception:
        return templates.TemplateResponse("register.html", {
            "request": request, "code": code, "valid": True,
            "error": "Benutzername bereits vergeben.",
        })
    await db_exec("UPDATE invite_codes SET used=1 WHERE code IN (?,?)", _token_pair(code))
    return RedirectResponse(
        "/login?success=Registrierung+erfolgreich+–+bitte+einloggen", status_code=302
    )


_TAGS_CACHE = {"at": None, "tags": []}


async def verfuegbare_versionen() -> list:
    """Die Versionen, auf die sich zurueckspringen laesst - aus den Tags des Repos.

    Getaggt ist ab v1.16.0. Weiter zurueck fuehrt kein sinnvoller Weg: die Datenbank hat
    seitdem Dutzende Migrationen hinter sich, und eine alte Fassung kennt die Spalten nicht,
    die inzwischen dazugekommen sind.
    """
    jetzt = datetime.datetime.utcnow()
    if _TAGS_CACHE["at"] and (jetzt - _TAGS_CACHE["at"]).total_seconds() < 600:
        return _TAGS_CACHE["tags"]

    kopf = _github_kopf_fest()

    def _fetch():
        req = urllib.request.Request(_GITHUB_TAGS_URL, headers=kopf)
        with urllib.request.urlopen(req, timeout=6) as r:
            return _djson.loads(r.read().decode())
    try:
        roh = await asyncio.get_event_loop().run_in_executor(None, _fetch)
        namen = [t["name"] for t in roh
                 if isinstance(t, dict) and re.fullmatch(r"v\d+\.\d+\.\d+", t.get("name") or "")]
        namen.sort(key=lambda n: _ver_tuple(n[1:]), reverse=True)
        _TAGS_CACHE["tags"], _TAGS_CACHE["at"] = namen, jetzt
        return namen
    except Exception as e:
        print(f"[update] Versionsliste nicht abrufbar: {e}")
        return _TAGS_CACHE["tags"]


_AENDERUNGEN_URL = ("https://api.github.com/repos/LucyWolf/phobos-bot/commits"
                    "?sha={zweig}&per_page=25")
_AENDERUNGEN_CACHE: dict = {}
# Die Versionsschilder gelten fuer das ganze Repo - einmal holen reicht fuer beide Zweige.
_SCHILDER_CACHE: dict = {"at": None, "nach_sha": {}}


def changelog_abschnitte(grenze: int = 25) -> list:
    """Die Eintraege aus CHANGELOG.md, neueste zuerst.

    Die Updates-Seite zeigte bisher nur Commit-Zeilen von GitHub. Das hat zwei Luecken: ohne
    Netz steht die Seite leer da - also genau dann, wenn man wissen will, was man sich
    einspielt -, und eine Commit-Nachricht erklaert immer nur ihre eine Aenderung, nie den
    Stand einer Version. CHANGELOG.md liegt im Repo, das ohnehin eingehaengt ist; gelesen
    wird also von der Platte, nicht aus dem Netz.

    Gelesen statt zwischengespeichert: die Datei ist klein, und nach einem Update soll der
    neue Stand sofort dastehen und nicht bis zum naechsten Neustart der alte.
    """
    kandidaten = ["/repo/CHANGELOG.md",
                  str(Path(__file__).resolve().parent.parent / "CHANGELOG.md")]
    roh = ""
    for pfad in kandidaten:
        try:
            with open(pfad, encoding="utf-8") as f:
                roh = f.read()
            break
        except OSError:
            continue
    if not roh:
        return []

    abschnitte = []
    for stueck in roh.split("\n## ")[1:]:
        zeilen = stueck.split("\n")
        titel = zeilen[0].strip()
        # Die Trennlinie zwischen zwei Eintraegen gehoert nicht in den Text.
        rumpf = "\n".join(zeilen[1:]).strip()
        while rumpf.endswith("---"):
            rumpf = rumpf[:-3].strip()
        abschnitte.append({"titel": titel, "rumpf": rumpf})
        if len(abschnitte) >= grenze:
            break
    return abschnitte


def changelog_html(text: str) -> markupsafe.Markup:
    """Der Eintrag als Anzeige: erst alles entschaerfen, dann die drei Zeichen zurueckholen,
    die in diesen Notizen wirklich vorkommen - **fett**, `Code` und Aufzaehlungen.

    Absichtlich kein Markdown-Paket: das waere eine neue Abhaengigkeit fuer drei Muster, und
    jede davon ist eine Stelle mehr, an der fremder Text zu Markup werden kann. Hier wird
    zuerst escaped - was danach noch zu HTML wird, ist ausschliesslich das, was diese
    Funktion selbst setzt.
    """
    sicher = str(markupsafe.escape(text))
    sicher = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", sicher)
    sicher = re.sub(r"`([^`]+?)`", r"<code>\1</code>", sicher)
    zeilen = []
    offen = False
    for zeile in sicher.split("\n"):
        if zeile.lstrip().startswith("- "):
            if not offen:
                zeilen.append("<ul style='margin:0.3rem 0 0.3rem 1.1rem;padding:0;'>")
                offen = True
            zeilen.append(f"<li>{zeile.lstrip()[2:]}</li>")
            continue
        if offen:
            zeilen.append("</ul>")
            offen = False
        zeilen.append(zeile if zeile.strip() else "<br>")
    if offen:
        zeilen.append("</ul>")
    return markupsafe.Markup("\n".join(zeilen))


async def aenderungen_holen(zweig: str) -> list:
    """Was sich auf diesem Zweig zuletzt getan hat - als Liste fuer die Updates-Seite.

    Quelle sind die Commit-Nachrichten des Repos. Die erste Zeile ist die Ueberschrift,
    der Rest die Begruendung; beides wird getrennt zurueckgegeben, damit die Seite den
    langen Teil einklappen kann. Wo ein Versionsschild auf genau diesen Commit zeigt,
    steht die Nummer dabei.

    Faellt der Abruf aus (kein Netz, GitHub zickt, Zugriffsgrenze erreicht), kommt die
    zuletzt geholte Liste zurueck und sonst eine leere - die Updates-Seite soll daran
    nicht scheitern, sie hat Wichtigeres zu tun.
    """
    jetzt = datetime.datetime.utcnow()
    eintrag = _AENDERUNGEN_CACHE.get(zweig)
    if eintrag and (jetzt - eintrag["at"]).total_seconds() < 600:
        return eintrag["liste"]

    kopf = _github_kopf_fest()

    def _fetch(url):
        req = urllib.request.Request(url, headers=kopf)
        with urllib.request.urlopen(req, timeout=6) as r:
            return _djson.loads(r.read().decode())

    schleife = asyncio.get_event_loop()
    try:
        roh = await schleife.run_in_executor(
            None, _fetch, _AENDERUNGEN_URL.format(zweig=urllib.parse.quote(zweig)))
    except Exception as e:
        print(f"[update] Aenderungen fuer {zweig} nicht abrufbar: {e}")
        return eintrag["liste"] if eintrag else []

    # Versionsschilder einmal mitholen, um die Nummern zuordnen zu koennen. Schlaegt das
    # fehl, bleibt die Liste trotzdem brauchbar - dann eben ohne Nummern.
    #
    # Zehn Minuten im Zwischenspeicher, und zwar fuer alle Zweige gemeinsam: die Schilder
    # haengen am Repo, nicht am Zweig. Vorher holte jeder Zweig sie neu, was die Haelfte
    # aller GitHub-Anfragen dieser Seite ausmachte.
    jetzt_t = datetime.datetime.utcnow()
    schilder = _SCHILDER_CACHE
    if schilder["at"] and (jetzt_t - schilder["at"]).total_seconds() < 600:
        nach_sha = schilder["nach_sha"]
    else:
        nach_sha = {}
        try:
            for t in await schleife.run_in_executor(None, _fetch, _GITHUB_TAGS_URL):
                name = (t or {}).get("name") or ""
                sha = ((t or {}).get("commit") or {}).get("sha") or ""
                if sha and re.fullmatch(r"v\d+\.\d+\.\d+", name):
                    nach_sha[sha] = name
            schilder["nach_sha"], schilder["at"] = nach_sha, jetzt_t
        except Exception:
            # Bei einem Fehlschlag die zuletzt geholten Schilder weiterverwenden, statt die
            # Liste ohne Nummern zu zeigen.
            nach_sha = schilder["nach_sha"]

    liste = []
    for c in roh if isinstance(roh, list) else []:
        if not isinstance(c, dict):
            continue
        nachricht = ((c.get("commit") or {}).get("message") or "").strip()
        if not nachricht:
            continue
        kopf, _, rumpf = nachricht.partition("\n")
        # Die Mitzeichnungszeilen am Ende gehoeren nicht in die Anzeige.
        zeilen = [z for z in rumpf.strip().split("\n")
                  if not z.lower().startswith(("co-authored-by:", "signed-off-by:"))]
        datum = ((c.get("commit") or {}).get("author") or {}).get("date") or ""
        sha = c.get("sha") or ""
        liste.append({
            "kopf": kopf.strip(),
            "rumpf": "\n".join(zeilen).strip(),
            "datum": _fmt_dt(datum.replace("Z", "+00:00")) if datum else "",
            "sha": sha[:7],
            "version": nach_sha.get(sha, ""),
        })
    _AENDERUNGEN_CACHE[zweig] = {"at": jetzt, "liste": liste}
    return liste


@web.get("/bot/update", response_class=HTMLResponse)
async def bot_update_page(request: Request, success: str = "", error: str = ""):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    token_set = await _token_configured()
    latest = await check_latest_version()
    update_available = bool(latest and _ver_tuple(latest) > _ver_tuple(VERSION))
    return templates.TemplateResponse("bot_update.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": token_set,
        "active": "bot_update",
        "current_version": VERSION, "latest_version": latest,
        "update_available": update_available,
        "is_android": IS_ANDROID,
        "update_kanal": await update_kanal(),
        "update_kanaele": list(UPDATE_KANAELE),
        # Nur aeltere anbieten: "zurueck" auf die laufende oder eine neuere Fassung waere
        # kein Zurueckpatchen, sondern ein Update - dafuer gibt es den Knopf darueber.
        "versionen": [v for v in await verfuegbare_versionen()
                      if _ver_tuple(v[1:]) < _ver_tuple(VERSION)][:30],
        # Was sich auf beiden Zweigen zuletzt getan hat, damit man vor dem Einspielen
        # sieht, was man bekommt - und auf der Beta, was man bekaeme.
        # Das Changelog kommt von der Platte und nicht aus dem Netz: die Seite wird
        # gebraucht, wenn etwas nicht stimmt - und dann ist GitHub oft das Erste, was fehlt.
        "changelog": changelog_abschnitte(),
        "changelog_html": changelog_html,
        "repo_url": _GITHUB_REPO_URL,
        "aenderungen_stable": await aenderungen_holen("main"),
        "aenderungen_beta": await aenderungen_holen("beta"),
        "success": success, "error": error,
    })


_GITHUB_REPO_URL = "https://github.com/LucyWolf/phobos-bot"


@web.get("/settings/report", response_class=HTMLResponse)
async def report_page(request: Request):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    lang = request.session.get("lang", "de")
    tr = get_tr(lang)
    body_template = (
        f"**{tr['report_body_question']}**\n\n\n"
        "---\n"
        f"{tr['report_body_auto_attached']}\n"
        f"- {tr['report_body_version_label']}: v{VERSION}\n"
        f"- {tr['report_body_platform_label']}: {_os_display_string()}\n"
    )
    return templates.TemplateResponse("settings_report.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request),
        # Without this the sidebar's "no bot token yet" warning fired on this page: the
        # template reads token_set, an absent one is undefined, and undefined is falsy - so
        # opening "Melden" turned Einstellungen red on an installation that has a token.
        "token_set": await _token_configured(),
        "active": "report",
        "github_repo_url": _GITHUB_REPO_URL,
        "github_signup_url": "https://github.com/signup",
        "body_template": body_template,
    })


_update_status: dict = {"logs": [], "done": False, "error": ""}


def _ulog(msg: str, t: str = "info"):
    _update_status["logs"].append({"t": t, "msg": msg})


_UPDATE_IN_PROGRESS_HTML = """<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="UTF-8">
<title>Phobos Bot – Update</title>
<style>
  * { box-sizing:border-box; margin:0; padding:0; }
  body { background:#0f1117; color:#e2e8f0; font-family:system-ui,sans-serif;
         display:flex; align-items:center; justify-content:center;
         min-height:100vh; padding:1rem; }
  .box { max-width:660px; width:100%; }
  .title-row { display:flex; align-items:center; gap:0.75rem; margin-bottom:1.25rem; }
  .spinner { width:24px; height:24px; border:3px solid rgba(124,58,237,.3);
             border-top-color:#7c3aed; border-radius:50%;
             animation:spin 0.9s linear infinite; flex-shrink:0; }
  @keyframes spin { to { transform:rotate(360deg); } }
  h2 { font-size:1.15rem; font-weight:700; }
  /* terminal */
  .term {
    background:#000; border:1px solid #1e2030; border-radius:0.5rem;
    overflow:hidden;
  }
  .term-bar {
    background:#1a1d27; padding:0.45rem 0.9rem;
    display:flex; align-items:center; gap:0.45rem;
    border-bottom:1px solid #1e2030;
  }
  .tb { width:10px; height:10px; border-radius:50%; }
  .tb-r { background:#ef4444; } .tb-y { background:#eab308; } .tb-g { background:#22c55e; }
  .term-title { font-size:0.72rem; color:#64748b; margin-left:0.5rem; font-family:monospace; }
  .term-body {
    padding:0.85rem 1rem; font-size:0.8rem; font-family:'Courier New',Courier,monospace;
    line-height:1.6; min-height:280px; max-height:520px; overflow-y:auto;
    display:flex; flex-direction:column; gap:0;
    white-space:pre-wrap; word-break:break-all;
  }
  .t-cmd      { color:#a78bfa; font-weight:700; margin-top:0.5rem; }
  .t-cmd:first-child { margin-top:0; }
  .t-info     { color:#94a3b8; }
  .t-progress { color:#38bdf8; }
  .t-file     { color:#4b5563; }
  .t-ok       { color:#22c55e; font-weight:600; }
  .t-warn     { color:#eab308; }
  .t-err      { color:#ef4444; font-weight:700; }
  .t-restart  { color:#f97316; font-weight:700; }
  .cursor { display:inline-block; width:8px; height:14px; background:#a78bfa;
            animation:blink 1s step-end infinite; vertical-align:text-bottom; }
  @keyframes blink { 0%,100%{opacity:1} 50%{opacity:0} }
  .hint { text-align:center; color:#475569; font-size:0.75rem; margin-top:0.9rem; }
  #status-bar { font-size:0.75rem; color:#64748b; text-align:right; margin-top:0.4rem; font-family:monospace; }
</style>
</head>
<body>
<div class="box">
  <div class="title-row">
    <div class="spinner" id="spin"></div>
    <h2>🔄 Update wird durchgeführt</h2>
  </div>
  <div class="term">
    <div class="term-bar">
      <span class="tb tb-r"></span><span class="tb tb-y"></span><span class="tb tb-g"></span>
      <span class="term-title">phobos-bot — update</span>
    </div>
    <div class="term-body" id="log"><span class="cursor"></span></div>
  </div>
  <div id="status-bar"></div>
  <p class="hint" id="hint">Bitte warten – der Server startet automatisch neu.</p>
</div>
<script>
const IS_ANDROID = __IS_ANDROID__;
const log    = document.getElementById('log');
const spin   = document.getElementById('spin');
const hint   = document.getElementById('hint');
const sbar   = document.getElementById('status-bar');
let offset   = 0;
let restarting = false;
let waitTries  = 0;

function addLine(msg, t) {
  const cursor = log.querySelector('.cursor');
  if (cursor) cursor.remove();
  const d = document.createElement('div');
  d.className = 't-' + t;
  d.textContent = msg;
  log.appendChild(d);
  if (!restarting) {
    const c = document.createElement('span');
    c.className = 'cursor';
    log.appendChild(c);
  }
  log.scrollTop = log.scrollHeight;
}

function waitForServer() {
  fetch('/ping', {cache:'no-store'})
    .then(r => r.json())
    .then(d => {
      if (d.ok) {
        addLine('[+] Running 1/1', 'ok');
        addLine(' ✔ Container phobos-bot-phobos  Started', 'ok');
        addLine('✅  Server wieder online – weiterleiten…', 'ok');
        setTimeout(() => { window.location = '/'; }, 1500);
      } else retry();
    })
    .catch(() => retry());
}
function retry() {
  waitTries++;
  hint.textContent = 'Warte auf Neustart… (' + waitTries + ')';
  if (waitTries === 5)  addLine('  ⏳  Neustart dauert länger – bitte warten…', 'info');
  if (waitTries === 15) addLine('  ⏳  Server verbindet sich mit Discord…', 'info');
  if (waitTries === 30) addLine('  ⚠   Startet noch – falls nötig: docker compose restart', 'warn');
  if (waitTries < 120) setTimeout(waitForServer, 2500);
  else { addLine('❌  Timeout – bitte Container manuell neu starten.', 'err'); spin.style.display='none'; }
}

// Android: the OLD server doesn't go down on its own the instant the download finishes - it
// keeps serving this exact page until the user actually confirms the install dialog and the OS
// replaces the app. So "reachable" right now doesn't mean anything yet; this waits to actually
// SEE the old process die first, and only treats a later reachable ping (the NEW build coming
// back up) as the real "update finished" signal - otherwise it'd redirect immediately, before
// the user has even tapped Install.
let androidSawDown = false;
let androidTries = 0;
function waitForAndroidRestart() {
  fetch('/ping', {cache:'no-store'})
    .then(r => r.json())
    .then(d => {
      if (d.ok && androidSawDown) {
        addLine('✅  Neue Version läuft – weiterleiten…', 'ok');
        setTimeout(() => { window.location = '/'; }, 1500);
        return;
      }
      if (!d.ok) androidSawDown = true;
      androidRetry();
    })
    .catch(() => { androidSawDown = true; androidRetry(); });
}
function androidRetry() {
  androidTries++;
  if (!androidSawDown) {
    hint.textContent = '📲  Installationsdialog sollte auf dem Handy erschienen sein – bitte dort bestätigen.';
  } else {
    hint.textContent = 'Warte auf Neustart der App auf dem Handy… (' + androidTries + ')';
    if (androidTries % 10 === 0) {
      addLine('  ⏳  Alte Version beendet – App auf dem Handy öffnen und "Start Bot" tippen, falls nötig.', 'info');
    }
  }
  if (androidTries < 300) setTimeout(waitForAndroidRestart, 2500);
  else { addLine('❌  Timeout – App auf dem Handy öffnen und manuell starten.', 'err'); spin.style.display='none'; }
}

function poll() {
  fetch('/bot/update/status?offset=' + offset, {cache:'no-store'})
    .then(r => r.json())
    .then(d => {
      d.logs.forEach(l => addLine(l.msg, l.t));
      offset += d.logs.length;
      sbar.textContent = offset + ' Zeilen';

      if (d.error) {
        spin.style.display = 'none';
        hint.textContent = 'Update fehlgeschlagen.';
        const cursor = log.querySelector('.cursor');
        if (cursor) cursor.remove();
        return;
      }
      if (d.done) {
        spin.style.display = 'none';
        restarting = true;
        const cursor = log.querySelector('.cursor');
        if (cursor) cursor.remove();
        if (IS_ANDROID) {
          hint.textContent = '📲  Installationsdialog sollte gleich auf dem Handy erscheinen – bitte dort bestätigen.';
          setTimeout(waitForAndroidRestart, 2500);
        } else {
          setTimeout(waitForServer, 8000);
        }
      } else {
        setTimeout(poll, 600);
      }
    })
    .catch(() => {
      if (!restarting) {
        restarting = true;
        const cursor = log.querySelector('.cursor');
        if (cursor) cursor.remove();
        addLine('🚀  Verbindung unterbrochen – Server startet neu…', 'restart');
        if (IS_ANDROID) {
          androidSawDown = true;
          setTimeout(waitForAndroidRestart, 2500);
        } else {
          setTimeout(waitForServer, 8000);
        }
      }
    });
}
setTimeout(poll, 400);
</script>
</body>
</html>"""


@web.get("/bot/update/status")
async def bot_update_status(request: Request, offset: int = 0):
    if r := auth_redirect(request): return r
    logs = _update_status.get("logs", [])
    return JSONResponse({
        "logs": logs[offset:],
        "total": len(logs),
        "done": _update_status.get("done", False),
        "error": _update_status.get("error", ""),
    })


# The release TAG stays fixed forever (deliberately not tied to a bot version, to avoid exactly
# the confusion an earlier "android-v1.6.16-debug" tag name caused) while its one asset gets
# replaced on every Android-related commit - see CLAUDE.md/android/README.md history - so this
# URL never needs updating even as VERSION keeps climbing. Public repo, no auth needed.
_ANDROID_APK_URL = (
    "https://github.com/LucyWolf/phobos-bot/releases/download/"
    "android-debug/phobos-bot.apk"
)


def _reap_stray_zombies():
    """Best-effort, non-blocking cleanup for any child process that has already exited but was
    never waited on. This process runs as PID 1 inside the container (no init system like tini
    - confirmed live via `docker exec ... cat /proc/1/cmdline`, it's directly `python main.py`)
    - PID 1 is responsible for reaping EVERY one of its children, including ones it never
    explicitly tracked itself (e.g. a helper process `git` spawns internally for an HTTPS
    fetch, which becomes an orphan reparented to PID 1 if it outlives git's own exit - asyncio's
    subprocess machinery only reaps the exact PID it launched via create_subprocess_exec, it has
    no way to know about such a grandchild). Confirmed live: 70 stray zombie `git` processes had
    accumulated across this project's many update cycles in one long session, all with comm=git
    and an already-empty cmdline (the telltale sign of an unreaped, already-exited child) -
    os.waitpid(-1, os.WNOHANG) reaps ALL of this process's exited children in one sweep,
    regardless of whether _run() below was the one that spawned them. Non-blocking (WNOHANG)
    so it only ever cleans up processes that already exited, never waits on a still-running one."""
    try:
        while True:
            pid, _ = os.waitpid(-1, os.WNOHANG)
            if pid == 0:
                break
    except ChildProcessError:
        pass  # no children at all left to reap


async def _do_git_update(ziel: str = ""):
    """ziel leer = dem eingestellten Kanal folgen, sonst ein Tag wie "v1.17.50"."""
    global _update_status, _update_running
    _update_status = {"logs": [], "done": False, "error": ""}
    _reap_stray_zombies()  # clean up anything left over from earlier update runs first

    # Was die Befehle ausgegeben haben. Gesammelt, weil der Grund eines Fehlschlags in
    # der Ausgabe steht und nicht im Rueckgabewert: git meldet "No space left on device"
    # und beendet sich mit 128 - eine Zahl, aus der niemand etwas ablesen kann.
    ausgabe: list = []

    async def _run(cmd: list, cwd: str | None = None) -> int:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        async for raw in proc.stdout:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                ausgabe.append(line)
                _ulog(line, "info")
        rc = await proc.wait()
        _reap_stray_zombies()
        return rc

    def _pruefe_platz(rc: int, was: str) -> None:
        """Nach einem fehlgeschlagenen Befehl: lag es am Platz? Dann das auch sagen.

        Vorher stand hier nur "(exit 128)". Die Ursache stand zwar in der Ausgabe
        darueber, aber in git-Sprache und zwischen anderen Zeilen.
        """
        if rc == 0:
            return
        frei, gesamt = _platz_frei()
        if any(_ist_platzmangel(z) for z in ausgabe[-15:]):
            raise RuntimeError(
                f"Der Speicherplatz reicht nicht — frei sind {_groesse(frei)} von "
                f"{_groesse(gesamt)}. Erst Platz schaffen, dann das Update erneut "
                f"starten.")
        raise RuntimeError(f"{was} fehlgeschlagen (exit {rc})")

    try:
        _ulog("$ phobos-bot update — " + datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "cmd")

        # /repo ist der Projektordner des Wirts, in den Container eingehaengt. Ohne ihn gibt
        # es hier kein Git und damit kein Update. Gemeldet am 18.11.2026 von einer fremden
        # Installation beim Wechsel auf den Beta-Kanal: git meldete "cannot change to
        # '/repo': No such file or directory", die Seite zeigte "exit 128" - eine Zahl, aus
        # der niemand den fehlenden Einhaengepunkt ablesen kann.
        #
        # Der Bot kann das auch nicht selbst richten: Docker uebernimmt Einbindungen nur
        # beim NEUERSTELLEN eines Containers, ein Neustart aendert daran nichts. Die
        # Meldung muss also sagen, was auf dem Wirt zu tun ist - sonst beschreibt sie nur
        # ein Problem, und das hilft niemandem.
        if not IS_ANDROID and not os.path.isdir("/repo/.git"):
            was = ("ist nicht eingehängt" if not os.path.isdir("/repo")
                   else "enthält kein Git-Repository")
            raise RuntimeError(
                f"Der Projektordner /repo {was}. Das Update holt den Code per git aus "
                f"/repo — ohne diesen Ordner geht es nicht, und der Bot kann es von innen "
                f"nicht beheben. Auf dem Wirt, im Ordner mit der docker-compose.yml: unter "
                f"\"volumes:\" muss die Zeile \"- .:/repo\" stehen, danach einmal "
                f"\"docker compose up -d\" ausführen. Ein Neustart des Containers reicht "
                f"nicht — Docker übernimmt Einbindungen erst beim Neuerstellen.")

        # Vor dem ersten Befehl nachsehen. Ein git fetch, dem mittendrin der Platz
        # ausgeht, laesst halb geschriebene Objekte im Repo liegen - der naechste Versuch
        # scheitert dann an etwas anderem als am eigentlichen Grund.
        _frei, _gesamt = _platz_frei()
        if _frei is not None and _frei < MIN_PLATZ_UPDATE:
            raise RuntimeError(
                f"Der Speicherplatz reicht nicht — frei sind {_groesse(_frei)} von "
                f"{_groesse(_gesamt)}, gebraucht werden mindestens "
                f"{_groesse(MIN_PLATZ_UPDATE)}. Erst Platz schaffen, dann das Update "
                f"erneut starten.")

        # Ziel bestimmen: entweder der Zweig des eingestellten Kanals, oder ein Tag, auf
        # den jemand ausdruecklich zurueckspringen will.
        if ziel:
            marke, holen = ziel, ["git", "-C", "/repo", "fetch", "--tags", "--force", "origin"]
            _ulog(f"$ git -C /repo fetch --tags origin   (Ziel: {ziel})", "cmd")
        else:
            zweig = UPDATE_KANAELE.get(await update_kanal(), "main")
            marke, holen = f"origin/{zweig}", ["git", "-C", "/repo", "fetch", "origin", zweig]
            _ulog(f"$ git -C /repo fetch origin {zweig}", "cmd")
        rc = await _run(holen)
        _pruefe_platz(rc, "git fetch")

        # Hard-reset to the chosen target (handles any local drift)
        _ulog(f"$ git -C /repo reset --hard {marke}", "cmd")
        rc = await _run(["git", "-C", "/repo", "reset", "--hard", marke])
        _pruefe_platz(rc, "git reset")
        _ulog("  ✓  Code aktualisiert", "ok")

        # Einmaliger Uebergang: der laufende Container hat den Docker-Socket noch
        # eingehaengt, die neue compose-Datei nennt ihn nicht mehr. Ein Neustart wuerde das
        # nicht aendern - Docker uebernimmt Einbindungen erst beim Neuerstellen. Also hier,
        # mit dem Socket, der gleich verschwindet.
        if await asyncio.get_event_loop().run_in_executor(None, _neu_erstellen_noetig):
            verzeichnis = await asyncio.get_event_loop().run_in_executor(None, _get_compose_dir)
            if verzeichnis:
                _ulog("  Der Container haengt noch am Docker-Socket - er wird ohne ihn "
                      "neu aufgebaut.", "warn")
                for befehl in (["docker", "compose", "up", "-d"], ["docker-compose", "up", "-d"]):
                    _ulog("$ " + " ".join(befehl), "cmd")
                    try:
                        if await _run(befehl, cwd=verzeichnis) == 0:
                            _update_status["done"] = True
                            return   # der neue Container laeuft bereits, dieser hier geht gleich
                    except FileNotFoundError:
                        continue
                _ulog("  Neuaufbau nicht moeglich - bitte einmal von Hand "
                      "\"docker compose up -d\" ausfuehren, damit der Socket wegfaellt.", "warn")

        _ulog("$ exec python " + " ".join(sys.argv), "cmd")
        _ulog("  🚀  Server wird neu gestartet…", "restart")
        _update_status["done"] = True
        await asyncio.sleep(1)
        try:
            os.execv(sys.executable, [sys.executable] + sys.argv)
        except Exception as e:
            # Letzter Ausweg: beenden und den Neustart dem Container ueberlassen. Besser als
            # mit altem Code weiterzulaufen, nachdem die Dateien schon neu sind.
            _ulog(f"  Neustart ueber exec nicht moeglich ({e}) - Prozess wird beendet", "warn")
            await asyncio.sleep(0.5)
            os._exit(0)

    except Exception as e:
        _ulog(f"❌  Fehler: {e}", "err")
        _update_status["error"] = str(e)[:300]
    finally:
        _update_running = False


async def _do_android_update():
    global _update_status, _update_running
    _update_status = {"logs": [], "done": False, "error": ""}

    def _download():
        req = urllib.request.Request(_ANDROID_APK_URL, headers={"User-Agent": "phobos-bot"})
        tmp_path = DATA_DIR / "update.apk.part"
        apk_path = DATA_DIR / "update.apk"
        with urllib.request.urlopen(req, timeout=30) as resp:
            total = int(resp.headers.get("Content-Length", 0))
            written = 0
            last_pct = -1
            with open(tmp_path, "wb") as f:
                while True:
                    chunk = resp.read(262144)
                    if not chunk:
                        break
                    f.write(chunk)
                    written += len(chunk)
                    if total:
                        pct = (written * 100) // total
                        if pct != last_pct and pct % 10 == 0:
                            _ulog(f"  {pct}%  ({written // 1024}KB / {total // 1024}KB)", "progress")
                            last_pct = pct
            if total and written != total:
                tmp_path.unlink(missing_ok=True)
                raise RuntimeError(f"Download unvollständig ({written}/{total} Bytes)")
        # Renamed into place only once fully written - MainActivity's poll loop watches for
        # update.apk specifically, so a half-downloaded file (still named .part) never
        # accidentally triggers an install of a broken APK.
        tmp_path.rename(apk_path)
        return written

    try:
        _ulog("$ phobos-bot android-update — " + datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "cmd")
        _ulog(f"$ curl -L -o update.apk {_ANDROID_APK_URL}", "cmd")
        size = await asyncio.get_event_loop().run_in_executor(None, _download)
        _ulog(f"  ✓  {size // 1024}KB heruntergeladen", "ok")
        _ulog("  📲  Installationsdialog wird auf dem Handy geöffnet…", "restart")
        _update_status["done"] = True
    except Exception as e:
        _ulog(f"❌  Fehler: {e}", "err")
        _update_status["error"] = str(e)[:300]
    finally:
        _update_running = False


_update_running = False


@web.post("/bot/update/kanal")
async def bot_update_kanal(request: Request, kanal: str = Form("stable")):
    """Welchem Zweig diese Installation folgt. Gilt fuer die Installation, nicht je Server."""
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    wert = kanal.strip().lower()
    if wert not in UPDATE_KANAELE:
        return RedirectResponse("/bot/update?error=Ungültige+Eingabe", status_code=302)
    await set_config("update_kanal", wert)
    # Der zwischengespeicherte Versionsstand gehoert zum alten Kanal - sonst stuende nach
    # dem Wechsel bis zu fuenf Minuten lang die Version des anderen Zweigs da.
    _UPDATE_CACHE["at"] = None
    return RedirectResponse("/bot/update?success=Gespeichert", status_code=302)


@web.post("/bot/update/apply")
async def bot_update_apply(request: Request, ziel: str = Form("")):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    # Nur Versionsmarken zulassen - was hier ankommt, geht in einen git-Aufruf.
    ziel = ziel.strip()
    if ziel and not re.fullmatch(r"v\d+\.\d+\.\d+", ziel):
        return RedirectResponse("/bot/update?error=Ungültige+Version", status_code=302)

    # Without this, a double-click (or two people hitting "Jetzt updaten" on two devices at
    # once) starts two concurrent updates that both reassign the shared `_update_status` global
    # at the top of _do_git_update()/_do_android_update() - the second reassignment would
    # silently swallow the first update's in-flight progress/done/error state, corrupting what
    # gets shown to whichever page is still polling it. A second click while one is already
    # running just re-attaches to the same in-progress update instead of starting a new one.
    global _update_running
    if not _update_running:
        _update_running = True
        if IS_ANDROID:
            asyncio.create_task(_do_android_update())
        else:
            asyncio.create_task(_do_git_update(ziel))
    html = _UPDATE_IN_PROGRESS_HTML.replace("__IS_ANDROID__", "true" if IS_ANDROID else "false")
    return HTMLResponse(html)


# ── AMP Gameserver ────────────────────────────────────────────────────────────

@web.post("/servers/{guild_id}/amp/save")
async def amp_save(
    request: Request, guild_id: int,
    label: str = Form(""), url: str = Form(""),
    username: str = Form(""), password: str = Form(""),
    command_channel_id: str = Form(""),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    url = url.strip().rstrip("/")
    if url and not (url.startswith("http://") or url.startswith("https://")):
        return RedirectResponse(
            f"/servers/{guild_id}?tab=amp&error=URL+muss+mit+http://+oder+https://+beginnen", status_code=302
        )
    if not url or not username.strip():
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=URL+und+Nutzername+erforderlich", status_code=302)
    command_channel_id = command_channel_id.strip()
    if command_channel_id and command_channel_id not in {str(c.id) for c in guild.text_channels}:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Ungültiger+Kanal", status_code=302)
    # A blank password field means "keep the existing one" (same convention as SMTP/Twitch
    # credential forms elsewhere) - only overwrite it if the admin actually typed something,
    # so re-saving the label/URL doesn't silently wipe out a previously stored password.
    existing = await db_one("SELECT url, password FROM amp_configs WHERE guild_id=?",
                            (str(guild_id),))
    # Aber nicht ueber einen Hostwechsel hinweg. Sonst reicht es, die Adresse auf einen
    # eigenen Server zu aendern und zu speichern: das Passwortfeld bleibt leer, das alte
    # Passwort wandert mit - und der Bot meldet sich damit beim fremden Host an. Gemeldet
    # am 16.11.2026 aus einer fremden Installation ("an existing AMP password follows a
    # changed integration URL"). Wer die Adresse wechselt, tippt das Passwort neu.
    def _host(adresse: str) -> str:
        try:
            teile = urllib.parse.urlparse(adresse or "")
        except ValueError:
            return ""
        return f"{teile.scheme}://{(teile.netloc or '').lower()}"

    getippt = password.strip()
    alter_host = _host(existing["url"]) if existing else ""
    if existing and alter_host and alter_host != _host(url) and (existing["password"] or ""):
        if not getippt:
            return RedirectResponse(
                f"/servers/{guild_id}?tab=amp&error=Adresse+geändert+—+bitte+das+Passwort+neu+eingeben",
                status_code=302)
    final_password = getippt or (existing["password"] if existing else "")
    await db_exec(
        "INSERT INTO amp_configs (guild_id,label,url,username,password,command_channel_id) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(guild_id) DO UPDATE SET label=excluded.label, url=excluded.url, "
        "username=excluded.username, password=excluded.password, command_channel_id=excluded.command_channel_id",
        (str(guild_id), label.strip(), url, username.strip(), final_password, command_channel_id),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=amp&success=Gespeichert", status_code=302)


async def _amp_cfg_for_guild(guild_id: int):
    return await db_one("SELECT * FROM amp_configs WHERE guild_id=?", (str(guild_id),))


# Maps cogs.amp.AMP_APP_STATES's category keys to their translated dashboard label - kept here
# (not in the cog) since it needs i18n's tr dict, which the cog has no access to.
# Just 4 broad stages now (was 14 in v1.14.19-23, collapsed per explicit request - see
# cogs.amp.AMP_APP_STATES's comment for why finer-grained AppState detail turned out unreliable).
_AMP_STATE_TR_KEYS = {
    "online": "amp_status_online", "offline": "amp_status_offline",
    "busy": "amp_status_busy", "error": "amp_status_error_state",
}


def _amp_state_label(state: str, tr: dict) -> str:
    return tr.get(_AMP_STATE_TR_KEYS.get(state, "amp_status_offline"), state)


@web.post("/servers/{guild_id}/amp/start")
async def amp_start_web(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    cfg = await _amp_cfg_for_guild(guild_id)
    if not cfg or not cfg.get("url"):
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Kein+Gameserver+verknüpft", status_code=302)
    amp_cog = bot.cogs.get("AMP")
    if not amp_cog:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Bot+nicht+verbunden", status_code=302)
    ok, error = await amp_cog._set_running(cfg, start=True)
    if not ok:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error={urllib.parse.quote(error[:150])}", status_code=302)
    return RedirectResponse(f"/servers/{guild_id}?tab=amp&success=Startbefehl+gesendet", status_code=302)


@web.post("/servers/{guild_id}/amp/stop")
async def amp_stop_web(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    cfg = await _amp_cfg_for_guild(guild_id)
    if not cfg or not cfg.get("url"):
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Kein+Gameserver+verknüpft", status_code=302)
    amp_cog = bot.cogs.get("AMP")
    if not amp_cog:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Bot+nicht+verbunden", status_code=302)
    ok, error = await amp_cog._set_running(cfg, start=False)
    if not ok:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error={urllib.parse.quote(error[:150])}", status_code=302)
    return RedirectResponse(f"/servers/{guild_id}?tab=amp&success=Stoppbefehl+gesendet", status_code=302)


@web.post("/servers/{guild_id}/amp/restart")
async def amp_restart_web(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    cfg = await _amp_cfg_for_guild(guild_id)
    if not cfg or not cfg.get("url"):
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Kein+Gameserver+verknüpft", status_code=302)
    amp_cog = bot.cogs.get("AMP")
    if not amp_cog:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Bot+nicht+verbunden", status_code=302)
    ok, error = await amp_cog._restart(cfg)
    if not ok:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error={urllib.parse.quote(error[:150])}", status_code=302)
    return RedirectResponse(f"/servers/{guild_id}?tab=amp&success=Neustart-Befehl+gesendet", status_code=302)


@web.post("/servers/{guild_id}/amp/delete")
async def amp_delete_web(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    await db_exec("DELETE FROM amp_configs WHERE guild_id=?", (str(guild_id),))
    had_custom_commands = await db_exec_rowcount(
        "DELETE FROM amp_instance_commands WHERE guild_id=?", (str(guild_id),)
    )
    if had_custom_commands:
        # Removes any custom /prefix-* commands this guild had - otherwise they'd linger,
        # pointing at a connection that no longer exists.
        guild_bot = bot._bot_for_guild(guild_id)
        amp_cog = guild_bot.cogs.get("AMP") if guild_bot else None
        if amp_cog:
            await amp_cog.resync_guild_commands(guild_id)
    return RedirectResponse(f"/servers/{guild_id}?tab=amp&success=Verbindung+gelöscht", status_code=302)


@web.post("/servers/{guild_id}/amp/instance/{instance_id}/command-name")
async def amp_instance_command_name(
    request: Request, guild_id: int, instance_id: str,
    start_name: str = Form(""), stop_name: str = Form(""), restart_name: str = Form(""),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild_bot = bot._bot_for_guild(guild_id)
    amp_cog = guild_bot.cogs.get("AMP") if guild_bot else None
    if not amp_cog:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Bot+nicht+verbunden", status_code=302)
    cfg = await _amp_cfg_for_guild(guild_id)
    if cfg and cfg.get("url"):
        # Same "cfg exists but url could theoretically be empty" guard every other _amp_cfg_
        # for_guild() caller in this file applies (e.g. amp_start_web right below) - normal
        # dashboard usage can never produce such a row (amp_save() rejects an empty URL before
        # ever writing one), but a crafted/corrupted backup restore could (the amp_configs
        # insert in _BACKUP_TBL_INSERT doesn't itself re-validate non-empty). This route was the
        # one place still checking bare `if cfg:` instead.
        is_ads, conn_error = await _amp_is_ads_instance(amp_cog, cfg, instance_id)
        if conn_error:
            # Fail CLOSED here, unlike the action routes below (which just show the connection
            # error and stop, nothing gets persisted either way): this specific check exists
            # because a saved custom command is a PERSISTENT way to later trigger an action
            # against whatever instance_id it names - if AMP can't be reached right now to
            # confirm this instance_id isn't the ADS's own, saving anyway would let exactly the
            # unsafe case through unverified, armed and waiting for the connection to come back.
            return RedirectResponse(f"/servers/{guild_id}?tab=amp&error={urllib.parse.quote(conn_error[:150])}", status_code=302)
        if is_ads:
            # Same reasoning as above, just for the confirmed (not merely unverifiable) case - a
            # custom command saved against the ADS's own instance_id would be a PERSISTENT way to
            # trigger an unverified action against it (worse than a one-off crafted POST to
            # /start etc., since it'd sit there as a real slash command anyone with manage_guild
            # could use going forward).
            return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Nicht+erlaubt", status_code=302)

    validated = {}
    for field, raw in (("start_name", start_name), ("stop_name", stop_name), ("restart_name", restart_name)):
        raw = raw.strip()
        if not raw:
            validated[field] = ""
            continue
        valid = amp_cog._valid_command_name(raw)
        if not valid:
            return RedirectResponse(
                f"/servers/{guild_id}?tab=amp&error=Ungültiger+Befehlsname+(nur+a-z,+0-9,+-,+_,+max.+32+Zeichen)",
                status_code=302,
            )
        validated[field] = valid

    # A plain per-column UNIQUE index can't express "unique across any of these 3 columns, for
    # any instance in this guild" - checked here instead. Own three values must also not
    # collide with each other (e.g. the same name typed for both start and stop).
    new_names = [v for v in validated.values() if v]
    if len(new_names) != len(set(new_names)):
        return RedirectResponse(
            f"/servers/{guild_id}?tab=amp&error=Die+drei+Befehlsnamen+müssen+sich+voneinander+unterscheiden",
            status_code=302,
        )
    if new_names:
        other_rows = await db_rows(
            "SELECT start_name, stop_name, restart_name FROM amp_instance_commands "
            "WHERE guild_id=? AND instance_id!=?",
            (str(guild_id), instance_id),
        )
        used = {row[col] for row in other_rows for col in ("start_name", "stop_name", "restart_name") if row[col]}
        if used & set(new_names):
            return RedirectResponse(
                f"/servers/{guild_id}?tab=amp&error=Befehlsname+wird+bereits+von+einer+anderen+Instanz+genutzt",
                status_code=302,
            )

    if not any(validated.values()):
        await db_exec(
            "DELETE FROM amp_instance_commands WHERE guild_id=? AND instance_id=?",
            (str(guild_id), instance_id),
        )
    else:
        await db_exec(
            "INSERT INTO amp_instance_commands (guild_id, instance_id, prefix, start_name, stop_name, restart_name) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(guild_id, instance_id) DO UPDATE SET "
            "start_name=excluded.start_name, stop_name=excluded.stop_name, restart_name=excluded.restart_name",
            (str(guild_id), instance_id, "", validated["start_name"], validated["stop_name"], validated["restart_name"]),
        )
    await amp_cog.resync_guild_commands(guild_id)
    return RedirectResponse(f"/servers/{guild_id}?tab=amp&success=Befehlsnamen+gespeichert", status_code=302)


@web.get("/servers/{guild_id}/amp/instances.json")
async def amp_instances_json(request: Request, guild_id: int):
    # Polled client-side (see server_config.html's amp tab) so a game's status tile updates
    # live in place without the admin having to manually reload the whole page to see the
    # current state.
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"instances": []}, status_code=403)
    cfg = await _amp_cfg_for_guild(guild_id)
    amp_cog = bot.cogs.get("AMP")
    if not cfg or not cfg.get("url") or not amp_cog:
        return JSONResponse({"instances": []})
    listing = await amp_cog._list_instances(cfg)
    tr = get_tr(request.session.get("lang", "de"))
    return JSONResponse({"instances": [
        {"id": i["id"], "color": i["color"], "label": _amp_state_label(i["state"], tr), "app_state": i["app_state"]}
        for i in listing["instances"]
    ]})


async def _amp_is_ads_instance(amp_cog, cfg: dict, instance_id: str) -> tuple[bool, str | None]:
    """Returns (is_ads, connection_error). The template never renders Start/Stop/Restart forms
    for the ADS controller's own tile (game_instances excludes module=='ADS'), and the Discord
    command path excludes it too via _resolve_target() - but that's UI/command-layer protection
    only. A hand-crafted POST straight to these three routes could still target the ADS's own
    instance_id, and ADSModule's {method}Instance calls were never verified to make sense
    against the ADS's own instance name (unlike a real game instance) - worst case it could
    affect the whole AMP connection for every hosted game at once. Checked here too so that
    safety guarantee doesn't depend on the admin only ever clicking the rendered buttons.
    connection_error is surfaced separately (rather than just treating a failed lookup as
    "not the ADS, proceed") so callers can bail out immediately with the real error instead of
    proceeding to _instance_action(), which would then make its own, equally doomed second
    login attempt against a connection that's already known to be down - the same "two round
    trips feels like the bot is hanging" issue fixed for cogs/amp.py's Discord command path in
    the same v1.14.47 round this was found in."""
    listing = await amp_cog._list_instances(cfg)
    if listing.get("connection_error"):
        return False, listing["error"]
    match = next((i for i in listing["instances"] if i["id"] == instance_id), None)
    return bool(match and match.get("module") == "ADS"), None


@web.post("/servers/{guild_id}/amp/instance/{instance_id}/start")
async def amp_instance_start_web(request: Request, guild_id: int, instance_id: str, instance_name: str = Form("")):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    cfg = await _amp_cfg_for_guild(guild_id)
    if not cfg or not cfg.get("url"):
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Kein+Gameserver+verknüpft", status_code=302)
    amp_cog = bot.cogs.get("AMP")
    if not amp_cog:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Bot+nicht+verbunden", status_code=302)
    is_ads, conn_error = await _amp_is_ads_instance(amp_cog, cfg, instance_id)
    if conn_error:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error={urllib.parse.quote(conn_error[:150])}", status_code=302)
    if is_ads:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Nicht+erlaubt", status_code=302)
    ok, error = await amp_cog._instance_action(cfg, instance_name, "Start")
    if not ok:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error={urllib.parse.quote(error[:150])}", status_code=302)
    return RedirectResponse(f"/servers/{guild_id}?tab=amp&success=Startbefehl+gesendet", status_code=302)


@web.post("/servers/{guild_id}/amp/instance/{instance_id}/stop")
async def amp_instance_stop_web(request: Request, guild_id: int, instance_id: str, instance_name: str = Form("")):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    cfg = await _amp_cfg_for_guild(guild_id)
    if not cfg or not cfg.get("url"):
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Kein+Gameserver+verknüpft", status_code=302)
    amp_cog = bot.cogs.get("AMP")
    if not amp_cog:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Bot+nicht+verbunden", status_code=302)
    is_ads, conn_error = await _amp_is_ads_instance(amp_cog, cfg, instance_id)
    if conn_error:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error={urllib.parse.quote(conn_error[:150])}", status_code=302)
    if is_ads:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Nicht+erlaubt", status_code=302)
    ok, error = await amp_cog._instance_action(cfg, instance_name, "Stop")
    if not ok:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error={urllib.parse.quote(error[:150])}", status_code=302)
    return RedirectResponse(f"/servers/{guild_id}?tab=amp&success=Stoppbefehl+gesendet", status_code=302)


@web.post("/servers/{guild_id}/amp/instance/{instance_id}/restart")
async def amp_instance_restart_web(request: Request, guild_id: int, instance_id: str, instance_name: str = Form("")):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    cfg = await _amp_cfg_for_guild(guild_id)
    if not cfg or not cfg.get("url"):
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Kein+Gameserver+verknüpft", status_code=302)
    amp_cog = bot.cogs.get("AMP")
    if not amp_cog:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Bot+nicht+verbunden", status_code=302)
    is_ads, conn_error = await _amp_is_ads_instance(amp_cog, cfg, instance_id)
    if conn_error:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error={urllib.parse.quote(conn_error[:150])}", status_code=302)
    if is_ads:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error=Nicht+erlaubt", status_code=302)
    ok, error = await amp_cog._instance_action(cfg, instance_name, "Restart")
    if not ok:
        return RedirectResponse(f"/servers/{guild_id}?tab=amp&error={urllib.parse.quote(error[:150])}", status_code=302)
    return RedirectResponse(f"/servers/{guild_id}?tab=amp&success=Neustart-Befehl+gesendet", status_code=302)


# ── Free Stuff ────────────────────────────────────────────────────────────────

@web.get("/servers/{guild_id}/freestuff", response_class=HTMLResponse)
async def freestuff_page(request: Request, guild_id: str, success: str = "", error: str = ""):
    if r := auth_redirect(request): return r
    token_set = await _token_configured()
    guild = bot.get_guild(int(guild_id))
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    user_allowed_tabs = await _viewer_allowed_tabs(request, guild_id)
    if user_allowed_tabs is not None and "freestuff" not in user_allowed_tabs:
        return _redirect_no_access(guild_id, user_allowed_tabs)
    channels = [{"id": str(c.id), "name": c.name} for c in guild.text_channels]
    cfg = await db_one("SELECT * FROM freestuff_channels WHERE guild_id=?", (guild_id,))
    return templates.TemplateResponse("freestuff.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": token_set,
        "active": f"server_{guild_id}",
        "guild_id": guild_id, "guild_name": guild.name,
        "channels": channels, "cfg": cfg,
        # Fuer die Ping-Auswahl - @everyone bleibt draussen, siehe _ping_roles().
        "roles": [{"id": str(r.id), "name": r.name} for r in guild.roles if not r.is_default()],
        "success": success, "error": error,
        "enabled_features": await _get_enabled_features(guild_id),
        "user_allowed_tabs": user_allowed_tabs,
        "plugin_nav": await _plugin_nav(guild_id),
    })


DEAL_PLATFORMS = {"steam", "gog", "humble", "fanatical", "gmg"}  # only ones with a CheapShark price API


@web.post("/servers/{guild_id}/freestuff/save")
async def freestuff_save(
    request: Request, guild_id: str,
    channel_id: str = Form(""),
    platforms: List[str] = Form(default=[]),
    deal_max_price: str = Form(""),
    deal_min_discount: str = Form("75"),
    deal_channel_id: str = Form(""),
    deal_platforms: List[str] = Form(default=[]),
    ping_role_id: str = Form(""),
    deal_ping_role_id: str = Form(""),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(int(guild_id))
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    valid_channel_ids = {str(c.id) for c in guild.text_channels}
    if channel_id and channel_id not in valid_channel_ids:
        return RedirectResponse(f"/servers/{guild_id}/freestuff?error=Ungültiger+Kanal", status_code=302)
    if deal_channel_id and deal_channel_id not in valid_channel_ids:
        return RedirectResponse(f"/servers/{guild_id}/freestuff?error=Ungültiger+Deal-Kanal", status_code=302)

    valid = {"epic", "steam", "gog", "humble", "fanatical", "gmg", "ea", "ubisoft", "battlenet", "itchio"}
    plat_str = ",".join(p for p in platforms if p in valid)
    if not plat_str:
        plat_str = "epic"
    try:
        max_price = float(deal_max_price.replace(",", ".")) if deal_max_price.strip() else None
    except ValueError:
        max_price = None
    try:
        min_disc = max(0, min(100, int(deal_min_discount or 75)))
    except ValueError:
        min_disc = 75
    deal_ch = deal_channel_id if deal_channel_id else None
    deal_plat_str = ",".join(p for p in deal_platforms if p in DEAL_PLATFORMS)
    if deal_ch and max_price and not deal_plat_str:
        # A deal channel + max price alone don't do anything without at least one selected
        # platform (check_loop only fetches deals for platforms actually in deal_platforms) -
        # the platform checkboxes start unchecked by design (v1.4.26), so this is an easy
        # trap to fall into: saving would otherwise silently produce a config the dashboard
        # status line shows as "active" while it never actually posts anything.
        return RedirectResponse(
            f"/servers/{guild_id}/freestuff?error=Bitte+mindestens+eine+Angebots-Plattform+wählen",
            status_code=302,
        )
    # Rollen gegen die des Servers pruefen, wie ueberall sonst - eine erfundene ID wuerde sonst
    # gespeichert und spaeter stumm ins Leere zeigen.
    _b = bot._bot_for_guild(int(guild_id)) if str(guild_id).isdigit() else None
    _g = _b.get_guild(int(guild_id)) if _b else None
    _gueltig = {str(r.id) for r in _g.roles if not r.is_default()} if _g else set()
    for _rid in (ping_role_id, deal_ping_role_id):
        if _rid.strip() and _rid.strip() not in _gueltig:
            return RedirectResponse(
                f"/servers/{guild_id}/freestuff?error=Ungültige+Rolle", status_code=302)
    await db_exec(
        """INSERT INTO freestuff_channels
               (guild_id, channel_id, platforms, deal_max_price, deal_min_discount, deal_channel_id,
                deal_platforms, ping_role_id, ping_enabled, deal_ping_role_id, deal_ping_enabled)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(guild_id) DO UPDATE SET
               channel_id=excluded.channel_id,
               platforms=excluded.platforms,
               deal_max_price=excluded.deal_max_price,
               deal_min_discount=excluded.deal_min_discount,
               deal_channel_id=excluded.deal_channel_id,
               deal_platforms=excluded.deal_platforms,
               ping_role_id=excluded.ping_role_id,
               ping_enabled=excluded.ping_enabled,
               deal_ping_role_id=excluded.deal_ping_role_id,
               deal_ping_enabled=excluded.deal_ping_enabled""",
        (guild_id, channel_id, plat_str, max_price, min_disc, deal_ch, deal_plat_str,
         ping_role_id.strip(), 1, deal_ping_role_id.strip(), 1),
    )
    return RedirectResponse(f"/servers/{guild_id}/freestuff?success=Gespeichert", status_code=302)


@web.post("/servers/{guild_id}/freestuff/test")
async def freestuff_test(request: Request, guild_id: str):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    cfg = await db_one("SELECT * FROM freestuff_channels WHERE guild_id=?", (guild_id,))
    if not cfg or not cfg.get("channel_id"):
        return RedirectResponse(
            f"/servers/{guild_id}/freestuff?error=Gratis-Spiele-Kanal+nicht+konfiguriert", status_code=302
        )
    # Find the bot that is connected to this guild
    target_bot = None
    for b in bot._bots.values():
        if b.get_guild(int(guild_id)):
            target_bot = b
            break
    if not target_bot:
        return RedirectResponse(
            f"/servers/{guild_id}/freestuff?error=Bot+nicht+mit+diesem+Server+verbunden", status_code=302
        )
    cog = target_bot.cogs.get("FreeStuff")
    if not cog:
        return RedirectResponse(
            f"/servers/{guild_id}/freestuff?error=FreeStuff-Modul+nicht+geladen", status_code=302
        )
    ch = target_bot.get_channel(int(cfg["channel_id"]))
    if not ch:
        return RedirectResponse(
            f"/servers/{guild_id}/freestuff?error=Kanal+nicht+gefunden", status_code=302
        )
    try:
        platforms = set((cfg["platforms"] or "epic").split(","))
        games = await cog._fetch_free(platforms)
        games = [g for g in games if g["platform"] in platforms]
        if not games:
            return RedirectResponse(
                f"/servers/{guild_id}/freestuff?error=Aktuell+keine+Gratis-Spiele+gefunden", status_code=302
            )
        for game in games:
            await cog._send_embed(ch, game, is_deal=False)
        return RedirectResponse(
            f"/servers/{guild_id}/freestuff?success={len(games)}+Spiel(e)+in+den+Kanal+gesendet",
            status_code=302,
        )
    except Exception as e:
        return RedirectResponse(
            f"/servers/{guild_id}/freestuff?error={urllib.parse.quote(str(e)[:120])}", status_code=302
        )


# ── Auto-Delete ───────────────────────────────────────────────────────────────

async def _reload_auto_delete():
    for b in bot._bots.values():
        cog = b.cogs.get("AutoDelete")
        if cog:
            await cog.reload()

@web.post("/servers/{guild_id}/auto-delete/save")
async def auto_delete_save(
    request: Request, guild_id: str, channel_id: str = Form(""), delay_seconds: str = Form(""),
    include_bot_messages: str = Form(""),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(int(guild_id))
    if not guild or channel_id not in {str(c.id) for c in guild.text_channels}:
        return RedirectResponse(f"/servers/{guild_id}?tab=autodelete&error=Ungültiger+Kanal", status_code=302)
    try:
        delay_int = int(delay_seconds)
    except (ValueError, TypeError):
        delay_int = 0
    if delay_int <= 0:
        # Used to silently save nothing here while still reporting "Gespeichert" — an
        # empty/invalid/zero delay is a form mistake, not a valid setting, so say so instead
        # of pretending it worked. (Turning an *existing* entry off has its own ✕ button
        # in the table above — this form is only for adding a new channel.)
        return RedirectResponse(
            f"/servers/{guild_id}?tab=autodelete&error=Ungültige+Verzögerung", status_code=302
        )
    include_bot_int = 1 if include_bot_messages else 0
    await db_exec(
        "INSERT INTO auto_delete_channels (guild_id, channel_id, delay_seconds, include_bot_messages) VALUES (?,?,?,?) "
        "ON CONFLICT(guild_id, channel_id) DO UPDATE SET delay_seconds=excluded.delay_seconds, "
        "include_bot_messages=excluded.include_bot_messages",
        (guild_id, channel_id, delay_int, include_bot_int),
    )
    await _reload_auto_delete()
    return RedirectResponse(f"/servers/{guild_id}?tab=autodelete&success=Gespeichert", status_code=302)

@web.post("/servers/{guild_id}/auto-delete/edit/{entry_id}")
async def auto_delete_edit(
    request: Request, guild_id: str, entry_id: int, channel_id: str = Form(""), delay_seconds: str = Form(""),
    include_bot_messages: str = Form(""),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(int(guild_id))
    if not guild or channel_id not in {str(c.id) for c in guild.text_channels}:
        return RedirectResponse(f"/servers/{guild_id}?tab=autodelete&error=Ungültiger+Kanal", status_code=302)
    try:
        delay_int = int(delay_seconds)
    except (ValueError, TypeError):
        delay_int = 0
    if delay_int <= 0:
        return RedirectResponse(f"/servers/{guild_id}?tab=autodelete&error=Ungültige+Verzögerung", status_code=302)
    include_bot_int = 1 if include_bot_messages else 0
    try:
        await db_exec(
            "UPDATE auto_delete_channels SET channel_id=?, delay_seconds=?, include_bot_messages=? "
            "WHERE id=? AND guild_id=?",
            (channel_id, delay_int, include_bot_int, entry_id, guild_id),
        )
    except Exception:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=autodelete&error=Für+diesen+Kanal+existiert+schon+eine+Regel", status_code=302
        )
    await _reload_auto_delete()
    return RedirectResponse(f"/servers/{guild_id}?tab=autodelete&success=Gespeichert", status_code=303)

@web.post("/servers/{guild_id}/auto-delete/delete/{entry_id}")
async def auto_delete_remove(request: Request, guild_id: str, entry_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    await db_exec("DELETE FROM auto_delete_channels WHERE id=? AND guild_id=?", (entry_id, guild_id))
    await _reload_auto_delete()
    return RedirectResponse(f"/servers/{guild_id}?tab=autodelete&success=Gelöscht", status_code=302)


# ── VRC-Link ──────────────────────────────────────────────────────────────────
# A member gets a personal link, opens a page of their own, proves the VRChat account is
# theirs by putting a short code into their VRChat status message, and a moderator (optionally) waves it
# through. The member-facing pages below are the only ones in this file that are reachable
# WITHOUT a dashboard login: the people using them are Discord members, not administrators.
# The token in the URL is what stands in for a login, and it is scoped to exactly one member
# on exactly one server and expires within the hour - see cogs/vrc_link.py for the rest.

async def _vrc_apply(guild_id: int, user_id: str, vrchat_name: str, revoke: bool = False) -> None:
    """Run the cog's own apply/revoke against the bot instance that serves this guild, so the
    dashboard and the slash commands can never end up doing two different things."""
    try:
        b = bot._bot_for_guild(guild_id)
        guild = b.get_guild(guild_id) if b else None
        member = guild.get_member(int(user_id)) if guild and str(user_id).isdigit() else None
        if not member:
            return
        from cogs.vrc_link import apply_link, revoke_link, sync_vrc_roles
        if revoke:
            await revoke_link(b, guild, member)
            return
        await apply_link(b, guild, member, vrchat_name)
        # "sobald der account verlinkt wurde": the VRChat roles this member's Discord roles
        # earn them are pushed the moment the link takes effect, not only on the next
        # interval - and an interval is optional on top of this, not a replacement for it.
        link = await db_one("SELECT * FROM vrc_links WHERE guild_id=? AND user_id=?",
                            (str(guild_id), str(user_id)))
        if link:
            await sync_vrc_roles(guild, member, link)
    except Exception as e:
        print(f"[vrc_link] dashboard apply failed for {user_id} in {guild_id}: {e}")


def _konto_schluessel_ok(roh: str) -> bool:
    """Does this look like a key this code hands out?

    Accepted are exactly three shapes: VRC_ACCOUNT_KEY, "vrc_" plus twelve hex digits, and
    a Discord snowflake from older data. Everything else is made up - and the value ends up
    both as a database key and as an element id on the page, so taking it as given would
    mean a row with any key at all and ids that fall apart.
    """
    return bool(roh) and bool(re.fullmatch(r"(0|vrc_[0-9a-f]{12}|[1-9]\d{0,19})", roh))


async def _sperre_vermerken(konto: str, status: int, meldung: str) -> str:
    """Record a network block VRChat reported, and return the text to show.

    The debug report and the connection test knock at VRChat themselves, so they are the
    first to learn about a block - but they used to only display it and forget. Meanwhile
    the card showed the last error of the background run, which cannot know about it.
    Three messages, none of them right.

    Returns the text to show the user, or "" when there is no block.
    """
    tief = (meldung or "").lower()
    # 429 is the plain rate limit; the captcha demand is the same thing wearing a different
    # hat - VRChat asks for one after too many failed attempts from an address.
    gesperrt = status == 429 or "too many" in tief or "captcha" in tief
    if not gesperrt:
        return ""
    # An hour is an estimate, not a documented figure - VRChat does not say how long it
    # holds. Long enough that the block is not kept alive by our own retries.
    bis = datetime.datetime.utcnow() + datetime.timedelta(minutes=60)
    text = (f"VRChat hat zu viele fehlgeschlagene Anmeldungen aus diesem Netz gesehen und "
            f"sperrt es vorübergehend. Das hat nichts mit Passwort oder 2FA zu tun. Der Bot "
            f"versucht es bis {bis.strftime('%H:%M')} UTC nicht erneut — jeder weitere "
            f"Versuch würde die Sperre verlängern.")
    try:
        await db_exec("UPDATE vrc_accounts SET retry_after=?, last_error=?, last_check=? "
                      "WHERE guild_id=?",
                      (bis.isoformat(), text, datetime.datetime.utcnow().isoformat(), konto))
    except Exception as e:
        # Not being able to write it down is no reason to withhold the finding.
        print(f"[vrchat] Sperre nicht vermerkt: {e}")
    return text


def _antwort_kurz(data: dict, roh: str) -> str:
    """What of a VRChat response may appear in the report.

    The report is meant to be copied and passed on. VRChat's /auth/user hands back the
    complete account profile on a successful sign-in - email address, date joined, friend
    list, worlds. Writing that in raw means it reaches everyone the report is forwarded to.

    So only what the diagnosis needs gets through. Error responses are small and contain
    nothing but the message, so those stay whole.
    """
    # No account id means this is not a profile - an error body, or something unparsable.
    # Those are short and safe to show as they came.
    if not isinstance(data, dict) or not data.get("id"):
        return roh[:600]
    # Exactly the fields that answer "who is this and what does VRChat want".
    erlaubt = ("id", "displayName", "requiresTwoFactorAuth", "requiresCaptcha",
               "twoFactorAuthEnabled", "emailVerified", "state")
    teile = [f'"{k}": {_djson.dumps(data[k])}' for k in erlaubt if k in data]
    # Say how much was held back, so nobody wonders whether the report is truncated.
    weggelassen = len(data) - len(teile)
    rest = f"  (+{weggelassen} weitere Felder nicht angezeigt)" if weggelassen > 0 else ""
    return "{" + ", ".join(teile) + "}" + rest


def _geheimnis_taugt(roh: str) -> bool:
    """Can a code actually be computed from this string?

    Mere presence says nothing: anything that is not readable base32 raises when signing
    in instead of producing a code. The page would otherwise report "lasts indefinitely"
    while every sign-in fails.
    """
    # VRChat shows the secret in groups of four; the spaces are display only.
    roh = (roh or "").strip().replace(" ", "")
    if not roh:
        return False
    try:
        import pyotp
        # Computing one is the only honest test - a format check would have to repeat
        # pyotp's own rules and would drift away from them.
        pyotp.TOTP(roh).now()
        return True
    except Exception:
        return False


@web.get("/settings/vrchat", response_class=HTMLResponse)
async def vrchat_settings_page(request: Request, error: str = "", success: str = ""):
    """The VRChat bot accounts of this installation, as cards.

    Not inside a guild's own tab: an account can serve several guilds, and asking for the
    credentials per guild would mean typing them again and again - with VRChat counting
    each one as another sign-in. Same arrangement as the Streaming-API page, which holds
    the Twitch apps every guild's settings then draw on.
    """
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r

    # Every account, default first. The list drives both the cards and everything derived
    # below, so it is fetched once.
    _alle = await vrc_accounts_list()
    # Which one currently holds the default role - normally VRC_ACCOUNT_KEY, but a
    # recorded successor once that row is gone.
    _standard = await vrc_standard_konto()

    konten = []
    for _row in _alle:
        _e = dict(_row)

        # An unusable secret from an older version may still be sitting in the row. It
        # blocks every sign-in - vrchat.login() aborts on it before it even offers the
        # route via a typed code - and used to be cleared only by vrc_session(), which
        # touches VRChat solely when a guild has a sync interval set. With all of them at
        # zero, the default, nothing ever came by. So it is discarded here, where somebody
        # is looking.
        _alt_text = (_e.get("last_error") or "")
        if "e-mail" in _alt_text.lower() or "email" in _alt_text.lower():
            # A prompt to enter an emailed code is not a fault but a next step. In the row
            # it would sit until the next successful sign-in - that is, exactly while none
            # is happening.
            try:
                await db_exec("UPDATE vrc_accounts SET last_error='' WHERE guild_id=?",
                              (_e["guild_id"],))
                _e["last_error"] = ""
            except Exception as _ex:
                print(f"[vrchat] E-Mail-Aufforderung nicht verworfen: {_ex}")

        # Is a usable secret stored? Decides the badge, the placeholder and which side of
        # the switch is preselected.
        _e["geheimnis_da"] = _geheimnis_taugt(_e.get("totp_secret") or "")
        if (_e.get("totp_secret") or "").strip() and not _e["geheimnis_da"]:
            # Present but unusable: discard it, for the same reason as above.
            try:
                await db_exec("UPDATE vrc_accounts SET totp_secret='' WHERE guild_id=?",
                              (_e["guild_id"],))
                print(f"[vrchat] unbrauchbares 2FA-Geheimnis bei {_e['guild_id']} verworfen")
            except Exception as _ex:
                print(f"[vrchat] konnte es nicht verwerfen: {_ex}")

        # The account needs no second factor at all - established by a successful sign-in,
        # never assumed. Only meaningful without a secret; with one the other path applies.
        _e["ohne_2fa"] = (not _e["geheimnis_da"]) and _e.get("needs_2fa") == 0
        # Does the sign-in hold without anyone doing anything? Either because a usable
        # secret is stored, or because the account asks for no second factor.
        _e["haelt_dauerhaft"] = _e["geheimnis_da"] or _e["ohne_2fa"]

        # When the stored error happened. Without it a message from an hour ago looks
        # exactly like one from a moment ago, and people go hunting for a cause that is
        # long gone - which is how an entire evening was spent at the wrong end.
        _e["fehler_zeit"] = ""
        _e["fehler_alt"] = False
        _rohz = (_e.get("last_check") or "").strip()
        if _rohz and _e.get("last_error"):
            try:
                _z = datetime.datetime.fromisoformat(_rohz)
                _e["fehler_zeit"] = _z.strftime("%H:%M")
                _e["fehler_alt"] = (datetime.datetime.utcnow() - _z
                                    ) > datetime.timedelta(minutes=10)
            except ValueError:
                # An unreadable timestamp is no reason to drop the page.
                pass

        # Until when sign-in attempts are paused. Only shown while it is still ahead of us.
        _e["pause_bis"] = ""
        _roh = (_e.get("retry_after") or "").strip()
        if _roh:
            try:
                _bis = datetime.datetime.fromisoformat(_roh)
                if _bis > datetime.datetime.utcnow():
                    _e["pause_bis"] = _bis.strftime("%H:%M")
            except ValueError:
                pass

        _e["anzeige"] = vrc_account_name(_row)
        _e["ist_standard"] = (_e["guild_id"] == _standard)
        # Did an older version leave its "username or password was rejected" behind? That
        # claim is wrong often enough to be worth flagging rather than repeating.
        _e["veraltete_meldung"] = "Benutzername oder Passwort wurde von VRChat abgelehnt" in (
            _e.get("last_error") or "")
        # Password, secret and cookies stay on the server. The page only needs to know
        # THAT something is stored, never what.
        for _geheim in ("password", "totp_secret", "auth_cookie", "two_factor_cookie"):
            _e[_geheim] = ""
        konten.append(_e)

    # Which guilds use which account - so it is visible who a deletion would affect,
    # rather than being noticed afterwards.
    _zuord, _zuord_ids = {}, {}
    try:
        # All assignments in one query. Asking vrc_account_for_guild() per guild was two
        # queries each - over a hundred for a page with fifty guilds. The fallback rule is
        # the same one it applies: an empty or unknown assignment means the default.
        _zuweisungen = {
            str(_r["guild_id"]): (_r["value"] or "").strip()
            for _r in await db_rows(
                "SELECT guild_id, value FROM guild_configs WHERE key='vrc_account'")}
        _vorhanden = {_r["guild_id"] for _r in _alle}
        for _g in await _guild_list(request):
            _wahl = _zuweisungen.get(str(_g["id"]), "")
            _konto_des_servers = _wahl if (_wahl and _wahl in _vorhanden) else _standard
            _zuord.setdefault(_konto_des_servers, []).append(_g["name"])
            _zuord_ids[str(_g["id"])] = _konto_des_servers
    except Exception as e:
        # The assignment is extra information; without it the page still works.
        print(f"[vrchat] Zuordnung der Server nicht ermittelbar: {e}")

    # For the tick boxes on each card: every guild, and per account the ones on it.
    try:
        _alle_server = [{"id": str(_g["id"]), "name": _g["name"]}
                        for _g in await _guild_list(request)]
    except Exception:
        _alle_server = []
    for _e in konten:
        _e["server"] = _zuord.get(_e["guild_id"], [])
        _e["server_ids"] = {_sid for _sid, _k in _zuord_ids.items() if _k == _e["guild_id"]}

    return templates.TemplateResponse("vrchat_settings.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request),
        "token_set": await _token_configured(),
        "active": "vrchat",
        "konten": konten,
        "alle_server": _alle_server,
        "error": error, "success": success,
    })


@web.post("/settings/vrchat/save")
async def vrc_account_save(request: Request):
    """Store a VRChat bot account and immediately try to sign in with it.

    Testing right here rather than offering a separate button: credentials that are only
    checked the first time something needs them fail hours later, in a background task, where
    the person who typed them is no longer looking.
    """
    # Admin-only, not per-server: one account can serve every guild, so a moderator of a
    # single guild must not be able to point it elsewhere - or read the result of trying.
    if r := admin_redirect(request): return r

    # Read the submitted form once; everything below works off this snapshot.
    form = await request.form()

    # The VRChat login name. Trimmed because leading spaces are always a typo here, and
    # capped so an oversized field cannot be written to the database or sent to VRChat.
    username = (form.get("vrc_username") or "").strip()[:200]

    # The password, NOT trimmed: a password may legitimately start or end with a space and
    # VRChat accepts it that way. Trimming turned a password that works in the browser into
    # "wrong password" here.
    password = (form.get("vrc_password") or "")[:500]

    # The 2FA secret. With it stored, vrc_session() in cogs/vrc_link.py renews the sign-in
    # on its own because the bot can compute the codes itself - that is the only way a
    # sign-in lasts beyond VRChat's roughly monthly cookie. Spaces are stripped because
    # VRChat displays the secret in groups of four.
    totp = (form.get("vrc_totp_secret") or "").strip().replace(" ", "")[:200]

    # A code typed in for this one sign-in. Never written to the database: it is valid for
    # about thirty seconds, so keeping it would store nothing useful.
    one_time = (form.get("vrc_code") or "").strip().replace(" ", "")[:16]

    # Which account row is being edited. Empty means "create a new one".
    #
    # Checked against the shape this code hands out, not taken as given: the value ends up
    # as a database key AND as an element id on the page. An unchecked one could create a
    # row with any key at all - unbounded in length, with characters that break the ids.
    konto = (form.get("vrc_konto") or "").strip()[:64]
    if konto and not _konto_schluessel_ok(konto):
        return RedirectResponse("/settings/vrchat?error=Ungültiger+Kontoschlüssel",
                                status_code=302)

    # The display name for the list. Collapses runs of whitespace so an all-space label
    # ends up empty rather than looking like a name made of nothing.
    label = " ".join((form.get("vrc_label") or "").split())[:60]

    if not konto:
        # Creating: find out whether this installation has any account at all.
        vorhanden = await vrc_accounts_list()
        if not vorhanden:
            # The very first account of an installation gets VRC_ACCOUNT_KEY, because every
            # guild without a choice of its own falls back to exactly that key.
            konto = VRC_ACCOUNT_KEY
        else:
            # Every later account gets a key of its own. Checking "is VRC_ACCOUNT_KEY free"
            # instead was a bug: after deleting the default account the key was free again,
            # so the next account created silently inherited every guild that had no choice
            # of its own. Hex, prefixed, so it can never collide with a Discord snowflake.
            konto = "vrc_" + secrets.token_hex(6)

    # The row as it currently stands - None when creating. Everything below compares
    # against it to decide what "leave it alone" means.
    existing = await db_one("SELECT * FROM vrc_accounts WHERE guild_id=?", (konto,))

    # An empty password box means "keep the stored one". The page never renders the saved
    # password back, so clearing the box would otherwise wipe it on every typo fix.
    if not password.strip() and existing:
        password = existing["password"]

    # Same for the secret: the page never shows it, so an empty box is not a delete command.
    if not totp and existing:
        totp = existing["totp_secret"] or ""

    # How the bot signs in - a genuine either/or. "geheimnis": it computes the codes from a
    # stored secret and the sign-in lasts indefinitely. "code": no secret, VRChat asks for a
    # code when it needs one.
    modus = (form.get("vrc_modus") or "").strip()

    # Whether the form carried a secret. Note this reads the FORM, not `totp` - by now that
    # may hold the stored one.
    getipptes_geheimnis = bool((form.get("vrc_totp_secret") or "").strip())

    if modus not in ("geheimnis", "code"):
        # No usable choice submitted (an older form, or a request from elsewhere).
        if getipptes_geheimnis:
            # Somebody typed a secret - that is the intent, whatever else is missing.
            modus = "geheimnis"
        else:
            # Otherwise keep whatever this account already does; nothing is switched over
            # unless it was asked for.
            modus = "code" if (existing and not (existing["totp_secret"] or "").strip()) \
                else "geheimnis"

    if modus == "code":
        # Drop the secret: it belongs to the other way. Keeping it would mean the bot goes
        # on computing codes while the page says they are entered by hand. No exception for
        # a secret that came along with the request - a collapsed input is still submitted
        # by the browser, so typing one and then switching would otherwise keep it.
        totp = ""
        # A stored error about the second factor is moot once the operator says there is
        # none. Leaving it would have the page contradict them with a message from before.
        if existing and "2fa" in (existing["last_error"] or "").lower():
            try:
                await db_exec("UPDATE vrc_accounts SET last_error='' WHERE guild_id=?",
                              (konto,))
            except Exception as _ex:
                print(f"[vrchat] alten 2FA-Fehler nicht entfernt: {_ex}")

    # Reject an unusable secret before it reaches the database. Previously any string was
    # stored, the card then claimed "lasts indefinitely", and every sign-in failed anyway
    # because no code can be derived from it. Two statements that contradict each other are
    # worse than one that is missing.
    if totp:
        try:
            import pyotp
            pyotp.TOTP(totp).now()
        except Exception:
            return RedirectResponse(
                "/settings/vrchat?error=" + urllib.parse.quote_plus(
                    "Das 2FA-Geheimnis ist unbrauchbar. Erwartet wird die Zeichenfolge, die "
                    "beim Einrichten neben dem QR-Code steht — Buchstaben A–Z und Ziffern "
                    "2–7, keine 0, 1 oder 8. Gespeichert wurde nichts."),
                status_code=302)

    # Without both of these there is nothing to try, and an empty row would only confuse.
    if not username or not password.strip():
        return RedirectResponse(
            f"/settings/vrchat?error=Benutzername+und+Passwort+erforderlich",
            status_code=302)

    # Two rows for the same VRChat user would mean two sessions on one account, hence twice
    # the sign-ins - which is exactly what triggers VRChat's rate limiting. The account
    # being edited is excluded, otherwise every save would be a duplicate of itself.
    doppelt = await db_one(
        "SELECT guild_id FROM vrc_accounts WHERE LOWER(username)=LOWER(?) AND guild_id<>?",
        (username, konto))
    if doppelt:
        return RedirectResponse(
            "/settings/vrchat?error=" + urllib.parse.quote_plus(
                f"Für „{username}“ gibt es schon ein Konto. Bearbeite es über das "
                f"Zahnrad statt ein zweites anzulegen."),
            status_code=302)

    from vrchat import login as vrc_login, VRChatError

    # Compares case- and whitespace-insensitively. A different spelling used to count as a
    # different account, which threw both cookies away - VRChat then saw a brand new sign-in
    # and asked for a code again.
    def _gleich(a, b):
        return (a or "").strip().casefold() == (b or "").strip().casefold()

    # Only the same VRChat user may reuse the stored session. Pointing the row at another
    # account has to start a real sign-in.
    same_account = bool(existing and _gleich(existing["username"], username))

    try:
        # The actual sign-in. Returns a reused session where possible, and carries VRChat's
        # cookies plus whether a second factor was involved.
        result = await vrc_login(
            username, password, totp,
            auth_cookie=existing["auth_cookie"] if same_account else "",
            two_factor_cookie=existing["two_factor_cookie"] if same_account else "",
            one_time_code=one_time,
        )
    except VRChatError as e:
        # The sign-in was refused. The credentials are still stored - they are what the
        # operator just entered, and losing them on every failed attempt would mean typing
        # them again each time.
        _text = str(e)[:500]
        # One exception: the prompt to enter an emailed code is not a fault, it is the next
        # step. Written into the row it would sit there until the next successful sign-in -
        # that is, exactly while none is happening. It still shows once in the redirect.
        if "e-mail" in _text.lower() or "email" in _text.lower():
            _text = ""
        await db_exec(
            "INSERT INTO vrc_accounts (guild_id, username, password, totp_secret, last_check, "
            "last_error, label, needs_2fa, needs_email, auth_cookie, two_factor_cookie) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(guild_id) DO UPDATE SET username=excluded.username, "
            "password=excluded.password, totp_secret=excluded.totp_secret, "
            "last_check=excluded.last_check, last_error=excluded.last_error, label=excluded.label, "
            "needs_2fa=excluded.needs_2fa, needs_email=excluded.needs_email, "
            "auth_cookie=excluded.auth_cookie, two_factor_cookie=excluded.two_factor_cookie",
            (konto, username, password, totp,
             datetime.datetime.utcnow().isoformat(), _text, label,
             # Whether the account needs a second factor is something only a successful
             # sign-in establishes. Writing a guess here would undo a measurement.
             existing["needs_2fa"] if existing else 1,
             existing["needs_email"] if existing else 1,
             # Keep the cookies only while this is still the same VRChat account. Pointing
             # the row at another one and failing used to leave the old session behind -
             # the next attempt then matched by name and sent a stranger's cookies along.
             existing["auth_cookie"] if (existing and same_account) else "",
             existing["two_factor_cookie"] if (existing and same_account) else ""),
        )
        return RedirectResponse(
            f"/settings/vrchat?error={urllib.parse.quote_plus(str(e))}",
            status_code=302)
    except Exception as e:
        # A network failure, a DNS hiccup, VRChat handing back something unparseable - none
        # of it should surface as a 500 on a page somebody is mid-way through filling in.
        print(f"[vrchat] unexpected error during login as {username!r}: {e!r}")
        return RedirectResponse(
            f"/settings/vrchat?error=VRChat+war+nicht+erreichbar",
            status_code=302)

    # From here the sign-in worked. VRChat's own account data tells us who it actually is.
    user = result["user"]
    await db_exec(
        "INSERT INTO vrc_accounts (guild_id, username, password, totp_secret, auth_cookie, "
        "two_factor_cookie, vrc_user_id, vrc_display_name, last_check, last_error, label, "
        "needs_2fa, needs_email, retry_after) "
        "VALUES (?,?,?,?,?,?,?,?,?,'',?,?,?,'') ON CONFLICT(guild_id) DO UPDATE SET "
        "username=excluded.username, password=excluded.password, totp_secret=excluded.totp_secret, "
        "auth_cookie=excluded.auth_cookie, two_factor_cookie=excluded.two_factor_cookie, "
        "vrc_user_id=excluded.vrc_user_id, vrc_display_name=excluded.vrc_display_name, "
        "last_check=excluded.last_check, last_error='', label=excluded.label, "
        "needs_2fa=excluded.needs_2fa, needs_email=excluded.needs_email, retry_after=''",
        (konto, username, password, totp, result["auth_cookie"],
         result["two_factor_cookie"], str(user.get("id") or ""),
         str(user.get("displayName") or ""), datetime.datetime.utcnow().isoformat(), label,
         # Now it is measured rather than assumed: VRChat either asked for a second factor
         # during this sign-in or it did not.
         1 if result.get("two_factor") else 0,
         1),
    )
    who = urllib.parse.quote_plus(str(user.get("displayName") or username))
    # Said on every save, because the difference decides whether anyone has to come back:
    # with a secret the bot renews by itself, without one VRChat's cookie runs out in about
    # a month and the connection stops with nobody knowing why.
    if totp:
        msg = f"Verbunden+als+{who}+—+die+Anmeldung+hält+dauerhaft"
    else:
        msg = (f"Verbunden+als+{who}"
               "+—+in+etwa+einem+Monat+ist+erneut+ein+Code+nötig")
    return RedirectResponse(f"/settings/vrchat?success={msg}", status_code=303)


@web.post("/settings/vrchat/test")
async def vrc_account_test(request: Request):
    """Is the stored sign-in still good? Without attempting one.

    Only asks, with the stored cookie, who the session belongs to. VRChat does not count
    that as a sign-in, so it cannot trigger a block - unlike the full debug report, which
    knocks once with the password at the end. That is why this is a button of its own:
    "is it still up" is the more frequent question and must cost nothing.
    """
    # Admin-only, same reason as saving: this account serves the whole installation.
    if r := admin_redirect(request): return r

    # Imported here rather than at module level so a missing VRChat module cannot keep the
    # dashboard from starting.
    import aiohttp
    from vrchat import API_BASE, TIMEOUT, _headers

    # Which account to check. Falls back to the default key so an older form still works.
    form = await request.form()
    # Unbekannte Form heisst Standardkonto - der Wert geht zwar nur in parametrisierte
    # Abfragen, aber was nicht wie ein Schluessel aussieht, ist auch keiner.
    konto = (form.get("konto") or VRC_ACCOUNT_KEY).strip()[:64]
    if not _konto_schluessel_ok(konto):
        konto = VRC_ACCOUNT_KEY
    row = await db_one("SELECT * FROM vrc_accounts WHERE guild_id=?", (konto,))
    if not row:
        return JSONResponse({"ok": False, "text": "Kein Konto hinterlegt."})
    if not row["auth_cookie"]:
        # No stored session means there is nothing to check without signing in - and that
        # is what the debug report is for.
        return JSONResponse({"ok": False, "text":
            "Keine gespeicherte Sitzung. Zum Prüfen müsste sich der Bot neu anmelden — "
            "dafür unten den Debug-Bericht nehmen."})

    try:
        async with aiohttp.ClientSession() as s_http:
            # /auth/user with the stored cookies: returns the account when the session is
            # still valid, and an error when it is not.
            async with s_http.get(
                    f"{API_BASE}/auth/user",
                    headers=_headers(row["auth_cookie"], row["two_factor_cookie"]),
                    timeout=TIMEOUT) as r:
                try:
                    data = await r.json(content_type=None)
                except Exception:
                    # Not JSON - treat it as "nothing usable came back" rather than raising.
                    data = {}
                if r.status == 200 and data.get("id"):
                    # Session is alive. Prefer VRChat's current display name; it may have
                    # changed since the row was written.
                    name = data.get("displayName") or row["vrc_display_name"] or "?"
                    from vrchat import _cookie_from
                    # VRChat renews the twoFactorAuth cookie even on a plain query.
                    # Dropping it would let the stored one expire while a fresh one was
                    # handed over - and then VRChat asks for a code again.
                    _neuer = _cookie_from(r, "twoFactorAuth")
                    await db_exec(
                        # The brake is moot while the session runs: it is meant to delay
                        # the next sign-in attempt, and none is needed. Left standing, the
                        # card reported "paused" while everything was fine.
                        "UPDATE vrc_accounts SET last_error='', retry_after='', "
                        "last_check=?, vrc_display_name=?, vrc_user_id=?, "
                        "two_factor_cookie=? WHERE guild_id=?",
                        (datetime.datetime.utcnow().isoformat(), name,
                         str(data.get("id") or ""),
                         _neuer or row["two_factor_cookie"], konto))
                    return JSONResponse({"ok": True, "text":
                        f"Verbunden als {name}. Die Anmeldung läuft."})
                # Not a valid session. Before blaming the cookie, check whether VRChat is
                # rate-limiting this network - that reads the same from here but means
                # something entirely different.
                from vrchat import _api_meldung
                sperre = await _sperre_vermerken(konto, r.status, _api_meldung(data))
                if sperre:
                    return JSONResponse({"ok": False, "text": sperre})
                return JSONResponse({"ok": False, "text":
                    f"Die gespeicherte Anmeldung gilt nicht mehr (HTTP {r.status}). "
                    f"VRChat lässt eine Sitzung etwa einen Monat gelten — oben einen "
                    f"neuen Code eintragen und speichern."})
    except Exception as e:
        # Network trouble, DNS, a hung connection: say so plainly instead of failing the
        # request. The type alone is enough here; the detail would only be noise.
        return JSONResponse({"ok": False, "text":
            f"VRChat war nicht erreichbar ({type(e).__name__})."})


@web.post("/settings/vrchat/debug")
async def vrc_account_debug(request: Request):
    """Says WHY the sign-in fails - as text to copy.

    Built because the page used to claim "username or password was rejected" on every
    refusal. VRChat answers with that same 401 for a captcha demand and for a block after
    too many attempts; only the response body says which it is. An operator spent days
    checking a password that had been right the whole time.

    Makes at most ONE sign-in attempt: every further one extends a possible block. The
    stored session is checked first because that costs nothing - if it is alive, the
    credentials are not the problem anyway. Password, secret and cookies are left out.
    """
    if r := admin_redirect(request): return r

    import aiohttp
    from vrchat import API_BASE, USER_AGENT, TIMEOUT, _headers, _basic_auth, _api_meldung

    form = await request.form()
    # Unbekannte Form heisst Standardkonto - der Wert geht zwar nur in parametrisierte
    # Abfragen, aber was nicht wie ein Schluessel aussieht, ist auch keiner.
    konto = (form.get("konto") or VRC_ACCOUNT_KEY).strip()[:64]
    if not _konto_schluessel_ok(konto):
        konto = VRC_ACCOUNT_KEY
    row = await db_one("SELECT * FROM vrc_accounts WHERE guild_id=?", (konto,))
    z = []
    z.append("═══ Phobos VRChat-Anmeldung — Debug ═══")
    z.append(f"Erzeugt: {datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC · Phobos v{VERSION}")
    z.append("")

    if not row:
        z.append("Kein VRChat-Konto hinterlegt — oben eintragen und speichern.")
        return JSONResponse({"bericht": "\n".join(z)})

    user = (row["username"] or "")
    pw = (row["password"] or "")

    # ── 1. Was hinterlegt ist ────────────────────────────────────────────────
    # No password, but everything that gives away a mistyped one: length, edge spaces,
    # non-ASCII. Those three are exactly what nobody spots by looking.
    z.append("── 1. Hinterlegtes Konto ──")
    z.append(f"  Benutzername:    {user!r}")
    if "@" in user:
        z.append("                   ⚠ sieht aus wie eine E-Mail-Adresse. Die VRChat-Website")
        z.append("                     nimmt beides an, diese Schnittstelle verlangt den")
        z.append("                     Benutzernamen. Einmal damit versuchen.")
    if user != user.strip():
        z.append("                   ⚠ Leerzeichen am Rand")
    hinweise = []
    if pw != pw.strip():
        hinweise.append("MIT Leerzeichen am Rand")
    if any(ord(c) > 127 for c in pw):
        hinweise.append("enthält Sonderzeichen außerhalb ASCII")
    z.append(f"  Passwort:        {len(pw)} Zeichen"
             + (" — " + ", ".join(hinweise) if hinweise else ""))
    z.append(f"  auth-Keks:       {'vorhanden' if row['auth_cookie'] else 'keiner'}")
    z.append(f"  2FA-Keks:        {'vorhanden' if row['two_factor_cookie'] else 'keiner'}")
    z.append(f"  Erkannt als:     {row['vrc_display_name'] or '—'} [{row['vrc_user_id'] or '—'}]")
    z.append(f"  Letzte Prüfung:  {row['last_check'] or '—'}")
    z.append(f"  Letzter Fehler:  {row['last_error'] or '—'}")
    z.append("")

    async with aiohttp.ClientSession() as s_http:
        # ── 2. Welche Adresse sieht VRChat ───────────────────────────────────
        # A captcha block attaches to the address, not the account. That is why the same
        # account can work in a browser at home and be refused here - the one thing that
        # is never visible from outside.
        z.append("── 2. Adresse dieses Servers (VRChat sperrt pro Adresse) ──")
        try:
            async with s_http.get("https://api.ipify.org",
                                  timeout=aiohttp.ClientTimeout(total=10)) as r:
                z.append(f"  {await r.text()}")
        except Exception as e:
            z.append(f"  nicht ermittelbar ({type(e).__name__})")
        z.append("")

        # ── 2b. Ist die Schnittstelle ueberhaupt offen? ──────────────────────
        # /config needs no sign-in and therefore does not count as a failed attempt. This
        # section separates two cases that otherwise feel identical: a block that only hits
        # the sign-in route, or one that shuts this address out entirely. Still 429 after
        # three hours does not mean "wait a moment" any more.
        z.append("── 2b. Schnittstelle ohne Anmeldung (/config) ──")
        try:
            async with s_http.get(f"{API_BASE}/config",
                                  headers={"User-Agent": USER_AGENT,
                                           "Accept": "application/json"},
                                  timeout=TIMEOUT) as r:
                text = await r.text()
                z.append(f"  HTTP {r.status}")
                if r.status == 200:
                    z.append("  → Die Schnittstelle antwortet dieser Adresse normal.")
                    z.append("    Gesperrt ist also nur der Anmeldeweg, nicht die Adresse.")
                else:
                    z.append(f"  {text[:300]}")
                    z.append("  → Auch ohne Anmeldung abgewiesen: die Sperre trifft diese")
                    z.append("    Adresse insgesamt, nicht nur das Anmelden.")
        except Exception as e:
            z.append(f"  nicht erreichbar: {type(e).__name__}: {str(e)[:200]}")
            z.append("  → Das ist kein VRChat-Problem, sondern Netz oder DNS auf diesem")
            z.append("    Server. Alles Weitere unten ist dann ohne Aussage.")
        z.append("")

        # No sign-in, but WITH the stored cookie: if VRChat answers differently here, it
        # is the cookie and not the address.
        # ── 3. Gespeicherte Sitzung ──────────────────────────────────────────
        z.append("── 3. Gespeicherte Sitzung (kostet keinen Anmeldeversuch) ──")
        sitzung_lebt = False
        if not row["auth_cookie"]:
            z.append("  keine gespeichert")
        else:
            try:
                async with s_http.get(
                        f"{API_BASE}/auth/user",
                        headers=_headers(row["auth_cookie"], row["two_factor_cookie"]),
                        timeout=TIMEOUT) as r:
                    text = await r.text()
                    z.append(f"  HTTP {r.status}")
                    if r.status == 200:
                        try:
                            z.append(f"  angemeldet als: {_djson.loads(text).get('displayName')}")
                        except Exception:
                            # Kein lesbares JSON - dann ist es auch kein Kontoprofil, aber
                            # kurz gehalten bleibt es trotzdem.
                            z.append(f"  {text[:200]}")
                        z.append("  → Die Sitzung lebt. Das Problem liegt NICHT bei den Zugangsdaten.")
                        sitzung_lebt = True
                    else:
                        z.append(f"  {text[:400]}")
                        z.append("  → abgelaufen, deshalb der Anmeldeversuch unten")
            except Exception as e:
                z.append(f"  Fehler: {type(e).__name__}: {str(e)[:200]}")
        z.append("")

        # ── 4. Ein Anmeldeversuch ────────────────────────────────────────────
        z.append("── 4. Anmeldung mit Benutzername und Passwort (genau ein Versuch) ──")
        # While a brake is on, this report stays quiet too. Otherwise the very tool used
        # to investigate the block would be what extends it - and checking whether it is
        # over would keep it alive.
        _pause = (row["retry_after"] if "retry_after" in row.keys() else "") or ""
        _wartet = False
        if _pause:
            try:
                _bis = datetime.datetime.fromisoformat(_pause)
                _wartet = _bis > datetime.datetime.utcnow()
            except ValueError:
                _wartet = False
        if _wartet and not sitzung_lebt:
            z.append(f"  übersprungen — VRChat sperrt dieses Netz gerade. Der nächste")
            z.append(f"  Versuch ist ab {_bis.strftime('%H:%M')} UTC sinnvoll; bis dahin")
            z.append(f"  würde jeder weitere die Sperre nur verlängern. Das gilt auch für")
            z.append(f"  diesen Bericht — deswegen fragt er jetzt nicht nach.")
        elif sitzung_lebt:
            # Knocking while the door stands open could only do harm - sign-in attempts
            # are what trigger VRChat's block.
            z.append("  übersprungen — die gespeicherte Sitzung läuft (Abschnitt 3).")
            z.append("  Ein Anmeldeversuch könnte hier nur eine Sperre auslösen.")
        elif not user or not pw:
            z.append("  übersprungen — Benutzername oder Passwort fehlt")
        else:
            try:
                h = _headers(two_factor_cookie=row["two_factor_cookie"])
                h["Authorization"] = _basic_auth(user, pw)
                async with s_http.get(f"{API_BASE}/auth/user", headers=h, timeout=TIMEOUT) as r:
                    text = await r.text()
                    try:
                        data = _djson.loads(text)
                    except Exception:
                        data = {}
                    z.append(f"  HTTP {r.status}")
                    gesetzt = [n for n in ("auth", "twoFactorAuth")
                               if any(c.startswith(f"{n}=") for c in r.headers.getall("Set-Cookie", []))]
                    z.append(f"  Set-Cookie:      {', '.join(gesetzt) if gesetzt else '(keiner)'}")
                    z.append(f"  VRChat sagt:     {_api_meldung(data) or '(kein Text)'}")
                    z.append(f"  Antwort:         {_antwort_kurz(data, text)}")
                    z.append("")
                    noetig = data.get("requiresTwoFactorAuth") or []
                    if r.status == 200 and data.get("id"):
                        z.append("  ⇒ ERGEBNIS: Die Anmeldung funktioniert. Benutzername und")
                        z.append("     Passwort sind richtig.")
                    elif noetig:
                        z.append("  ⇒ ERGEBNIS: Benutzername und Passwort sind RICHTIG.")
                        z.append(f"     VRChat will zusätzlich: {', '.join(str(x) for x in noetig)}")
                        if any("email" in str(x).lower() for x in noetig):
                            z.append("     Ein Code liegt im Postfach des VRChat-Kontos. Oben ins")
                            z.append("     Code-Feld eintragen und speichern.")
                        else:
                            z.append("     Den Code aus der Authenticator-App oben eintragen.")
                    elif data.get("requiresCaptcha") or "captcha" in (_api_meldung(data) or "").lower():
                        z.append("  ⇒ ERGEBNIS: VRChat verlangt ein Captcha. Das löst der Bot nicht.")
                        z.append("     Ursache ist fast immer eine Sperre nach zu vielen Versuchen")
                        z.append("     von der Adresse aus Abschnitt 2. Eine Stunde nichts tun,")
                        z.append("     dann genau einmal speichern. Über das Passwort sagt das")
                        z.append("     nichts aus.")
                        if await _sperre_vermerken(konto, r.status, _api_meldung(data)):
                            z.append("     Der Bot pausiert ab jetzt von allein.")
                    elif r.status == 401:
                        z.append("  ⇒ ERGEBNIS: abgelehnt, ohne dass VRChat einen Grund nennt.")
                        z.append("     Möglich sind: Passwort wirklich falsch · E-Mail statt")
                        z.append("     Benutzername eingetragen · eine Sperre auf der Adresse aus")
                        z.append("     Abschnitt 2. Der Text unter „VRChat sagt“ entscheidet.")
                    elif r.status == 403:
                        z.append("  ⇒ ERGEBNIS: VRChat weist die Anfrage ab (403). Das kommt bei")
                        z.append("     gesperrten Konten und bei einer offenen Bestätigung, die im")
                        z.append("     Browser abgenickt werden muss.")
                    elif r.status == 429:
                        z.append("  ⇒ ERGEBNIS: VRChat sperrt dieses Netz vorübergehend, weil")
                        z.append("     zu viele Anmeldungen fehlgeschlagen sind. Das hat NICHTS")
                        z.append("     mit Passwort oder 2FA zu tun — auch richtige Daten")
                        z.append("     werden jetzt abgelehnt. Nur Warten hilft; jeder weitere")
                        z.append("     Versuch verlängert die Sperre.")
                        gemerkt = await _sperre_vermerken(konto, r.status, _api_meldung(data))
                        if gemerkt:
                            z.append("     Der Bot pausiert ab jetzt von allein.")
                    else:
                        z.append(f"  ⇒ ERGEBNIS: unerwarteter Status {r.status}.")
            except Exception as e:
                z.append(f"  Fehler beim Versuch: {type(e).__name__}: {str(e)[:300]}")

    z.append("")
    z.append("Diese Ausgabe enthält kein Passwort und keine Sitzungsdaten.")
    return JSONResponse({"bericht": "\n".join(z)})


@web.post("/settings/vrchat/meldung")
async def vrc_meldung_weg(request: Request):
    """Clear an account's stored error message.

    It is a state from back then, not a live status: written on the last sign-in attempt
    and cleared only on the next successful one. Someone not actively using VRChat is left
    with a red box that nothing removes.

    Only the display is cleared. If the error happens again it comes back - that is the
    difference between clearing and hiding.
    """
    if r := admin_redirect(request): return r
    form = await request.form()
    # Unbekannte Form heisst Standardkonto - der Wert geht zwar nur in parametrisierte
    # Abfragen, aber was nicht wie ein Schluessel aussieht, ist auch keiner.
    konto = (form.get("konto") or VRC_ACCOUNT_KEY).strip()[:64]
    if not _konto_schluessel_ok(konto):
        konto = VRC_ACCOUNT_KEY
    # Only the message. The brake stays: it protects against extending a block, and that
    # has nothing to do with whether anyone has read the message.
    await db_exec("UPDATE vrc_accounts SET last_error='' WHERE guild_id=?", (konto,))
    return RedirectResponse("/settings/vrchat", status_code=303)


@web.post("/settings/vrchat/server")
async def vrc_account_server(request: Request):
    """Which Discord guilds use this bot - set from the account card.

    The same assignment that sits in each guild's VRC-Link tab, seen from the other side:
    there a guild picks its bot, here a bot picks its guilds. Both write the same key,
    otherwise there would be two truths about one thing.

    A guild can only ever have ONE bot. So this does not just set, it also takes away:
    whoever was on this account and is no longer ticked loses the assignment and falls
    back to the default account.
    """
    if r := admin_redirect(request): return r
    form = await request.form()
    konto = (form.get("konto") or "").strip()[:64]
    if not konto:
        return RedirectResponse("/settings/vrchat?error=Kein+Konto+angegeben", status_code=302)
    # Assigning to an account that does not exist would leave guilds pointing nowhere.
    if not await db_one("SELECT guild_id FROM vrc_accounts WHERE guild_id=?", (konto,)):
        return RedirectResponse("/settings/vrchat?error=Dieses+Konto+gibt+es+nicht",
                                status_code=302)

    # Nothing to set for the default account: a guild without a choice of its own ends up
    # there anyway. Its boxes are disabled and it has no submit button - but a submitted
    # form would still act, and disabled fields are not sent, so it would clear every
    # assignment pointing at it.
    if konto == await vrc_standard_konto():
        return RedirectResponse("/settings/vrchat", status_code=303)

    # Only guilds this session may actually see. Without that, a forged form could move
    # the assignments of guilds the user has no business with.
    erlaubt = {str(g["id"]) for g in await _guild_list(request)}
    gewaehlt = {str(x) for x in form.getlist("server")} & erlaubt

    for gid in erlaubt:
        vorher = (await get_guild_config(int(gid), "vrc_account") or "").strip()
        if gid in gewaehlt:
            # Ticked: point it here, unless it already does.
            if vorher != konto:
                await set_guild_config(int(gid), "vrc_account", konto)
        elif vorher == konto:
            # Unticked and it used to be here: drop the assignment, which sends the guild
            # back to the default account.
            await set_guild_config(int(gid), "vrc_account", "")
    return RedirectResponse("/settings/vrchat?success=Zuordnung+gespeichert", status_code=303)


@web.post("/settings/vrchat/delete")
async def vrc_account_delete(request: Request):
    """Remove one account row, and clean up what pointed at it."""
    # Admin-only for the same reason as saving it - see there.
    if r := admin_redirect(request): return r
    form = await request.form()
    # Unbekannte Form heisst Standardkonto - der Wert geht zwar nur in parametrisierte
    # Abfragen, aber was nicht wie ein Schluessel aussieht, ist auch keiner.
    konto = (form.get("konto") or VRC_ACCOUNT_KEY).strip()[:64]
    if not _konto_schluessel_ok(konto):
        konto = VRC_ACCOUNT_KEY
    await db_exec("DELETE FROM vrc_accounts WHERE guild_id=?", (konto,))
    # Guilds that pointed here would otherwise point nowhere. vrc_account_for_guild()
    # catches that and falls back, but the tab would still show an account that is gone.
    try:
        await db_exec("DELETE FROM guild_configs WHERE key='vrc_account' AND value=?", (konto,))
    except Exception as e:
        print(f"[vrchat] Zuweisungen zu {konto} nicht aufgeraeumt: {e}")
    # If that was the default account, hand the role to a remaining one and write it down.
    # Recomputing it every time would be unstable: the list is sorted by display name, so
    # renaming an account would move the default and drag every guild without a choice
    # along with it.
    try:
        uebrig = await vrc_accounts_list()
        if uebrig and not any(r["guild_id"] == VRC_ACCOUNT_KEY for r in uebrig):
            jetzt = (await get_config("vrc_standard_konto") or "").strip()
            if not jetzt or not any(r["guild_id"] == jetzt for r in uebrig):
                await set_config("vrc_standard_konto", uebrig[0]["guild_id"])
        elif not uebrig:
            # Nothing left - clear the note so a fresh account starts from scratch.
            await set_config("vrc_standard_konto", "")
    except Exception as e:
        print(f"[vrchat] Nachfolger fuer das Standardkonto nicht gesetzt: {e}")
    return RedirectResponse("/settings/vrchat?success=VRChat-Konto+entfernt", status_code=303)


@web.post("/servers/{guild_id}/vrc/decide/{link_id}")
async def vrc_decide(request: Request, guild_id: int, link_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    action = form.get("action", "")
    row = await db_one("SELECT * FROM vrc_links WHERE id=? AND guild_id=?", (link_id, str(guild_id)))
    if not row:
        return RedirectResponse(f"/servers/{guild_id}?tab=vrclink&error=Nicht+gefunden", status_code=302)
    who = request.session.get("username", "admin")
    now = datetime.datetime.utcnow().isoformat()
    if action == "approve":
        await db_exec(
            "UPDATE vrc_links SET status='approved', decided_at=?, decided_by=? WHERE id=?",
            (now, who, link_id))
        await _vrc_apply(guild_id, row["user_id"], row["vrchat_name"])
        # Freigeben heisst: ab jetzt gehoert die Person dazu. Bis hierher bekam sie dabei
        # nur ihre Discord-Rolle - die VRChat-Gruppe wurde nicht einmal angesehen, und
        # die Einladung musste auf den naechsten Reihendurchgang warten, der alle zehn
        # Minuten sechs Konten durchgeht. Gemeldet als "wenn der user in dc frei gegeben
        # wirt zb eine rolle bekommt dann soll der user auch ... die einladung bekommen".
        #
        # _vrc_sync_group() schreibt den Gruppenstand und laedt danach ein, wenn der
        # Server das eingeschaltet hat und die Person noch nicht drin ist. Fehler bleiben
        # dort: die Freigabe selbst hat geklappt, und sie an einer VRChat-Stoerung
        # scheitern zu lassen waere das schlechtere Verhalten.
        try:
            frisch = await db_one("SELECT * FROM vrc_links WHERE id=?", (link_id,))
            await _vrc_sync_group(guild_id, frisch or row)
        except Exception as e:
            print(f"[vrc_link] Gruppenstand nach Freigabe von link {link_id}: {e}")
        # Dieselbe Entscheidung, nur ueber das Dashboard getroffen: die Meldung im
        # Freigabe-Kanal muss trotzdem zumachen, die Direktnachricht trotzdem raus.
        await _vrc_review_nachtragen(guild_id, link_id, True, "", who)
        msg = "Freigegeben"
    elif action == "revoke":
        # Back to pending rather than deleted: the member keeps their entry and the moderator
        # keeps the history of who asked for what, which a delete would throw away.
        await db_exec(
            "UPDATE vrc_links SET status='pending', decided_at=?, decided_by=? WHERE id=?",
            (now, who, link_id))
        await _vrc_apply(guild_id, row["user_id"], row["vrchat_name"], revoke=True)
        msg = "Freigabe+zurückgenommen"
    elif action == "delete":
        # Reihenfolge wie beim Selbst-Loesen: zuruecknehmen, solange die Zeile noch da ist.
        if row["status"] == "approved":
            await _vrc_apply(guild_id, row["user_id"], row["vrchat_name"], revoke=True)
        # Eine wartende Anfrage zu loeschen IST die Ablehnung - also dasselbe Nachspiel wie
        # beim Knopf im Kanal, solange die Zeile noch steht.
        if row["status"] == VRC_STATE_PENDING:
            await _vrc_review_nachtragen(guild_id, link_id, False, str(form.get("grund") or ""),
                                         who)
        await db_exec("DELETE FROM vrc_links WHERE id=?", (link_id,))
        msg = "Eintrag+gelöscht"
    else:
        return RedirectResponse(f"/servers/{guild_id}?tab=vrclink&error=Unbekannte+Aktion", status_code=302)
    return RedirectResponse(f"/servers/{guild_id}?tab=vrclink&success={msg}", status_code=303)


@web.post("/servers/{guild_id}/vrc/invite/{link_id}")
async def vrc_force_invite(request: Request, guild_id: int, link_id: int):
    """Die Gruppeneinladung von Hand ausloesen - und sagen, was VRChat geantwortet hat.

    Gebaut, weil "es passiert nichts" von aussen immer gleich aussieht, egal woran es
    liegt: der Schalter ist aus, die Person gilt schon als eingeladen, sie ist noch nicht
    an der Reihe (der Reihendurchgang sieht alle zehn Minuten sechs Konten an), oder dem
    Bot-Konto fehlt in der VRChat-Gruppe schlicht das Recht dazu. Vier Ursachen, ein Bild.

    Dieser Knopf geht an allem davon vorbei: er fragt nicht nach dem Schalter, nicht nach
    dem Vermerk und nicht nach der Bremse, sondern schickt die Einladung und gibt die
    Antwort von VRChat unveraendert weiter. Damit ist nach einem Klick klar, welcher der
    vier Faelle vorliegt.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    ziel = f"/servers/{guild_id}?tab=vrclink"
    link = await db_one("SELECT * FROM vrc_links WHERE id=? AND guild_id=?",
                        (link_id, str(guild_id)))
    if not link:
        return RedirectResponse(f"{ziel}&error=Nicht+gefunden", status_code=302)
    if not link["vrc_user_id"]:
        return RedirectResponse(
            f"{ziel}&error=" + urllib.parse.quote_plus(
                "Für diese Verknüpfung ist kein VRChat-Konto hinterlegt."), status_code=302)
    group_id = (await get_guild_config(guild_id, "vrc_group_id") or "").strip()
    if not group_id:
        return RedirectResponse(
            f"{ziel}&error=" + urllib.parse.quote_plus(
                "Für diesen Server ist keine VRChat-Gruppe eingestellt."), status_code=302)
    if link["vrc_group_member"]:
        return RedirectResponse(
            f"{ziel}&success=" + urllib.parse.quote_plus(
                f"{link['vrchat_name']} ist bereits in der Gruppe — keine Einladung nötig."),
            status_code=303)

    from cogs.vrc_link import send_group_invite
    zustand, detail = await send_group_invite(group_id, link["vrc_user_id"], guild_id)
    print(f"[vrc_link] Einladung von Hand an {link['vrchat_name']}: {zustand}"
          + (f" ({detail})" if detail else ""))
    if zustand in ("sent", "already"):
        await _einladung_vermerken(guild_id, link_id)
        wort = ("Einladung an {name} gesendet." if zustand == "sent"
                else "{name} war bereits eingeladen oder ist Mitglied.")
        return RedirectResponse(
            f"{ziel}&success=" + urllib.parse.quote_plus(
                wort.replace("{name}", link["vrchat_name"])), status_code=303)
    # Der Grund kommt unveraendert durch. "Es hat nicht geklappt" waere genau die Antwort,
    # die diesen Knopf ueberfluessig machen wuerde - fehlende Gruppenrechte und eine
    # Bremse von VRChat verlangen voellig verschiedene Reaktionen.
    return RedirectResponse(
        f"{ziel}&error=" + urllib.parse.quote_plus(
            f"Einladung an {link['vrchat_name']} fehlgeschlagen: {detail or zustand}"),
        status_code=303)


# Wie lange ein Sammel-Einladen hoechstens arbeitet, bevor es mit Zwischenstand
# zurueckkommt. Eine Webanfrage, die zwei Minuten haengt, sieht fuer jeden Browser wie ein
# Ausfall aus - lieber in mehreren Klicks, jeder mit einer Zahl am Ende.
async def _einladung_vermerken(guild_id: int, link_id) -> None:
    """Festhalten, dass eine Einladung wirklich herausging - und die Bremse loesen.

    Stand dreimal fast gleich da (Einzelknopf, Sammelknopf, automatischer Weg). Zusammen
    gezogen, weil die beiden Haelften zusammengehoeren: wer vermerkt ist, braucht keine
    Bremse mehr, und wer nicht vermerkt ist, darf nicht gebremst bleiben.
    """
    from cogs.vrc_link import _einladung_versucht
    try:
        _einladung_versucht.pop((int(guild_id), int(link_id)), None)
    except (TypeError, ValueError):
        pass
    try:
        await db_exec("UPDATE vrc_links SET vrc_group_invited=? WHERE id=?",
                      (datetime.datetime.utcnow().isoformat(), link_id))
    except Exception as e:
        print(f"[vrc_link] Einladungsvermerk fuer {link_id} nicht gespeichert: {e}")


# Welche Server gerade einen Sammellauf haben. Ein zweiter Klick waehrenddessen wuerde
# dieselben Leute ein zweites Mal anschreiben - und zwei Laeufe nebeneinander sind genau
# das Anfragemuster, auf das VRChats Bremse ausgelegt ist. Der Knopf schaltet sich zwar
# im Browser ab, aber das schuetzt nur den einen Browser.
_sammel_laeuft: set = set()

EINLADUNG_ZEITBUDGET = 20.0
# Pause zwischen zwei Einladungen. VRChat bremst, wer zu schnell schreibt, und ein
# Sammellauf ist genau das Muster, auf das diese Bremse ausgelegt ist.
EINLADUNG_ABSTAND = 0.8


@web.post("/servers/{guild_id}/vrc/invite-all")
async def vrc_invite_all(request: Request, guild_id: int):
    """Alle einladen, die noch nicht in der Gruppe sind - auch die, die als eingeladen gelten.

    Gebraucht, weil bis v1.19.3 jeder Fehlversuch als erledigt vermerkt wurde: fehlte dem
    Bot-Konto das Recht zum Einladen, ist seitdem jeder abgehakt, ohne je eine bekommen
    zu haben. Der Vermerk wird hier deshalb bewusst uebergangen - "alle sollen das nochmal
    bekommen" ist der ganze Zweck.

    Drei Vorkehrungen, damit daraus kein Schaden wird:
    - Abstand zwischen den Anfragen, weil VRChat bremst, wer zu schnell schreibt.
    - Ein Zeitbudget: was nicht mehr hineinpasst, bleibt fuer den naechsten Klick liegen.
      Die Antwort sagt, wie viele noch offen sind.
    - Abbruch nach drei gleichen Fehlern. Scheitert es an fehlenden Gruppenrechten,
      scheitert es bei jedem - hundertmal dieselbe Ablehnung zu kassieren bringt niemanden
      weiter und faellt bei VRChat auf.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    ziel = f"/servers/{guild_id}?tab=vrclink"
    group_id = (await get_guild_config(guild_id, "vrc_group_id") or "").strip()
    if not group_id:
        return RedirectResponse(
            f"{ziel}&error=" + urllib.parse.quote_plus(
                "Für diesen Server ist keine VRChat-Gruppe eingestellt."), status_code=302)

    if guild_id in _sammel_laeuft:
        return RedirectResponse(
            f"{ziel}&error=" + urllib.parse.quote_plus(
                "Es läuft gerade schon ein Sammel-Einladen für diesen Server."),
            status_code=303)

    offen = await db_rows(
        "SELECT * FROM vrc_links WHERE guild_id=? AND status=? "
        "AND COALESCE(vrc_user_id,'')<>'' AND COALESCE(vrc_group_member,0)=0 "
        "ORDER BY COALESCE(vrc_group_invited,''), id",
        (str(guild_id), VRC_STATE_APPROVED))
    if not offen:
        return RedirectResponse(
            f"{ziel}&success=" + urllib.parse.quote_plus(
                "Niemand wartet auf eine Einladung — alle Verknüpften sind in der Gruppe."),
            status_code=303)

    from cogs.vrc_link import send_group_invite
    begonnen = time.monotonic()
    gesendet = schon = fehler = 0
    letzter_grund = ""
    gleiche_fehler = 0
    erledigt = 0
    _sammel_laeuft.add(guild_id)
    try:
        for link in offen:
            if time.monotonic() - begonnen > EINLADUNG_ZEITBUDGET:
                break
            if erledigt:
                await asyncio.sleep(EINLADUNG_ABSTAND)
            zustand, detail = await send_group_invite(group_id, link["vrc_user_id"], guild_id)
            erledigt += 1
            if zustand in ("sent", "already"):
                if zustand == "sent":
                    gesendet += 1
                else:
                    schon += 1
                # Eine geglueckte Einladung macht die Serie kaputt: der Abbruch unten soll
                # greifen, wenn es DURCHGEHEND scheitert, nicht wenn sich drei Fehlschlaege
                # ueber den ganzen Lauf verteilen und dazwischen alles klappt.
                gleiche_fehler = 0
                letzter_grund = ""
                await _einladung_vermerken(guild_id, link["id"])
                continue
            fehler += 1
            gleiche_fehler = gleiche_fehler + 1 if detail == letzter_grund else 1
            letzter_grund = detail
            if gleiche_fehler >= 3:
                # Dreimal hintereinander dasselbe heisst: es liegt nicht an dieser Person.
                break
    finally:
        _sammel_laeuft.discard(guild_id)
    rest = len(offen) - erledigt
    print(f"[vrc_link] Sammel-Einladung in {guild_id}: {gesendet} gesendet, "
          f"{schon} bereits, {fehler} fehlgeschlagen, {rest} offen")

    teile = [f"{gesendet} eingeladen"]
    if schon:
        teile.append(f"{schon} waren schon eingeladen")
    if fehler:
        teile.append(f"{fehler} fehlgeschlagen")
    if rest > 0:
        teile.append(f"{rest} noch offen — noch einmal klicken")
    text = " · ".join(teile)
    if fehler and gesendet == 0 and schon == 0:
        # Nichts ging durch: der Grund ist die eigentliche Nachricht, nicht die Zahl.
        # "already" zaehlt dabei als Erfolg - VRChat sagt damit, dass die Person bereits
        # eingeladen ist, und das ist kein Fehlschlag, sondern das gewuenschte Ergebnis.
        return RedirectResponse(
            f"{ziel}&error=" + urllib.parse.quote_plus(
                f"Keine Einladung ging durch. VRChat sagt: {letzter_grund or 'kein Grund genannt'}"),
            status_code=303)
    if fehler:
        text += f" ({letzter_grund})" if letzter_grund else ""
    return RedirectResponse(f"{ziel}&success=" + urllib.parse.quote_plus(text),
                            status_code=303)


@web.post("/servers/{guild_id}/vrc/refresh")
async def vrc_refresh(request: Request, guild_id: int):
    """Re-apply role and nickname to every approved link - the "Bulk actions" of the service
    this was modelled on, for when the nickname format changed after people already linked."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    rows = await db_rows(
        "SELECT * FROM vrc_links WHERE guild_id=? AND status='approved'", (str(guild_id),))
    done = 0
    umbenannt = 0
    for row in rows:
        # Das VRChat-Profil WIRKLICH neu lesen. Vorher hat dieser Knopf nur Rolle und
        # Spitznamen aus dem gespeicherten Namen neu gesetzt - wer sich bei VRChat umbenannt
        # hatte, behielt hier also ewig den alten Namen, obwohl genau dieser Knopf laut
        # Beschreibung der Weg dafuer ist. Kostet eine Anfrage je Mitglied; deshalb sitzt er
        # hinter einem Knopf und auf keiner Zeitschaltuhr.
        neuer_name = row["vrchat_name"]
        if row["vrc_user_id"]:
            from cogs.vrc_link import fetch_profile, profile_fields
            state, user = await fetch_profile(row["vrc_user_id"], guild_id)
            if state == "ok" and user:
                fields = profile_fields(user)
                neuer_name = fields["vrchat_name"] or row["vrchat_name"]
                try:
                    await db_exec(
                        "UPDATE vrc_links SET vrchat_name=?, vrc_trust=?, vrc_age_verified=?, "
                        "vrc_supporter=?, vrc_avatar=? WHERE id=?",
                        (neuer_name, fields["vrc_trust"], fields["vrc_age_verified"],
                         fields["vrc_supporter"], fields["vrc_avatar"], row["id"]),
                    )
                    if neuer_name != row["vrchat_name"]:
                        umbenannt += 1
                except Exception as e:
                    # Der neue Name kann mit einer anderen Verknuepfung auf diesem Server
                    # kollidieren - dann gewinnt der eindeutige Index, und dieses eine
                    # Mitglied bleibt, wie es war. Der Rest laeuft weiter.
                    print(f"[vrc_link] Auffrischen von {row['id']} fehlgeschlagen: {e}")
                    neuer_name = row["vrchat_name"]
        # Sequential on purpose: each iteration is one or two Discord edits, and firing a few
        # hundred of them at once is how a bot earns a rate limit that stalls everything else
        # it is doing. discord.py serialises per route anyway, so this only looks slower.
        #
        # The group is re-read here too, which is one VRChat request per member. That is a lot,
        # and it is why this sits behind a button an admin presses deliberately rather than on
        # any timer - "refresh everything" is exactly when somebody wants the group state to be
        # current, and no_op when no group is configured.
        await _vrc_sync_group(guild_id, row)
        await _vrc_apply(guild_id, row["user_id"], neuer_name)
        done += 1
    hinweis = f"{done}+Verknüpfung(en)+aufgefrischt"
    if umbenannt:
        hinweis += f",+davon+{umbenannt}+mit+neuem+VRChat-Namen"
    return RedirectResponse(f"/servers/{guild_id}?tab=vrclink&success={hinweis}",
                            status_code=303)


@web.post("/servers/{guild_id}/vrc/panel")
async def vrc_panel_post(request: Request, guild_id: int):
    """Post the link panel into the configured channel.

    A button on a message is what makes this feature reachable at all: a slash command only
    appears once Discord has propagated it, which takes up to an hour globally and is exactly
    what made the first version look broken. A posted message works the instant it exists.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    channel_id = await get_guild_config(guild_id, "vrc_panel_channel") or ""
    b = bot._bot_for_guild(guild_id)
    guild = b.get_guild(guild_id) if b else None
    channel = guild.get_channel(int(channel_id)) if guild and str(channel_id).isdigit() else None
    if not guild or not isinstance(channel, discord.TextChannel):
        return RedirectResponse(
            f"/servers/{guild_id}?tab=vrclink&error=Bitte+zuerst+einen+Textkanal+auswählen+und+speichern",
            status_code=303)
    try:
        from cogs.vrc_link import post_panel
        await post_panel(b, guild, channel)
    except discord.Forbidden:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=vrclink&error=Dem+Bot+fehlt+die+Berechtigung+in+diesem+Kanal",
            status_code=303)
    except Exception as e:
        print(f"[vrc_link] panel post failed in {guild_id}: {e}")
        return RedirectResponse(
            f"/servers/{guild_id}?tab=vrclink&error={urllib.parse.quote_plus(str(e)[:120])}",
            status_code=303)
    return RedirectResponse(
        f"/servers/{guild_id}?tab=vrclink&success=Panel+gepostet", status_code=303)


@web.post("/servers/{guild_id}/vrc/probe")
async def vrc_probe(request: Request, guild_id: int, vrchat_name: str = Form("")):
    """Show an admin exactly what VRChat hands back for one name.

    Built because the ownership check kept reporting the code as missing while it was
    plainly visible on the profile, and there was no way to tell the two possible causes apart
    from the outside: the text has not reached VRChat's API yet, or the bot never receives that
    field at all. The same question applies to the 18+ badge, which VRChat has shipped under
    more than one name and may not expose for other people's accounts.

    So this answers it with facts instead of guesses: which fields came back, how long the text
    is, whether the age flag is there. Admin-level and read-only - it stores nothing.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"error": "Kein Zugriff"}, status_code=403)
    name = " ".join((vrchat_name or "").split())[:MAX_VRCHAT_NAME_WEB]
    if not name:
        return JSONResponse({"error": "Bitte einen VRChat-Namen eingeben."})
    from cogs.vrc_link import resolve_vrchat, profile_text, PROFILE_TEXT_FIELDS
    try:
        state, user = await resolve_vrchat(name, guild_id)
    except Exception as e:
        return JSONResponse({"error": f"Abfrage fehlgeschlagen: {str(e)[:200]}"})
    if state == "not_found":
        return JSONResponse({"error": f"VRChat kennt kein Konto namens „{name}“."})
    if state != "ok":
        return JSONResponse({"error": "VRChat ist nicht erreichbar oder kein Konto verbunden."})
    from vrchat import trust_rank, is_age_verified, is_supporter
    text = profile_text(user)
    return JSONResponse({
        "name": str(user.get("displayName") or ""),
        "id": str(user.get("id") or ""),
        "trust": trust_rank(user),
        "age": bool(is_age_verified(user)),
        # The three spellings is_age_verified() looks at, reported separately - "no 18+" means
        # something very different when NONE of them came back than when one came back false.
        "age_fields": {k: user.get(k) for k in ("ageVerified", "ageVerificationStatus")
                       if k in user},
        "age_tag": "system_age_verified" in set(user.get("tags") or []),
        "supporter": bool(is_supporter(user)),
        # Which of the fields the ownership check reads actually arrived, and what is in them.
        "text_fields": {k: (user.get(k) if isinstance(user.get(k), str) else None)
                        for k in PROFILE_TEXT_FIELDS},
        "text": text[:600],
        "text_len": len(text),
        "fields": sorted(user.keys())[:80],
    })


async def _vrc_group_and_bot(guild_id: int) -> dict:
    """The configured group, plus where the BOT account itself stands with it.

    The bot cannot be granted a single group permission until it is a member, so this is the
    first thing an operator needs to see - and it was previously nowhere on the page.
    """
    group_id = (await get_guild_config(guild_id, "vrc_group_id") or "").strip()
    if not group_id:
        return {"error": "Für diesen Server ist keine Gruppen-ID eingetragen."}
    account = await db_one("SELECT * FROM vrc_accounts WHERE guild_id=?",
                           (await vrc_account_for_guild(guild_id),))
    if not account or not account["vrc_user_id"]:
        return {"error": "Es ist kein VRChat-Bot-Konto verbunden."}
    from cogs.vrc_link import vrc_session_fuer_guild
    session = await vrc_session_fuer_guild(guild_id)
    if not session:
        return {"error": "Die VRChat-Anmeldung des Bot-Kontos funktioniert gerade nicht."}
    from vrchat import get_group, group_member, GROUP_STATUS_LABELS
    out = {"group_id": group_id, "bot_name": account["vrc_display_name"] or account["username"]}
    try:
        group = await get_group(group_id, session["auth_cookie"], session["two_factor_cookie"])
    except Exception as e:
        # A group the bot cannot see is the normal answer for "not a member yet", not a
        # breakdown - so the name stays unknown and the membership check below still runs.
        group = None
        out["group_note"] = str(e)[:200]
    if group:
        out["group_name"] = str(group.get("name") or "")
        out["group_members"] = group.get("memberCount")
    try:
        member = await group_member(group_id, account["vrc_user_id"],
                                    session["auth_cookie"], session["two_factor_cookie"])
    except Exception as e:
        return {**out, "error": str(e)[:200]}
    status = "member" if member else "inactive"
    if isinstance(member, dict) and member.get("membershipStatus"):
        status = str(member["membershipStatus"])
    out["bot_status"] = status
    out["bot_status_text"] = GROUP_STATUS_LABELS.get(status, status)
    out["bot_is_member"] = status == "member"
    return out


@web.post("/servers/{guild_id}/vrc/group/check")
async def vrc_group_check(request: Request, guild_id: int):
    """Read-only: is the bot account in this group, and what is the group called."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"error": "Kein Zugriff"}, status_code=403)
    try:
        return JSONResponse(await _vrc_group_and_bot(guild_id))
    except Exception as e:
        print(f"[vrc_link] group check for guild {guild_id} failed: {e}")
        return JSONResponse({"error": str(e)[:200]})


@web.post("/servers/{guild_id}/vrc/group/roles")
async def vrc_group_roles(request: Request, guild_id: int):
    """The group's own roles, for the mapping dropdown. Read-only."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"error": "Kein Zugriff"}, status_code=403)
    group_id = (await get_guild_config(guild_id, "vrc_group_id") or "").strip()
    if not group_id:
        return JSONResponse({"error": "Für diesen Server ist keine Gruppen-ID eingetragen."})
    from cogs.vrc_link import vrc_session_fuer_guild
    session = await vrc_session_fuer_guild(guild_id)
    if not session:
        return JSONResponse({"error": "Die VRChat-Anmeldung des Bot-Kontos funktioniert gerade nicht."})
    from vrchat import get_group_roles
    try:
        roles = await get_group_roles(group_id, session["auth_cookie"],
                                      session["two_factor_cookie"])
    except Exception as e:
        return JSONResponse({"error": str(e)[:200]})
    return JSONResponse({"roles": roles})


@web.post("/servers/{guild_id}/vrc/instances/check")
async def vrc_instances_check(request: Request, guild_id: int):
    """Look for open group instances right now and announce whatever is new.

    The same routine the timer runs, on a button - so an admin can see it work instead of
    waiting out an interval to find out whether the channel and permissions are right.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"error": "Kein Zugriff"}, status_code=403)
    group_id = (await get_guild_config(guild_id, "vrc_group_id") or "").strip()
    if not group_id:
        return JSONResponse({"error": "Für diesen Server ist keine Gruppen-ID eingetragen."})
    b = bot._bot_for_guild(guild_id)
    guild = b.get_guild(guild_id) if b else None
    if not guild:
        return JSONResponse({"error": "Der Bot ist auf diesem Server gerade nicht erreichbar."})
    from cogs.vrc_link import vrc_session_fuer_guild, announce_instances
    session = await vrc_session_fuer_guild(guild_id)
    if not session:
        return JSONResponse({"error": "Die VRChat-Anmeldung des Bot-Kontos funktioniert gerade nicht."})
    from vrchat import get_group_instances_raw, _parse_group_instances
    try:
        # Roh holen und selbst auswerten, damit die Antwort BEIDE Zahlen kennt: was VRChat
        # geschickt hat und was davon lesbar war. "Er sieht die Instanz nicht" und "er sieht
        # die Leute nicht" sehen sonst gleich aus, sind aber zwei verschiedene Probleme.
        roh = await get_group_instances_raw(group_id, session["auth_cookie"],
                                            session["two_factor_cookie"])
    except Exception as e:
        return JSONResponse({"error": str(e)[:200]})
    instances = _parse_group_instances(roh)
    posted = 0
    if (await get_guild_config(guild_id, "vrc_instance_channel") or "").strip().isdigit():
        posted = await announce_instances(b, guild)
    return JSONResponse({
        "geliefert": len(roh) if isinstance(roh, list) else 0,
        "open": [{"world": i["world_name"] or "(ohne Namen)", "count": i["count"]}
                 for i in instances],
        "posted": posted,
    })


def _kurzfassung(wert, tiefe: int = 0):
    """Ein Wert so, dass ein Mensch ihn lesen kann, ohne dass eine Seite explodiert.

    Zahlen, Wahrheitswerte und kurze Texte kommen unveraendert; laengere Texte werden
    gekuerzt; verschachtelte Objekte zeigen ihre Schluessel statt ihres ganzen Inhalts. Es
    geht darum zu sehen, WELCHE Felder es gibt und was ungefaehr drinsteht - nicht darum,
    eine Antwort vollstaendig abzudrucken.
    """
    if isinstance(wert, str):
        return wert if len(wert) <= 120 else wert[:117] + "…"
    if isinstance(wert, (int, float, bool)) or wert is None:
        return wert
    if isinstance(wert, dict):
        if tiefe >= 1:
            return f"{{…{len(wert)} Felder: {', '.join(sorted(wert)[:8])}}}"
        return {k: _kurzfassung(v, tiefe + 1) for k, v in sorted(wert.items())}
    if isinstance(wert, list):
        if not wert:
            return []
        return [_kurzfassung(x, tiefe + 1) for x in wert[:5]] + \
               ([f"… und {len(wert) - 5} weitere"] if len(wert) > 5 else [])
    return str(wert)[:120]


@web.post("/servers/{guild_id}/vrc/instances/raw")
async def vrc_instances_raw(request: Request, guild_id: int):
    """Zeigt unveraendert, was VRChat fuer die offenen Instanzen dieser Gruppe liefert.

    Gebaut, weil zwei Fragen offen sind, die sich nicht nachlesen lassen: ob eine Instanz
    einen selbst vergebenen Namen mitbringt, und ob VRChat die drei Zustaende unterscheidet -
    offen, geschlossen (keiner kommt mehr rein, die Drinnen bleiben) und beendet. Die
    Schnittstelle ist nicht dokumentiert; was in einer Antwort steht, sieht man nur nach.

    Zusaetzlich wird fuer die erste Instanz die EINZELANSICHT geholt: Gruppenliste und
    Einzelansicht liefern erfahrungsgemaess nicht dasselbe, und ein Zustandsfeld steht eher
    dort. Nur fuer die erste, damit die Prüfhilfe nicht selbst zur Anfragenschleuder wird.

    Liest nur, speichert nichts.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"error": "Kein Zugriff"}, status_code=403)
    group_id = (await get_guild_config(guild_id, "vrc_group_id") or "").strip()
    if not group_id:
        return JSONResponse({"error": "Für diesen Server ist keine Gruppen-ID eingetragen."})
    from cogs.vrc_link import vrc_session_fuer_guild
    session = await vrc_session_fuer_guild(guild_id)
    if not session:
        return JSONResponse({"error": "Die VRChat-Anmeldung des Bot-Kontos funktioniert gerade nicht."})
    from vrchat import get_group_instances_raw, get_instance
    try:
        roh = await get_group_instances_raw(group_id, session["auth_cookie"],
                                            session["two_factor_cookie"])
    except Exception as e:
        return JSONResponse({"error": str(e)[:200]})
    if not isinstance(roh, list):
        return JSONResponse({"error": "VRChat antwortete nicht mit einer Liste."})

    eintraege = []
    for entry in roh[:10]:
        if isinstance(entry, dict):
            eintraege.append({"felder": sorted(entry.keys()),
                              "inhalt": _kurzfassung(entry)})
    einzeln = None
    ort = ""
    for entry in roh:
        if isinstance(entry, dict):
            ort = str(entry.get("location") or "")
            if not ort:
                w = entry.get("world") if isinstance(entry.get("world"), dict) else {}
                wid, iid = str(w.get("id") or ""), str(entry.get("instanceId") or "")
                ort = f"{wid}:{iid}" if wid and iid else ""
            if ort:
                break
    if ort:
        try:
            details = await get_instance(ort, session["auth_cookie"],
                                         session["two_factor_cookie"])
            if details:
                einzeln = {"ort": ort, "felder": sorted(details.keys()),
                           "inhalt": _kurzfassung(details)}
        except Exception as e:
            einzeln = {"ort": ort, "fehler": str(e)[:200]}
    return JSONResponse({"anzahl": len(roh), "instanzen": eintraege, "einzelansicht": einzeln})


# ── Debug-Bericht ────────────────────────────────────────────────────────────────
# Gebaut auf Zuruf ("kannst du ein debug machen dann teste ich das direkt, ich will gerne
# sehen was der alles melden kann"). Anders als "Rohdaten anzeigen" kuerzt hier nichts auf
# eine Feldliste zusammen: der Bericht ist ein Text zum Kopieren, der in EINEM Durchlauf
# alles sammelt, was der Bot ueber VRChat erfahren kann - Konto, Gruppe, Rollen, jede offene
# Instanz roh und ausgewertet, dazu der eigene gespeicherte Stand und die Einstellungen.
# Damit laesst sich von aussen beantworten, was sich nicht nachlesen laesst: wie VRChat einen
# selbst vergebenen Instanznamen nennt und ob ueberhaupt ein Feld den Zwischenzustand
# "geschlossen" verraet.

# Feldnamen, die nach Zustand, Name oder Zugang klingen. Nur zum Hervorheben - der ganze
# Baum steht ohnehin darunter, das hier spart nur das Suchen.
_DEBUG_SPUR = ("clos", "hard", "end", "activ", "shut", "lock", "queue", "full", "capacit",
               "name", "displayname", "type", "access", "public", "invite", "strict",
               "count", "occupan", "user", "age", "role", "owner", "created", "region",
               "canrequest", "hidden", "secure", "permanent", "tag")


def _flach(wert, pfad: str = "", raus: list | None = None) -> list:
    """Macht aus einer verschachtelten Antwort flache "pfad = wert"-Paare.

    Listen werden bei 8 Eintraegen gekappt, lange Texte bei 200 Zeichen: der Bericht soll
    vollstaendig genug sein, um Feldnamen zu finden, und kurz genug, um ihn zu verschicken.
    """
    raus = [] if raus is None else raus
    if isinstance(wert, dict):
        if not wert:
            raus.append((pfad or ".", "{}"))
        for k in sorted(wert):
            _flach(wert[k], f"{pfad}.{k}" if pfad else str(k), raus)
    elif isinstance(wert, list):
        if not wert:
            raus.append((pfad or ".", "[]"))
        for i, v in enumerate(wert[:8]):
            _flach(v, f"{pfad}[{i}]", raus)
        if len(wert) > 8:
            raus.append((f"{pfad}[…]", f"und {len(wert) - 8} weitere"))
    else:
        text = wert if isinstance(wert, (int, float, bool)) or wert is None else str(wert)
        text = str(text)
        raus.append((pfad or ".", text if len(text) <= 200 else text[:197] + "…"))
    return raus


def _baum(wert, einzug: str = "  ") -> list:
    """Der flache Baum als Textzeilen."""
    return [f"{einzug}{p} = {w}" for p, w in _flach(wert)]


def _auffaellig(wert) -> list:
    """Die Zeilen daraus, deren Feldname nach einem Zustands- oder Namensfeld klingt."""
    treffer = []
    for p, w in _flach(wert):
        letzte = p.split(".")[-1].split("[")[0].lower()
        if any(s in letzte for s in _DEBUG_SPUR):
            treffer.append(f"  {p} = {w}")
    return treffer


@web.post("/servers/{guild_id}/vrc/debug")
async def vrc_debug(request: Request, guild_id: int):
    """Sammelt in einem Rutsch alles, was der Bot ueber die VRChat-Seite sagen kann.

    Kostet je nach Lage etwa fuenf bis zehn VRChat-Anfragen - deswegen ein Knopf und keine
    Schleife. Liest nur, schreibt nichts, und laesst Passwoerter, Geheimnisse und Kekse
    draussen. Jeder Abschnitt faengt seine Fehler selbst ab: faellt einer aus, steht das
    drin und der Rest wird trotzdem fertig.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"error": "Kein Zugriff"}, status_code=403)

    b = bot._bot_for_guild(guild_id)
    guild = b.get_guild(guild_id) if b else None
    z = []
    z.append("═══ Phobos VRC-Debug ═══")
    z.append(f"Erzeugt: {datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC · Phobos v{VERSION}")
    z.append(f"Server:  {(guild.name if guild else '(Bot nicht auf dem Server)')} [{guild_id}]")
    z.append("")

    cfg = await get_all_guild_config(guild_id)
    group_id = (cfg.get("vrc_group_id") or "").strip()

    # ── 1. Einstellungen ─────────────────────────────────────────────────────
    z.append("── 1. Einstellungen (vrc_*) ──")
    geheim = ("pass", "secret", "token", "cookie")
    vrc_keys = sorted(k for k in cfg if k.startswith("vrc_"))
    if not vrc_keys:
        z.append("  (nichts eingetragen)")
    for k in vrc_keys:
        v = cfg.get(k) or ""
        if any(g in k.lower() for g in geheim):
            v = "(nicht angezeigt)" if v else ""
        if len(v) > 200:
            v = v[:197] + "…"
        z.append(f"  {k} = {v}")
    z.append("")

    # ── 2. Bot-Konto ─────────────────────────────────────────────────────────
    z.append("── 2. VRChat-Konto des Bots ──")
    konto = await db_one("SELECT * FROM vrc_accounts WHERE guild_id=?",
                         (await vrc_account_for_guild(guild_id),))
    if not konto or not konto["username"]:
        z.append("  Kein VRChat-Konto hinterlegt - ab hier geht nichts weiter.")
        return JSONResponse({"report": "\n".join(z)})
    z.append(f"  Benutzername:   {konto['username']}")
    z.append(f"  VRChat-ID:      {konto['vrc_user_id'] or '(unbekannt)'}")
    z.append(f"  Anzeigename:    {konto['vrc_display_name'] or '(unbekannt)'}")
    z.append(f"  2FA-Geheimnis:  {'hinterlegt' if konto['totp_secret'] else 'nein'}")
    z.append(f"  Sitzungs-Keks:  {'vorhanden' if konto['auth_cookie'] else 'nein'}")
    z.append(f"  Letzte Prüfung: {konto['last_check'] or '-'}")
    z.append(f"  Letzter Fehler: {konto['last_error'] or '-'}")
    session = await vrc_session_fuer_guild(guild_id)
    if not session:
        z.append("  → Anmeldung klappt gerade NICHT. Ohne sie bleibt der Rest leer.")
        return JSONResponse({"report": "\n".join(z)})
    z.append("  → Anmeldung steht.")
    z.append("")

    import vrchat as V

    # ── 3. Gruppe ────────────────────────────────────────────────────────────
    z.append("── 3. Gruppe ──")
    if not group_id:
        z.append("  Keine Gruppen-ID eingetragen - Abschnitte 3 bis 6 entfallen.")
        return JSONResponse({"report": "\n".join(z)})
    z.append(f"  Gruppen-ID: {group_id}")
    try:
        gruppe = await V.get_group(group_id, session["auth_cookie"], session["two_factor_cookie"])
        if not gruppe:
            z.append("  VRChat kennt diese Gruppe nicht (oder der Bot darf sie nicht sehen).")
        else:
            z.extend(_baum(gruppe))
    except Exception as e:
        z.append(f"  Fehler: {str(e)[:300]}")
    z.append("")

    # ── 4. Rollen der Gruppe ─────────────────────────────────────────────────
    z.append("── 4. Rollen der Gruppe ──")
    try:
        rollen = await V.get_group_roles(group_id, session["auth_cookie"],
                                         session["two_factor_cookie"])
        if not rollen:
            z.append("  Keine Rollen gelesen. Meist fehlt dem Bot-Konto das Recht dazu.")
        for ro in rollen[:25]:
            z.append(f"  • {ro.get('name', '?')}  [{ro.get('id', '?')}]"
                     f"{'  (Verwaltung)' if ro.get('isManagementRole') else ''}")
    except Exception as e:
        z.append(f"  Fehler: {str(e)[:300]}")
    zuord = await db_rows("SELECT * FROM vrc_role_map WHERE guild_id=?", (str(guild_id),))
    z.append(f"  Hinterlegte Zuordnungen Discord → VRChat: {len(zuord)}")
    for zz in zuord[:25]:
        rolle = guild.get_role(int(zz["discord_role_id"])) if guild and str(zz["discord_role_id"]).isdigit() else None
        z.append(f"    {(rolle.name if rolle else zz['discord_role_id'])} → "
                 f"{zz['vrc_role_name'] or zz['vrc_role_id']}")
    z.append("")

    # ── 5. Offene Instanzen ──────────────────────────────────────────────────
    z.append("── 5. Instanzen, wie die Gruppenliste sie liefert ──")
    roh = []
    try:
        roh = await V.get_group_instances_raw(group_id, session["auth_cookie"],
                                              session["two_factor_cookie"])
    except Exception as e:
        z.append(f"  Fehler: {str(e)[:300]}")
    if not isinstance(roh, list):
        z.append(f"  VRChat antwortete nicht mit einer Liste, sondern mit {type(roh).__name__}.")
        roh = []
    z.append(f"  VRChat liefert {len(roh)} Eintrag/Einträge.")
    for n, eintrag in enumerate(roh[:5], 1):
        z.append("")
        z.append(f"  ┌─ Eintrag {n} ─ vollständig ─")
        z.extend("  " + line for line in _baum(eintrag))
    if len(roh) > 5:
        z.append(f"  … und {len(roh) - 5} weitere Einträge, hier nicht abgedruckt.")
    z.append("")

    z.append("── 5b. Was der Bot daraus macht ──")
    try:
        gelesen = V._parse_group_instances(roh)
        if not gelesen:
            z.append("  Nichts lesbar. Wenn oben Einträge stehen, heißen die Felder anders "
                     "als erwartet - genau das steht dann in Abschnitt 5.")
        for i in gelesen:
            z.append(f"  • Welt: {i.get('world_name') or '(ohne Namen)'}")
            z.append(f"    Ort:  {i.get('location')}")
            z.append(f"    Drin: {i.get('count')}")
            z.append(f"    Link: {V.launch_url(i.get('location') or '')}")
    except Exception as e:
        z.append(f"  Fehler beim Auswerten: {str(e)[:300]}")
    z.append("")

    # ── 6. Einzelansicht ─────────────────────────────────────────────────────
    z.append("── 6. Einzelansicht je Instanz (eigene Anfrage, oft mehr Felder) ──")
    orte = [str(i.get("location") or "") for i in (V._parse_group_instances(roh) or [])]
    orte = [o for o in orte if o][:3]
    if not orte:
        z.append("  Kein Ort bekannt, also nichts abzufragen.")
    for ort in orte:
        z.append("")
        z.append(f"  ┌─ {ort} ─")
        try:
            det = await V.get_instance(ort, session["auth_cookie"], session["two_factor_cookie"])
            if not det:
                z.append("    VRChat gibt dazu nichts zurück (Instanz schon vorbei?).")
            else:
                z.extend("  " + line for line in _baum(det))
                from vrchat import instance_state
                lage = instance_state(det)
                z.append("    ── so liest der Bot das ──")
                z.append(f"    Zustand: {'GESCHLOSSEN seit ' + lage['closed_at'] if lage['closed_at'] else 'offen'}"
                         f" · hart: {lage['hard_close']}")
                z.append(f"    Eigener Name: {lage['name'] or '(keiner, nur die Instanznummer)'}")
                z.append(f"    Drin: {lage['count']}")
                spur = _auffaellig(det)
                if spur:
                    z.append("    ── davon interessant für Zustand/Name ──")
                    z.extend("  " + s for s in spur)
        except Exception as e:
            z.append(f"    Fehler: {str(e)[:300]}")
    z.append("")

    # ── 7. Eigener Stand ─────────────────────────────────────────────────────
    z.append("── 7. Was der Bot selbst gespeichert hat ──")
    eigene = await db_rows("SELECT * FROM vrc_instances WHERE guild_id=? ORDER BY id DESC "
                           "LIMIT 15", (str(guild_id),))
    if not eigene:
        z.append("  Noch keine Instanz vermerkt.")
    for e in eigene:
        z.append(f"  • {e['location']}")
        z.append(f"    Welt {e['world_name'] or '-'} · Nachricht {e['message_id'] or '-'} · "
                 f"zuletzt {e['last_count'] if e['last_count'] is not None else '-'} drin")
        z.append(f"    zuerst gesehen {e['first_seen'] or '-'} · beendet {e['closed_at'] or '-'}")
    z.append("")

    # ── 8. Verknüpfte Mitglieder ─────────────────────────────────────────────
    z.append("── 8. Verknüpfte Mitglieder (Zahlen, keine Namen) ──")
    try:
        links = await db_rows("SELECT * FROM vrc_links WHERE guild_id=?", (str(guild_id),))
        z.append(f"  Verknüpft: {len(links)}")
        z.append(f"  davon bestätigt: {sum(1 for l in links if l['verified_at'])}")
        z.append(f"  davon 18+ bei VRChat: {sum(1 for l in links if l['vrc_age_verified'])}")
        z.append(f"  davon in der Gruppe: {sum(1 for l in links if l['vrc_group_member'])}")
        offen = [l for l in links if l["verified_at"] and not l["vrc_group_member"]]
        z.append(f"  bestätigt, aber NICHT in der Gruppe: {len(offen)}"
                 + ("   <- diese bekommen keine VRChat-Rollen" if offen else ""))
        nie = [l for l in links if l["vrc_group_member"] and not (l["vrc_roles_synced"] or "")]
        z.append(f"  in der Gruppe, aber nie abgeglichen: {len(nie)}")
        letzte = sorted((l["vrc_roles_synced"] or "") for l in links if l["vrc_roles_synced"])
        z.append(f"  letzter Rollenabgleich: {letzte[-1] if letzte else 'nie'}")
    except Exception as e:
        z.append(f"  Fehler: {str(e)[:300]}")

    z.append("")
    z.append("── 9. Rollenabgleich ──")
    try:
        takt = (await get_guild_config(guild_id, "vrc_role_sync_minutes") or "0").strip()
        z.append(f"  Intervall: {takt} Minuten" + ("   <- 0 heißt: nur beim Verknüpfen, nie auf Zeit"
                                                   if takt in ("", "0") else ""))
        fehler = (await get_guild_config(guild_id, "vrc_sync_fehler") or "").strip()
        z.append(f"  letzter Anmeldefehler: {fehler or 'keiner'}"
                 + ("   <- ohne VRChat-Anmeldung werden keine Rollen vergeben" if fehler else ""))
    except Exception as e:
        z.append(f"  Fehler: {str(e)[:300]}")

    bericht = "\n".join(z)
    if len(bericht) > 120000:
        bericht = bericht[:120000] + "\n… hier abgeschnitten."
    return JSONResponse({"report": bericht})


@web.post("/servers/{guild_id}/vrc/rolemap/add")
async def vrc_rolemap_add(request: Request, guild_id: int, discord_role_id: str = Form(""),
                          vrc_role_id: str = Form(""), vrc_role_name: str = Form("")):
    """Add one "Discord role → VRChat group role" pair."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    b = bot._bot_for_guild(guild_id)
    guild = b.get_guild(guild_id) if b else None
    valid = {str(ro.id) for ro in guild.roles if not ro.is_default()} if guild else set()
    if discord_role_id not in valid:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=vrclink&error=Ungültige+Discord-Rolle", status_code=303)
    vrc_role_id = (vrc_role_id or "").strip()[:64]
    if not vrc_role_id:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=vrclink&error=Bitte+eine+VRChat-Rolle+wählen",
            status_code=303)
    try:
        await db_exec(
            "INSERT OR IGNORE INTO vrc_role_map (guild_id, discord_role_id, vrc_role_id, "
            "vrc_role_name, created_at) VALUES (?,?,?,?,?)",
            (str(guild_id), discord_role_id, vrc_role_id, (vrc_role_name or "").strip()[:100],
             datetime.datetime.utcnow().isoformat()),
        )
    except Exception as e:
        print(f"[vrc_link] could not store the role mapping for {guild_id}: {e}")
        return RedirectResponse(
            f"/servers/{guild_id}?tab=vrclink&error=Zuordnung+konnte+nicht+gespeichert+werden",
            status_code=303)
    weg = await _vrc_sync_rolemap(guild_id)
    hinweis = "Zuordnung+gespeichert"
    if weg:
        hinweis += f",+bei+{weg}+Mitglied(ern)+angewendet"
    return RedirectResponse(f"/servers/{guild_id}?tab=vrclink&success={hinweis}", status_code=303)


@web.post("/servers/{guild_id}/vrc/rolemap/delete/{map_id}")
async def vrc_rolemap_delete(request: Request, guild_id: int, map_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    # guild_id in the WHERE as well as the id: without it, a moderator of one server could
    # delete another server's mapping by guessing a number.
    await db_exec("DELETE FROM vrc_role_map WHERE id=? AND guild_id=?", (map_id, str(guild_id)))
    weg = await _vrc_sync_rolemap(guild_id)
    hinweis = "Zuordnung+entfernt"
    if weg:
        hinweis += f",+bei+{weg}+Mitglied(ern)+nachgezogen"
    return RedirectResponse(f"/servers/{guild_id}?tab=vrclink&success={hinweis}", status_code=303)


async def _vrc_sync_rolemap(guild_id: int) -> int:
    """Zieht die VRChat-Rollen aller bestaetigten Mitglieder nach. Gibt zurueck, bei wie vielen.

    Gebraucht, wenn sich die ZUORDNUNG aendert statt der Discord-Rollen. Fuer Rollenwechsel
    gibt es den Listener im Cog; eine geloeschte Zuordnung loest den aber nicht aus - die
    Betroffenen behielten ihre VRChat-Rolle, bis sich zufaellig etwas anderes an ihnen
    aenderte. Ein Admin, der eine Zuordnung wegnimmt, meint damit die Rechte.

    Kostet je betroffenem Mitglied eine VRChat-Anfrage und sonst nichts: sync_vrc_roles()
    vergleicht gegen den gemerkten Stand und ruft nur an, wo sich wirklich etwas unterscheidet.
    """
    b = bot._bot_for_guild(guild_id)
    guild = b.get_guild(guild_id) if b else None
    if not guild:
        return 0
    from cogs.vrc_link import sync_vrc_roles
    rows = await db_rows(
        "SELECT * FROM vrc_links WHERE guild_id=? AND status='approved' AND vrc_group_member=1",
        (str(guild_id),))
    betroffen = 0
    for row in rows:
        member = guild.get_member(int(row["user_id"])) if str(row["user_id"]).isdigit() else None
        if not member:
            continue
        try:
            if await sync_vrc_roles(guild, member, row):
                betroffen += 1
        except Exception as e:
            print(f"[vrc_link] Nachziehen fuer {row['user_id']} in {guild_id}: {e}")
    return betroffen


@web.post("/servers/{guild_id}/vrc/group/join")
async def vrc_group_join(request: Request, guild_id: int):
    """Have the bot account join the configured group.

    An open group takes it straight away; a request-based one answers "requested" and the
    group's own staff decide. Either way this saves an operator from signing in to vrchat.com
    as the bot account, two-factor and all, to press one button.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"error": "Kein Zugriff"}, status_code=403)
    group_id = (await get_guild_config(guild_id, "vrc_group_id") or "").strip()
    if not group_id:
        return JSONResponse({"error": "Für diesen Server ist keine Gruppen-ID eingetragen."})
    from cogs.vrc_link import vrc_session_fuer_guild
    session = await vrc_session_fuer_guild(guild_id)
    if not session:
        return JSONResponse({"error": "Die VRChat-Anmeldung des Bot-Kontos funktioniert gerade nicht."})
    from vrchat import join_group, GROUP_STATUS_LABELS
    try:
        status = await join_group(group_id, session["auth_cookie"], session["two_factor_cookie"])
    except Exception as e:
        return JSONResponse({"error": str(e)[:200]})
    return JSONResponse({
        "bot_status": status,
        "bot_status_text": GROUP_STATUS_LABELS.get(status, status),
        "bot_is_member": status == "member",
    })


# ── VRC-Link: the member's own page ───────────────────────────────────────────
# Everything below is reachable WITHOUT a dashboard login. That is the point: these pages are
# for Discord members, who have no account here and never will. A token is the whole
# credential, which is why it names exactly one member on exactly one server, expires within
# the hour, and is the only thing any of these routes will act on - none of them take a user
# or guild id from the request.
#
# The token is carried in the FORM, not in the address - and these pages set no cookie of any
# kind, by request ("ich wil keine cookies"). That leaves exactly one place where it is visible:
# the link handed out in Discord, because a link cannot carry anything else. From the first
# page onwards every action is a POST with the token in the body, where no proxy log, no
# browser history, no Referer header and no screenshot of an address bar ever sees it. Even the
# language switch is a POST for that reason.
#
# Worth being plain about what that does NOT achieve: the entry link itself still appears once
# in the access log and the history, for as long as it is valid. Without a cookie there is no
# way around that - a reload is a GET, and a GET can only carry state in its address. Exactly
# the same exposure the invite link and the password-reset link in this project already have.
#
# CSRF: a form on someone else's site cannot supply the token, since there is no cookie the
# browser would attach on its own. The token IS the proof, and only the member has it.

# How long to wait between two VRChat lookups for the same visitor. Every one of them is a
# request to an interface that rate-limits hard and whose operator bans accounts for hammering
# it - and all three routes that reach VRChat are behind this, not just the obvious one. In
# memory rather than in the table on purpose: losing it on a restart costs nothing, and this is
# a politeness brake, not a security boundary.
_VRC_CHECK_COOLDOWN = 8.0
_vrc_last_check: dict[str, float] = {}
# Above this many remembered visitors the oldest half is dropped. Without it the dict grows by
# one entry per handed-out link and never shrinks - slow, but it never stops either.
_VRC_CHECK_MAX = 2000


def _vrc_throttled(token: str) -> bool:
    """True when this visitor asked for a VRChat lookup too recently. Records the attempt."""
    now = time.monotonic()
    last = _vrc_last_check.get(token, 0.0)
    if now - last < _VRC_CHECK_COOLDOWN:
        return True
    if len(_vrc_last_check) >= _VRC_CHECK_MAX:
        for stale, _ in sorted(_vrc_last_check.items(), key=lambda kv: kv[1])[:_VRC_CHECK_MAX // 2]:
            _vrc_last_check.pop(stale, None)
    _vrc_last_check[token] = now
    return False


def _vrc_harden(response, request: Request):
    """Headers every member-facing page carries.

    no-referrer so the address never travels to anywhere the member clicks on from here;
    no-store so a shared or borrowed browser does not hand the next person a cached copy of
    somebody's linking page; DENY so the page cannot be framed into a look-alike.
    """
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["X-Frame-Options"] = "DENY"
    # Billig und ohne Nebenwirkung: sollte eine dieser Adressen je bei einem Crawler landen,
    # soll sie nicht in einem Suchindex stehen. Ein Treffer dort waere dauerhaft, auch
    # nachdem der Schluessel laengst weg ist.
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response

# VRChat display names are at most 32 characters; anything longer is not a name, it is a
# paste accident. The cog states the same limit for its own use - written out here rather
# than imported because every cog import in this file is deliberately done inside the
# function that needs it, and a constant read at module scope would undo that.
MAX_VRCHAT_NAME_WEB = 32

# How long a sent group invite counts as "already on its way". Long enough that somebody who
# wanders off and comes back does not trigger a second one, short enough that an invite which
# genuinely went missing can be asked for again within the hour.
VRC_INVITE_COOLDOWN = 30 * 60


async def _vrc_fresh_code() -> str:
    """An ownership code that no other open claim is currently using.

    Two people must never be handed the same code ("jeder bekommt einen anderen code dann zum
    eingeben der darf nicht der selbe sein"). Random already makes that vanishingly unlikely -
    six characters out of twenty-seven is roughly 387 million - but "unlikely" is not the same
    as "cannot", and the check costs one indexed lookup. Falls back to the last drawn code
    after a few tries rather than looping forever: at that point the database is the problem,
    and refusing the member their link would help nobody.
    """
    code = vrc_verify_code()
    for _ in range(5):
        try:
            clash = await db_one("SELECT id FROM vrc_links WHERE verify_code=?", (code,))
        except Exception as e:
            print(f"[vrc_link] could not check the code for collisions: {e}")
            return code
        if not clash:
            return code
        code = vrc_verify_code()
    return code


async def _vrc_token_row(token: str):
    """The token's row, or None when it is unknown, expired - or the server has switched the
    feature off in the meantime.

    Die Abschalt-Pruefung sitzt genau hier, weil jede der sechs oeffentlichen Routen ueber
    diese Funktion geht. Vorher stand sie nur dort, wo der Link AUSGEGEBEN wird: schaltete ein
    Admin VRC-Link ab, konnten alle, die kurz vorher einen Link bekommen hatten, munter
    weitermachen - Konto verknuepfen, Rolle und Spitzname kassieren, Gruppeneinladungen
    anfordern. Ein abgeschalteter Schalter muss sofort wirken, nicht erst wenn der letzte
    ausgegebene Link abgelaufen ist.
    """
    row = await db_one("SELECT * FROM vrc_link_tokens WHERE token=?", (token,))
    if not row:
        return None
    try:
        if datetime.datetime.fromisoformat(row["expires_at"]) < datetime.datetime.utcnow():
            return None
    except ValueError:
        return None
    if not str(row["guild_id"]).isdigit():
        return None
    if (await get_guild_config(int(row["guild_id"]), "vrc_enabled") or "0") != "1":
        return None
    return row


def _vrc_public_lang(request: Request, lang: str = "") -> str:
    """Which language the member's page speaks.

    An explicit ?lang= wins, otherwise the browser's own preference decides. There is no
    session here to remember a choice in - these pages have no login by design - so the page
    carries the parameter through its own links instead.
    """
    if lang in ("de", "en"):
        return lang
    accept = (request.headers.get("accept-language") or "").lower()
    # German is this project's default everywhere else, so only a browser that clearly asks
    # for English before German gets English.
    for part in accept.split(","):
        code = part.split(";")[0].strip()[:2]
        if code == "en":
            return "en"
        if code == "de":
            return "de"
    return "de"


async def _vrc_page(request: Request, row, lang: str,
                    error: str = "", success: str = "", status_code: int = 200,
                    verbraucht: bool = False):
    """Render the member's page from scratch, whatever just happened to them.

    `row` is the token row this visitor proved they hold, or None. Every route below ends here
    rather than redirecting, so an error keeps the member on the step they were on with their
    own words still on screen - a redirect would throw away the name they just typed and make
    them start over.
    """
    tr = get_tr(lang)
    if not row:
        # One page for all three ways of getting here - a link that was already opened once, an
        # hour that has passed, a browser that refuses cookies. The member cannot tell them
        # apart and does not need to: the answer is the same in every case, get a fresh link.
        return _vrc_harden(templates.TemplateResponse("vrc_link_public.html", {
            "request": request, "tr": tr, "lang": lang,
            "expired": True, "guild": None, "member": None, "link": None,
            "error": "", "success": "",
        }, status_code=410), request)

    guild = bot.get_guild(int(row["guild_id"])) if str(row["guild_id"]).isdigit() else None
    member = guild.get_member(int(row["user_id"])) if guild and str(row["user_id"]).isdigit() else None
    link = await db_one("SELECT * FROM vrc_links WHERE guild_id=? AND user_id=?",
                        (row["guild_id"], row["user_id"]))
    cfg = await get_all_guild_config(int(row["guild_id"])) if str(row["guild_id"]).isdigit() else {}
    role = None
    if guild and str(cfg.get("vrc_linked_role") or "").isdigit():
        role = guild.get_role(int(cfg["vrc_linked_role"]))
    nick_preview = ""
    if link and member:
        nick_preview = vrc_nickname(cfg.get("vrc_nickname_format") or DEFAULT_VRC_NICKNAME_FORMAT,
                                    link["vrchat_name"], member.name)
    return _vrc_harden(templates.TemplateResponse("vrc_link_public.html", {
        "request": request, "tr": tr, "lang": lang, "expired": False,
        # Handed to the page so every form can carry it in its BODY. Never built into a link:
        # that would put it back into the address bar, the proxy log and the browser history,
        # which is the whole point of doing it this way.
        "token": row["token"],
        # So the page can show how long this door stays open, and close itself when the time
        # is up instead of letting somebody type into a form that will be refused.
        "expires_at": row["expires_at"],
        "guild": guild, "member": member, "link": link,
        "guild_name": guild.name if guild else f"#{row['guild_id']}",
        "guild_icon": guild.icon.url if guild and guild.icon else "",
        "member_name": member.display_name if member else "",
        "member_handle": member.name if member else "",
        "member_avatar": member.display_avatar.url if member else "",
        "role_name": role.name if role else "",
        # Gruppenzustand: nur zeigen, wenn der Server überhaupt eine Gruppe eingetragen hat.
        "group_on": bool((cfg.get("vrc_group_id") or "").strip()),
        "group_member": bool(link and link["vrc_group_member"]),
        "group_invited": bool(link and link["vrc_group_invited"]),
        "group_can_invite": cfg.get("vrc_group_invite") == "1",
        "nick_preview": nick_preview if cfg.get("vrc_nickname_enabled") == "1" else "",
        "needs_approval": cfg.get("vrc_auto_approve") != "1",
        # Der Schluessel ist mit dieser Antwort verbraucht: die Seite zeigt dann keine
        # Knoepfe mehr an, die beim naechsten Klick ohnehin ins Leere liefen, sondern einen
        # Satz, wie man wieder herkommt. Ein toter Knopf ist aergerlicher als keiner.
        "verbraucht": verbraucht,
        "error": error, "success": success,
    }, status_code=status_code), request)


# ── Profile: die Leseadresse fuer die VRChat-Welt ─────────────────────────────
# Gewuenscht war, die Texte nach Pastebin/Gist zu schieben, damit die Welt sie laden kann.
# Das waere eine oeffentliche Adresse fuer sehr private Angaben, auf einem Dienst, der
# nichts davon wieder loswird. Stattdessen liefert Phobos sie selbst - mit drei Schranken,
# die eine Pastebin-Adresse nicht haette:
#
#   1. Der Server muss die Anzeige in der Welt eingeschaltet haben (profil_welt_on).
#   2. Die Anfrage braucht den Schluessel dieses Servers (profil_welt_key). Ohne Schluessel
#      antwortet die Adresse ueberhaupt nicht - auch nicht mit "gibt es nicht", das waere
#      schon eine Auskunft.
#   3. Die betroffene Person muss ihr Profil selbst freigegeben haben (welt=1). Ohne
#      Freigabe sieht die Welt nichts, egal wer fragt.
#
# Gesucht wird ueber den VRChat-Namen, nicht ueber die Discord-Kennung: in der Welt weiss
# die Oberflaeche, wer vor ihr steht - naemlich einen VRChat-Namen -, und sonst nichts. Die
# Zuordnung dazu steht in vrc_links, also genau da, wo sie ohnehin gepflegt wird.
# Eine Adresse, die ohne Anmeldung erreichbar ist, wird auch ohne Anmeldung durchprobiert.
# Die Bremse zaehlt je Absender-Adresse und verhindert, dass jemand Schluessel oder Namen in
# Serie durchtestet. Ehrlich ueber ihre Grenzen - genau wie die Bremse bei der Anmeldung:
# die Adresse kommt aus X-Forwarded-For, wer die faelscht, kommt daran vorbei. Gegen den
# entschlossenen Fall hilft eine Sperre im Proxy, nicht Code hier.
_PROFIL_API_MAX = 60             # Anfragen
_PROFIL_API_FENSTER = 60.0       # je Minute
_profil_api_zaehler: dict[str, list] = {}


def _profil_api_zu_viel(request: Request) -> bool:
    import time as _t
    jetzt = _t.monotonic()
    wer = _login_client(request)
    eintrag = _profil_api_zaehler.get(wer)
    if not eintrag or jetzt - eintrag[1] > _PROFIL_API_FENSTER:
        _profil_api_zaehler[wer] = [1, jetzt]
        # Nicht unbegrenzt wachsen lassen: sonst ist die Bremse selbst der Angriff.
        if len(_profil_api_zaehler) > 5000:
            for k in [k for k, v in _profil_api_zaehler.items()
                      if jetzt - v[1] > _PROFIL_API_FENSTER]:
                _profil_api_zaehler.pop(k, None)
        return False
    eintrag[0] += 1
    return eintrag[0] > _PROFIL_API_MAX


@web.get("/api/profil")
async def profil_fuer_welt(request: Request, key: str = "", vrc: str = ""):
    leer = {"gefunden": False, "felder": []}
    schluessel = (key or "").strip()
    name = (vrc or "").strip()
    if _profil_api_zu_viel(request):
        return JSONResponse(leer, status_code=429)
    if not schluessel or not name:
        return JSONResponse(leer, status_code=400)

    # Welcher Server hat genau diesen Schluessel? Ueber alle Server zu suchen ist hier
    # richtig: die Welt kennt keine Server-Kennung, nur ihren eigenen Schluessel.
    treffer = await db_rows(
        "SELECT guild_id FROM guild_configs WHERE key='profil_welt_key' AND value=? AND value<>''",
        (schluessel,))
    if not treffer:
        return JSONResponse(leer, status_code=403)
    guild_id = str(treffer[0]["guild_id"])

    if await get_guild_config(guild_id, "profil_welt_on") != "1":
        return JSONResponse(leer, status_code=403)

    link = await db_one(
        "SELECT user_id, vrchat_name FROM vrc_links WHERE guild_id=? AND status='approved' "
        "AND (vrc_user_id=? OR vrchat_name=? COLLATE NOCASE)",
        (guild_id, name, name))
    if not link:
        return JSONResponse(leer)

    rows = await db_rows(
        "SELECT feld, text, geaendert FROM profil_eintraege "
        "WHERE guild_id=? AND user_id=? AND welt=1 AND text<>''",
        (guild_id, str(link["user_id"])))
    if not rows:
        return JSONResponse(leer)

    from cogs.profile import FELDER
    reihenfolge = {f["name"]: i for i, f in enumerate(FELDER)}
    # "erwachsen" steht mit in der Antwort, damit die Welt selbst entscheiden kann, was sie
    # jedem Vorbeilaufenden zeigt. Hier im Bot haengt an diesem Merkmal die Altersschranke;
    # in der Welt gibt es keine - was dort auf einer Tafel steht, sieht jeder, der davor
    # steht. Ohne die Angabe koennte die Oberflaeche nicht einmal unterscheiden.
    erwachsen = {f["name"]: bool(f["erwachsen"]) for f in FELDER}
    felder = sorted(({"feld": r["feld"], "text": r["text"], "geaendert": r["geaendert"],
                      "erwachsen": erwachsen.get(r["feld"], True)}
                     for r in rows), key=lambda r: reihenfolge.get(r["feld"], 99))
    # Der gespeicherte Name, nicht der angefragte: sonst gibt die Antwort zurueck, was
    # jemand hineingeschrieben hat, und die Welt zeigt am Ende fremden Text an.
    return JSONResponse({"gefunden": True, "vrchat_name": link["vrchat_name"],
                         "felder": felder})


async def _vrc_visitor(token: str):
    """The token row this visitor supplied in their form, or None.

    Every POST below carries it in the body rather than the address - see the note above the
    route block for why, and for what that does and does not buy.
    """
    return await _vrc_token_row(token) if token else None


@web.get("/vrc/{token}", response_class=HTMLResponse)
async def vrc_public_open(request: Request, token: str, lang: str = ""):
    """The link handed out in Discord, and the only place the token is ever visible.

    Rendered directly rather than redirected: with no cookie there is nothing to carry the
    member across a redirect, so the page is served here and every form on it takes the token
    along in its body from then on.

    ── Der Schluessel aus der Adresse wird beim Oeffnen verbraucht ──────────────────────
    Bis v1.19.46 blieb diese Adresse die volle Stunde abrufbar. Das war Absicht gewesen
    (wer neu laedt, soll nicht ausgesperrt sein), hat sich aber als die falsche Abwaegung
    erwiesen und wurde von aussen gemeldet: wer die Adresse in dem Fenster in die Finger
    bekommt, sieht die Abschluss-Seite mit Discord-Name, VRChat-Name, Spitznamen und
    Pruefmerkmalen - auch lange nachdem die Person fertig war.

    Beim Oeffnen wird der Schluessel deshalb GETAUSCHT: die Zeile bekommt einen frischen,
    der ausschliesslich in den Formularen dieser einen Antwort steht. Der Schluessel aus
    der Adresse existiert danach nicht mehr - weder fuer ein zweites Oeffnen noch fuer
    irgendeine der POST-Routen. Eine Adresse aus einem Protokoll, einem Verlauf oder einem
    weitergeleiteten Screenshot ist damit tot, nicht bloss "nicht mehr anzeigbar".

    Das ist das Token-Drehen aus v1.17.1, nur ohne das Cookie, das damals dazugehoerte:
    jenes brauchte eine Weiterleitung, um die Adresszeile zu saeubern, und eine
    Weiterleitung braucht etwas, das den Besucher traegt. Hier wird nicht weitergeleitet,
    sondern direkt ausgeliefert - der frische Schluessel reist im Rumpf der Formulare, und
    es gibt nichts zu tragen.

    Getauscht wird nur hier, nicht bei jedem Schritt. Ein Schluessel, der sich mit jeder
    Antwort aendert, macht die Zurueck-Taste und einen doppelten Klick zur Sackgasse -
    mitten in einem Ablauf, bei dem man zwischendurch zu VRChat und wieder zurueck muss.
    Das Risiko sitzt in der ADRESSE, und die gibt es genau einmal.

    Wer die Seite doch noch einmal braucht, holt sich mit /vrc-link einen neuen Link; das
    steht auch auf der Seite, die er stattdessen bekommt.
    """
    lang = _vrc_public_lang(request, lang)
    row = await _vrc_token_row(token)
    # Automatische Vorab-Abrufe (Discords Link-/Sicherheitspruefung, Vorschau-Crawler, Viren-
    # und Firmen-Scanner) laden die Adresse, BEVOR der Mensch sie anklickt. Wuerde so ein Abruf
    # den Einmal-Schluessel tauschen, saehe die Person beim echten Klick nur noch "abgelaufen" -
    # genau das von aussen gemeldete Problem. Solche Abrufe bekommen die Seite, aber der
    # Schluessel bleibt stehen, bis ein echter Browser ihn benutzt. Erkennung ueber den
    # User-Agent: echte Browser schicken immer einen, die Crawler nennen sich fast alle, und ein
    # fehlender User-Agent zaehlt als Maschine.
    ua = (request.headers.get("user-agent") or "").lower()
    ist_vorab_abruf = (not ua) or any(z in ua for z in (
        "bot", "crawl", "spider", "preview", "scan", "monitor", "fetch",
        "discord", "slack", "telegram", "whatsapp", "facebookexternalhit",
        "twitter", "embed", "python-requests", "curl", "wget", "headless",
        "http-client", "go-http", "okhttp", "java/", "libwww"))
    if row and not ist_vorab_abruf:
        frisch = secrets.token_urlsafe(32)
        try:
            # Ueber den Rueckgabewert und nicht blind: zwei Anfragen mit DEMSELBEN alten
            # Schluessel koennen gleichzeitig hier ankommen - ein Doppelklick auf den Knopf
            # in Discord reicht. Beide lesen die Zeile als gueltig, beide wollen tauschen,
            # aber nur eine trifft noch etwas. Wuerde die zweite ihren frischen Schluessel
            # trotzdem in die Seite schreiben, bekaeme dieser Fensterinhalt lauter Formulare
            # mit einem Schluessel, den es nirgends gibt: eine Seite, die aussieht, als
            # ginge sie, und bei jedem Knopf ins Leere laeuft.
            getauscht = await db_exec_rowcount(
                "UPDATE vrc_link_tokens SET token=?, used_at=? WHERE token=?",
                (frisch, datetime.datetime.utcnow().isoformat(), token))
        except Exception as e:
            # Klappt der Tausch gar nicht, bekommt die Person trotzdem ihre Seite - mit dem
            # alten Schluessel. Ein Link, der laenger gilt als gewollt, ist das kleinere
            # Uebel als einer, der wegen eines Datenbankfehlers gar nicht erst aufgeht.
            print(f"[vrc_link] Schluessel liess sich nicht tauschen: {e}")
            getauscht = -1
        if getauscht == 1:
            row = dict(row)
            row["token"] = frisch
        elif getauscht == 0:
            # Jemand anderes war schneller - das lebende Fenster ist das andere. Hier die
            # gleiche Antwort wie fuer einen abgelaufenen Link, statt einer Seite, die
            # nicht funktioniert.
            return await _vrc_page(request, None, lang)
    return await _vrc_page(request, row, lang)


@web.post("/vrc/lang", response_class=HTMLResponse)
async def vrc_public_lang_switch(request: Request, t: str = Form(""), lang: str = Form("")):
    """Switching language is a POST for one reason only: a link would put the token back into
    the address bar, which is exactly what this arrangement exists to avoid."""
    lang = _vrc_public_lang(request, lang)
    return await _vrc_page(request, await _vrc_visitor(t), lang)


@web.post("/vrc/name", response_class=HTMLResponse)
async def vrc_public_name(request: Request, lang: str = Form(""), t: str = Form(""),
                          vrchat_name: str = Form("")):
    """Step one: the member states a VRChat name, and it gets looked up for real."""
    lang = _vrc_public_lang(request, lang)
    tr = get_tr(lang)
    row = await _vrc_visitor(t)
    if not row:
        return await _vrc_page(request, None, lang)

    name = " ".join((vrchat_name or "").split())[:MAX_VRCHAT_NAME_WEB]
    if not name:
        return await _vrc_page(request, row, lang, error=tr["vrcp_err_empty"])
    # Behind the same brake as the other two: this route is the one that costs TWO VRChat
    # requests per press, so leaving it unthrottled while guarding the cheaper ones would have
    # been protecting the wrong door.
    if _vrc_throttled(t):
        return await _vrc_page(request, row, lang, error=tr["vrcp_err_toofast"])

    from cogs.vrc_link import resolve_vrchat, profile_fields
    state, user = await resolve_vrchat(name, row["guild_id"])
    if state == "not_found":
        return await _vrc_page(request, row, lang,
                               error=tr["vrcp_err_notfound"].replace("{name}", name))
    if state != "ok":
        return await _vrc_page(request, row, lang, error=tr["vrcp_err_unavailable"])

    fields = profile_fields(user)
    name = fields["vrchat_name"] or name

    # One VRChat account per server, the other half of "one VRChat profile per Discord
    # profile". Matched on the VRChat id as well as the name: somebody who renames themselves
    # on VRChat must not be able to claim their own account a second time under the new name.
    taken = await db_one(
        "SELECT user_id FROM vrc_links WHERE guild_id=? AND user_id!=? "
        "AND (LOWER(vrchat_name)=LOWER(?) OR (vrc_user_id!='' AND vrc_user_id=?))",
        (row["guild_id"], row["user_id"], name, fields["vrc_user_id"]),
    )
    if taken:
        return await _vrc_page(request, row, lang,
                               error=tr["vrcp_err_taken"].replace("{name}", name))

    existing = await db_one("SELECT * FROM vrc_links WHERE guild_id=? AND user_id=?",
                            (row["guild_id"], row["user_id"]))

    # Whether the member has to prove the account is theirs with a code in their VRChat status.
    # A switch rather than a law, and on by default: without it "linking" means nothing more
    # than that somebody typed a name, and a member could wear the nickname and role of
    # anybody they can spell. A server that only wants the plain job - read the VRChat name
    # and the 18+ badge, carry the name over to Discord - can turn it off and have exactly
    # that, and the moderator approval below is then what stands between a claim and a role.
    require_proof = (await get_guild_config(int(row["guild_id"]), "vrc_require_ownership")
                     or "1") != "0"
    auto = await _vrc_auto_ok(int(row["guild_id"]), fields.get("vrc_age_verified"))
    if require_proof:
        new_status = VRC_STATE_UNVERIFIED
        # An unfinished claim for the SAME account keeps the code it was given. The member has
        # likely already pasted it into VRChat by the time they land back here, and handing out
        # a fresh one would silently invalidate what they just did.
        if existing and existing["status"] == VRC_STATE_UNVERIFIED \
                and existing["vrc_user_id"] == fields["vrc_user_id"] and existing["verify_code"]:
            code = existing["verify_code"]
        else:
            code = await _vrc_fresh_code()
        decided_at = decided_by = ""
    else:
        new_status = VRC_STATE_APPROVED if auto else VRC_STATE_PENDING
        code = ""
        decided_at = datetime.datetime.utcnow().isoformat() if auto else ""
        decided_by = "Ohne Eigentumsnachweis" if auto else ""

    now = datetime.datetime.utcnow().isoformat()
    try:
        if existing:
            # Ist es ein ANDERES VRChat-Konto als bisher, gilt nichts mehr von dem, was ueber
            # das alte bekannt war. Der gemerkte Rollenstand gehoerte dem alten Konto: bliebe
            # er stehen, haelt sync_vrc_roles() "Soll == Ist" fuer erfuellt und gibt dem neuen
            # Konto nie eine Rolle. Ebenso der Einladungs-Merker - sonst wartet jemand auf
            # eine Einladung, die an ein fremdes Konto ging.
            wechsel = (existing["vrc_user_id"] or "") != fields["vrc_user_id"]
            await db_exec(
                "UPDATE vrc_links SET vrchat_name=?, vrc_user_id=?, vrc_trust=?, "
                "vrc_age_verified=?, vrc_supporter=?, vrc_avatar=?, status=?, verify_code=?, "
                "verified_at='', requested_at=?, decided_at=?, decided_by=?"
                + (", vrc_group_member=0, vrc_group_roles='[]', vrc_roles_synced='', "
                   "vrc_group_invited='', vrc_group_checked=''" if wechsel else "")
                + " WHERE id=?",
                (name, fields["vrc_user_id"], fields["vrc_trust"], fields["vrc_age_verified"],
                 fields["vrc_supporter"], fields["vrc_avatar"], new_status, code,
                 now, decided_at, decided_by, existing["id"]),
            )
            if existing["status"] == VRC_STATE_APPROVED:
                # They had a confirmed link and are now claiming a different account. Whatever
                # the old one earned them has to go before the new one is even a candidate.
                await _vrc_apply(int(row["guild_id"]), row["user_id"],
                                 existing["vrchat_name"], revoke=True)
        else:
            await db_exec(
                "INSERT INTO vrc_links (guild_id, user_id, vrchat_name, vrc_user_id, vrc_trust, "
                "vrc_age_verified, vrc_supporter, vrc_avatar, status, verify_code, requested_at, "
                "decided_at, decided_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (row["guild_id"], row["user_id"], name, fields["vrc_user_id"],
                 fields["vrc_trust"], fields["vrc_age_verified"], fields["vrc_supporter"],
                 fields["vrc_avatar"], new_status, code, now, decided_at, decided_by),
            )
    except Exception as e:
        # Both unique indexes on this table can still reject the write even though the checks
        # above passed: two people can claim the same name in the same instant, and the
        # database is the only place that can settle that.
        print(f"[vrc_link] storing claim for {row['user_id']} in {row['guild_id']} failed: {e}")
        return await _vrc_page(request, row, lang,
                               error=tr["vrcp_err_taken"].replace("{name}", name))
    # Whether they are already in the VRChat group is part of knowing WHO this is, so it is
    # settled the moment the link exists - not only later, on the confirmation step. With the
    # ownership proof switched off there IS no confirmation step, and the group would
    # otherwise stay unknown until somebody happened to press "refresh".
    stored = await db_one("SELECT * FROM vrc_links WHERE guild_id=? AND user_id=?",
                          (row["guild_id"], row["user_id"]))
    await _vrc_sync_group(int(row["guild_id"]), stored)

    if new_status == VRC_STATE_APPROVED:
        # Nothing left to confirm - the role and the nickname are due right now.
        await _vrc_apply(int(row["guild_id"]), row["user_id"], name)
        return await _vrc_page(request, row, lang, success=tr["vrcp_ok_verified"])
    if new_status == VRC_STATE_PENDING:
        await _vrc_review_melden(int(row["guild_id"]), stored)
        return await _vrc_page(request, row, lang, success=tr["vrcp_ok_pending"])
    return await _vrc_page(request, row, lang)


@web.post("/vrc/verify", response_class=HTMLResponse)
async def vrc_public_verify(request: Request, lang: str = Form(""), t: str = Form("")):
    """Step two: read the VRChat profile back and look for the code the member was given."""
    lang = _vrc_public_lang(request, lang)
    tr = get_tr(lang)
    row = await _vrc_visitor(t)
    if not row:
        return await _vrc_page(request, None, lang)
    link = await db_one("SELECT * FROM vrc_links WHERE guild_id=? AND user_id=?",
                        (row["guild_id"], row["user_id"]))
    if not link or link["status"] != VRC_STATE_UNVERIFIED:
        return await _vrc_page(request, row, lang)
    if _vrc_throttled(t):
        return await _vrc_page(request, row, lang, error=tr["vrcp_err_toofast"])

    from cogs.vrc_link import fetch_profile, code_present, profile_fields, profile_text
    state, user = await fetch_profile(link["vrc_user_id"], link["guild_id"])
    if state == "not_found":
        return await _vrc_page(request, row, lang, error=tr["vrcp_err_gone"])
    if state != "ok":
        return await _vrc_page(request, row, lang, error=tr["vrcp_err_unavailable"])
    if not code_present(user, link["verify_code"]):
        # "It is not there" without saying what WAS there is the kind of answer that costs an
        # evening - reported as exactly that ("der sagt immer nur dass der code nicht drin
        # ist", with a screenshot showing the code plainly in the profile). So the member is
        # shown what the bot actually read back, which separates the two causes that look
        # identical from the outside: the text has not reached VRChat's API yet, or the bot
        # cannot see that field at all.
        seen = profile_text(user).strip()
        if seen:
            extra = tr["vrcp_err_nocode_saw"].replace("{seen}", seen[:300])
        else:
            extra = tr["vrcp_err_nocode_empty"]
        print(f"[vrc_link] code {link['verify_code']} not found for {link['vrc_user_id']} - "
              f"profile text was {seen[:300]!r}")
        return await _vrc_page(request, row, lang,
                               error=tr["vrcp_err_nocode"] + " " + extra)

    fields = profile_fields(user)
    approved = await _vrc_auto_ok(int(row["guild_id"]), fields.get("vrc_age_verified"))
    new_status = VRC_STATE_APPROVED if approved else VRC_STATE_PENDING
    now = datetime.datetime.utcnow().isoformat()
    await db_exec(
        "UPDATE vrc_links SET vrchat_name=?, vrc_trust=?, vrc_age_verified=?, vrc_supporter=?, "
        "vrc_avatar=?, status=?, verified_at=?, verify_code='', decided_at=?, decided_by=? "
        "WHERE id=?",
        (fields["vrchat_name"] or link["vrchat_name"], fields["vrc_trust"],
         fields["vrc_age_verified"], fields["vrc_supporter"], fields["vrc_avatar"],
         new_status, now, now if approved else "", "VRChat-Bestätigung" if approved else "",
         link["id"]),
    )
    # One more VRChat request while the member is already waiting - the only moment it is
    # honest to spend one, and it saves them a second round trip to see their group state.
    await _vrc_sync_group(int(row["guild_id"]), link)
    if approved:
        await _vrc_apply(int(row["guild_id"]), row["user_id"],
                         fields["vrchat_name"] or link["vrchat_name"])
    else:
        frisch = await db_one("SELECT * FROM vrc_links WHERE id=?", (link["id"],))
        await _vrc_review_melden(int(row["guild_id"]), frisch or link)

    # ── Hier ist der Vorgang zu Ende, also ist es der Schluessel auch ───────────────────
    # Gewuenscht am 18.11.2026: "der link darf danach nicht mehr existieren weil das eine
    # gefahr sein könnte". Geloescht statt nur als verbraucht vermerkt - eine Zeile, die es
    # nicht mehr gibt, kann auch kein spaeterer Fehler wieder aufmachen.
    #
    # Was danach kommt, kommt aus Discord: /vrc-link gibt jederzeit einen frischen Link.
    # Die Abschluss-Seite unten wird noch aus der Zeile im Speicher gebaut - die Person
    # sieht ihre Bestaetigung also vollstaendig, nur ein zweiter Aufruf der Adresse geht
    # ins Leere.
    try:
        await db_exec("DELETE FROM vrc_link_tokens WHERE token=?", (row["token"],))
    except Exception as e:
        # Bleibt er doch stehen, laeuft er spaetestens mit seiner Frist ab - und das
        # Oeffnen ist ohnehin schon verbraucht.
        print(f"[vrc_link] konnte den verbrauchten Link nicht loeschen: {e}")
    return await _vrc_page(request, row, lang, verbraucht=True,
                           success=tr["vrcp_ok_verified"] if approved else tr["vrcp_ok_pending"])


@web.post("/vrc/refresh", response_class=HTMLResponse)
async def vrc_public_refresh(request: Request, lang: str = Form(""), t: str = Form("")):
    """Re-read the VRChat profile of a confirmed link - picks up a rename and the badges."""
    lang = _vrc_public_lang(request, lang)
    tr = get_tr(lang)
    row = await _vrc_visitor(t)
    if not row:
        return await _vrc_page(request, None, lang)
    link = await db_one("SELECT * FROM vrc_links WHERE guild_id=? AND user_id=?",
                        (row["guild_id"], row["user_id"]))
    if not link or not link["vrc_user_id"]:
        return await _vrc_page(request, row, lang)
    if _vrc_throttled(t):
        return await _vrc_page(request, row, lang, error=tr["vrcp_err_toofast"])

    from cogs.vrc_link import fetch_profile, profile_fields
    state, user = await fetch_profile(link["vrc_user_id"], link["guild_id"])
    if state == "not_found":
        return await _vrc_page(request, row, lang, error=tr["vrcp_err_gone"])
    if state != "ok":
        return await _vrc_page(request, row, lang, error=tr["vrcp_err_unavailable"])
    fields = profile_fields(user)
    name = fields["vrchat_name"] or link["vrchat_name"]
    try:
        await db_exec(
            "UPDATE vrc_links SET vrchat_name=?, vrc_trust=?, vrc_age_verified=?, "
            "vrc_supporter=?, vrc_avatar=? WHERE id=?",
            (name, fields["vrc_trust"], fields["vrc_age_verified"], fields["vrc_supporter"],
             fields["vrc_avatar"], link["id"]),
        )
    except Exception as e:
        # The new name can collide with somebody else's link on this server - the unique index
        # is what stops two members wearing the same linked nickname, and it has to win here
        # too. Everything else about the link stays as it was.
        print(f"[vrc_link] refresh of link {link['id']} failed: {e}")
        return await _vrc_page(request, row, lang,
                               error=tr["vrcp_err_taken"].replace("{name}", name))
    await _vrc_sync_group(int(row["guild_id"]), link)
    if link["status"] == VRC_STATE_APPROVED:
        await _vrc_apply(int(row["guild_id"]), row["user_id"], name)
    return await _vrc_page(request, row, lang, success=tr["vrcp_ok_refreshed"])


async def _vrc_auto_ok(guild_id: int, age_verified) -> bool:
    """Darf eine Verknuepfung auf diesem Server ohne Menschen freigegeben werden?

    Nur wenn die automatische Freigabe an ist - und, wenn der Server 18+ verlangt, auch nur
    mit bestaetigtem 18+ bei VRChat. Fehlt die Bestaetigung, bleibt die Anfrage liegen statt
    abgelehnt zu werden: "nicht bestaetigt" heisst auch "VRChat sagt gerade nichts dazu",
    und wer gerade erst verifiziert hat, soll nicht ohne Weg zurueck durchfallen. Ein Mensch
    entscheidet dann - im Kanal oder im Dashboard.
    """
    if (await get_guild_config(guild_id, "vrc_auto_approve") or "0") != "1":
        return False
    if (await get_guild_config(guild_id, "vrc_require_18") or "0") == "1" and not age_verified:
        return False
    return True


async def _vrc_review_melden(guild_id: int, link) -> None:
    """Meldet eine wartende Verknuepfung im Freigabe-Kanal, wenn der Server das will."""
    try:
        b = bot._bot_for_guild(guild_id)
        if not b:
            return
        from cogs.vrc_link import review_melden
        grund = await review_melden(b, guild_id, link)
        if grund:
            print(f"[vrc_link] keine Freigabe-Meldung fuer {link['id']}: {grund}")
    except Exception as e:
        print(f"[vrc_link] Freigabe-Meldung fuer {guild_id}: {e}")


async def _vrc_review_nachtragen(guild_id: int, link_id: int, ok: bool, grund: str,
                                 wer: str) -> None:
    """Meldung im Freigabe-Kanal schliessen, Direktnachricht, Log - nach einer Entscheidung
    im Dashboard. Die Zeile wird vorher frisch gelesen: der Aufrufer hat den Stand von
    davor."""
    try:
        b = bot._bot_for_guild(guild_id)
        if not b:
            return
        zeile = await db_one("SELECT * FROM vrc_links WHERE id=?", (link_id,))
        if not zeile:
            return
        from cogs.vrc_link import review_nachtragen
        await review_nachtragen(b, guild_id, dict(zeile), ok, grund, wer)
    except Exception as e:
        print(f"[vrc_link] Nachtrag zur Entscheidung {link_id}: {e}")


async def _vrc_sync_group(guild_id: int, link) -> None:
    """Re-read whether this member is in the server's VRChat group and write it down.

    Called only where a person is already waiting on a VRChat request anyway - confirming a
    link, refreshing their own page - never on a timer. An unreachable group leaves the stored
    flag exactly as it was: reading an outage as "not a member" would strip the group role off
    everybody the first time VRChat hiccups.
    """
    group_id = (await get_guild_config(guild_id, "vrc_group_id") or "").strip()
    if not group_id or not link or not link["vrc_user_id"]:
        return
    from cogs.vrc_link import group_membership
    state, is_member = await group_membership(group_id, link["vrc_user_id"], guild_id)
    if state != "ok":
        return
    try:
        # Wer nicht (mehr) in der Gruppe ist, hat dort auch keine Rollen mehr - VRChat nimmt
        # sie mit der Mitgliedschaft weg. Der gemerkte Stand muss deshalb mitgeleert werden,
        # sonst haelt sync_vrc_roles() beim Wiedereintritt "Soll == Ist" fuer erfuellt und
        # vergibt nie wieder etwas. Genau der Fall: austreten, wieder beitreten, Rollen weg.
        await db_exec(
            "UPDATE vrc_links SET vrc_group_member=?, vrc_group_checked=?"
            + ("" if is_member else ", vrc_group_roles='[]'")
            + " WHERE id=?",
            (1 if is_member else 0, datetime.datetime.utcnow().isoformat(), link["id"]),
        )
    except Exception as e:
        print(f"[vrc_link] could not store group membership for link {link['id']}: {e}")
        return
    if is_member:
        return
    # Nicht in der Gruppe - und genau jetzt steht die Person davor und wartet. Bis hierher
    # ging die Einladung erst im naechsten Reihendurchgang heraus, und der sieht alle zehn
    # Minuten sechs Konten an; bei vielen Verknuepften dauert das Stunden. Wer gerade
    # verknuepft hat und nichts bekommt, haelt die Funktion fuer kaputt - so gemeldet.
    #
    # einladen_wenn_gewuenscht() entscheidet selbst, ob ueberhaupt eingeladen wird
    # (Schalter, Gruppe hinterlegt, noch nicht eingeladen) und vermerkt es nur bei Erfolg.
    try:
        from cogs.vrc_link import einladen_wenn_gewuenscht
        aktuell = await db_one("SELECT * FROM vrc_links WHERE id=?", (link["id"],))
        await einladen_wenn_gewuenscht(guild_id, aktuell or link)
    except Exception as e:
        # Eine misslungene Einladung darf das Verknuepfen nicht scheitern lassen - die
        # Verbindung steht, und der Reihendurchgang versucht es ohnehin wieder.
        print(f"[vrc_link] Sofort-Einladung fuer link {link['id']} fehlgeschlagen: {e}")


@web.post("/vrc/invite", response_class=HTMLResponse)
async def vrc_public_invite(request: Request, lang: str = Form(""), t: str = Form("")):
    """Ask the bot to send this member a group invite.

    Only offered once the link is confirmed: an invite is a real action on VRChat's side, and
    handing one out on nothing but a typed name would let anybody pull a stranger's account
    into the group.
    """
    lang = _vrc_public_lang(request, lang)
    tr = get_tr(lang)
    row = await _vrc_visitor(t)
    if not row:
        return await _vrc_page(request, None, lang)
    link = await db_one("SELECT * FROM vrc_links WHERE guild_id=? AND user_id=?",
                        (row["guild_id"], row["user_id"]))
    if not link or link["status"] != VRC_STATE_APPROVED or not link["vrc_user_id"]:
        return await _vrc_page(request, row, lang, error=tr["vrcp_invite_not_yet"])
    guild_id = int(row["guild_id"])
    group_id = (await get_guild_config(guild_id, "vrc_group_id") or "").strip()
    if not group_id or (await get_guild_config(guild_id, "vrc_group_invite") or "0") != "1":
        return await _vrc_page(request, row, lang, error=tr["vrcp_invite_off"])
    if link["vrc_group_member"]:
        return await _vrc_page(request, row, lang, success=tr["vrcp_group_yes"])
    # An invite already on its way is not a reason to send another one. The eight-second brake
    # below only stops an impatient double-click; somebody coming back ten minutes later would
    # otherwise fire a second, third and fourth invite at VRChat for the same person - and
    # repeated writes are exactly the pattern that gets a bot account flagged.
    if link["vrc_group_invited"]:
        try:
            sent_at = datetime.datetime.fromisoformat(link["vrc_group_invited"])
            fresh = (datetime.datetime.utcnow() - sent_at).total_seconds() < VRC_INVITE_COOLDOWN
        except ValueError:
            fresh = False
        if fresh:
            return await _vrc_page(request, row, lang, success=tr["vrcp_group_invited"])
    if _vrc_throttled(t):
        return await _vrc_page(request, row, lang, error=tr["vrcp_err_toofast"])

    from cogs.vrc_link import send_group_invite
    state, detail = await send_group_invite(group_id, link["vrc_user_id"], link["guild_id"])
    if state == "error":
        # Passed through rather than flattened into "it failed": the two things that actually
        # go wrong here - the bot account lacking the group's invite permission, and VRChat
        # rate-limiting - need different responses from whoever reads it.
        return await _vrc_page(request, row, lang,
                               error=tr["vrcp_invite_failed"] + " " + detail)
    # Ueber denselben Helfer wie die beiden Knoepfe im Dashboard: der loest auch die
    # Bremse. Ohne das blieb sie nach einer Einladung, die das Mitglied selbst angefordert
    # hat, bis zu zehn Minuten stehen und hielt den automatischen Weg zurueck.
    await _einladung_vermerken(int(link["guild_id"]), link["id"])
    if state == "already":
        # VRChat meldet "bereits eingeladen" und "ist schon Mitglied" beide als dasselbe
        # "already" - welches von beiden, sagt nur ein Blick in die Mitgliederliste. Ohne den
        # blieb der Merker auf "kein Mitglied" stehen: die Gruppenrolle auf Discord kam nie,
        # obwohl der Betreffende laengst drin war. Kostet eine Anfrage, und nur in diesem
        # seltenen Zweig.
        await _vrc_sync_group(guild_id, link)
    return await _vrc_page(request, row, lang,
                           success=tr["vrcp_invite_sent"] if state == "sent"
                           else tr["vrcp_invite_already"])


@web.post("/vrc/unlink", response_class=HTMLResponse)
async def vrc_public_unlink(request: Request, lang: str = Form(""), t: str = Form("")):
    lang = _vrc_public_lang(request, lang)
    tr = get_tr(lang)
    row = await _vrc_visitor(t)
    if not row:
        return await _vrc_page(request, None, lang)
    link = await db_one("SELECT * FROM vrc_links WHERE guild_id=? AND user_id=?",
                        (row["guild_id"], row["user_id"]))
    if not link:
        return await _vrc_page(request, row, lang)
    # Erst zuruecknehmen, DANN loeschen - nicht umgekehrt. revoke_link() schlaegt die Zeile
    # noch einmal nach, um die auf VRChat-Seite vergebenen Gruppenrollen abzunehmen; war sie
    # da schon geloescht, fand es nichts mehr und die Rollen blieben dem Mitglied erhalten.
    # Wer sich loesen liess, behielt also genau die Rechte, um die es ging.
    if link["status"] == VRC_STATE_APPROVED:
        await _vrc_apply(int(row["guild_id"]), row["user_id"], link["vrchat_name"], revoke=True)
    await db_exec("DELETE FROM vrc_links WHERE id=?", (link["id"],))
    return await _vrc_page(request, row, lang, success=tr["vrcp_ok_unlinked"])


# ── Kooperationen zwischen zwei Phobos-Installationen ─────────────────────────
# Zwei Communities arbeiten zusammen, jede betreibt ihren eigenen Bot. Wer drueben schon
# geprueft wurde, soll hier nicht noch einmal durch dieselbe Pruefung. Genau dafuer ist das
# hier - und fuer nichts sonst: uebertragen wird eine einzige Antwort, ja oder nein, zu einer
# einzigen Discord-ID. Keine Mitgliederlisten, keine Namen, keine Rollen.

# Wie oft ein Partner fragen darf, bevor gebremst wird. Ohne Bremse waere die Schnittstelle
# ein Werkzeug, um reihenweise Discord-IDs durchzuprobieren - "ist dieser Mensch bei euch?"
# ist fuer sich genommen schon eine Auskunft.
_COOP_MAX_PER_MINUTE = 60
_coop_anfragen: dict = {}

# Wie viel wir von einer Partner-Antwort ueberhaupt einlesen. Ein Ja oder Nein braucht
# zwanzig Zeichen, eine Liste geteilter Rollennamen ein paar hundert. Ohne Grenze haengt das
# eigene Gedaechtnis daran, dass die Gegenseite sich benimmt - und Dashboard und Bot teilen
# sich einen Prozess.
_COOP_MAX_ANTWORT = 64 * 1024


async def _coop_antwort_lesen(antwort):
    """Liest hoechstens _COOP_MAX_ANTWORT Bytes und macht JSON daraus, oder None."""
    roh = await antwort.content.read(_COOP_MAX_ANTWORT + 1)
    if len(roh) > _COOP_MAX_ANTWORT:
        raise ValueError("Antwort des Partners ist unverhältnismäßig groß.")
    try:
        return _djson.loads(roh.decode("utf-8", "replace"))
    except Exception:
        return None


def _coop_gebremst(schluessel_hash: str) -> bool:
    """True, wenn dieser Partner sein Minutenkontingent ausgeschoepft hat."""
    jetzt = time.monotonic()
    fenster = _coop_anfragen.setdefault(schluessel_hash, [])
    while fenster and jetzt - fenster[0] > 60:
        fenster.pop(0)
    if len(fenster) >= _COOP_MAX_PER_MINUTE:
        return True
    fenster.append(jetzt)
    if len(_coop_anfragen) > 500:
        for k in [k for k, v in _coop_anfragen.items() if not v or jetzt - v[-1] > 300]:
            _coop_anfragen.pop(k, None)
    return False


@web.post("/coop/check")
async def coop_check(request: Request):
    """Beantwortet einem Partner, ob eine Discord-ID hier als geprueft gilt.

    Die einzige Route dieses Bereichs ohne Anmeldung - sie gehoert keinem Menschen, sondern
    der anderen Installation. Ausgewiesen wird sie durch den Kooperations-Schluessel, den
    diese Seite selbst erzeugt hat und jederzeit zuruecknehmen kann.

    Die Antwort ist absichtlich duenn: {"verified": true|false}. Kein Name, keine Rollen,
    kein Hinweis darauf, ob die Person hier ueberhaupt Mitglied ist - ein Nein bedeutet
    "nicht geprueft" und sonst nichts. Wer den Schluessel hat, soll Verifizierungen
    anerkennen koennen, nicht die Mitgliederliste abtasten.
    """
    form = await request.form()
    schluessel = (form.get("key") or "").strip()
    user_id = (form.get("user_id") or "").strip()
    if not schluessel or not user_id.isdigit():
        return JSONResponse({"verified": False}, status_code=400)

    digest = _token_hash(schluessel)
    if _coop_gebremst(digest):
        return JSONResponse({"verified": False, "error": "too many requests"}, status_code=429)

    row = await db_one(
        "SELECT * FROM coop_partners WHERE key_in_hash=? AND enabled=1", (digest,))
    if not row:
        # Derselbe Wortlaut wie bei einer abgelehnten Person: ein falscher Schluessel darf
        # sich nicht von "kenne ich nicht" unterscheiden lassen.
        return JSONResponse({"verified": False}, status_code=403)

    geteilt = {r for r in (row["share_role_ids"] or "").split(",") if r.strip()}
    if not geteilt:
        return JSONResponse({"verified": False})

    b = bot._bot_for_guild(int(row["guild_id"])) if str(row["guild_id"]).isdigit() else None
    guild = b.get_guild(int(row["guild_id"])) if b else None
    member = guild.get_member(int(user_id)) if guild else None
    verifiziert = bool(member and {str(r.id) for r in member.roles} & geteilt)

    try:
        await db_exec("UPDATE coop_partners SET last_in=? WHERE id=?",
                      (datetime.datetime.utcnow().isoformat(), row["id"]))
    except Exception as e:
        print(f"[coop] konnte den Zeitstempel nicht setzen: {e}")
    return JSONResponse({"verified": verifiziert})


@web.post("/coop/info")
async def coop_info(request: Request):
    """Sagt dem Partner, wer wir sind und welche Rollen wir mit ihm teilen.

    Damit muss beim Einrichten niemand raten, wie die Rollen drueben heissen - die
    Gegenseite bekommt sie angezeigt und waehlt danach aus, was sie dafuer vergibt.

    Herausgegeben werden nur die NAMEN der Rollen, die diese Seite ausdruecklich fuer diese
    Kooperation ausgewaehlt hat, und der Servername. Nicht die uebrigen Rollen, nicht ihre
    IDs, nichts ueber Mitglieder. Wer den Schluessel hat, sieht damit genau das, worauf er
    sich ohnehin berufen koennen soll.
    """
    form = await request.form()
    schluessel = (form.get("key") or "").strip()
    if not schluessel:
        return JSONResponse({"ok": False}, status_code=400)
    digest = _token_hash(schluessel)
    if _coop_gebremst(digest):
        return JSONResponse({"ok": False, "error": "too many requests"}, status_code=429)
    row = await db_one("SELECT * FROM coop_partners WHERE key_in_hash=? AND enabled=1", (digest,))
    if not row:
        return JSONResponse({"ok": False}, status_code=403)

    b = bot._bot_for_guild(int(row["guild_id"])) if str(row["guild_id"]).isdigit() else None
    guild = b.get_guild(int(row["guild_id"])) if b else None
    geteilt = [r.strip() for r in (row["share_role_ids"] or "").split(",") if r.strip()]
    namen = []
    if guild:
        for rid in geteilt:
            rolle = guild.get_role(int(rid)) if rid.isdigit() else None
            if rolle:
                namen.append(rolle.name)
    try:
        await db_exec("UPDATE coop_partners SET last_in=? WHERE id=?",
                      (datetime.datetime.utcnow().isoformat(), row["id"]))
    except Exception as e:
        print(f"[coop] konnte den Zeitstempel nicht setzen: {e}")
    return JSONResponse({"ok": True, "server": guild.name if guild else "", "roles": namen})


async def coop_trennung_merken(row, getrennt: bool):
    """Haelt fest, ob die Gegenseite unseren Schluessel noch annimmt.

    Ein 403 vom Partner heisst: er kennt diesen Schluessel nicht mehr. Damit ist die
    Kooperation einseitig tot - wir fragen ins Leere, und es gibt keinen Grund, IHN weiter
    bei uns fragen zu lassen. Also wird die Zeile stillgelegt; der Schluessel, den er von
    uns hat, faellt damit sofort durch (/coop/check verlangt enabled=1).

    Geloescht wird der Vermerk, sobald wieder eine normale Antwort kommt - allerdings ohne
    die Kooperation von selbst wieder anzuschalten. Das bleibt eine Entscheidung von Hand:
    wer getrennt wurde, soll das sehen und nicht davon ueberrascht werden, dass die
    Verbindung nachts von allein wieder stand.
    """
    try:
        if getrennt:
            if (row["getrennt_at"] or "").strip():
                return
            await db_exec("UPDATE coop_partners SET getrennt_at=?, enabled=0 WHERE id=?",
                          (datetime.datetime.utcnow().isoformat(), row["id"]))
            print(f"[coop] Partner {row['name']!r} weist unseren Schluessel zurueck - stillgelegt")
        elif (row["getrennt_at"] or "").strip():
            await db_exec("UPDATE coop_partners SET getrennt_at='' WHERE id=?", (row["id"],))
    except Exception as e:
        print(f"[coop] Trennung konnte nicht vermerkt werden: {e}")


async def coop_frage_info(row) -> dict:
    """Holt beim Partner, wie er heisst und welche Rollen er mit uns teilt.

    Gibt {"ok": False, "error": "..."} zurueck, wenn etwas dazwischenkommt - der Text geht
    unveraendert an die Oberflaeche, weil "Schluessel abgelehnt" und "Adresse nicht
    erreichbar" voellig verschiedene Dinge sind und man beim Einrichten genau wissen will,
    welches davon vorliegt.
    """
    ziel = (row["base_url"] or "").strip().rstrip("/")
    schluessel = (row["key_out"] or "").strip()
    if not ziel or not schluessel:
        return {"ok": False, "error": "Adresse oder Schlüssel fehlt."}
    if not _is_public_http_url(ziel):
        return {"ok": False, "error": "Diese Adresse ist von außen nicht erreichbar."}
    try:
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as sitzung:
            # allow_redirects=False ist hier KEINE Feinheit, sondern der halbe Schutz:
            # geprueft wird die Adresse, die wir anrufen. Folgt die Verbindung danach einer
            # Umleitung, landet sie ungeprueft irgendwo - und "irgendwo" heisst bei einem
            # Server im eigenen Netz eben auch 127.0.0.1 oder der Metadaten-Dienst des
            # Anbieters. aiohttp folgt von sich aus bis zu zehn Umleitungen.
            async with sitzung.post(f"{ziel}/coop/info", data={"key": schluessel},
                                    allow_redirects=False) as antwort:
                if antwort.status == 403:
                    await coop_trennung_merken(row, True)
                    return {"ok": False, "error": "Der Partner lehnt diesen Schlüssel ab."}
                if antwort.status == 429:
                    return {"ok": False, "error": "Der Partner bremst gerade zu viele Anfragen."}
                if antwort.status != 200:
                    return {"ok": False, "error": f"Der Partner antwortete mit Status {antwort.status}."}
                daten = await _coop_antwort_lesen(antwort)
    except Exception as e:
        return {"ok": False, "error": f"Nicht erreichbar: {str(e)[:120]}"}
    if not isinstance(daten, dict) or not daten.get("ok"):
        return {"ok": False, "error": "Unerwartete Antwort vom Partner."}
    await coop_trennung_merken(row, False)
    return {"ok": True, "server": str(daten.get("server") or "")[:100],
            "roles": [str(r)[:60] for r in (daten.get("roles") or [])][:40]}


async def coop_frage_partner(row, user_id) -> bool:
    """Fragt EINEN Partner, ob diese Discord-ID bei ihm geprueft ist.

    Gibt nur bei einem klaren Ja True zurueck. Jeder andere Ausgang - Netz weg, Schluessel
    zurueckgezogen, Partner gerade neu gestartet - ist ein Nein: eine Rolle zu vergeben, weil
    eine Anfrage unklar ausging, waere genau das Gegenteil dessen, wofuer die Pruefung da ist.
    """
    ziel = (row["base_url"] or "").strip().rstrip("/")
    schluessel = (row["key_out"] or "").strip()
    if not ziel or not schluessel:
        return False
    if not _is_public_http_url(ziel):
        # Dieselbe Schranke wie beim Umfrage-Vorschaubild: der Server steht im Netz und
        # erreicht Dinge, die die fragende Person nie erreichen wuerde.
        print(f"[coop] Adresse {ziel[:60]} ist keine oeffentliche - Anfrage unterbleibt")
        return False
    try:
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as sitzung:
            # Keine Umleitungen - siehe coop_frage_info().
            async with sitzung.post(f"{ziel}/coop/check",
                                    data={"key": schluessel, "user_id": str(user_id)},
                                    allow_redirects=False) as antwort:
                if antwort.status == 403:
                    # Nicht "gerade nicht erreichbar", sondern "diesen Schluessel kenne ich
                    # nicht mehr" - der einzige Status, der eine Aussage ueber die
                    # Partnerschaft selbst macht.
                    await coop_trennung_merken(row, True)
                    return False
                if antwort.status != 200:
                    return False
                daten = await _coop_antwort_lesen(antwort)
                await coop_trennung_merken(row, False)
    except Exception as e:
        print(f"[coop] Anfrage an {ziel[:60]} fehlgeschlagen: {e}")
        return False
    return bool(isinstance(daten, dict) and daten.get("verified") is True)


def _coop_rollen(form, feld: str, guild) -> str:
    """Die angekreuzten Rollen als Liste, gegen die echten Rollen des Servers geprueft."""
    echte = {str(r.id) for r in guild.roles if not r.is_default()} if guild else set()
    return ",".join(r for r in form.getlist(feld) if r in echte)


@web.post("/servers/{guild_id}/coop/add")
async def coop_add(request: Request, guild_id: int):
    """Legt eine Kooperation an und erzeugt den Schluessel, mit dem der Partner hier fragen darf.

    Der Schluessel wird EINMAL angezeigt und nur gehasht gespeichert - wie ein Passwort. Er
    wandert dafuer durch die Sitzung und nicht durch die Adresszeile: dort stuende er im
    Verlauf, im Proxy-Log und in jedem Referer.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    b = bot._bot_for_guild(guild_id)
    guild = b.get_guild(guild_id) if b else None
    form = await request.form()
    name = " ".join((form.get("name") or "").split())[:80] or "Partner"
    base_url = (form.get("base_url") or "").strip().rstrip("/")[:300]
    key_out = (form.get("key_out") or "").strip()[:200]
    if base_url and not base_url.startswith(("http://", "https://")):
        return RedirectResponse(
            f"/servers/{guild_id}?tab=rolerules&error=Die+Partner-Adresse+muss+mit+http+beginnen",
            status_code=302)
    schluessel = secrets.token_urlsafe(32)
    # Die Freigabe gilt serverweit: ein neuer Partner bekommt dieselbe wie die bestehenden,
    # sonst antwortet die frische Kooperation auf jede Frage mit Nein.
    _vorhanden = await db_one(
        "SELECT share_role_ids FROM coop_partners WHERE guild_id=? AND share_role_ids!='' LIMIT 1",
        (str(guild_id),))
    freigabe = (_vorhanden or {}).get("share_role_ids", "") if _vorhanden else ""
    try:
        await db_exec(
            "INSERT INTO coop_partners (guild_id, name, share_role_ids, key_in_hash, base_url, "
            "key_out, grant_role_ids, enabled, created_at, note) VALUES (?,?,?,?,?,?,?,1,?,?)",
            (str(guild_id), name, freigabe,
             _token_hash(schluessel), base_url, key_out,
             _coop_rollen(form, "grant_role_ids", guild),
             datetime.datetime.utcnow().isoformat(), (form.get("note") or "").strip()[:300]),
        )
    except Exception as e:
        print(f"[coop] anlegen fehlgeschlagen: {e}")
        return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&error=Konnte+nicht+angelegt+werden",
                                status_code=302)
    request.session["coop_new_key"] = schluessel
    request.session["coop_new_name"] = name
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Kooperation+angelegt",
                            status_code=302)


@web.post("/servers/{guild_id}/coop/{coop_id}/save")
async def coop_save(request: Request, guild_id: int, coop_id: int):
    """Aendert eine bestehende Kooperation - ohne den Schluessel anzufassen."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    b = bot._bot_for_guild(guild_id)
    guild = b.get_guild(guild_id) if b else None
    form = await request.form()
    base_url = (form.get("base_url") or "").strip().rstrip("/")[:300]
    if base_url and not base_url.startswith(("http://", "https://")):
        return RedirectResponse(
            f"/servers/{guild_id}?tab=rolerules&error=Die+Partner-Adresse+muss+mit+http+beginnen",
            status_code=302)
    bestehend = await db_one("SELECT key_out FROM coop_partners WHERE id=? AND guild_id=?",
                             (coop_id, str(guild_id)))
    # guild_id in der Bedingung, nicht nur die id: sonst liesse sich die Kooperation eines
    # fremden Servers durch Raten der Nummer aendern.
    # share_role_ids fehlt hier absichtlich: die Freigabe wird einmal fuer den ganzen
    # Server gesetzt (/coop/share) und nicht je Partner. Stuende sie im UPDATE, wuerde
    # jedes Speichern hier sie leeren, weil dieses Formular das Feld nicht mehr schickt.
    # Wer die Kooperation von Hand wieder anschaltet, nimmt sie damit wieder auf - der
    # Trennungsvermerk gehoert dann weg, sonst stuende die Zeile fuer immer rot da.
    await db_exec(
        "UPDATE coop_partners SET name=?, base_url=?, key_out=?, "
        "grant_role_ids=?, enabled=?, note=?, "
        "getrennt_at=CASE WHEN ?=1 THEN '' ELSE getrennt_at END WHERE id=? AND guild_id=?",
        (" ".join((form.get("name") or "").split())[:80] or "Partner",
         base_url,
         # Leer heisst "unveraendert lassen" - wie beim SMTP- und beim VRChat-Passwort.
         # Der Schluessel wird nicht mehr ins Formular zurueckgeschrieben, also darf ein
         # leeres Feld ihn nicht loeschen.
         (form.get("key_out") or "").strip()[:200] or (bestehend or {}).get("key_out", ""),
         _coop_rollen(form, "grant_role_ids", guild),
         1 if form.get("enabled") else 0, (form.get("note") or "").strip()[:300],
         1 if form.get("enabled") else 0,
         coop_id, str(guild_id)),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Gespeichert", status_code=302)


@web.post("/servers/{guild_id}/coop/share")
async def coop_share(request: Request, guild_id: int):
    """Setzt einmal fuer den ganzen Server, welche Rollen hier als Pruefung gelten.

    Frueher stand das je Partner in einer Tabelle mit einem Kaestchen pro Rolle - bei drei
    Partnern dreimal dieselbe Auswahl. Die Frage "was zaehlt bei uns als geprueft" haengt
    aber an diesem Server und nicht daran, wer fragt. Geschrieben wird weiterhin in die
    Spalte jedes Partners, damit /coop/check und /coop/info unveraendert bleiben.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    b = bot._bot_for_guild(guild_id)
    guild = b.get_guild(guild_id) if b else None
    form = await request.form()
    await db_exec("UPDATE coop_partners SET share_role_ids=? WHERE guild_id=?",
                  (_coop_rollen(form, "share_role_ids", guild), str(guild_id)))
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Gespeichert", status_code=302)


@web.post("/servers/{guild_id}/coop/{coop_id}/newkey")
async def coop_newkey(request: Request, guild_id: int, coop_id: int):
    """Zieht den alten Schluessel zurueck und gibt einen neuen aus.

    Der alte ist damit sofort wertlos - genau das, was man braucht, wenn eine Kooperation
    endet oder der Schluessel in falsche Haende geraten ist.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    row = await db_one("SELECT name FROM coop_partners WHERE id=? AND guild_id=?",
                       (coop_id, str(guild_id)))
    if not row:
        return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&error=Nicht+gefunden",
                                status_code=302)
    schluessel = secrets.token_urlsafe(32)
    await db_exec("UPDATE coop_partners SET key_in_hash=? WHERE id=? AND guild_id=?",
                  (_token_hash(schluessel), coop_id, str(guild_id)))
    request.session["coop_new_key"] = schluessel
    request.session["coop_new_name"] = row["name"]
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Neuer+Schlüssel+erzeugt",
                            status_code=302)


@web.post("/servers/{guild_id}/coop/{coop_id}/delete")
async def coop_delete(request: Request, guild_id: int, coop_id: int):
    """Beendet eine Kooperation. Vergebene Rollen bleiben - die gehoeren den Mitgliedern."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    await db_exec("DELETE FROM coop_partners WHERE id=? AND guild_id=?", (coop_id, str(guild_id)))
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Kooperation+beendet",
                            status_code=302)


@web.post("/servers/{guild_id}/coop/{coop_id}/status")
async def coop_status(request: Request, guild_id: int, coop_id: int):
    """Fragt beim Partner nach, wer er ist und was er teilt - und merkt es sich.

    Der Schritt vor allem anderen: erst steht die Verbindung, dann sieht man, welche Rollen
    drueben ueberhaupt geteilt werden, und erst dann waehlt man aus, was man dafuer vergibt.
    Vorher war das Raten.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"ok": False, "error": "Kein Zugriff"}, status_code=403)
    row = await db_one("SELECT * FROM coop_partners WHERE id=? AND guild_id=?",
                       (coop_id, str(guild_id)))
    if not row:
        return JSONResponse({"ok": False, "error": "Nicht gefunden"}, status_code=404)

    # Was gerade im Formular steht, hat Vorrang vor dem Gespeicherten. Sonst muesste man
    # zwingend erst speichern und dann pruefen - und genau das hat der Knopf nicht gesagt:
    # er meldete "Adresse oder Schluessel fehlt", obwohl beides eingetippt dastand.
    form = await request.form()
    entwurf = dict(row)
    for feld in ("base_url", "key_out"):
        wert = (form.get(feld) or "").strip()
        if wert:
            entwurf[feld] = wert.rstrip("/") if feld == "base_url" else wert
    if not entwurf.get("base_url") or not entwurf.get("key_out"):
        return JSONResponse({"ok": False,
                             "error": "Bitte Adresse und Schlüssel des Partners eintragen."})
    if not str(entwurf["base_url"]).startswith(("http://", "https://")):
        return JSONResponse({"ok": False, "error": "Die Adresse muss mit https:// beginnen."})

    info = await coop_frage_info(entwurf)
    if not info.get("ok"):
        return JSONResponse(info)
    try:
        # Adresse und Schluessel gleich mitsichern: sie haben sich soeben als richtig
        # erwiesen, und wer danach vergisst zu speichern, stuende sonst wieder ohne da.
        await db_exec(
            "UPDATE coop_partners SET partner_name=?, partner_roles=?, partner_checked=?, "
            "last_out=?, base_url=?, key_out=? WHERE id=? AND guild_id=?",
            (info["server"], ", ".join(info["roles"]),
             datetime.datetime.utcnow().isoformat(), datetime.datetime.utcnow().isoformat(),
             entwurf["base_url"], entwurf["key_out"], coop_id, str(guild_id)),
        )
    except Exception as e:
        print(f"[coop] konnte den Partner-Stand nicht merken: {e}")
    return JSONResponse(info)


@web.post("/servers/{guild_id}/coop/interval")
async def coop_interval_save(request: Request, guild_id: int, minutes: str = Form("")):
    """Wie oft der Bot die Mitglieder mit den Partnern abgleicht. 0 = nur beim Beitritt."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    try:
        wert = max(0, min(1440, int((minutes or "").strip() or 0)))
    except ValueError:
        wert = 15
    await set_guild_config(guild_id, "coop_interval_minutes", str(wert))
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Gespeichert",
                            status_code=302)


@web.post("/servers/{guild_id}/coop/dm")
async def coop_dm_save(request: Request, guild_id: int, text: str = Form(""),
                       enabled: str = Form("")):
    """Was jemand per Direktnachricht liest, der ueber eine Kooperation eine Rolle bekommt.

    Der Haken entscheidet, nicht der leere Text: wer die Nachricht eine Weile ausstellen
    will, soll seinen Satz dabei nicht verlieren. Ein leerer Text sendet trotzdem nichts -
    das ist der Zustand nach dem Update.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    # 1800 statt 2000: die Platzhalter werden erst beim Senden ersetzt und koennen den Text
    # laenger machen als er hier aussieht. Discord schneidet bei 2000 hart ab.
    await set_guild_config(guild_id, "coop_dm_text", (text or "").strip()[:1800])
    await set_guild_config(guild_id, "coop_dm_enabled", "1" if enabled else "0")
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Gespeichert",
                            status_code=302)


@web.post("/servers/{guild_id}/coop/{coop_id}/sync")
async def coop_sync(request: Request, guild_id: int, coop_id: int):
    """Gleicht sofort ab, statt auf das Intervall zu warten.

    Gebraucht, weil der Beitritts-Listener nur NEUE Mitglieder erfasst. Beim Einrichten ist
    aber jeder schon da - ohne diesen Knopf passiert sichtbar nichts, obwohl alles richtig
    eingestellt ist. Genau so ist es dem Nutzer ergangen: der Partner sagte ja, die Rolle
    kam trotzdem nicht.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"ok": False, "error": "Kein Zugriff"}, status_code=403)
    b = bot._bot_for_guild(guild_id)
    guild = b.get_guild(guild_id) if b else None
    cog = b.cogs.get("RoleRules") if b else None
    if not guild or not cog:
        return JSONResponse({"ok": False, "error": "Der Bot ist auf diesem Server gerade nicht erreichbar."})
    try:
        ergebnis = await cog.kooperations_durchgang(guild, coop_id=coop_id, limit=50)
    except Exception as e:
        print(f"[coop] Abgleich fehlgeschlagen: {e}")
        return JSONResponse({"ok": False, "error": str(e)[:160]})
    return JSONResponse({"ok": True, **ergebnis})


@web.post("/servers/{guild_id}/coop/{coop_id}/test")
async def coop_test(request: Request, guild_id: int, coop_id: int, user_id: str = Form("")):
    """Fragt den Partner testweise nach einer Discord-ID und zeigt, was zurueckkommt.

    Gebaut, weil sich sonst nur an einem echten Beitritt zeigt, ob Adresse und Schluessel
    stimmen - und dann zur falschen Zeit.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"error": "Kein Zugriff"}, status_code=403)
    row = await db_one("SELECT * FROM coop_partners WHERE id=? AND guild_id=?",
                       (coop_id, str(guild_id)))
    if not row:
        return JSONResponse({"error": "Nicht gefunden"}, status_code=404)
    if not (row["base_url"] or "").strip():
        return JSONResponse({"error": "Für diese Kooperation ist keine Partner-Adresse eingetragen."})
    # Frueher stand hier ein Rueckfall auf request.session["user_id"] - das ist aber die
    # Nummer des DASHBOARD-Kontos, nicht die Discord-ID. Der Test haette damit nach einer
    # Person gefragt, die es bei Discord gar nicht gibt, und immer "nein" gemeldet.
    ziel = (user_id or "").strip()
    if not ziel.isdigit():
        return JSONResponse({"error": "Bitte ein Mitglied aus der Liste auswählen."})
    verifiziert = await coop_frage_partner(row, ziel)
    return JSONResponse({"verified": bool(verifiziert), "user_id": ziel})


# ── Auto-Thread ───────────────────────────────────────────────────────────────
# One thread per message in the configured channels - see cogs/auto_thread.py.

# Mirrors ALLOWED_ARCHIVE_MINUTES in cogs/auto_thread.py. Duplicated as a literal rather than
# imported because main.py never imports from a cog at module level (the cogs are loaded as
# extensions, and one of them importing main.py back would be circular) - the cog re-validates
# the stored value anyway, so the two can't silently drift into accepting different things.
_AUTO_THREAD_ARCHIVE_MINUTES = (60, 1440, 4320, 10080)


async def _reload_auto_thread():
    for b in bot._bots.values():
        cog = b.cogs.get("AutoThread")
        if cog:
            await cog.reload()


def _auto_thread_form(guild, channel_id: str, name_template: str, archive_minutes: str,
                      starter_message: str) -> tuple[tuple | None, str | None]:
    """Shared validation for auto-thread/save and .../edit - returns (values, None) or
    (None, error), same convention as _role_rule_form_data."""
    if not guild or channel_id not in {str(c.id) for c in guild.text_channels}:
        return None, "Ungültiger+Kanal"
    try:
        archive = int(archive_minutes)
    except (ValueError, TypeError):
        return None, "Ungültige+Archivierungsdauer"
    if archive not in _AUTO_THREAD_ARCHIVE_MINUTES:
        return None, "Ungültige+Archivierungsdauer"
    template = (name_template or "").strip()[:100] or "{user}"
    return (template, archive, (starter_message or "").strip()[:1500]), None


@web.post("/servers/{guild_id}/auto-thread/save")
async def auto_thread_save(
    request: Request, guild_id: str, channel_id: str = Form(""),
    name_template: str = Form(""), archive_minutes: str = Form("1440"),
    skip_bots: str = Form(""), require_attachment: str = Form(""),
    starter_message: str = Form(""),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(int(guild_id))
    values, error = _auto_thread_form(guild, channel_id, name_template, archive_minutes, starter_message)
    if error:
        return RedirectResponse(f"/servers/{guild_id}?tab=autothread&error={error}", status_code=302)
    template, archive, starter = values
    await db_exec(
        "INSERT INTO auto_thread_channels (guild_id, channel_id, name_template, archive_minutes, "
        "skip_bots, require_attachment, starter_message) VALUES (?,?,?,?,?,?,?) "
        "ON CONFLICT(guild_id, channel_id) DO UPDATE SET name_template=excluded.name_template, "
        "archive_minutes=excluded.archive_minutes, skip_bots=excluded.skip_bots, "
        "require_attachment=excluded.require_attachment, starter_message=excluded.starter_message",
        (guild_id, channel_id, template, archive, 1 if skip_bots else 0,
         1 if require_attachment else 0, starter),
    )
    await _reload_auto_thread()
    return RedirectResponse(f"/servers/{guild_id}?tab=autothread&success=Gespeichert", status_code=303)


@web.post("/servers/{guild_id}/auto-thread/edit/{entry_id}")
async def auto_thread_edit(
    request: Request, guild_id: str, entry_id: int, channel_id: str = Form(""),
    name_template: str = Form(""), archive_minutes: str = Form("1440"),
    skip_bots: str = Form(""), require_attachment: str = Form(""),
    starter_message: str = Form(""),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(int(guild_id))
    values, error = _auto_thread_form(guild, channel_id, name_template, archive_minutes, starter_message)
    if error:
        return RedirectResponse(f"/servers/{guild_id}?tab=autothread&error={error}", status_code=302)
    template, archive, starter = values
    # Moving an entry onto a channel that already has one would hit the UNIQUE constraint -
    # reported as its own message instead of a generic failure, same as auto_delete_edit.
    try:
        await db_exec(
            "UPDATE auto_thread_channels SET channel_id=?, name_template=?, archive_minutes=?, "
            "skip_bots=?, require_attachment=?, starter_message=? WHERE id=? AND guild_id=?",
            (channel_id, template, archive, 1 if skip_bots else 0,
             1 if require_attachment else 0, starter, entry_id, guild_id),
        )
    except Exception:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=autothread&error=Für+diesen+Kanal+existiert+schon+ein+Eintrag",
            status_code=302,
        )
    await _reload_auto_thread()
    return RedirectResponse(f"/servers/{guild_id}?tab=autothread&success=Gespeichert", status_code=303)


@web.post("/servers/{guild_id}/auto-thread/delete/{entry_id}")
async def auto_thread_remove(request: Request, guild_id: str, entry_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    await db_exec("DELETE FROM auto_thread_channels WHERE id=? AND guild_id=?", (entry_id, guild_id))
    await _reload_auto_thread()
    return RedirectResponse(f"/servers/{guild_id}?tab=autothread&success=Gelöscht", status_code=303)


# ── Scheduled Messages ────────────────────────────────────────────────────────

@web.post("/servers/{guild_id}/scheduled/add")
async def scheduled_add(request: Request, guild_id: str):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(int(guild_id))
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    channel_id = form.get("channel_id", "")
    message = form.get("message", "").strip()
    send_at = form.get("send_at", "")
    if channel_id and channel_id not in {str(c.id) for c in guild.text_channels}:
        return RedirectResponse(f"/servers/{guild_id}?tab=scheduled&error=Ungültiger+Kanal", status_code=302)
    if channel_id and message and send_at:
        await db_exec(
            "INSERT INTO scheduled_messages (guild_id, channel_id, message, send_at) VALUES (?,?,?,?)",
            (guild_id, channel_id, message, send_at),
        )
    return RedirectResponse(f"/servers/{guild_id}?tab=scheduled&success=Geplant", status_code=302)

@web.post("/servers/{guild_id}/scheduled/edit/{msg_id}")
async def scheduled_edit(request: Request, guild_id: str, msg_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(int(guild_id))
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    channel_id = form.get("channel_id", "")
    message = form.get("message", "").strip()
    send_at = form.get("send_at", "")
    if channel_id and channel_id not in {str(c.id) for c in guild.text_channels}:
        return RedirectResponse(f"/servers/{guild_id}?tab=scheduled&error=Ungültiger+Kanal", status_code=302)
    if channel_id and message and send_at:
        existing = await db_one(
            "SELECT event_id FROM scheduled_messages WHERE id=? AND guild_id=?", (msg_id, guild_id)
        )
        if existing and existing.get("event_id"):
            # This row is an event reminder/announcement - the edit form pre-fills send_at in
            # the viewer's own dashboard timezone (see _add_event_send_at_fields), so the
            # submitted value must be interpreted the same way and re-normalized back to
            # Europe/Berlin, matching the storage convention events_create/edit rely on. A
            # plain (non-event) scheduled message has no such convention, so it's stored as-is.
            try:
                send_dt = _aware(datetime.datetime.fromisoformat(send_at), _request_tz.get())
                send_at = send_dt.astimezone(ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%dT%H:%M")
            except ValueError:
                return RedirectResponse(f"/servers/{guild_id}?tab=scheduled&error=Ungültiger+Zeitpunkt", status_code=302)
        updated = await db_exec_rowcount(
            "UPDATE scheduled_messages SET channel_id=?, message=?, send_at=? WHERE id=? AND guild_id=? AND sent=0",
            (channel_id, message, send_at, msg_id, guild_id),
        )
        if not updated:
            # The AND sent=0 guard means this silently affects 0 rows if the scheduler's own
            # 1-minute tick already sent this message in the time between the admin loading the
            # edit form and submitting it - a real, if narrow, race (not just a raw-POST edge
            # case) for anything scheduled to fire soon. Previously showed "Gespeichert" anyway,
            # implying the edit took effect when the message had already gone out with the OLD
            # content/time.
            return RedirectResponse(f"/servers/{guild_id}?tab=scheduled&error=Nachricht+wurde+bereits+gesendet", status_code=302)
    return RedirectResponse(f"/servers/{guild_id}?tab=scheduled&success=Gespeichert", status_code=302)

@web.post("/servers/{guild_id}/scheduled/delete/{msg_id}")
async def scheduled_delete(request: Request, guild_id: str, msg_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    await db_exec("DELETE FROM scheduled_messages WHERE id=? AND guild_id=?", (msg_id, guild_id))
    return RedirectResponse(f"/servers/{guild_id}?tab=scheduled&success=Gelöscht", status_code=302)


# ── Discord Events ───────────────────────────────────────────────────────────

_EVENT_START_MESSAGE = "🔴 Das Event startet jetzt!"
_EVENT_END_MESSAGE = "🏁 Das Event ist jetzt beendet!"


def _add_event_send_at_fields(row: dict) -> None:
    """event_id-linked scheduled_messages rows store send_at as a naive Europe/Berlin
    wall-clock string (see events_create/events_edit) - the generic `dt`/`dtlocal` filters
    can't be reused here since they assume UTC for naive values, which would apply the wrong
    offset. Adds send_at_display (pretty, for read-only display) and send_at_edit (datetime-
    local input format) in the viewer's own configured dashboard timezone."""
    try:
        send_dt = _aware(datetime.datetime.fromisoformat(row["send_at"]), ZoneInfo("Europe/Berlin"))
        local_dt = send_dt.astimezone(_request_tz.get())
        row["send_at_display"] = local_dt.strftime("%d.%m.%Y %H:%M")
        row["send_at_edit"] = local_dt.strftime("%Y-%m-%dT%H:%M")
    except ValueError:
        row["send_at_display"] = row["send_at"]
        row["send_at_edit"] = row["send_at"]


def _add_series_next_start_display(row: dict) -> None:
    """Same Europe/Berlin wall-clock storage convention as _add_event_send_at_fields above,
    applied to event_series.next_start_at."""
    try:
        next_dt = _aware(datetime.datetime.fromisoformat(row["next_start_at"]), ZoneInfo("Europe/Berlin"))
        row["next_start_display"] = next_dt.astimezone(_request_tz.get()).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        row["next_start_display"] = row["next_start_at"]


async def _event_series_list(guild_id) -> list[dict]:
    rows = await db_rows(
        "SELECT * FROM event_series WHERE guild_id=? AND active=1 ORDER BY next_start_at", (str(guild_id),)
    )
    for row in rows:
        _add_series_next_start_display(row)
    return rows


async def _event_reminders_by_event(guild_id) -> dict[str, list[dict]]:
    rows = await db_rows(
        "SELECT * FROM scheduled_messages WHERE guild_id=? AND sent=0 AND event_id IS NOT NULL ORDER BY send_at",
        (str(guild_id),),
    )
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        _add_event_send_at_fields(row)
        grouped.setdefault(row["event_id"], []).append(row)
    return grouped


@web.post("/servers/{guild_id}/events/create")
async def events_create(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Server+nicht+gefunden", status_code=302)

    form = await request.form()
    name = form.get("name", "").strip()
    description = form.get("description", "").strip()
    start_at = form.get("start_at", "")
    end_at = form.get("end_at", "")
    entity_type = form.get("entity_type", "voice")
    channel_id = form.get("channel_id", "")
    location = form.get("location", "").strip()
    announce_channel_id = form.get("announce_channel_id", "")
    notify_end = form.get("notify_end") == "1"
    recurrence = form.get("recurrence", "")
    if recurrence not in ("daily", "weekly", "monthly"):
        recurrence = ""

    reminders = []
    for off, msg in zip(form.getlist("reminder_offset"), form.getlist("reminder_message")):
        msg = msg.strip()
        if not off or not msg:
            continue
        try:
            off_min = int(off)
        except ValueError:
            continue
        if off_min < 0:
            continue
        reminders.append((off_min, msg))

    if not name or not start_at:
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Name+und+Start+erforderlich", status_code=302)
    if (reminders or notify_end) and not announce_channel_id:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=events&error=Ankündigungskanal+für+Erinnerungen/Ende-Benachrichtigung+erforderlich",
            status_code=302,
        )
    if announce_channel_id and announce_channel_id not in {str(c.id) for c in guild.text_channels}:
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Ungültiger+Ankündigungskanal", status_code=302)

    tz = _request_tz.get()
    try:
        start_dt = _aware(datetime.datetime.fromisoformat(start_at), tz)
    except ValueError:
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Ungültiger+Startzeitpunkt", status_code=302)
    end_dt = None
    if end_at:
        try:
            end_dt = _aware(datetime.datetime.fromisoformat(end_at), tz)
        except ValueError:
            return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Ungültiger+Endzeitpunkt", status_code=302)
    if notify_end and not end_dt:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=events&error=Für+Ende-Benachrichtigung+muss+ein+Enddatum+gesetzt+sein",
            status_code=302,
        )

    kwargs = {
        "name": name,
        "description": description or None,
        "start_time": start_dt,
        "privacy_level": discord.PrivacyLevel.guild_only,
    }
    if entity_type == "external":
        if not end_dt:
            return RedirectResponse(
                f"/servers/{guild_id}?tab=events&error=Ende+für+externe+Events+erforderlich",
                status_code=302,
            )
        kwargs["entity_type"] = discord.EntityType.external
        kwargs["location"] = location or guild.name
        kwargs["end_time"] = end_dt
    else:
        try:
            channel = guild.get_channel(int(channel_id))
        except (ValueError, TypeError):
            channel = None
        if not channel:
            return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Kanal+nicht+gefunden", status_code=302)
        kwargs["entity_type"] = discord.EntityType.voice
        kwargs["channel"] = channel
        if end_dt:
            kwargs["end_time"] = end_dt

    try:
        event = await guild.create_scheduled_event(**kwargs)
    except (discord.HTTPException, OSError) as e:
        # Same three-part fix already established for Embed-Nachrichten's identical pattern:
        # OSError caught alongside HTTPException (discord.py 2.3.2's http.py re-raises a real
        # network failure unwrapped on Linux, this project's actual runtime), _discord_error_text()
        # used instead of a bare e.text (OSError has no .text attribute, which would otherwise
        # itself raise AttributeError for that case), and urllib.parse.quote() so a &/%/+ in the
        # message (e.g. Discord quoting back a rejected URL with a query string) can't get cut
        # off or garbled by the redirect query string parser.
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Discord-Fehler:+{urllib.parse.quote(_discord_error_text(e))}", status_code=302)

    if announce_channel_id:
        berlin_tz = ZoneInfo("Europe/Berlin")
        entries = [(0, _EVENT_START_MESSAGE)] + reminders
        for off_min, msg in entries:
            fire_at = (start_dt - datetime.timedelta(minutes=off_min)).astimezone(berlin_tz)
            await db_exec(
                "INSERT INTO scheduled_messages (guild_id, channel_id, message, send_at, event_id) VALUES (?,?,?,?,?)",
                (str(guild_id), announce_channel_id, msg, fire_at.strftime("%Y-%m-%dT%H:%M"), str(event.id)),
            )
        if notify_end and end_dt:
            fire_at_end = end_dt.astimezone(berlin_tz)
            await db_exec(
                "INSERT INTO scheduled_messages (guild_id, channel_id, message, send_at, event_id) VALUES (?,?,?,?,?)",
                (str(guild_id), announce_channel_id, _EVENT_END_MESSAGE, fire_at_end.strftime("%Y-%m-%dT%H:%M"), str(event.id)),
            )

    # User-requested ("ich will bei den events wiederholende sachen da auch eintragen können") -
    # this first occurrence is created exactly as before; a series row just records everything
    # needed to recreate the NEXT one (cogs/scheduler.py's periodic check does the actual
    # recreating, see database.py's event_series migration comment for why - no native
    # discord.py support to build on here).
    if recurrence:
        berlin_tz = ZoneInfo("Europe/Berlin")
        duration_minutes = int((end_dt - start_dt).total_seconds() // 60) if end_dt else None
        next_start = _add_recurrence_interval(start_dt, recurrence).astimezone(berlin_tz)
        series_id = await db_insert(
            "INSERT INTO event_series (guild_id, name, description, entity_type, channel_id, location, "
            "duration_minutes, announce_channel_id, notify_end, recurrence, next_start_at, last_discord_event_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(guild_id), name, description, entity_type, channel_id, location, duration_minutes,
             announce_channel_id, int(notify_end), recurrence,
             next_start.strftime("%Y-%m-%dT%H:%M"), str(event.id)),
        )
        for off_min, msg in reminders:
            await db_exec(
                "INSERT INTO event_series_reminders (series_id, offset_minutes, message) VALUES (?,?,?)",
                (series_id, off_min, msg),
            )

    return RedirectResponse(f"/servers/{guild_id}?tab=events&success=Event+erstellt", status_code=302)


@web.post("/servers/{guild_id}/events/edit/{event_id}")
async def events_edit(request: Request, guild_id: int, event_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Server+nicht+gefunden", status_code=302)
    try:
        event = await guild.fetch_scheduled_event(event_id)
    except discord.NotFound:
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Event+nicht+gefunden", status_code=302)
    if event.status != discord.EventStatus.scheduled:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=events&error=Event+läuft+bereits+oder+ist+beendet,+nur+noch+löschbar",
            status_code=302,
        )

    form = await request.form()
    name = form.get("name", "").strip()
    description = form.get("description", "").strip()
    start_at = form.get("start_at", "")
    end_at = form.get("end_at", "")
    channel_id = form.get("channel_id", "")
    location = form.get("location", "").strip()

    if not name or not start_at:
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Name+und+Start+erforderlich", status_code=302)

    tz = _request_tz.get()
    try:
        start_dt = _aware(datetime.datetime.fromisoformat(start_at), tz)
    except ValueError:
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Ungültiger+Startzeitpunkt", status_code=302)
    end_dt = None
    if end_at:
        try:
            end_dt = _aware(datetime.datetime.fromisoformat(end_at), tz)
        except ValueError:
            return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Ungültiger+Endzeitpunkt", status_code=302)

    kwargs = {
        "name": name,
        "description": description or None,
        "start_time": start_dt,
    }
    if event.entity_type == discord.EntityType.external:
        if not end_dt:
            return RedirectResponse(
                f"/servers/{guild_id}?tab=events&error=Ende+für+externe+Events+erforderlich",
                status_code=302,
            )
        kwargs["location"] = location or guild.name
        kwargs["end_time"] = end_dt
    else:
        try:
            channel = guild.get_channel(int(channel_id))
        except (ValueError, TypeError):
            channel = None
        if not channel:
            return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Kanal+nicht+gefunden", status_code=302)
        kwargs["channel"] = channel
        kwargs["end_time"] = end_dt  # explicit None clears an existing end time

    old_start_dt = event.start_time

    try:
        await event.edit(**kwargs)
    except (discord.HTTPException, OSError) as e:
        # Same three-part fix already established for Embed-Nachrichten's identical pattern:
        # OSError caught alongside HTTPException (discord.py 2.3.2's http.py re-raises a real
        # network failure unwrapped on Linux, this project's actual runtime), _discord_error_text()
        # used instead of a bare e.text (OSError has no .text attribute, which would otherwise
        # itself raise AttributeError for that case), and urllib.parse.quote() so a &/%/+ in the
        # message (e.g. Discord quoting back a rejected URL with a query string) can't get cut
        # off or garbled by the redirect query string parser.
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Discord-Fehler:+{urllib.parse.quote(_discord_error_text(e))}", status_code=302)

    berlin_tz = ZoneInfo("Europe/Berlin")
    pending = await db_rows(
        "SELECT * FROM scheduled_messages WHERE event_id=? AND sent=0", (str(event_id),)
    )
    for row in pending:
        if row["message"] == _EVENT_END_MESSAGE:
            if not end_dt:
                await db_exec("DELETE FROM scheduled_messages WHERE id=?", (row["id"],))
                continue
            new_send_dt = end_dt.astimezone(berlin_tz)
        else:
            try:
                old_send_dt = _aware(datetime.datetime.fromisoformat(row["send_at"]), berlin_tz)
            except ValueError:
                continue
            offset = old_start_dt.astimezone(berlin_tz) - old_send_dt
            new_send_dt = start_dt.astimezone(berlin_tz) - offset
        await db_exec(
            "UPDATE scheduled_messages SET send_at=? WHERE id=?",
            (new_send_dt.strftime("%Y-%m-%dT%H:%M"), row["id"]),
        )

    return RedirectResponse(f"/servers/{guild_id}?tab=events&success=Event+aktualisiert", status_code=302)


@web.post("/servers/{guild_id}/events/delete/{event_id}")
async def events_delete(request: Request, guild_id: int, event_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Server+nicht+gefunden", status_code=302)
    try:
        event = await guild.fetch_scheduled_event(event_id)
        await event.delete()
    except discord.NotFound:
        pass
    except (discord.HTTPException, OSError) as e:
        # Same three-part fix already established for Embed-Nachrichten's identical pattern:
        # OSError caught alongside HTTPException (discord.py 2.3.2's http.py re-raises a real
        # network failure unwrapped on Linux, this project's actual runtime), _discord_error_text()
        # used instead of a bare e.text (OSError has no .text attribute, which would otherwise
        # itself raise AttributeError for that case), and urllib.parse.quote() so a &/%/+ in the
        # message (e.g. Discord quoting back a rejected URL with a query string) can't get cut
        # off or garbled by the redirect query string parser.
        return RedirectResponse(f"/servers/{guild_id}?tab=events&error=Discord-Fehler:+{urllib.parse.quote(_discord_error_text(e))}", status_code=302)
    await db_exec("DELETE FROM scheduled_messages WHERE event_id=? AND sent=0", (str(event_id),))
    return RedirectResponse(f"/servers/{guild_id}?tab=events&success=Event+gelöscht", status_code=302)


@web.post("/servers/{guild_id}/events/series/delete/{series_id}")
async def events_series_delete(request: Request, guild_id: int, series_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    # Only stops FUTURE occurrences from being created - deliberately does not touch the
    # already-created current/most recent Discord event or its pending reminders, same
    # "don't retroactively undo something already live" principle as e.g. deleting a ticket
    # panel not affecting tickets already opened from it.
    await db_exec("DELETE FROM event_series WHERE id=? AND guild_id=?", (series_id, str(guild_id)))
    await db_exec("DELETE FROM event_series_reminders WHERE series_id=?", (series_id,))
    return RedirectResponse(f"/servers/{guild_id}?tab=events&success=Wiederholung+beendet", status_code=302)


@web.post("/servers/{guild_id}/events/series/pause/{series_id}")
async def events_series_pause(request: Request, guild_id: int, series_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    # Flips paused 0<->1 - cogs/scheduler.py's _check_recurring skips paused series entirely
    # (no new occurrence gets created), but next_start_at itself is left untouched: resuming an
    # already-overdue series creates its next occurrence on the very next 5-minute tick instead
    # of silently skipping whatever was missed while paused, same catch-up behavior already
    # used elsewhere in this project (giveaways/polls resuming after the bot was offline).
    await db_exec(
        "UPDATE event_series SET paused = 1 - paused WHERE id=? AND guild_id=?",
        (series_id, str(guild_id)),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=events&success=Aktualisiert", status_code=302)


# ── Temp Voice ────────────────────────────────────────────────────────────────

def _tempvoice_panel_fields(form) -> tuple:
    """The panel fields, shared by tempvoice/add and .../edit so the two can't drift."""
    # One JSON object rather than six columns - see database.py's migration note. A caption
    # left exactly as the default is not stored at all, so a later change to the German
    # wording still reaches every server that never touched its own.
    labels = {}
    for key, default in DEFAULT_TEMPVOICE_LABELS.items():
        value = (form.get(f"label_{key}") or "").strip()[:80]
        if value and value != default:
            labels[key] = value
    return (
        1 if form.get("panel_enabled") else 0,
        (form.get("panel_title") or "").strip()[:256],   # Discord's embed title limit
        (form.get("panel_text") or "").strip()[:4000],   # Discord's embed description limit
        _djson.dumps(labels) if labels else "",
    )


@web.post("/servers/{guild_id}/tempvoice/add")
async def tempvoice_add(request: Request, guild_id: str):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(int(guild_id))
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    trigger = form.get("trigger_channel_id", "")
    category = form.get("category_id", "")
    name_tpl = form.get("name_template", "{user}'s Channel") or "{user}'s Channel"
    try:
        user_limit = max(0, min(99, int(form.get("user_limit") or 0)))
    except (ValueError, TypeError):
        user_limit = 0
    if trigger not in {str(c.id) for c in guild.voice_channels}:
        return RedirectResponse(f"/servers/{guild_id}?tab=tempvoice&error=Ungültiger+Kanal", status_code=302)
    if category and category not in {str(c.id) for c in guild.categories}:
        return RedirectResponse(f"/servers/{guild_id}?tab=tempvoice&error=Ungültige+Kategorie", status_code=302)
    # INSERT OR REPLACE used to quietly overwrite an existing trigger: entering a channel that
    # already had a configuration threw away its settings - a hand-written panel text included -
    # and still answered "Gespeichert". The edit route has always refused the same collision
    # with a clear message; this one now does too, and points at the entry that already exists.
    existing = await db_one(
        "SELECT id FROM temp_voice_config WHERE guild_id=? AND trigger_channel_id=?",
        (guild_id, trigger),
    )
    if existing:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=tempvoice&error=Für+diesen+Kanal+existiert+schon+ein+Trigger+"
            f"—+bearbeite+ihn+über+das+Zahnrad", status_code=302)
    panel_enabled, panel_title, panel_text, panel_labels = _tempvoice_panel_fields(form)
    await db_exec(
        "INSERT INTO temp_voice_config (guild_id, trigger_channel_id, category_id, "
        "name_template, user_limit, panel_enabled, panel_title, panel_text, panel_labels) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (guild_id, trigger, category, name_tpl, user_limit, panel_enabled, panel_title,
         panel_text, panel_labels),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=tempvoice&success=Gespeichert", status_code=302)

@web.post("/servers/{guild_id}/tempvoice/edit/{config_id}")
async def tempvoice_edit(request: Request, guild_id: str, config_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(int(guild_id))
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    trigger = form.get("trigger_channel_id", "")
    category = form.get("category_id", "")
    name_tpl = form.get("name_template", "{user}'s Channel") or "{user}'s Channel"
    try:
        user_limit = max(0, min(99, int(form.get("user_limit") or 0)))
    except (ValueError, TypeError):
        user_limit = 0
    if trigger not in {str(c.id) for c in guild.voice_channels}:
        return RedirectResponse(f"/servers/{guild_id}?tab=tempvoice&error=Ungültiger+Kanal", status_code=302)
    if category and category not in {str(c.id) for c in guild.categories}:
        return RedirectResponse(f"/servers/{guild_id}?tab=tempvoice&error=Ungültige+Kategorie", status_code=302)
    try:
        panel_enabled, panel_title, panel_text, panel_labels = _tempvoice_panel_fields(form)
        await db_exec(
            "UPDATE temp_voice_config SET trigger_channel_id=?, category_id=?, name_template=?, "
            "user_limit=?, panel_enabled=?, panel_title=?, panel_text=?, panel_labels=? "
            "WHERE id=? AND guild_id=?",
            (trigger, category, name_tpl, user_limit, panel_enabled, panel_title, panel_text,
             panel_labels, config_id, guild_id),
        )
    except Exception:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=tempvoice&error=Für+diesen+Kanal+existiert+schon+ein+Trigger", status_code=302
        )
    return RedirectResponse(f"/servers/{guild_id}?tab=tempvoice&success=Gespeichert", status_code=303)

@web.post("/servers/{guild_id}/tempvoice/delete/{config_id}")
async def tempvoice_delete(request: Request, guild_id: str, config_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id): return RedirectResponse("/servers", status_code=302)
    await db_exec("DELETE FROM temp_voice_config WHERE id=? AND guild_id=?", (config_id, guild_id))
    return RedirectResponse(f"/servers/{guild_id}?tab=tempvoice&success=Gelöscht", status_code=302)


# ── Notifications ─────────────────────────────────────────────────────────────

@web.get("/servers/{guild_id}/notifications", response_class=HTMLResponse)
async def notifications_page(request: Request, guild_id: str, success: str = "", error: str = ""):
    if r := auth_redirect(request): return r
    token_set = await _token_configured()
    guild = bot.get_guild(int(guild_id))
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    user_allowed_tabs = await _viewer_allowed_tabs(request, guild_id)
    if user_allowed_tabs is not None and "notifications" not in user_allowed_tabs:
        return _redirect_no_access(guild_id, user_allowed_tabs)
    channels = [{"id": str(c.id), "name": c.name} for c in guild.text_channels]
    subs = await db_rows("SELECT * FROM notifications WHERE guild_id=? ORDER BY platform, target_name", (guild_id,))
    uid = request.session.get("user_id")
    srv_role = request.session.get("role")
    if srv_role == "admin":
        twitch_apis = await db_rows("SELECT * FROM twitch_apis ORDER BY created_at")
    else:
        twitch_apis = await db_rows(
            """SELECT DISTINCT ta.* FROM twitch_apis ta
               LEFT JOIN twitch_api_access taa ON taa.api_id = ta.id
               WHERE ta.owner_id=? OR taa.user_id=?
               ORDER BY ta.created_at""",
            (uid, uid),
        )
    current_api_cfg = await db_one(
        "SELECT value FROM guild_configs WHERE guild_id=? AND key='twitch_api_id'", (guild_id,)
    )
    # Mirror twitch_loop()'s own auto-select rule exactly (cogs/notifications.py): it only
    # auto-picks an API when exactly one is registered GLOBALLY - with 2+ and nothing
    # explicitly saved for this guild, the loop skips the guild entirely. Must use the global
    # count here, not len(twitch_apis) - that list is role-scoped (a moderator may only see
    # one of several globally-registered APIs), so it alone can't tell whether the cog would
    # actually auto-select. Getting this wrong would show an API as "selected" in the dropdown
    # that was never actually saved, while notifications silently never fire.
    global_api_count = (await db_one("SELECT COUNT(*) AS c FROM twitch_apis"))["c"]
    if current_api_cfg:
        current_api_id = int(current_api_cfg["value"])
    elif global_api_count == 1 and twitch_apis:
        current_api_id = twitch_apis[0]["id"]
    else:
        current_api_id = 0
    api_unresolved = global_api_count > 1 and not current_api_cfg
    return templates.TemplateResponse("notifications.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": token_set,
        "active": f"server_{guild_id}",
        "guild_id": guild_id, "guild_name": guild.name,
        "channels": channels, "subs": subs,
        # Fuer die Ping-Auswahl - @everyone bleibt draussen, siehe _ping_roles().
        "roles": [{"id": str(r.id), "name": r.name} for r in guild.roles if not r.is_default()],
        "twitch_apis": twitch_apis,
        "current_api_id": current_api_id,
        "api_unresolved": api_unresolved,
        "twitch_configured": bool(twitch_apis),
        "success": success, "error": error,
        "enabled_features": await _get_enabled_features(guild_id),
        "user_allowed_tabs": user_allowed_tabs,
        "plugin_nav": await _plugin_nav(guild_id),
    })


@web.post("/servers/{guild_id}/notifications/api")
async def notifications_set_api(request: Request, guild_id: str, twitch_api_id: str = Form("")):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    if twitch_api_id.strip():
        role = request.session.get("role")
        uid = request.session.get("user_id")
        if role == "admin":
            allowed = await db_one("SELECT 1 FROM twitch_apis WHERE id=?", (twitch_api_id.strip(),))
        else:
            allowed = await db_one(
                """SELECT 1 FROM twitch_apis ta
                   LEFT JOIN twitch_api_access taa ON taa.api_id = ta.id
                   WHERE ta.id=? AND (ta.owner_id=? OR taa.user_id=?)""",
                (twitch_api_id.strip(), uid, uid),
            )
        if not allowed:
            return RedirectResponse(f"/servers/{guild_id}/notifications?error=Ungültige+API", status_code=302)
        await set_guild_config(int(guild_id), "twitch_api_id", twitch_api_id.strip())
    return RedirectResponse(f"/servers/{guild_id}/notifications?success=API+gespeichert", status_code=302)


@web.post("/servers/{guild_id}/notifications/add")
async def notifications_add(
    request: Request, guild_id: str,
    platform: str = Form(...),
    target: str = Form(...),
    target_name: str = Form(""),
    discord_channel_id: str = Form(...),
    custom_message: str = Form(""),
    next_url: str = Form(""),
    ping_role_id: str = Form(""),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    target = target.strip()
    if not target or not discord_channel_id:
        return RedirectResponse(f"/servers/{guild_id}/notifications?error=Pflichtfelder+fehlen", status_code=302)
    guild = bot.get_guild(int(guild_id))
    if not guild or discord_channel_id not in {str(c.id) for c in guild.text_channels}:
        return RedirectResponse(f"/servers/{guild_id}/notifications?error=Ungültiger+Kanal", status_code=302)
    # Normalize YouTube channel URL to ID
    if platform == "youtube" and "youtube.com" in target:
        parts = target.rstrip("/").split("/")
        target = parts[-1]
    # Normalize a pasted Twitch channel URL (e.g. https://www.twitch.tv/ninja) to the login name
    if platform == "twitch" and "twitch.tv" in target:
        target = target.split("?")[0].rstrip("/").split("/")[-1]
    existing = await db_rows(
        "SELECT id FROM notifications WHERE guild_id=? AND platform=? AND target=?",
        (guild_id, platform, target.lower() if platform == "twitch" else target),
    )
    if existing:
        dest = next_url or f"/servers/{guild_id}/notifications"
        return RedirectResponse(f"{dest}?error=Bereits+eingetragen", status_code=302)
    await db_exec(
        "INSERT INTO notifications (guild_id,platform,discord_channel_id,target,target_name,"
        "custom_message,ping_role_id,ping_enabled) VALUES (?,?,?,?,?,?,?,?)",
        (guild_id, platform, discord_channel_id, target.lower() if platform == "twitch" else target,
         target_name.strip(), custom_message.strip(),
         ping_role_id.strip() if ping_role_id.strip() in _ping_roles(guild) else "",
         1),
    )
    dest = next_url or f"/servers/{guild_id}/notifications"
    return RedirectResponse(f"{dest}&success=1" if "?" in dest else f"{dest}?success=1", status_code=302)


@web.post("/servers/{guild_id}/notifications/edit/{nid}")
async def notifications_edit(
    request: Request, guild_id: str, nid: int,
    target: str = Form(...),
    target_name: str = Form(""),
    discord_channel_id: str = Form(...),
    custom_message: str = Form(""),
    next_url: str = Form(""),
    ping_role_id: str = Form(""),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    existing_sub = await db_one("SELECT platform, target FROM notifications WHERE id=? AND guild_id=?", (nid, guild_id))
    if not existing_sub:
        return RedirectResponse(f"/servers/{guild_id}/notifications?error=Nicht+gefunden", status_code=302)
    platform = existing_sub["platform"]
    target = target.strip()
    if not target or not discord_channel_id:
        return RedirectResponse(f"/servers/{guild_id}/notifications?error=Pflichtfelder+fehlen", status_code=302)
    guild = bot.get_guild(int(guild_id))
    if not guild or discord_channel_id not in {str(c.id) for c in guild.text_channels}:
        return RedirectResponse(f"/servers/{guild_id}/notifications?error=Ungültiger+Kanal", status_code=302)
    # Normalize YouTube channel URL to ID
    if platform == "youtube" and "youtube.com" in target:
        target = target.rstrip("/").split("/")[-1]
    # Normalize a pasted Twitch channel URL (e.g. https://www.twitch.tv/ninja) to the login name
    if platform == "twitch" and "twitch.tv" in target:
        target = target.split("?")[0].rstrip("/").split("/")[-1]
    target_norm = target.lower() if platform == "twitch" else target
    dup = await db_rows(
        "SELECT id FROM notifications WHERE guild_id=? AND platform=? AND target=? AND id!=?",
        (guild_id, platform, target_norm, nid),
    )
    if dup:
        dest = next_url or f"/servers/{guild_id}/notifications"
        return RedirectResponse(f"{dest}?error=Bereits+eingetragen", status_code=302)
    if target_norm != existing_sub["target"]:
        # Target changed - reset live-tracking state, otherwise stale state from the
        # previous streamer could suppress the first real notification for the new one.
        await db_exec(
            "UPDATE notifications SET discord_channel_id=?, target=?, target_name=?, custom_message=?, "
            "ping_role_id=?, ping_enabled=?, live=0, last_id='' WHERE id=? AND guild_id=?",
            (discord_channel_id, target_norm, target_name.strip(), custom_message.strip(),
             ping_role_id.strip() if ping_role_id.strip() in _ping_roles(guild) else "",
             1, nid, guild_id),
        )
    else:
        await db_exec(
            "UPDATE notifications SET discord_channel_id=?, target=?, target_name=?, custom_message=?, "
            "ping_role_id=?, ping_enabled=? WHERE id=? AND guild_id=?",
            (discord_channel_id, target_norm, target_name.strip(), custom_message.strip(),
             ping_role_id.strip() if ping_role_id.strip() in _ping_roles(guild) else "",
             1, nid, guild_id),
        )
    dest = next_url or f"/servers/{guild_id}/notifications"
    return RedirectResponse(f"{dest}&success=1" if "?" in dest else f"{dest}?success=1", status_code=302)


@web.post("/servers/{guild_id}/notifications/delete/{nid}")
async def notifications_delete(request: Request, guild_id: str, nid: int, next_url: str = Form("")):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    await db_exec("DELETE FROM notifications WHERE id=? AND guild_id=?", (nid, guild_id))
    dest = next_url or f"/servers/{guild_id}/notifications"
    return RedirectResponse(f"{dest}&success=1" if "?" in dest else f"{dest}?success=1", status_code=302)


@web.get("/settings/notifications", response_class=HTMLResponse)
async def notif_settings_page(request: Request, saved: bool = False, error: str = "", success: str = ""):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    token_set = await _token_configured()
    # admin_redirect above guarantees role=='admin' for anyone reaching this point - the
    # owner/access-scoped query this used to fall back to for non-admins is unreachable dead
    # code since notif_settings_page became admin-only (same cleanup as tokens_page above).
    twitch_apis = await db_rows("SELECT * FROM twitch_apis ORDER BY owner_id, created_at")
    all_users_map = {u["id"]: u["username"] for u in await db_rows("SELECT id, username FROM users")}
    # attach owner name and list of users with granted access
    access_rows = await db_rows("SELECT api_id, user_id FROM twitch_api_access")
    access_map: dict[int, list] = {}
    for ar in access_rows:
        access_map.setdefault(ar["api_id"], []).append(ar["user_id"])
    for a in twitch_apis:
        a["owner_name"] = all_users_map.get(a["owner_id"], "—")
        a["is_own"] = True
        granted_ids = access_map.get(a["id"], [])
        a["granted_users"] = [{"id": gid, "username": all_users_map.get(gid, str(gid))} for gid in granted_ids]
    # users available to grant (all except self and already granted)
    all_users = await db_rows("SELECT id, username FROM users ORDER BY username")
    return templates.TemplateResponse("notif_settings.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": token_set,
        "active": "notif_settings",
        "twitch_apis": twitch_apis,
        "all_users": all_users,
        "saved": saved, "error": error, "success": success,
    })


@web.post("/settings/notifications/{api_id}/access/add")
async def notif_api_access_add(request: Request, api_id: int, grant_user_id: int = Form(...)):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    api = await db_one("SELECT * FROM twitch_apis WHERE id=?", (api_id,))
    if not api:
        return RedirectResponse("/settings/notifications?error=Keine+Berechtigung", status_code=302)
    await db_exec(
        "INSERT OR IGNORE INTO twitch_api_access (api_id, user_id) VALUES (?,?)",
        (api_id, grant_user_id),
    )
    return RedirectResponse("/settings/notifications?success=Zugriff+gewaehrt", status_code=302)


@web.post("/settings/notifications/{api_id}/access/remove/{target_uid}")
async def notif_api_access_remove(request: Request, api_id: int, target_uid: int):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    api = await db_one("SELECT * FROM twitch_apis WHERE id=?", (api_id,))
    if not api:
        return RedirectResponse("/settings/notifications?error=Keine+Berechtigung", status_code=302)
    await db_exec(
        "DELETE FROM twitch_api_access WHERE api_id=? AND user_id=?",
        (api_id, target_uid),
    )
    return RedirectResponse("/settings/notifications?success=Zugriff+entzogen", status_code=302)


@web.post("/settings/notifications/add")
async def notif_api_add(
    request: Request,
    label: str = Form("Standard"),
    twitch_client_id: str = Form(""),
    twitch_client_secret: str = Form(""),
):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    cid = twitch_client_id.strip()
    sec = twitch_client_secret.strip()
    if not cid or not sec:
        return RedirectResponse("/settings/notifications?error=Client-ID+und+Secret+erforderlich", status_code=302)
    uid = request.session.get("user_id")
    try:
        await db_exec(
            "INSERT INTO twitch_apis (owner_id, label, client_id, client_secret) VALUES (?,?,?,?)",
            (uid, label.strip() or "Meine API", cid, sec),
        )
    except Exception as e:
        return RedirectResponse(f"/settings/notifications?error={urllib.parse.quote(str(e)[:120])}", status_code=302)
    return RedirectResponse("/settings/notifications?success=API+hinzugefuegt", status_code=302)


@web.post("/settings/notifications/edit/{api_id}")
async def notif_api_edit(
    request: Request, api_id: int,
    label: str = Form(""),
    twitch_client_id: str = Form(""),
    twitch_client_secret: str = Form(""),
):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    api = await db_one("SELECT * FROM twitch_apis WHERE id=?", (api_id,))
    if not api:
        return RedirectResponse("/settings/notifications?error=Keine+Berechtigung", status_code=302)
    if label.strip():
        await db_exec("UPDATE twitch_apis SET label=? WHERE id=?", (label.strip(), api_id))
    creds_changed = bool(twitch_client_id.strip() or twitch_client_secret.strip())
    if twitch_client_id.strip():
        await db_exec("UPDATE twitch_apis SET client_id=? WHERE id=?", (twitch_client_id.strip(), api_id))
    if twitch_client_secret.strip():
        await db_exec("UPDATE twitch_apis SET client_secret=? WHERE id=?", (twitch_client_secret.strip(), api_id))
    if creds_changed:
        # A cached OAuth token from the old credentials could otherwise keep being used for
        # up to an hour (see Notifications.reset_token_cache) even though they were just
        # changed here, e.g. specifically to replace a compromised/regenerated secret.
        for b in bot._bots.values():
            cog = b.cogs.get("Notifications")
            if cog:
                cog.reset_token_cache(api_id)
    return RedirectResponse("/settings/notifications?success=API+aktualisiert", status_code=302)


@web.post("/settings/notifications/delete/{api_id}")
async def notif_api_delete(request: Request, api_id: int):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    api = await db_one("SELECT * FROM twitch_apis WHERE id=?", (api_id,))
    if not api:
        return RedirectResponse("/settings/notifications?error=Keine+Berechtigung", status_code=302)
    await db_exec("DELETE FROM twitch_apis WHERE id=?", (api_id,))
    await db_exec("DELETE FROM twitch_api_access WHERE api_id=?", (api_id,))
    # Guilds that had this API selected would otherwise be left pointing at a
    # dead twitch_api_id — streaming silently stops working with no visible error.
    await db_exec("DELETE FROM guild_configs WHERE key='twitch_api_id' AND value=?", (str(api_id),))
    return RedirectResponse("/settings/notifications?success=API+gelöscht", status_code=302)


# ── SMTP Settings ─────────────────────────────────────────────────────────────

@web.get("/settings/smtp", response_class=HTMLResponse)
async def smtp_settings_page(request: Request, saved: bool = False, error: str = "", test_ok: bool = False):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    token_set = await _token_configured()
    return templates.TemplateResponse("smtp_settings.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": token_set, "active": "smtp",
        "smtp_host":  await get_config("smtp_host") or "",
        "smtp_port":  await get_config("smtp_port") or "587",
        "smtp_user":  await get_config("smtp_user") or "",
        "smtp_from":  await get_config("smtp_from") or "",
        "base_url":   await get_config("base_url") or "",
        "saved": saved, "error": error, "test_ok": test_ok,
    })


@web.post("/settings/smtp")
async def smtp_settings_save(
    request: Request,
    smtp_host: str = Form(""), smtp_port: str = Form("587"),
    smtp_user: str = Form(""), smtp_pass: str = Form(""),
    smtp_from: str = Form(""), base_url: str = Form(""),
):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    if smtp_port.strip():
        try:
            if not (1 <= int(smtp_port.strip()) <= 65535):
                raise ValueError
        except ValueError:
            # _send_reset_email() does int(get_config("smtp_port") or 587) completely
            # unguarded - a non-numeric value saved here would raise there instead, and
            # forgot_pw_submit only shows that exception's message when the submitted email
            # actually belongs to a registered user (the no-such-user path always shows the
            # generic "an email was sent if this address is registered" success message to
            # prevent enumeration) - a broken port value would silently defeat that
            # protection by making a real account distinguishable via the resulting error.
            return RedirectResponse("/settings/smtp?error=Ungültiger+SMTP-Port", status_code=302)
    for key, val in [
        ("smtp_host", smtp_host), ("smtp_port", smtp_port),
        ("smtp_user", smtp_user), ("smtp_from", smtp_from),
        ("base_url", base_url),
    ]:
        await set_config(key, val.strip())
    if smtp_pass.strip():
        await set_config("smtp_pass", smtp_pass.strip())
    # Redirects back to the SMTP page itself (not the general /settings page, which shows
    # unrelated App-Name/Zeitzone cards) - confirmed live as confusing: after saving SMTP,
    # landing on a page about the app name looked like a wrong/unrelated destination.
    return RedirectResponse("/settings/smtp?saved=true", status_code=302)


@web.post("/settings/smtp/test")
async def smtp_test(request: Request, test_email: str = Form(...)):
    """Schickt eine Testnachricht - und zwar eine, die auch als solche zu erkennen ist.

    Verschickt wurde hier frueher die echte Passwort-zuruecksetzen-Mail mit einem
    absichtlich ungueltigen Token. Wer sie bekam, las "Klicke diesen Link um dein Passwort
    zurueckzusetzen" und musste annehmen, jemand versuche gerade genau das - der Test sah
    aus wie ein Vorfall. Jetzt steht in der Nachricht, was sie ist.

    In der Sprache dessen, der auf den Knopf drueckt: die Mail geht an die Person, die
    gerade im Dashboard steht, und deren Sprache ist bekannt.
    """
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    tr = get_tr(request.session.get("lang", "de"))
    try:
        await _send_mail(test_email.strip(),
                         f"{_app_name}: {tr['smtp_test_subject']}",
                         tr["smtp_test_body"])
        return RedirectResponse("/settings/smtp?test_ok=true", status_code=302)
    except Exception as e:
        return RedirectResponse(f"/settings/smtp?error={urllib.parse.quote(str(e))}",
                                status_code=302)


# ── Token Management ──────────────────────────────────────────────────────────

# ══════════════════════════════════════════════════════════════════════════════════════
#  Plugins - Pakete aus Einstellungen
#
#  Gewuenscht am 18.11.2026. Die eigentliche Arbeit (Format, Pruefung, Anwenden,
#  Entfernen) steht in plugins.py; hier liegt nur die Oberflaeche davor.
#
#  Alle Routen sind Admin-Sache, nicht Moderator: ein Plugin legt auf einen Schlag
#  Befehle, Panels und Rollenregeln an - dieselbe Hausnummer wie ein eingespieltes
#  Backup, und das kann hier auch nur ein Admin.
# ══════════════════════════════════════════════════════════════════════════════════════

def _plugin_fehler(ziel: str, text: str) -> RedirectResponse:
    trenn = "&" if "?" in ziel else "?"
    return RedirectResponse(f"{ziel}{trenn}error={urllib.parse.quote_plus(text[:220])}",
                            status_code=302)


def _plugin_ok(ziel: str, text: str) -> RedirectResponse:
    trenn = "&" if "?" in ziel else "?"
    return RedirectResponse(f"{ziel}{trenn}success={urllib.parse.quote_plus(text[:220])}",
                            status_code=302)


async def _plugin_nav(guild_id) -> list:
    """Die auf DIESEM Server angelegten Plugins, wie sie in der Seitenleiste stehen.

    Gewuenscht am 18.11.2026: kein generischer "🧩 Plugins"-Eintrag mehr, sondern jedes
    angelegte Plugin mit seinem Icon und Namen - "wenn man bei plugins was rein laedt dann
    sollte direkt der name mit icon stehen". Hinzugefuegt wird nur noch zentral unter
    Einstellungen, also braucht die Leiste keinen Verwaltungseintrag.

    Bewusst schlank gehalten (ein JOIN, nur das Noetige): dieselbe Abfrage laeuft auf jeder
    Seite, die zu einem Server gehoert, nicht nur auf der Konfigurationsseite.
    """
    aus = []
    for z in await db_rows(
            "SELECT p.id, p.name, p.inhalt FROM plugin_guilds g "
            "JOIN plugins p ON p.id=g.plugin_id WHERE g.guild_id=? "
            "ORDER BY p.name COLLATE NOCASE", (str(guild_id),)):
        try:
            icon = (_djson.loads(z["inhalt"]) or {}).get("icon") or plugin_mod.STANDARD_ICON
        except Exception:
            icon = plugin_mod.STANDARD_ICON
        aus.append({"id": z["id"], "name": z["name"], "icon": icon})
    return aus


async def _plugin_features(guild_id) -> list:
    """Die Plugins, die bei den „Angezeigten Funktionen" je Server an/aus gehen.

    Gewuenscht am 19.11.2026: ein eingespieltes Plugin wird je Server nur noch angehakt oder
    abgehakt, wie jede andere Funktion. Nur Plugins OHNE serverspezifische Felder stehen hier
    - eins, das eine Rolle oder einen Kanal braucht, kann man nicht mit einem Haken ueberall
    gleich anlegen und bleibt beim Anlegen je Server.
    """
    gid = str(guild_id)
    aktiv = {str(z["plugin_id"]) for z in await db_rows(
        "SELECT plugin_id FROM plugin_guilds WHERE guild_id=?", (gid,))}
    aus = []
    for z in await db_rows(
            "SELECT id, name, inhalt FROM plugins ORDER BY name COLLATE NOCASE"):
        try:
            paket = _djson.loads(z["inhalt"]) or {}
        except Exception:
            continue
        if plugin_mod.braucht_server_wahl(paket):
            continue
        aus.append({"id": z["id"], "name": z["name"],
                    "icon": paket.get("icon") or plugin_mod.STANDARD_ICON,
                    "aktiv": str(z["id"]) in aktiv})
    return aus


async def _plugins_fuer_server(guild_id, lang: str = "de") -> list:
    """Alle Plugins dieser Installation, je Server um den Stand davor ergaenzt.

    Eine Liste statt zweier (installiert / hinzugefuegt): die Seite zeigt beides in
    derselben Reihe, und was hinzugefuegt ist, erkennt man am Schalter, nicht an der
    Position.
    """
    gid = str(guild_id)
    aus = []
    for zeile in await db_rows(
            "SELECT id, kennung, name, version, autor, beschreibung, inhalt FROM plugins "
            "ORDER BY name COLLATE NOCASE"):
        try:
            paket = _djson.loads(zeile["inhalt"])
        except Exception:
            # Eine Zeile, die sich nicht mehr lesen laesst, darf nicht die ganze Seite
            # mitnehmen - sie wird uebersprungen und faellt beim Export auf.
            continue
        dabei = await db_one(
            "SELECT id, einstellungen, version, angelegt, daten_an, daten_key "
            "FROM plugin_guilds WHERE plugin_id=? AND guild_id=?", (zeile["id"], gid))
        werte = {}
        if dabei:
            try:
                werte = _djson.loads(dabei["einstellungen"]) or {}
            except Exception:
                werte = {}
        # Was dort tatsaechlich steht, mit Namen - erst nachgeschlagen, wenn das Plugin auf
        # diesem Server auch angelegt ist.
        angelegt = (await plugin_mod.angelegte_eintraege(dabei["id"], lang)) if dabei else {}
        aus.append({
            "id": zeile["id"], "kennung": zeile["kennung"], "name": zeile["name"],
            "version": zeile["version"], "autor": zeile["autor"],
            "beschreibung": zeile["beschreibung"],
            # Die drei freiwilligen Hinweis-Texte aus dem Plugin selbst (info/warnung/debug) -
            # der Reiter zeigt je ein Icon nur, wenn der Text da ist.
            "info": paket.get("info", ""),
            "warnung": paket.get("warnung", ""),
            "debug": paket.get("debug", ""),
            "angelegt": angelegt,
            "einstellungen": paket.get("einstellungen", []),
            # Was das Plugin lesen moechte, und was dieser Server davon freigegeben hat.
            "daten": [
                {**a,
                 "titel": plugin_mod.DATENQUELLEN[a["quelle"]]["titel"][0 if lang != "en" else 1],
                 "an": a["quelle"] in {q for q in ((dabei or {}).get("daten_an") or "").split(",") if q}}
                for a in paket.get("daten", []) if a["quelle"] in plugin_mod.DATENQUELLEN
            ],
            "daten_key": (dabei or {}).get("daten_key", ""),
            "teile": plugin_mod.zusammenfassung(paket, lang),
            "aktiv": bool(dabei),
            "werte": werte,
            "stand": (dabei or {}).get("version", ""),
            # Das Plugin wurde seit dem Hinzufuegen neu hochgeladen: auf diesem Server
            # stehen noch die Zeilen der alten Fassung.
            "veraltet": bool(dabei and (dabei.get("version") or "") != zeile["version"]),
        })
    return aus


@web.get("/settings/plugins", response_class=HTMLResponse)
async def plugins_page(request: Request, success: str = "", error: str = ""):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    lang = request.session.get("lang", "de")
    liste = await plugin_mod.plugin_liste()
    # Welche Server der Bot ueberhaupt bedient - fuer die "auf Server anlegen"-Auswahl. Nur
    # die mit Zugriff; ein Moderator sieht hier dieselben Server wie ueberall.
    server = await _guild_list(request)
    namen = {str(g["id"]): g["name"] for g in server}
    for p in liste:
        paket = await plugin_mod.plugin_paket(p["id"]) or {}
        p["icon"] = paket.get("icon") or plugin_mod.STANDARD_ICON
        p["teile"] = plugin_mod.zusammenfassung(paket, lang)
        p["einstellungen"] = paket.get("einstellungen", [])
        # Braucht das Plugin pro Server eine Rolle/Kanal-Auswahl, oder lässt es sich in
        # einem Zug auf allen anlegen? Entscheidet, welche Oberfläche die Seite zeigt.
        p["braucht_wahl"] = plugin_mod.braucht_server_wahl(paket)
        # Die zentral gesetzten Werte, damit das Formular sie vorausgefüllt zeigt.
        try:
            p["werte"] = _djson.loads(p.get("werte") or "{}") or {}
        except Exception:
            p["werte"] = {}
        # Auf wie vielen Servern das Plugin aktiv ist - für die Anzeige „läuft auf N".
        p["aktiv_zahl"] = (await db_one(
            "SELECT COUNT(*) AS n FROM plugin_guilds WHERE plugin_id=?", (p["id"],)))["n"]
        # Auf welchen Servern dieses Plugin schon laeuft - mit Namen, damit die Seite es
        # zeigen kann, ohne dass jemand Server-Kennungen lesen muss.
        p["laeuft_auf"] = [
            {"id": str(z["guild_id"]), "name": namen.get(str(z["guild_id"]), str(z["guild_id"]))}
            for z in await db_rows(
                "SELECT guild_id FROM plugin_guilds WHERE plugin_id=?", (p["id"],))
            if str(z["guild_id"]) in namen]
    return templates.TemplateResponse("plugins.html", {
        **session(request), "request": request,
        "guilds": server, "server_wahl": server, "token_set": await _token_configured(),
        "active": "plugins", "plugins": liste,
        "arten": sorted(plugin_mod.ARTEN),
        "format": plugin_mod.FORMAT,
        "success": success, "error": error,
    })


async def _plugin_speichern(paket: dict, quelle: str = "") -> str:
    """Ein geprueftes Paket ablegen - neu oder als neue Fassung - und sagen, was geschah.

    Dieselbe Kennung nochmal ist eine neue Fassung, kein zweites Plugin. Die Server, die es
    benutzen, werden NICHT von selbst umgestellt: das wuerde ihre Zeilen hinter ihrem
    Ruecken ersetzen. Sie sehen auf ihrer Seite, dass etwas Neueres bereitliegt.
    """
    jetzt = datetime.datetime.utcnow().isoformat()
    # Kommt das Paket von einer Adresse, aber nennt selbst keine, gilt die Adresse, von der
    # es geholt wurde. Sonst waere ein ueber einen Link eingespieltes Plugin beim naechsten
    # Mal wieder nur von Hand zu aktualisieren.
    paket["quelle"] = paket.get("quelle") or quelle
    text = _djson.dumps(paket, ensure_ascii=False)
    vorhanden = await db_one("SELECT id, version FROM plugins WHERE kennung=?",
                             (paket["kennung"],))
    if vorhanden:
        await db_exec(
            "UPDATE plugins SET name=?, version=?, autor=?, beschreibung=?, quelle=?, "
            "homepage=?, inhalt=?, geaendert=?, neue_version='' WHERE id=?",
            (paket["name"], paket["version"], paket["autor"], paket["beschreibung"],
             paket["quelle"], paket.get("homepage", ""), text, jetzt, vorhanden["id"]))
        benutzt = (await db_one("SELECT COUNT(*) AS n FROM plugin_guilds WHERE plugin_id=?",
                                (vorhanden["id"],)))["n"]
        hinweis = (f" {benutzt} Server benutzen es — dort steht noch die alte Fassung, "
                   f"bis jemand dort auf „Auf die neue Fassung bringen“ drückt.") if benutzt else ""
        return (f"„{paket['name']}“ auf {paket['version']} gebracht "
                f"(vorher {vorhanden['version'] or '?'}).{hinweis}")

    await db_exec(
        "INSERT INTO plugins (kennung, name, version, autor, beschreibung, quelle, "
        "homepage, inhalt, angelegt, geaendert) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (paket["kennung"], paket["name"], paket["version"], paket["autor"],
         paket["beschreibung"], paket["quelle"], paket.get("homepage", ""),
         text, jetzt, jetzt))
    return (f"„{paket['name']}“ hinzugefügt. Auf einem Server anlegen: Server öffnen, "
            f"Reiter „Plugins“.")


@web.post("/settings/plugins/import")
async def plugins_import(request: Request, plugin_file: UploadFile = File(None),
                         quelle: str = Form("")):
    """Einspielen - als hochgeladene Datei oder ueber einen Link.

    Beides in einer Route, weil es danach derselbe Weg ist: lesen, pruefen, ablegen. Der
    Unterschied liegt nur in den ersten zwei Zeilen.
    """
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    url = (quelle or "").strip()
    # Ein leer gelassenes Dateifeld schickt der Browser trotzdem mit, nur ohne Namen.
    hat_datei = bool(plugin_file and (plugin_file.filename or "").strip())
    if not hat_datei and not url:
        return _plugin_fehler("/settings/plugins",
                              "Weder eine Datei noch eine Adresse angegeben.")
    try:
        if hat_datei:
            paket = plugin_mod.lese_paket(await plugin_file.read())
            url = ""
        else:
            url = plugin_mod.pruefe_quelle(url)
            paket = await plugin_mod.hole_paket(url)
    except plugin_mod.PluginFehler as e:
        return _plugin_fehler("/settings/plugins", str(e))
    except Exception as e:
        print(f"[plugins] einspielen fehlgeschlagen: {e}")
        return _plugin_fehler("/settings/plugins",
                              "Das Plugin liess sich nicht lesen." if hat_datei
                              else "Die Adresse war nicht erreichbar.")
    return _plugin_ok("/settings/plugins", await _plugin_speichern(paket, url))


async def _plugin_nachsehen(zeile: dict) -> str:
    """Bei der Bezugsadresse eines Plugins nachfragen und das Ergebnis festhalten."""
    jetzt = datetime.datetime.utcnow().isoformat()
    paket = await plugin_mod.hole_paket(zeile["quelle"])
    if paket["kennung"] != zeile["kennung"]:
        # Unter der Adresse liegt inzwischen ein ANDERES Plugin. Das ist kein Update - weder
        # von selbst noch auf Knopfdruck -, denn es wuerde auf jedem Server, der das alte
        # benutzt, fremden Inhalt anlegen.
        await db_exec("UPDATE plugins SET geprueft=?, neue_version='' WHERE id=?",
                      (jetzt, zeile["id"]))
        raise plugin_mod.PluginFehler(
            f"Unter der Adresse liegt „{paket['kennung']}“, hier steht aber "
            f"„{zeile['kennung']}“. Das wird nicht eingespielt.")
    neuer = plugin_mod.version_neuer(paket["version"], zeile["version"])
    await db_exec("UPDATE plugins SET geprueft=?, neue_version=? WHERE id=?",
                  (jetzt, paket["version"] if neuer else "", zeile["id"]))
    if neuer:
        return f"„{zeile['name']}“: {paket['version']} liegt bereit (hier: {zeile['version']})."
    return f"„{zeile['name']}“ ist aktuell ({zeile['version']})."


@web.post("/settings/plugins/pruefen")
async def plugins_pruefen_alle(request: Request):
    """Bei allen Plugins nachsehen, die eine Adresse nennen."""
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    zeilen = await db_rows(
        "SELECT id, kennung, name, version, quelle FROM plugins WHERE quelle<>''")
    if not zeilen:
        return _plugin_fehler("/settings/plugins",
                              "Kein Plugin nennt eine Adresse, bei der man nachsehen könnte.")
    neu, fehler = [], []
    for z in zeilen:
        try:
            await _plugin_nachsehen(z)
        except plugin_mod.PluginFehler as e:
            fehler.append(f"{z['name']}: {e}")
            continue
        except Exception:
            fehler.append(f"{z['name']}: nicht erreichbar")
            continue
    # Nach dem Durchgang einmal frisch lesen, statt beim Zaehlen mitzuschreiben.
    for z in await db_rows("SELECT name, neue_version FROM plugins WHERE neue_version<>''"):
        neu.append(f"{z['name']} → {z['neue_version']}")
    teile = []
    teile.append(f"{len(zeilen)} geprüft")
    teile.append(("neu: " + ", ".join(neu)) if neu else "alles aktuell")
    if fehler:
        teile.append("nicht geklappt: " + "; ".join(fehler[:3]))
    return _plugin_ok("/settings/plugins", " — ".join(teile))


@web.post("/settings/plugins/{plugin_id}/pruefen")
async def plugins_pruefen(request: Request, plugin_id: int):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    zeile = await db_one(
        "SELECT id, kennung, name, version, quelle FROM plugins WHERE id=?", (plugin_id,))
    if not zeile or not zeile["quelle"]:
        return _plugin_fehler("/settings/plugins",
                              "Dieses Plugin nennt keine Adresse zum Nachsehen.")
    try:
        return _plugin_ok("/settings/plugins", await _plugin_nachsehen(zeile))
    except plugin_mod.PluginFehler as e:
        return _plugin_fehler("/settings/plugins", str(e))
    except Exception as e:
        print(f"[plugins] pruefen fehlgeschlagen: {e}")
        return _plugin_fehler("/settings/plugins", "Die Adresse war nicht erreichbar.")


@web.post("/settings/plugins/{plugin_id}/aktualisieren")
async def plugins_aktualisieren(request: Request, plugin_id: int):
    """Die neueste Fassung von der Bezugsadresse holen und ablegen.

    Holt in jedem Fall neu, statt sich auf das Ergebnis des letzten Nachsehens zu verlassen:
    zwischen "nachgesehen" und "gedrueckt" koennen Tage liegen.
    """
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    zeile = await db_one(
        "SELECT id, kennung, name, version, quelle FROM plugins WHERE id=?", (plugin_id,))
    if not zeile or not zeile["quelle"]:
        return _plugin_fehler("/settings/plugins",
                              "Dieses Plugin nennt keine Adresse zum Nachladen.")
    try:
        paket = await plugin_mod.hole_paket(zeile["quelle"])
        if paket["kennung"] != zeile["kennung"]:
            raise plugin_mod.PluginFehler(
                f"Unter der Adresse liegt „{paket['kennung']}“, hier steht aber "
                f"„{zeile['kennung']}“. Das wird nicht eingespielt.")
    except plugin_mod.PluginFehler as e:
        return _plugin_fehler("/settings/plugins", str(e))
    except Exception as e:
        print(f"[plugins] aktualisieren fehlgeschlagen: {e}")
        return _plugin_fehler("/settings/plugins", "Die Adresse war nicht erreichbar.")
    if not plugin_mod.version_neuer(paket["version"], zeile["version"]) \
            and paket["version"] == zeile["version"]:
        return _plugin_ok("/settings/plugins",
                          f"„{zeile['name']}“ war schon auf {zeile['version']}.")
    return _plugin_ok("/settings/plugins",
                      await _plugin_speichern(paket, zeile["quelle"]))


@web.get("/settings/plugins/{plugin_id}/export")
async def plugins_export(request: Request, plugin_id: int):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    paket = await plugin_mod.plugin_paket(plugin_id)
    if not paket:
        return _plugin_fehler("/settings/plugins", "Dieses Plugin gibt es nicht mehr.")
    name = re.sub(r"[^\w\-]+", "_", paket.get("kennung", "plugin")).strip("_") or "plugin"
    fassung = re.sub(r"[^\w\.\-]+", "", paket.get("version", "")) or "1"
    return _json_dl(plugin_mod.paket_als_datei(paket), f"plugin_{name}_{fassung}.json")


@web.post("/settings/plugins/{plugin_id}/delete")
async def plugins_delete(request: Request, plugin_id: int):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    zeile = await db_one("SELECT name FROM plugins WHERE id=?", (plugin_id,))
    if not zeile:
        return _plugin_fehler("/settings/plugins", "Dieses Plugin gibt es nicht mehr.")
    # Erst von jedem Server herunternehmen, dann loeschen. Andersherum blieben Befehle und
    # Panels auf den Servern stehen, ohne dass sie noch jemand entfernen koennte - die
    # Buchfuehrung, die weiss welche Zeilen dazugehoeren, waere ja weg.
    server = 0
    for pg in await db_rows("SELECT id FROM plugin_guilds WHERE plugin_id=?", (plugin_id,)):
        await plugin_mod.entfernen(pg["id"])
        server += 1
    await db_exec("DELETE FROM plugin_guilds WHERE plugin_id=?", (plugin_id,))
    await db_exec("DELETE FROM plugins WHERE id=?", (plugin_id,))
    zusatz = f" Auf {server} Server wurde es vorher entfernt." if server else ""
    return _plugin_ok("/settings/plugins", f"„{zeile['name']}“ gelöscht.{zusatz}")


async def _plugin_anwenden(guild_id: int, plugin_id: int, werte_roh: dict) -> str:
    """Gemeinsamer Weg fuer „hinzufuegen", „Einstellungen speichern" und „aktualisieren".

    Alle drei tun dasselbe: Werte pruefen, merken, Inhalt neu anlegen. Getrennte Routen
    dafuer waeren drei Stellen, an denen dieselbe Pruefung vergessen werden kann.
    """
    paket = await plugin_mod.plugin_paket(plugin_id)
    if not paket:
        raise plugin_mod.PluginFehler("Dieses Plugin gibt es nicht mehr.")
    werte = plugin_mod.pruefe_werte(paket, werte_roh)

    gid = str(guild_id)
    jetzt = datetime.datetime.utcnow().isoformat()
    zeile = await db_one("SELECT id FROM plugin_guilds WHERE plugin_id=? AND guild_id=?",
                         (plugin_id, gid))
    if zeile:
        pg_id = zeile["id"]
        await db_exec(
            "UPDATE plugin_guilds SET einstellungen=?, version=?, geaendert=? WHERE id=?",
            (_djson.dumps(werte, ensure_ascii=False), paket.get("version", ""), jetzt, pg_id))
    else:
        pg_id = await db_insert(
            "INSERT INTO plugin_guilds (plugin_id, guild_id, einstellungen, version, "
            "angelegt, geaendert) VALUES (?,?,?,?,?,?)",
            (plugin_id, gid, _djson.dumps(werte, ensure_ascii=False),
             paket.get("version", ""), jetzt, jetzt))

    bilanz = await plugin_mod.anwenden(pg_id, paket, guild_id, werte)
    if not bilanz:
        return f"„{paket.get('name')}“ hinzugefügt — es ist allerdings nichts entstanden."
    teile = ", ".join(f"{n}× {a}" for a, n in sorted(bilanz.items()))
    return f"„{paket.get('name')}“ angelegt: {teile}."


def _werte_aus_formular(form) -> dict:
    """Die Felder des Einstellungsformulars - jedes mit „e_" davor.

    Das Praefix trennt sie von allem anderen im Formular: ein Plugin koennte sonst eine
    Einstellung „plugin_id" erklaeren und damit beim Absenden auf eine andere Zeile zeigen.
    """
    return {k[2:]: v for k, v in form.items()
            if isinstance(k, str) and k.startswith("e_") and isinstance(v, str)}


@web.post("/servers/{guild_id}/plugins/{plugin_id}/anwenden")
async def server_plugin_anwenden(request: Request, guild_id: int, plugin_id: int):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    ziel = f"/servers/{guild_id}?tab=plugins&p={plugin_id}"
    try:
        meldung = await _plugin_anwenden(guild_id, plugin_id,
                                         _werte_aus_formular(await request.form()))
    except plugin_mod.PluginFehler as e:
        return _plugin_fehler(ziel, str(e))
    except Exception as e:
        print(f"[plugins] anwenden fehlgeschlagen: {e}")
        return _plugin_fehler(ziel, "Das Plugin liess sich nicht anlegen.")
    return _plugin_ok(ziel, meldung)


@web.post("/servers/{guild_id}/plugins/{plugin_id}/daten")
async def server_plugin_daten(request: Request, guild_id: int, plugin_id: int):
    """Welche Datenansichten dieses Plugin auf diesem Server lesen darf - und womit.

    Getrennt vom Anlegen gespeichert: ein erneutes Anwenden des Plugins (geaenderte
    Einstellungen, neue Fassung) soll eine einmal erteilte Freigabe weder loeschen noch
    stillschweigend erweitern.
    """
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    ziel = f"/servers/{guild_id}?tab=plugins&p={plugin_id}"
    form = await request.form()
    zeile = await db_one("SELECT id FROM plugin_guilds WHERE plugin_id=? AND guild_id=?",
                         (plugin_id, str(guild_id)))
    if not zeile:
        return _plugin_fehler(ziel, "Dieses Plugin ist auf dem Server nicht angelegt.")

    paket = await plugin_mod.plugin_paket(plugin_id) or {}
    moeglich = {a["quelle"] for a in paket.get("daten", [])}
    an = [q for q in form.getlist("daten_an") if q in moeglich]
    schluessel = (form.get("daten_key") or "").strip()

    if an:
        # Dieselben Regeln wie beim Schluessel der Profil-Schnittstelle: kurz genug zum
        # Raten ist kein Schluessel, und zwei Server duerfen sich keinen teilen - gesucht
        # wird beim Abruf ueber den Schluessel, ein doppelter zeigte auf den falschen.
        if len(schluessel) < 20:
            return _plugin_fehler(
                ziel, "Der Schlüssel muss mindestens 20 Zeichen haben. Ohne ihn kann die "
                      "Welt nichts abrufen — und mit einem kurzen kann es jeder.")
        fremd = await db_one(
            "SELECT id FROM plugin_guilds WHERE daten_key=? AND daten_key<>'' AND id<>?",
            (schluessel, zeile["id"]))
        if fremd:
            return _plugin_fehler(ziel, "Diesen Schlüssel benutzt schon eine andere "
                                        "Freigabe. Nimm einen eigenen.")
    else:
        # Nichts freigegeben heisst auch: kein Schluessel, der weiterhin irgendwo steht.
        schluessel = ""

    await db_exec("UPDATE plugin_guilds SET daten_an=?, daten_key=? WHERE id=?",
                  (",".join(an), schluessel, zeile["id"]))
    if not an:
        return _plugin_ok(ziel, "Datenfreigabe ausgeschaltet.")
    return _plugin_ok(ziel, f"Freigegeben: {', '.join(an)}.")


# Wie bei der Profil-Schnittstelle: eine Bremse je Adresse. Eine Welt fragt alle paar
# Minuten, nicht hundertmal die Sekunde - wer das tut, probiert Schluessel durch.
_plugin_api_zugriffe: dict = {}


def _plugin_api_zu_viel(request: Request) -> bool:
    jetzt = time.time()
    adresse = (request.client.host if request.client else "?")
    fenster = [t for t in _plugin_api_zugriffe.get(adresse, []) if jetzt - t < 60]
    fenster.append(jetzt)
    _plugin_api_zugriffe[adresse] = fenster
    if len(_plugin_api_zugriffe) > 2000:
        for a in [a for a, ts in _plugin_api_zugriffe.items() if not ts or jetzt - ts[-1] > 300]:
            _plugin_api_zugriffe.pop(a, None)
    return len(fenster) > 30


@web.get("/api/plugin/{kennung}")
async def plugin_daten_api(request: Request, kennung: str, key: str = ""):
    """Die freigegebenen Daten eines Plugins - das, was eine VRChat-Welt abruft.

    Gewuenscht am 18.11.2026: wer etwas Eigenes braucht, baut sich ein Plugin und holt
    sich seine Daten selbst, statt dass fuer jeden Sonderfall eine Schnittstelle in den
    Bot muss.

    Gesucht wird ueber den Schluessel, nicht ueber eine Server-Kennung: die Welt kennt
    ihren Schluessel und sonst nichts. Antwort immer gleich aufgebaut, auch im Fehlerfall -
    wer Schluessel durchprobiert, soll an der Antwort nichts ablesen koennen.
    """
    leer = {"gefunden": False, "daten": {}}
    schluessel = (key or "").strip()
    if _plugin_api_zu_viel(request):
        return JSONResponse(leer, status_code=429)
    if not schluessel or len(schluessel) < 20:
        return JSONResponse(leer, status_code=400)

    zeile = await db_one(
        "SELECT g.guild_id, g.daten_an, p.kennung, p.name, p.version, p.inhalt "
        "FROM plugin_guilds g JOIN plugins p ON p.id=g.plugin_id "
        "WHERE g.daten_key=? AND g.daten_key<>''", (schluessel,))
    if not zeile or zeile["kennung"] != kennung:
        return JSONResponse(leer, status_code=403)
    erlaubt = {q for q in (zeile["daten_an"] or "").split(",") if q}
    if not erlaubt:
        return JSONResponse(leer, status_code=403)

    try:
        paket = _djson.loads(zeile["inhalt"])
    except Exception:
        return JSONResponse(leer, status_code=500)

    daten = await plugin_mod.daten_holen(zeile["guild_id"], paket.get("daten", []), erlaubt)
    return JSONResponse({
        "gefunden": True,
        "plugin": zeile["kennung"],
        "version": zeile["version"],
        "stand": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "daten": daten,
    })


@web.get("/servers/{guild_id}/vrclink/console")
async def vrc_console(request: Request, guild_id: int, cmd: str = "", arg: str = ""):
    """Debug-Kommandozeile im VRC-Link-Reiter. Nur zum Nachsehen - ändert nichts.

    Zwei Befehle, beide nach Name (Teiltreffer, Groß-/Kleinschreibung egal):
      data <name>   - die Datenpunkte, die ein Plugin aus der Quelle „vrchat" bekäme.
                      Dieselben Schranken wie die echte API: nur bestätigte Verknüpfungen,
                      nur die vier Felder.
      status <name> - der volle Verknüpfungs-Status, auch wartende und ungelöste, damit man
                      Probleme sieht (kein Eigentumsnachweis, hängt in „pending", ...).

    Admin-/Server-Zugriff wie der ganze Reiter. Gibt Textzeilen zurück, die die Oberfläche
    als Konsole ausgibt. Tabellen- und Spaltennamen stehen fest im Code, nie aus der Eingabe.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"zeilen": ["access denied"]}, status_code=403)
    cmd = (cmd or "").strip().lower()
    arg = (arg or "").strip()
    gid = str(guild_id)

    if cmd in ("", "help", "?", "hilfe"):
        return JSONResponse({"zeilen": [
            "Commands:",
            "  data <name>     plugin data points (vrchat source) — what a plugin reads",
            "  status <name>   full link status — to spot problems (pending, no proof, …)",
            "  live            stream this server's VRC-Link activity — 'stop' to end",
            "  stop            stop the live stream",
            "  help            this list",
            "",
            "Name matching is partial and case-insensitive.",
        ]})

    # Live-Strom: die neuen Vorgänge dieses Servers seit der zuletzt gesehenen Nummer (arg).
    # Die Oberfläche fragt im Takt nach und merkt sich den Cursor; stoppen tut sie selbst.
    if cmd in ("live", "watch", "tail"):
        from vrc_log import seit
        try:
            cursor = int(arg or 0)
        except ValueError:
            cursor = 0
        eintraege = seit(gid, cursor, 60)
        zeilen = [f"{e['zeit']}  {e['text']}" for e in eintraege]
        neuer = eintraege[-1]["nr"] if eintraege else cursor
        return JSONResponse({"zeilen": zeilen, "cursor": neuer, "live": True})

    if not arg:
        return JSONResponse({"zeilen": [f"usage: {cmd} <name>"]})
    suche = arg.lower()

    if cmd in ("data", "datapoints", "dp"):
        zeilen, n = [], 0
        for z in await db_rows(
                "SELECT vrchat_name, vrc_trust, vrc_age_verified, vrc_supporter, "
                "vrc_group_member FROM vrc_links WHERE guild_id=? AND status='approved' "
                "AND vrchat_name<>'' ORDER BY vrchat_name COLLATE NOCASE", (gid,)):
            if suche not in (z["vrchat_name"] or "").lower():
                continue
            n += 1
            zeilen += [
                f"● {z['vrchat_name']}",
                f"    trust: {z['vrc_trust'] or '—'}",
                f"    verifiziert_18: {bool(z['vrc_age_verified'])}",
                f"    supporter: {bool(z['vrc_supporter'])}",
                f"    gruppenmitglied: {bool(z['vrc_group_member'])}",
            ]
        if not n:
            return JSONResponse({"zeilen": ["no confirmed link matches."]})
        return JSONResponse({"zeilen": [f"{n} match(es) — exactly what a plugin reads:"] + zeilen})

    if cmd in ("status", "stat", "s"):
        # Bewusst sparsam: der VRChat-Name genügt zum Finden, Status/Nachweis/Flags sagen, ob
        # etwas klemmt. Discord-ID, VRChat-ID und genaue Zeitstempel braucht das Debuggen nicht
        # und identifizieren die Person unnötig - wer nur nachsieht, ob eine Verknüpfung hängt,
        # geht das nichts an. Gespeichert bleiben sie, nur diese Ansicht zeigt sie nicht mehr.
        zeilen, n = [], 0
        for z in await db_rows(
                "SELECT vrchat_name, status, verified_at, vrc_trust, vrc_age_verified, "
                "vrc_supporter, vrc_group_member, vrc_roles_synced, note FROM vrc_links "
                "WHERE guild_id=? AND vrchat_name<>'' ORDER BY vrchat_name COLLATE NOCASE", (gid,)):
            if suche not in (z["vrchat_name"] or "").lower():
                continue
            n += 1
            zeilen += [
                f"● {z['vrchat_name']}",
                f"    status: {z['status']}",
                f"    ownership proven: {'yes' if z['verified_at'] else 'NO — no proof yet'}",
                f"    trust: {z['vrc_trust'] or '—'}   18+: {bool(z['vrc_age_verified'])}   "
                f"supporter: {bool(z['vrc_supporter'])}   group: {bool(z['vrc_group_member'])}",
                f"    roles synced: {'yes' if z['vrc_roles_synced'] else 'no'}",
            ]
            if z["note"]:
                zeilen.append(f"    note: {z['note']}")
        if not n:
            return JSONResponse({"zeilen": ["no link matches (not even pending)."]})
        return JSONResponse({"zeilen": [f"{n} match(es):"] + zeilen})

    return JSONResponse({"zeilen": [f"unknown command: {cmd}", "type 'help'"]})


@web.post("/servers/{guild_id}/plugins/{plugin_id}/entfernen")
async def server_plugin_entfernen(request: Request, guild_id: int, plugin_id: int):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    ziel = f"/servers/{guild_id}?tab=plugins"
    zeile = await db_one("SELECT id FROM plugin_guilds WHERE plugin_id=? AND guild_id=?",
                         (plugin_id, str(guild_id)))
    if not zeile:
        return _plugin_fehler(ziel, "Dieses Plugin ist auf dem Server gar nicht angelegt.")
    weg = await plugin_mod.entfernen(zeile["id"])
    await db_exec("DELETE FROM plugin_guilds WHERE id=?", (zeile["id"],))
    return _plugin_ok(ziel, f"Entfernt — {weg} Einträge wurden zurückgenommen.")


@web.get("/servers/{guild_id}/plugins/{plugin_id}/einstellungen")
async def server_plugin_einstellungen_export(request: Request, guild_id: int, plugin_id: int):
    """Nur die Werte dieses Servers, nicht das Plugin selbst.

    Zwei getrennte Dateien mit Absicht: das Plugin gibt man weiter, die Werte sind die
    eigenen (Rollennummern, Kanalnummern, eigene Texte). Wer beides in einer Datei
    verschickt, verschickt die Struktur seines Servers gleich mit.
    """
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    zeile = await db_one(
        "SELECT p.kennung, p.name, p.version, g.einstellungen FROM plugin_guilds g "
        "JOIN plugins p ON p.id=g.plugin_id WHERE g.plugin_id=? AND g.guild_id=?",
        (plugin_id, str(guild_id)))
    if not zeile:
        return _plugin_fehler(f"/servers/{guild_id}?tab=plugins",
                              "Dieses Plugin ist auf dem Server nicht angelegt.")
    try:
        werte = _djson.loads(zeile["einstellungen"]) or {}
    except Exception:
        werte = {}
    name = re.sub(r"[^\w\-]+", "_", zeile["kennung"]).strip("_") or "plugin"
    return _json_dl({
        "phobos_plugin_einstellungen": plugin_mod.FORMAT,
        "kennung": zeile["kennung"],
        "plugin": zeile["name"],
        "version": zeile["version"],
        "werte": werte,
    }, f"einstellungen_{name}.json")


@web.post("/servers/{guild_id}/plugins/{plugin_id}/einstellungen")
async def server_plugin_einstellungen_import(request: Request, guild_id: int, plugin_id: int,
                                             einstellungen_file: UploadFile = File(...)):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    ziel = f"/servers/{guild_id}?tab=plugins&p={plugin_id}"
    try:
        roh = await einstellungen_file.read()
        if len(roh) > plugin_mod.MAX_DATEI:
            raise plugin_mod.PluginFehler("Die Datei ist zu groß.")
        daten = _djson.loads(roh.decode("utf-8"))
        if not isinstance(daten, dict) or "phobos_plugin_einstellungen" not in daten:
            raise plugin_mod.PluginFehler(
                "Das ist keine Einstellungsdatei. Ein ganzes Plugin wird unter "
                "Einstellungen → Plugins eingespielt, nicht hier.")
    except plugin_mod.PluginFehler as e:
        return _plugin_fehler(ziel, str(e))
    except Exception:
        return _plugin_fehler(ziel, "Die Datei ist kein gültiges JSON.")

    # Die Werte eines Plugins in ein anderes zu schieben ergaebe Unsinn: die Namen sind
    # verschieden, und was zufaellig gleich heisst, meint etwas anderes.
    paket = await plugin_mod.plugin_paket(plugin_id)
    if not paket:
        return _plugin_fehler(ziel, "Dieses Plugin gibt es nicht mehr.")
    if str(daten.get("kennung") or "") != str(paket.get("kennung") or ""):
        return _plugin_fehler(
            ziel, f"Die Datei gehört zu „{daten.get('kennung') or '?'}“, hier steht aber "
                  f"„{paket.get('kennung')}“.")

    werte = daten.get("werte")
    if not isinstance(werte, dict):
        return _plugin_fehler(ziel, "In der Datei stehen keine Werte.")
    try:
        meldung = await _plugin_anwenden(
            guild_id, plugin_id,
            {k: v for k, v in werte.items() if isinstance(k, str)})
    except plugin_mod.PluginFehler as e:
        return _plugin_fehler(ziel, str(e))
    except Exception as e:
        print(f"[plugins] Einstellungen einspielen fehlgeschlagen: {e}")
        return _plugin_fehler(ziel, "Die Einstellungen liessen sich nicht anwenden.")
    return _plugin_ok(ziel, "Einstellungen eingespielt. " + meldung)


@web.get("/settings/tokens", response_class=HTMLResponse)
async def tokens_page(request: Request, success: str = "", error: str = ""):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    # admin_redirect above already guarantees role=='admin' for anyone reaching this point -
    # the non-admin branch this used to have (a per-user-assigned-tokens-only view) has been
    # unreachable since tokens_page became admin-only (v1.5.0), per the already-documented
    # dead code (v1.5.1: "unreachable code... left in place, out of scope for that round").
    # Removed now rather than left as permanent technical debt.
    token_rows = await db_rows(
        "SELECT id, label, token, enabled, created_at FROM bot_tokens ORDER BY id"
    )
    all_users = await db_rows("SELECT id, username FROM users ORDER BY username")
    tu_rows = await db_rows("SELECT token_id, user_id FROM bot_token_users")
    token_users: dict[int, set] = {}
    for r in tu_rows:
        token_users.setdefault(r["token_id"], set()).add(r["user_id"])
    for t in token_rows:
        tok = t["token"]
        t["masked"] = ("•" * 40 + tok[-6:]) if len(tok) > 6 else "•" * len(tok)
        t["running"] = t["id"] in bot._bots
    legacy_token = await get_config("discord_token")
    token_set = await _token_configured()
    return templates.TemplateResponse("tokens.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": token_set,
        "active": "tokens", "tokens": token_rows,
        "legacy_token": bool(legacy_token),
        "legacy_running": 0 in bot._bots,
        "success": success, "error": error,
        "all_users": all_users,
        "token_users": token_users,
    })


@web.post("/settings/tokens/add")
async def tokens_add(request: Request):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    form = await request.form()
    label = (form.get("label") or "Bot").strip()
    token = (form.get("token") or "").strip()
    aus_setup = (form.get("next") or "") == "/setup"
    if not token:
        ziel = "/setup?schritt=2" if aus_setup else "/settings/tokens"
        trenn = "&" if "?" in ziel else "?"
        return RedirectResponse(f"{ziel}{trenn}error=Token+darf+nicht+leer+sein",
                                status_code=302)
    if aus_setup and not await _token_angenommen(token):
        # Im Assistenten gehoert der Fehler ans Eingabefeld, nicht drei Schritte weiter.
        return RedirectResponse(
            "/setup?schritt=2&error=Discord+hat+den+Token+abgelehnt+–+bitte+prüfen",
            status_code=302)
    uid = request.session.get("user_id")
    is_admin = request.session.get("role") == "admin"
    token_id = await db_insert(
        "INSERT INTO bot_tokens (label, token, owner_id) VALUES (?, ?, ?)",
        (label or "Bot", token, uid),
    )
    if is_admin:
        user_ids = form.getlist("user_ids")
        valid = {str(u["id"]) for u in await db_rows("SELECT id FROM users")}
        for uid_s in user_ids:
            if uid_s in valid:
                await db_exec(
                    "INSERT OR IGNORE INTO bot_token_users (token_id, user_id) VALUES (?,?)",
                    (token_id, int(uid_s)),
                )
    else:
        await db_exec(
            "INSERT OR IGNORE INTO bot_token_users (token_id, user_id) VALUES (?,?)",
            (token_id, uid),
        )
    asyncio.create_task(_start_bot_by_id(token_id))
    # Aus dem Einrichtungsassistenten heraus geht es dorthin zurueck - sonst steht man
    # nach dem Speichern auf der Token-Seite und der Assistent ist weg. Nur dieses eine
    # Ziel ist erlaubt, damit das Feld keine offene Umleitung wird.
    if (form.get("next") or "") == "/setup":
        return RedirectResponse("/setup?success=Token+hinzugefügt+und+Bot+wird+gestartet.",
                                status_code=302)
    return RedirectResponse(
        "/settings/tokens?success=Token+hinzugefügt+und+Bot+wird+gestartet.",
        status_code=302,
    )


@web.post("/settings/tokens/users/{token_id}")
async def tokens_set_users(request: Request, token_id: int):
    if r := admin_redirect(request): return r
    form = await request.form()
    user_ids = form.getlist("user_ids")
    valid = {str(u["id"]) for u in await db_rows("SELECT id FROM users")}
    await db_exec("DELETE FROM bot_token_users WHERE token_id=?", (token_id,))
    for uid_s in user_ids:
        if uid_s in valid:
            await db_exec(
                "INSERT OR IGNORE INTO bot_token_users (token_id, user_id) VALUES (?,?)",
                (token_id, int(uid_s)),
            )
    return RedirectResponse("/settings/tokens?success=Benutzer+aktualisiert", status_code=302)


@web.post("/settings/tokens/delete/{token_id}")
async def tokens_delete(request: Request, token_id: int):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    # admin_redirect guarantees admin here - the per-assigned-user allowance check this had
    # was unreachable dead code (same cleanup as tokens_page above).
    await db_exec("UPDATE bot_tokens SET enabled=0 WHERE id=?", (token_id,))
    await _stop_bot(token_id)
    await db_exec("DELETE FROM bot_tokens WHERE id=?", (token_id,))
    await db_exec("DELETE FROM bot_token_users WHERE token_id=?", (token_id,))
    return RedirectResponse("/settings/tokens?success=Token+gelöscht.", status_code=302)


@web.post("/settings/tokens/rename/{token_id}")
async def tokens_rename(request: Request, token_id: int):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    form = await request.form()
    label = (form.get("label") or "").strip()
    if not label:
        return RedirectResponse("/settings/tokens?error=Bezeichnung+darf+nicht+leer+sein", status_code=302)
    await db_exec("UPDATE bot_tokens SET label=? WHERE id=?", (label, token_id))
    return RedirectResponse("/settings/tokens?success=Bezeichnung+gespeichert", status_code=302)


@web.post("/settings/tokens/toggle/{token_id}")
async def tokens_toggle(request: Request, token_id: int):
    if r := auth_redirect(request): return r
    if r := admin_redirect(request): return r
    row = await db_one("SELECT enabled FROM bot_tokens WHERE id=?", (token_id,))
    if row:
        new_enabled = 0 if row["enabled"] else 1
        await db_exec("UPDATE bot_tokens SET enabled=? WHERE id=?", (new_enabled, token_id))
        if new_enabled:
            asyncio.create_task(_start_bot_by_id(token_id))
        else:
            await _stop_bot(token_id)
    return RedirectResponse("/settings/tokens?success=Status+geändert.", status_code=302)


# ── User Email ─────────────────────────────────────────────────────────────────

@web.post("/users/email/{user_id}")
async def users_set_email(request: Request, user_id: int, email_addr: str = Form(...)):
    if r := admin_redirect(request): return r
    await db_exec("UPDATE users SET email=? WHERE id=?", (email_addr.strip(), user_id))
    return RedirectResponse("/users?success=E-Mail+gespeichert", status_code=302)


# ── Servers List ──────────────────────────────────────────────────────────────

@web.get("/servers", response_class=HTMLResponse)
async def servers_list(request: Request, success: str = ""):
    if r := auth_redirect(request): return r
    guilds = await _guild_list(request)
    token_set = await _token_configured()
    invite_url = get_invite_url()
    return templates.TemplateResponse("servers_list.html", {
        **session(request), "request": request,
        "guilds": guilds, "token_set": token_set,
        "bot_fehler": _bot_fehler_anzeige(),
        "invite_url": invite_url, "bot_online": bot.is_ready(),
        "active": "servers", "success": success,
    })


LOG_LIMIT_OPTIONS = (10, 50, 100, 200)
# Matches the 9 bullet points already documented in the Log page's info box
# (log_info_item_member/_roles/_bans/_delete/_bulk/_edit/_voice/_channel/_boost) - one
# category per bullet, tagged by cogs/logging_cog.py on every write. Always-on (no per-server
# switch), unlike BOT_EVENT_CATEGORIES below.
NATIVE_LOG_CATEGORIES = ("member", "roles", "bans", "delete", "bulk", "edit", "voice", "channel", "boost")
# The per-user display filter (checkboxes on the Log page) covers both the always-on native
# Discord-event categories AND the opt-in bot-action categories (cogs/log_utils.py) with the
# exact same mechanism - a viewer doesn't need to care which of the two a category belongs to
# when deciding what to look at.
# The individual events inside a category, for the ones that log more than one thing. A
# category not listed here logs exactly one kind of event, so splitting it would just be the
# same checkbox twice. Keys match the `sub` that cogs/logging_cog.py passes to _log(), and the
# stored form is "<category>.<sub>" - switching off a whole category still covers all of its
# sub-entries, so the two levels never contradict each other.
LOG_SUBCATEGORIES = {
    "member":  ("join", "leave"),
    "roles":   ("change", "nick", "timeout"),
    "bans":    ("ban", "unban"),
    "voice":   ("join", "leave", "move"),
    "channel": ("create", "delete", "rename"),
}

LOG_CATEGORIES = NATIVE_LOG_CATEGORIES + BOT_EVENT_CATEGORIES

# Was sich einem eigenen Kanal zuordnen lässt: die Arten und die einzelnen
# Ereignisse darunter. Dieselben Schlüssel, mit denen die Weiche in
# cogs/log_utils.py vergleicht - eine zweite Schreibweise wäre eine Zuordnung,
# die beim Speichern durchgeht und nie etwas trifft.
LOG_ROUTE_KEYS = set(LOG_CATEGORIES) | {
    f"{cat}.{sub}" for cat, subs in LOG_SUBCATEGORIES.items() for sub in subs}


@web.get("/servers/{guild_id}/log", response_class=HTMLResponse)
async def server_log_page(request: Request, guild_id: str, success: str = "", error: str = "",
                           limit: Optional[int] = None,
                           categories: Optional[List[str]] = Query(None)):
    if r := auth_redirect(request): return r
    token_set = await _token_configured()
    guild = bot.get_guild(int(guild_id))
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    user_allowed_tabs = await _viewer_allowed_tabs(request, guild_id)
    if user_allowed_tabs is not None and "log" not in user_allowed_tabs:
        return _redirect_no_access(guild_id, user_allowed_tabs)
    uid = request.session.get("user_id")
    if limit is not None and limit in LOG_LIMIT_OPTIONS:
        if uid:
            await db_exec("UPDATE users SET log_limit=? WHERE id=?", (limit, uid))
    else:
        user_row = await db_one("SELECT log_limit FROM users WHERE id=?", (uid,)) if uid else None
        limit = (user_row or {}).get("log_limit") or 200
    if limit not in LOG_LIMIT_OPTIONS:
        limit = 200

    if categories is not None:
        # Filter checkboxes were just submitted - normalize "every box checked" (or "none
        # checked", equally meaningless as an actual restriction) back to the stored
        # "show everything" empty value, same normalization already used for the
        # per-moderator tab-restriction save route.
        valid = [c for c in categories if c in LOG_CATEGORIES]
        log_categories_value = "" if (not valid or len(valid) == len(LOG_CATEGORIES)) else ",".join(valid)
        if uid:
            await db_exec("UPDATE users SET log_categories=? WHERE id=?", (log_categories_value, uid))
    else:
        user_row = await db_one("SELECT log_categories FROM users WHERE id=?", (uid,)) if uid else None
        log_categories_value = (user_row or {}).get("log_categories") or ""
    active_log_categories = [c for c in log_categories_value.split(",") if c] or list(LOG_CATEGORIES)

    channels = [{"id": str(c.id), "name": c.name} for c in guild.text_channels]
    log_channel = await get_guild_config(int(guild_id), "log_channel") or ""
    # Eigene Kanäle: welche Ereignisse in welchen Kanal gehen. Was keiner
    # Zuordnung entspricht, bleibt beim Standardkanal oben - siehe
    # cogs/log_utils.py. Zuordnungen auf inzwischen gelöschte Kanäle fliegen
    # hier aus der Anzeige: ein Kästchen, das auf nichts zeigt, ist nur eine
    # Falle beim nächsten Speichern.
    from cogs.log_utils import log_routen
    log_routes = [r for r in await log_routen(int(guild_id))
                  if r["kanal"] in {c["id"] for c in channels}]
    # Die Chips einer Zeile: Art und die Einzelereignisse darunter, schon mit
    # Beschriftung. Hier und nicht in der Vorlage, weil Jinja keine
    # Listen-Ausdrücke kennt und ein zusammengestückeltes JSON im HTML genau
    # die Sorte Falle ist, die bei einem Namen mit Anführungszeichen auffällt.
    _tr = get_tr(request.session.get("lang", "de"))
    log_route_arten = [{
        "k": cat,
        "n": _tr.get(f"log_category_{cat}", cat),
        "subs": [{"k": f"{cat}.{sub}", "n": _tr.get(f"log_sub_{cat}_{sub}", sub)}
                 for sub in LOG_SUBCATEGORIES.get(cat, ())],
    } for cat in LOG_CATEGORIES]
    _log_disabled = {
        x.strip() for x in
        (await get_guild_config(int(guild_id), "log_events_disabled") or "").split(",") if x.strip()
    }
    exclude_raw = await get_guild_config(int(guild_id), "log_exclude_channels") or ""
    log_exclude_channels = [c.strip() for c in exclude_raw.split(",") if c.strip()]
    bot_events_raw = await get_guild_config(int(guild_id), "log_bot_events") or ""
    active_bot_events = [c.strip() for c in bot_events_raw.split(",") if c.strip()]
    if log_categories_value:
        # Rows written before this feature existed (or by a future, not-yet-known category)
        # carry an empty category - always shown regardless of the filter, so switching the
        # filter on for the first time never makes older history disappear.
        placeholders = ",".join("?" for _ in active_log_categories)
        logs = await db_rows(
            f"""SELECT icon, title, description, created_at FROM server_logs
                WHERE guild_id=? AND (category='' OR category IN ({placeholders}))
                ORDER BY id DESC LIMIT ?""",
            (guild_id, *active_log_categories, limit),
        )
    else:
        logs = await db_rows(
            "SELECT icon, title, description, created_at FROM server_logs WHERE guild_id=? ORDER BY id DESC LIMIT ?",
            (guild_id, limit),
        )
    return templates.TemplateResponse("server_log.html", {
        **session(request), "request": request,
        "guilds": await _guild_list(request), "token_set": token_set,
        "active": f"server_{guild_id}",
        "guild_id": guild_id, "guild_name": guild.name,
        "channels": channels, "log_channel": log_channel,
        "log_routes": log_routes, "log_route_arten": log_route_arten,
        "native_log_categories": NATIVE_LOG_CATEGORIES,
        "log_subcategories": LOG_SUBCATEGORIES,
        "enabled_native_categories": [c for c in NATIVE_LOG_CATEGORIES if c not in _log_disabled],
        # Every sub-entry that is NOT in the disabled list. A category the server has never
        # touched has nothing stored at all, so all of its sub-entries come back enabled -
        # which is what "all on by default" has to mean here too.
        "enabled_log_subcategories": [
            f"{cat}.{sub}" for cat, subs in LOG_SUBCATEGORIES.items() for sub in subs
            if f"{cat}.{sub}" not in _log_disabled
        ],
        "log_exclude_channels": log_exclude_channels,
        "logs": logs, "success": success, "error": error,
        "log_limit": limit, "log_limit_options": LOG_LIMIT_OPTIONS,
        "log_categories": LOG_CATEGORIES, "active_log_categories": active_log_categories,
        "bot_event_categories": BOT_EVENT_CATEGORIES, "active_bot_events": active_bot_events,
        "enabled_features": await _get_enabled_features(guild_id),
        "user_allowed_tabs": user_allowed_tabs,
        "plugin_nav": await _plugin_nav(guild_id),
    })


@web.post("/servers/{guild_id}/log/save")
async def server_log_save(request: Request, guild_id: str):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(int(guild_id))
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    valid_channel_ids = {str(c.id) for c in guild.text_channels}

    form = await request.form()
    log_channel = form.get("log_channel", "")
    if log_channel and log_channel not in valid_channel_ids:
        return RedirectResponse(f"/servers/{guild_id}/log?error=Ungültiger+Log-Kanal", status_code=302)
    exclude_channels = ",".join(c for c in form.getlist("log_exclude_channels") if c in valid_channel_ids)
    # Eigene Kanäle: je Zeile ein Kanal und die Kategorien dazu, paarweise in
    # Zeilenreihenfolge. Zusammengebaut wird der Wert in cogs/log_utils.py -
    # dort liegt auch die Gegenseite, die ihn wieder liest.
    from cogs.log_utils import routen_aus_formular
    routes_value = routen_aus_formular(
        form.getlist("route_kanal"), form.getlist("route_kat"),
        valid_channel_ids, LOG_ROUTE_KEYS)
    bot_events = ",".join(c for c in form.getlist("log_bot_events") if c in BOT_EVENT_CATEGORIES)
    # Stored as what is switched OFF, not what is on: an empty value then still means "all
    # nine native event types", which is what every server that never opened this setting has.
    # Storing the enabled set instead would silence the whole log for all of them at once.
    enabled_native = {c for c in form.getlist("log_events") if c in NATIVE_LOG_CATEGORIES}
    enabled_subs = set(form.getlist("log_events_sub"))
    disabled = [c for c in NATIVE_LOG_CATEGORIES if c not in enabled_native]
    # Sub-entries are only recorded for categories that are still ON: inside a switched-off
    # category they would be redundant, and writing them anyway means silently re-enabling
    # them later when the category is switched back on is no longer possible.
    for cat, subs in LOG_SUBCATEGORIES.items():
        if cat not in enabled_native:
            continue
        disabled += [f"{cat}.{sub}" for sub in subs if f"{cat}.{sub}" not in enabled_subs]
    events_disabled = ",".join(disabled)

    from database import set_guild_config
    await set_guild_config(int(guild_id), "log_channel", log_channel)
    await set_guild_config(int(guild_id), "log_routes", routes_value)
    await set_guild_config(int(guild_id), "log_exclude_channels", exclude_channels)
    await set_guild_config(int(guild_id), "log_bot_events", bot_events)
    await set_guild_config(int(guild_id), "log_events_disabled", events_disabled)
    return RedirectResponse(f"/servers/{guild_id}/log?success=1", status_code=302)


@web.post("/servers/{guild_id}/leave")
async def server_leave(request: Request, guild_id: int):
    if r := admin_redirect(request): return r
    guild = bot.get_guild(guild_id)
    if guild:
        await guild.leave()
    return RedirectResponse("/servers?success=Server+verlassen", status_code=302)


# ── Leaderboard ───────────────────────────────────────────────────────────────

async def _guild_text_curve(guild_id: int) -> tuple[int, int, int]:
    # Mirrors cogs.leveling.Leveling._get_curve("text") - kept independent since this route
    # doesn't have a cog instance to call, just the same three config keys and defaults.
    defaults = (5, 50, 100)
    keys = ("leveling_curve_quad", "leveling_curve_linear", "leveling_curve_base")
    values = []
    for key, default in zip(keys, defaults):
        raw = await get_guild_config(guild_id, key)
        try:
            values.append(int(raw) if raw else default)
        except ValueError:
            values.append(default)
    return tuple(values)


@web.get("/leaderboard", response_class=HTMLResponse)
async def leaderboard_page(request: Request, guild_id: str = ""):
    if r := auth_redirect(request): return r
    guilds = await _guild_list(request)
    token_set = await _token_configured()

    if not guild_id and guilds:
        guild_id = guilds[0]["id"]

    selected_guild = None
    leaderboard = []

    if guild_id:
        guild = bot.get_guild(int(guild_id))
        if guild:
            selected_guild = {"id": str(guild.id), "name": guild.name,
                              "icon": str(guild.icon.url) if guild.icon else None}
            lb = await db_rows(
                "SELECT * FROM levels WHERE guild_id=? ORDER BY xp DESC, voice_xp DESC LIMIT 50", (int(guild_id),)
            )
            quad, linear, base = await _guild_text_curve(int(guild_id))
            for i, e in enumerate(lb, 1):
                m = guild.get_member(e["user_id"])
                e["username"] = str(m) if m else f"#{e['user_id']}"
                e["avatar"] = str(m.display_avatar.url) if m else None
                e["rank"] = i
                # Closed-form cumulative instead of summing xp_for_level() in a loop - same
                # O(level) blowup risk cogs.leveling.level_from_xp() had, just here it'd run
                # once per leaderboard ROW (up to 50) on every page load instead of per XP
                # grant, and a slow synchronous loop here blocks the whole dashboard's event
                # loop for everyone, not just the one Discord interaction.
                needed = _xp_for_level(e["level"], quad, linear, base)
                # Clamped to 0 - the stored level only catches up to a curve change on the
                # member's next XP grant, so right after an admin makes the curve harder this
                # can briefly go negative for members who leveled up under the old curve.
                in_level = max(0, e["xp"] - _cumulative_xp_for_level(e["level"], quad, linear, base))
                e["xp_needed"] = needed
                e["xp_in_level"] = in_level
                e["pct"] = min(int(in_level * 100 / needed), 100) if needed else 0
            leaderboard = lb

    return templates.TemplateResponse("leaderboard.html", {
        **session(request), "request": request,
        "guilds": guilds, "token_set": token_set, "active": "leaderboard",
        "selected_guild": selected_guild, "selected_guild_id": guild_id,
        "leaderboard": leaderboard, "bot_online": bot.is_ready(),
    })


# ── Server Config ─────────────────────────────────────────────────────────────

# Seeded once per guild the first time its automod tab is loaded (see server_config below) -
# after that, these live in automod_word_presets and are fully user-editable, this list is
# never referenced again.
_AUTOMOD_DEFAULT_PRESETS = [
    ("Spam-Floskeln", "kostenlos gewinnen, jetzt klicken, garantiert gewinnen, schnell geld verdienen"),
    ("Nitro-Köder", "kostenloser nitro, gratis nitro, nitro generator, free nitro"),
    ("Krypto-Scam", "bitcoin verdoppeln, krypto investment, garantierter gewinn, airdrop claim"),
    ("NS-Bezüge", "hitler, nazi, hakenkreuz"),
]


# Mirrors the labels in _server_subnav.html's ssnav-item links for the tabs that live inside
# server_config.html itself (not the ones that are real separate pages, like Streaming/Log) -
# keep both in sync if a tab is renamed. Used to show the active tab's own name in the page
# header instead of a static guild name, since every tab switch here is a real page reload
# (a plain <a href="?tab=..."> link, not client-side-only JS) and can render this correctly.
_SERVER_CONFIG_TAB_LABELS = {
    "config": "⚙️ Config", "welcome": "👋 Willkommen", "automod": "🛡️ Spam-Schutz",
    "leveling": "🏆 Leveling",
    "rr": "🎭 Reaction Roles", "commands": "📢 Commands", "tickets": "🎫 Tickets",
    "giveaways": "🎉 Giveaways", "warnings": "⚠️ Warnungen", "users": "👥 Nutzer",
    "tempvoice": "🔊 Temp-Voice", "scheduled": "📅 Geplant", "events": "🗓️ Events",
    "birthday": "🎂 Geburtstage", "autodelete": "🗑️ Auto-Delete",
    "autothread": "🧵 Auto-Thread", "vrclink": "🔗 VRC-Link", "profile": "🪪 Profile",
    "plugins": "🧩 Plugins",
    "amp": "🎮 Gameserver", "autokick": "🚪 Auto-Kick", "embeds": "📨 Embed-Nachrichten",
    "rolerules": "🔗 CrossVerification", "polls": "🗳️ Umfragen", "ratings": "⭐ Bewertungen",
}

# Features an admin can hide from THIS server's own sidebar (for everyone alike) to cut down on
# clutter for servers that only use a handful of them - "config" (base settings), "users"
# (access control) and "botdesign" (bot identity) are deliberately left out of THIS server-wide
# list and stay permanently visible here, since they're structural/administrative rather than a
# feature someone would opt in or out of for the whole server. Hiding a tab here only removes
# its sidebar link - a bookmarked or manually-typed URL to it still works, this is about
# decluttering navigation, not gating access (that's what user_guild_permissions/admin-only
# routes already handle separately). "config" specifically CAN still be hidden on a PER-
# MODERATOR basis though - see _MODERATOR_RESTRICTABLE_TABS just below, a separate, narrower
# restriction that only ever affects one already-granted moderator at a time, never the server
# as a whole.
_TOGGLEABLE_FEATURES = {
    "welcome": "👋 Willkommen",
    "automod": "🛡️ Spam-Schutz", "leveling": "🏆 Leveling", "rr": "🎭 Reaction Roles",
    "commands": "📢 Commands", "tickets": "🎫 Tickets", "giveaways": "🎉 Giveaways",
    "warnings": "⚠️ Warnungen", "tempvoice": "🔊 Temp-Voice", "scheduled": "📅 Geplant",
    "events": "🗓️ Events", "birthday": "🎂 Geburtstage", "autodelete": "🗑️ Auto-Delete",
    "autothread": "🧵 Auto-Thread", "vrclink": "🔗 VRC-Link", "profile": "🪪 Profile",
    # Plugins stehen BEWUSST NICHT mehr hier: seit sie als eigene Eintraege mit Namen und
    # Icon in der Leiste stehen (je angelegtem Plugin einer), gibt es keinen generischen
    # "Plugins"-Reiter mehr, den man ein- oder ausblenden koennte. Ein Eintrag in dieser
    # Liste hiess nur eine tote Kaestchen-Zeile unter "Angezeigte Funktionen".
    "amp": "🎮 Gameserver", "notifications": "🟣 Streaming", "freestuff": "🎁 Free Stuff",
    "log": "📋 Log", "autokick": "🚪 Auto-Kick", "embeds": "📨 Embed-Nachrichten",
    "rolerules": "🔗 CrossVerification", "polls": "🗳️ Umfragen", "ratings": "⭐ Bewertungen",
}

# User-requested ("ich will den das der mod auch nur das sieht was weigegeben ist ... also
# komplete ausblendung") - unlike _TOGGLEABLE_FEATURES above (server-wide declutter, config/
# users/botdesign deliberately excluded and always visible), the per-moderator restriction on
# the "👥 Nutzer" tab DOES let an admin hide "⚙️ Config" for a specific moderator - that tab's
# own content (feature-toggle + backup/restore) is already admin-only in the template regardless
# of this, so restricting it here is pure sidebar declutter, never a new access boundary. "users"/
# "botdesign" stay out of this superset too: their content is likewise already fully admin-gated
# (a restricted moderator visiting either just sees an empty/admin-only state), so hiding their
# links wouldn't add anything a determined narrowing-down admin actually needs.
# "plugins" hier ausdruecklich wieder dazu: aus den server-weiten "Angezeigten Funktionen"
# ist es raus (es gibt keinen Reiter zum Ausblenden), aber ein Admin soll einem Moderator
# die Plugin-Eintraege in der Leiste weiterhin geben oder nehmen koennen - die Subnav prueft
# genau das.
_MODERATOR_RESTRICTABLE_TABS = {**_TOGGLEABLE_FEATURES, "config": "⚙️ Config",
                                "plugins": "🧩 Plugins"}


def _restriction_fallback_url(guild_id, user_allowed_tabs: Optional[set]) -> str:
    """Where to bounce a moderator away from a tab they don't have - never straight back to
    'config' if THAT is also one of their blocked tabs (would otherwise redirect right back
    into the same enforcement check, config -> config -> ...). Picks their own 'config' first
    if they still have it (keeps the familiar landing spot for everyone else), else the first
    tab they DO have. `user_allowed_tabs` is only ever empty for a row that was never actually
    restricted (see _user_guild_allowed_tabs - an all-unchecked save also normalizes to
    unrestricted), so a restricted moderator always has at least one tab left to land on."""
    if user_allowed_tabs:
        tab = "config" if "config" in user_allowed_tabs else sorted(user_allowed_tabs)[0]
        return f"/servers/{guild_id}?tab={tab}"
    return "/servers"


def _redirect_no_access(guild_id, user_allowed_tabs: Optional[set]) -> RedirectResponse:
    base = _restriction_fallback_url(guild_id, user_allowed_tabs)
    sep = "&" if "?" in base else "?"
    return RedirectResponse(f"{base}{sep}error=Kein+Zugriff+auf+diesen+Bereich", status_code=302)


async def _get_enabled_features(guild_id) -> set:
    # No stored value at all = never customized yet. An explicitly saved empty string (every
    # checkbox unticked) is a real, deliberate "hide all optional tabs" choice and has to stay
    # empty rather than falling back to any default.
    raw = await get_guild_config(int(guild_id), "enabled_features")
    if raw is not None:
        return {f for f in raw.split(",") if f}
    # No enabled_features key yet - distinguish a genuinely new server (no guild_configs rows
    # at all) from one that predates this feature but already has other settings saved. Only
    # the latter falls back to "show everything", so upgrading doesn't retroactively hide tabs
    # an admin already relies on; a brand-new server starts with nothing shown until the admin
    # actively enables features, per request.
    # automod_presets_seeded is excluded: it's written automatically the first time this guild's
    # Auto-Mod tab is rendered (see server_config()), not from any deliberate admin action - a
    # guild's very first-ever page load would otherwise already count as "has config" before the
    # admin touched anything, defeating the "new server starts empty" default entirely.
    has_any_config = await db_one(
        "SELECT 1 FROM guild_configs WHERE guild_id=? AND key != 'automod_presets_seeded' LIMIT 1",
        (int(guild_id),),
    )
    if has_any_config:
        return set(_TOGGLEABLE_FEATURES.keys())
    return set()


# User-requested ("es wäre schön wenn mann den moderatoren nur zu bestimmte rechte geben kann
# mansche brauchen nur umfragen oder tikets") - a per-moderator, per-server restriction on top
# of the existing user_guild_permissions grant (that one is all-or-nothing: has access to this
# server's whole dashboard, or none at all). Deliberately the OPPOSITE default of
# `enabled_features` above: an empty/unset `allowed_tabs` here means UNRESTRICTED (every tab the
# server itself has enabled) rather than "nothing" - so a moderator already granted access today
# keeps working exactly as before until an admin explicitly narrows them down on the "👥 Nutzer"
# tab. Admins are never subject to this (checked by the caller, not in here) - this only ever
# narrows what an already-granted MODERATOR can reach, never grants anything beyond what
# user_guild_permissions/_guild_access already allow.
async def _user_guild_allowed_tabs(user_id, guild_id) -> Optional[set]:
    row = await db_one(
        "SELECT allowed_tabs FROM user_guild_permissions WHERE user_id=? AND guild_id=?",
        (user_id, str(guild_id)),
    )
    if not row or not row.get("allowed_tabs"):
        return None  # no row (e.g. token-based access) or never restricted = unrestricted
    return {t for t in row["allowed_tabs"].split(",") if t}


async def _viewer_allowed_tabs(request: Request, guild_id) -> Optional[set]:
    """None = unrestricted (admin, or a moderator never narrowed down) - the same "no
    restriction" meaning used throughout this feature and by _server_subnav.html's own
    `enabled_features is none` check it's meant to sit alongside."""
    if request.session.get("role") == "admin":
        return None
    return await _user_guild_allowed_tabs(request.session.get("user_id"), guild_id)


@web.get("/servers/{guild_id}", response_class=HTMLResponse)
async def server_config(
    request: Request, guild_id: int,
    saved: bool = False, tab: str = "config", error: str = "", success: str = "",
    vrc_q: str = "", vrc_per: int = 20, vrc_page: int = 1,
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse("/", status_code=302)

    # A restricted moderator ("nur umfragen oder tikets") gets bounced off any tab outside their
    # own allowed set - "users"/"botdesign" stay reachable regardless (their content is already
    # fully admin-gated in the template either way), but "config" CAN be hidden per moderator
    # too (_MODERATOR_RESTRICTABLE_TABS) since the user explicitly asked for it to be fully
    # hideable, not just its content admin-gated. An admin is never subject to this at all.
    user_allowed_tabs = await _viewer_allowed_tabs(request, guild_id)
    if user_allowed_tabs is not None and tab in _MODERATOR_RESTRICTABLE_TABS and tab not in user_allowed_tabs:
        return _redirect_no_access(guild_id, user_allowed_tabs)

    token_set = await _token_configured()
    cfg = await get_all_guild_config(guild_id)
    # In welcher Sprache dieser Server seinen Bot sprechen laesst. Getrennt von der
    # Sprache des Dashboards: die eine richtet sich an die Mitglieder, die andere an
    # die Verwaltung. Ohne Eintrag Deutsch - ein Update stellt nichts um.
    _bot_sprache = (cfg.get("bot_lang") or "de").strip().lower()
    if _bot_sprache not in bot_sprachen():
        _bot_sprache = "de"
    channels = [{"id": str(c.id), "name": c.name} for c in guild.text_channels]
    voice_channels = [{"id": str(c.id), "name": c.name} for c in guild.voice_channels]
    # Embed-Nachrichten-only channel picker (text channels + forums) - deliberately kept
    # separate from the plain `channels` list used everywhere else on this page (tickets,
    # auto-delete, scheduled messages, ...), none of which can meaningfully target a forum.
    embed_channels = (
        [{"id": str(c.id), "name": c.name, "is_forum": False, "tags": [], "require_tag": False}
         for c in guild.text_channels]
        + [{"id": str(c.id), "name": c.name, "is_forum": True, "require_tag": c.flags.require_tag,
            # A custom (server-uploaded) tag emoji str()s to raw Discord markup like
            # "<:pog:123...>" - rendering that literally in the tag picker would show that
            # exact ugly text next to the tag name instead of an actual emoji, since HTML has
            # no idea what that syntax means. emoji_url (PartialEmoji.url, Discord's own CDN
            # link for custom emoji, empty for a plain unicode one) lets the template show a
            # real <img> for a custom emoji instead - a unicode emoji has no url and keeps
            # rendering directly via the plain "emoji" text field, unicode already displays
            # correctly on its own.
            "tags": [{"id": str(t.id), "name": t.name,
                      "emoji": str(t.emoji) if t.emoji and not t.emoji.is_custom_emoji() else "",
                      "emoji_url": t.emoji.url if t.emoji and t.emoji.is_custom_emoji() else ""}
                     for t in c.available_tags]}
           for c in guild.forums]
    )
    roles = [{"id": str(ro.id), "name": ro.name} for ro in guild.roles if not ro.is_default()]
    categories = [{"id": str(c.id), "name": c.name} for c in guild.categories]
    leveling_channels = [c.strip() for c in cfg.get("leveling_channels", "").split(",") if c.strip()]

    # Level roles
    level_roles = await db_rows(
        "SELECT * FROM level_roles WHERE guild_id=? ORDER BY level", (str(guild_id),)
    )
    for lr in level_roles:
        ro = guild.get_role(int(lr["role_id"]))
        lr["role_name"] = ro.name if ro else "?"

    # Level rewards
    level_rewards = await db_rows(
        "SELECT * FROM level_rewards WHERE guild_id=? ORDER BY level", (str(guild_id),)
    )

    # Auto-Kick reminders
    auto_kick_reminders = await db_rows(
        "SELECT * FROM auto_kick_reminders WHERE guild_id=? ORDER BY hours", (str(guild_id),)
    )

    # Reaction roles
    rr_list = await db_rows("SELECT * FROM reaction_roles WHERE guild_id=? ORDER BY id", (guild_id,))
    for rr in rr_list:
        ch = guild.get_channel(rr["channel_id"])
        ro = guild.get_role(rr["role_id"])
        rr["channel_name"] = f"#{ch.name}" if ch else "?"
        rr["role_name"] = ro.name if ro else "?"
        # A custom server emoji is stored in its canonical "<:name:id>" form (see
        # normalize_reaction_emoji) - printed as-is the Emoji column shows that raw markup
        # instead of an emoji, which is unreadable exactly where the admin needs to tell one
        # row from another. Resolved to the CDN image Discord serves for it; a plain unicode
        # emoji has no id and keeps being printed as text.
        _m = re.fullmatch(r"<(a?):([A-Za-z0-9_]+):(\d+)>", rr["emoji"] or "")
        rr["emoji_image"] = (
            f"https://cdn.discordapp.com/emojis/{_m.group(3)}.{'gif' if _m.group(1) else 'png'}"
            if _m else None
        )
        rr["emoji_name"] = _m.group(2) if _m else None

    # Custom commands
    cmd_list = await db_rows(
        "SELECT * FROM custom_commands WHERE guild_id=? ORDER BY trigger", (guild_id,)
    )

    # Leaderboard
    lb = await db_rows(
        "SELECT * FROM levels WHERE guild_id=? ORDER BY xp DESC, voice_xp DESC LIMIT 20", (guild_id,)
    )
    for i, e in enumerate(lb, 1):
        m = guild.get_member(e["user_id"])
        e["username"] = str(m) if m else f"#{e['user_id']}"
        e["rank"] = i

    # Warnings grouped by user
    warn_groups = await db_rows(
        "SELECT user_id, COUNT(*) as count, MAX(timestamp) as last FROM warnings "
        "WHERE guild_id=? GROUP BY user_id ORDER BY count DESC",
        (guild_id,),
    )
    for wg in warn_groups:
        m = guild.get_member(wg["user_id"])
        wg["username"] = str(m) if m else f"#{wg['user_id']}"

    # Birthdays
    _birthdays = await db_rows(
        "SELECT * FROM birthdays WHERE guild_id=? ORDER BY birthday", (str(guild_id),)
    )
    for b in _birthdays:
        m = guild.get_member(int(b["user_id"]))
        b["username"] = str(m) if m else f"#{b['user_id']}"

    # Scheduled messages (event-linked rows get send_at_display/send_at_edit - see
    # _add_event_send_at_fields; plain, non-event scheduled messages are left untouched, that
    # feature stores/edits send_at as raw, unconverted browser-local text with no normalization)
    _scheduled_messages = await db_rows(
        "SELECT * FROM scheduled_messages WHERE guild_id=? AND sent=0 ORDER BY send_at", (str(guild_id),)
    )
    for sm in _scheduled_messages:
        if sm.get("event_id"):
            _add_event_send_at_fields(sm)

    # Ticket panels
    ticket_panels = await db_rows(
        # Wie bei den Embed-Nachrichten: eine von Hand gesetzte Reihenfolge geht vor,
        # alles Unverschobene steht auf 0 und bleibt damit neueste-zuerst.
        "SELECT * FROM ticket_panels WHERE guild_id=? ORDER BY sortierung, id DESC",
        (guild_id,)
    )
    for p in ticket_panels:
        if p.get("channel_id"):
            try:
                ch = guild.get_channel(int(p["channel_id"]))
                p["channel_name"] = ch.name if ch else None
            except (ValueError, TypeError):
                p["channel_name"] = None
        p["description_blocks"] = _parse_ticket_blocks(p.get("description")) or [""]
        p["ticket_message_blocks"] = _parse_ticket_blocks(p.get("ticket_message")) or [""]
        # Die Auswahleintraege dieses Panels. Ab zwei wird aus dem Knopf eine Liste - die
        # Seite zeigt das an, damit niemand raetselt, warum die Nachricht anders aussieht.
        p["optionen"] = await db_rows(
            "SELECT * FROM ticket_panel_options WHERE panel_id=? ORDER BY sortierung, id",
            (p["id"],)) or []

    embed_posts = await db_rows(
        # sortierung zuerst: wer die Liste einmal von Hand geordnet hat, soll sie so
        # wiederfinden. Alles Unverschobene steht auf 0 und bleibt damit in der bisherigen
        # Reihenfolge - neueste oben.
        "SELECT * FROM embed_posts WHERE guild_id=? ORDER BY sortierung, id DESC", (guild_id,)
    )
    for ep in embed_posts:
        if ep.get("channel_id"):
            try:
                ch = guild.get_channel(int(ep["channel_id"]))
                ep["channel_name"] = ch.name if ch else None
            except (ValueError, TypeError):
                ep["channel_name"] = None
        ep["content_blocks"] = _parse_ticket_blocks(ep.get("content")) or [""]
        ep["applied_tags_list"] = [t for t in (ep.get("applied_tags") or "").split(",") if t]
        # image_data can be a sizeable base64 blob - the template only ever needs to know
        # WHETHER an uploaded image exists (via image_filename) and fetches the actual bytes
        # through its own dedicated /embeds/{id}/image route when previewing it, never
        # straight out of this context.
        ep.pop("image_data", None)

    # VRC-Link
    _vrc_role_map_rows = await db_rows(
        "SELECT * FROM vrc_role_map WHERE guild_id=? ORDER BY id", (str(guild_id),))
    _role_names = {str(ro.id): ro.name for ro in guild.roles}
    for _rm in _vrc_role_map_rows:
        # A Discord role that has since been deleted still has a mapping pointing at it -
        # shown as its bare id rather than silently dropped, so an admin can see and remove it.
        _rm["discord_role_name"] = _role_names.get(_rm["discord_role_id"], "")
    # Zur Auswahl im Reiter: alle Konten, aber ohne irgendein Geheimnis.
    _vrc_konten = [{"id": _r["guild_id"], "name": vrc_account_name(_r),
                    "standard": _r["guild_id"] == VRC_ACCOUNT_KEY}
                   for _r in await vrc_accounts_list()]
    _vrc_gewaehlt = await vrc_account_for_guild(guild_id)
    _vrc_account = await db_one("SELECT * FROM vrc_accounts WHERE guild_id=?",
                                (_vrc_gewaehlt,))
    if _vrc_account:
        # The password and the session cookies never leave the server - the page only needs to
        # know THAT an account is stored, plus whoever it turned out to be.
        for _k in ("password", "totp_secret", "auth_cookie", "two_factor_cookie"):
            _vrc_account[_k] = ""
    _vrc_links = await db_rows(
        "SELECT * FROM vrc_links WHERE guild_id=? ORDER BY status DESC, requested_at ASC",
        (str(guild_id),),
    )
    for _vl in _vrc_links:
        _m = guild.get_member(int(_vl["user_id"])) if str(_vl["user_id"]).isdigit() else None
        _vl["member_name"] = _m.display_name if _m else f"#{_vl['user_id']}"
        _vl["in_guild"] = _m is not None
        # What the nickname WOULD become, so an admin can see the effect of the format before
        # queueing it onto 200 people.
        _vl["preview"] = vrc_nickname(
            cfg.get("vrc_nickname_format") or DEFAULT_VRC_NICKNAME_FORMAT,
            _vl["vrchat_name"], _m.name if _m else "")

    # ── Suche und Seiten fuer die Verknuepfungsliste ─────────────────────────
    # Auf einem gewachsenen Server stehen hier mehrere hundert Zeilen, und wer EINEN Namen
    # sucht, scrollt. Gesucht wird ueber beides - den Discord-Namen und den VRChat-Namen -,
    # und zusaetzlich ueber die Kennungen: wer eine Nummer aus dem Protokoll in der Hand
    # hat, soll sie hier einsetzen koennen.
    #
    # Gezaehlt wird weiter ueber ALLE Verknuepfungen (_vrc_links): die Zahl oben und die
    # Zahl der offenen Anfragen duerfen sich nicht aendern, nur weil jemand sucht.
    _vrc_suche = (vrc_q or "").strip()
    if _vrc_suche:
        _n = _vrc_suche.lower()
        _vrc_gefiltert = [v for v in _vrc_links if _n in " ".join([
            str(v.get("member_name") or ""), str(v.get("vrchat_name") or ""),
            str(v.get("user_id") or ""), str(v.get("vrc_user_id") or ""),
        ]).lower()]
    else:
        _vrc_gefiltert = _vrc_links
    # 10, 20 oder 50 - mehr nicht: eine Seite mit 500 Zeilen ist wieder das Problem, das
    # diese Liste gerade loswerden soll.
    _vrc_pro_seite = vrc_per if vrc_per in (10, 20, 50) else 20
    _vrc_seiten = max(1, -(-len(_vrc_gefiltert) // _vrc_pro_seite))
    _vrc_seite = min(max(1, vrc_page), _vrc_seiten)
    _vrc_von = (_vrc_seite - 1) * _vrc_pro_seite
    _vrc_sichtbar = _vrc_gefiltert[_vrc_von:_vrc_von + _vrc_pro_seite]

    # Temp Voice
    _tempvoice_configs = await db_rows(
        "SELECT * FROM temp_voice_config WHERE guild_id=?", (str(guild_id),)
    )
    for _tv in _tempvoice_configs:
        # The captions that are actually in effect, not the raw JSON: an untouched field has
        # nothing stored, and the form needs the German default to show in it.
        _tv["labels"] = parse_panel_labels(_tv.get("panel_labels") or "")

    # Role Rules
    role_rules = await db_rows(
        "SELECT * FROM role_rules WHERE guild_id=? ORDER BY priority ASC, id ASC", (str(guild_id),)
    )
    _all_guild_roles = [{"id": str(ro.id), "name": ro.name} for ro in guild.roles if not ro.is_default()]
    _role_names_by_id = {ro["id"]: ro["name"] for ro in _all_guild_roles}
    role_rule_target_guilds = await _role_rule_target_guilds(request, guild_id)
    role_rule_target_roles = {}
    for tg in role_rule_target_guilds:
        tg_obj = bot.get_guild(int(tg["id"]))
        role_rule_target_roles[tg["id"]] = (
            [{"id": str(ro.id), "name": ro.name} for ro in tg_obj.roles if not ro.is_default()]
            if tg_obj else []
        )
    for rr in role_rules:
        match_ids = [i for i in (rr.get("match_role_ids") or "").split(",") if i]
        rr["match_role_ids_list"] = match_ids
        rr["match_role_names"] = [_role_names_by_id.get(i, "?") for i in match_ids]
        action_ids = [i for i in (rr.get("action_role_ids") or "").split(",") if i]
        rr["action_role_ids_list"] = action_ids
        # Resolved via the unrestricted bot.get_guild() (same as action_guild_name below), not
        # the permission-filtered role_rule_target_roles dict used for the form's checkboxes -
        # a rule's target could be a guild the CURRENT viewer no longer has dashboard access to
        # (e.g. a moderator whose access was narrowed after another admin created the rule),
        # which would otherwise show every role name as "?" despite the rule itself resolving
        # and running just fine in the cog.
        tg_obj = bot.get_guild(int(rr["action_guild_id"]))
        rr["action_guild_name"] = tg_obj.name if tg_obj else "?"
        target_names_by_id = (
            {str(ro.id): ro.name for ro in tg_obj.roles if not ro.is_default()} if tg_obj else {}
        )
        rr["action_role_names"] = [target_names_by_id.get(i, "?") for i in action_ids]
        # Every action block of the rule, resolved for display and for re-populating the edit
        # form. A rule saved before multi-action existed comes back from role_rule_actions() as
        # a single block built from the legacy columns, so this list is never empty and the
        # template needs no special case for "old rule".
        rr["action_blocks"] = []
        for block in role_rule_actions(rr):
            b_guild = bot.get_guild(int(block["guild_id"])) if block["guild_id"].isdigit() else None
            b_names = (
                {str(ro.id): ro.name for ro in b_guild.roles if not ro.is_default()} if b_guild else {}
            )
            rr["action_blocks"].append({
                "action": block["action"],
                "guild_id": block["guild_id"],
                "guild_name": b_guild.name if b_guild else "?",
                "is_cross": block["guild_id"] != str(guild_id),
                "role_ids": block["role_ids"],
                "role_names": [b_names.get(i, "?") for i in block["role_ids"]],
            })
        # Flat "add:guild:id,id|remove:guild:id" encoding for the client-side test sandbox -
        # deliberately not JSON, matching the existing data-* convention documented at the
        # hidden .rr-rule-data block in the template (the js/jsraw filters only take scalars).
        rr["actions_encoded"] = "|".join(
            f"{b['action']}:{b['guild_id']}:{','.join(b['role_ids'])}" for b in rr["action_blocks"]
        )
    role_rules_interval = await get_guild_config(guild_id, "role_rules_interval_minutes") or "0"
    # Absent = on, mirroring the cog's own default - see role_rule_save_autocreate().
    role_rules_autocreate = (await get_guild_config(guild_id, "role_rules_autocreate") or "1") != "0"
    # Debug trace straight from the cog's own in-memory ring buffer (cogs/role_rules.py's
    # self._debug_log) - shown on the dashboard itself instead of requiring a docker exec/logs
    # round-trip for every troubleshooting attempt. Filtered to lines that mention THIS guild's
    # id (covers on_member_update/rule-match lines logged under it, AND lines where it's the
    # printed TARGET of a cross-server action from elsewhere) or any guild this tab's own rules
    # target, so an admin sees the full chain without wading through unrelated servers' entries.
    role_rules_debug_log = []
    _rr_guild_bot = bot._bot_for_guild(guild_id)
    _rr_cog = _rr_guild_bot.get_cog("RoleRules") if _rr_guild_bot else None
    # Distinguish "cog genuinely has nothing to show yet" from "the cog isn't even loaded on
    # the bot instance connected to this guild" (e.g. a startup error in cogs/role_rules.py) -
    # the latter would otherwise look identical to "no events yet" and send an admin chasing
    # the wrong problem.
    role_rules_cog_missing = _rr_cog is None
    if _rr_cog:
        # Built from every action BLOCK's target, not from the action_guild_id column: that
        # column only mirrors the FIRST block, so for a rule like "gib Rolle A auf Server Z UND
        # nimm Rolle B auf Server Y" the whole of Server Y's trace was filtered out of this
        # view - exactly the lines an admin opens the debug box to read when the second action
        # is the one not working.
        _rr_relevant_ids = {str(guild_id)} | {
            b["guild_id"] for rr in role_rules for b in rr["action_blocks"]
        }
        role_rules_debug_log = [
            line for line in reversed(_rr_cog._debug_log)
            if any(gid in line for gid in _rr_relevant_ids)
        ][:100]

    # Open tickets
    ticket_list = await db_rows(
        "SELECT * FROM tickets WHERE guild_id=? AND status='open' ORDER BY created_at DESC",
        (guild_id,),
    )
    _tr_tickets = get_tr(request.session.get("lang", "de"))
    for t in ticket_list:
        m = guild.get_member(t["user_id"])
        t["username"] = str(m) if m else f"#{t['user_id']}"
        ch = guild.get_channel(t["channel_id"])
        t["channel_name"] = f"#{ch.name}" if ch else _tr_tickets["tickets_channel_deleted"]

    # Active giveaways
    ga_list = await db_rows(
        "SELECT * FROM giveaways WHERE guild_id=? AND ended=0 ORDER BY ends_at", (guild_id,)
    )
    for g in ga_list:
        ch = guild.get_channel(g["channel_id"])
        g["channel_name"] = f"#{ch.name}" if ch else "?"

    # Active polls
    poll_list = await db_rows(
        "SELECT p.*, (SELECT COUNT(*) FROM poll_votes v WHERE v.poll_id=p.id) AS vote_count "
        "FROM polls p WHERE p.guild_id=? AND p.ended=0 ORDER BY p.created_at DESC", (str(guild_id),)
    )
    for p in poll_list:
        ch = guild.get_channel(int(p["channel_id"])) if p["channel_id"] else None
        p["channel_name"] = f"#{ch.name}" if ch else "?"
        p["options"] = await db_rows(
            "SELECT * FROM poll_options WHERE poll_id=? ORDER BY option_index", (p["id"],)
        )

    # Rating list ("die maps oder seiten in eine liste eintragen") - recommended items first
    # (manual admin flag), then everything else sorted by average rating.
    rating_list = await db_rows(
        "SELECT i.*, "
        "(SELECT COUNT(*) FROM rating_votes v WHERE v.item_id=i.id) AS vote_count, "
        "(SELECT AVG(stars) FROM rating_votes v WHERE v.item_id=i.id) AS avg_stars "
        "FROM rating_items i WHERE i.guild_id=? "
        "ORDER BY i.recommended DESC, avg_stars DESC, i.label COLLATE NOCASE",
        (str(guild_id),),
    )
    # "die bewerungen möchte ich auch in dc posten können ... ich muss dafür ein text chanel
    # anbinden können" - the persistent posted-list channel, if one's configured/posted yet.
    ratings_channel_id = await get_guild_config(guild_id, "ratings_channel_id") or ""
    ratings_posted = bool(await get_guild_config(guild_id, "ratings_message_id"))

    # Notifications
    subs = await db_rows(
        "SELECT * FROM notifications WHERE guild_id=? ORDER BY platform, target_name", (str(guild_id),)
    )
    twitch_configured = bool(await db_rows("SELECT 1 FROM twitch_apis LIMIT 1"))

    # Dashboard users & server access
    all_users = await db_rows(
        "SELECT id, username, role, alle_server FROM users ORDER BY role DESC, username")
    perm_rows = await db_rows(
        "SELECT user_id, allowed_tabs, is_admin FROM user_guild_permissions WHERE guild_id=?",
        (str(guild_id),)
    )
    server_perms = {p["user_id"] for p in perm_rows}
    # Wer von den Freigegebenen diesen Server verwalten darf wie eine Administratorin.
    server_user_admins = {p["user_id"] for p in perm_rows if p["is_admin"]}
    # Per-granted-moderator tab restriction, for the "👥 Nutzer" tab's own checklist - a user_id
    # NOT in this dict (or an empty set) means unrestricted, matching _viewer_allowed_tabs' own
    # "none/empty = no restriction" convention used for enforcement above.
    server_user_allowed_tabs = {
        p["user_id"]: {t for t in (p["allowed_tabs"] or "").split(",") if t} for p in perm_rows
    }
    server_admin_count = sum(1 for u in all_users if u["role"] == "admin")

    # Seeded once per guild, tracked separately from "table is empty" - otherwise a user who
    # deliberately deletes every preset would see the defaults silently reappear on next load.
    if not await get_guild_config(guild_id, "automod_presets_seeded"):
        for label, words in _AUTOMOD_DEFAULT_PRESETS:
            await db_exec(
                "INSERT INTO automod_word_presets (guild_id, label, words) VALUES (?,?,?)",
                (str(guild_id), label, words),
            )
        await set_guild_config(guild_id, "automod_presets_seeded", "1")
    automod_presets = await db_rows(
        "SELECT * FROM automod_word_presets WHERE guild_id=? ORDER BY id", (str(guild_id),)
    )

    amp_cfg = await db_one("SELECT * FROM amp_configs WHERE guild_id=?", (str(guild_id),))
    amp_status = None
    amp_instances = None
    amp_instances_error = None
    amp_connection_error = None
    amp_raw_debug = None
    if tab == "amp" and amp_cfg and amp_cfg.get("url"):
        # Only fetched when the amp tab is actually being viewed - every OTHER tab load would
        # otherwise pay for a live login+status round-trip to an external AMP instance it has
        # nothing to do with, every single time any tab on this page is opened.
        amp_cog = bot.cogs.get("AMP")
        if amp_cog:
            # A connection can be a single standalone AMP instance OR the main ADS controller
            # managing several game instances underneath it - try instance discovery first,
            # only fall back to the single-connection status view (amp_status) if none were
            # found (a genuinely standalone connection, or the discovery call itself failed).
            # The discovery error is surfaced in the dashboard (amp_instances_error) rather than
            # silently swallowed, since ADSModule.GetInstances()'s exact response shape was never
            # verified against a real ADS instance - without this, a genuine parsing/API mismatch
            # would look identical to "this connection just has no ADS layer", with no way for
            # the admin to tell the difference or report back what actually went wrong.
            listing = await amp_cog._list_instances(amp_cfg)
            amp_raw_debug = listing.get("raw_debug")
            if listing["instances"]:
                amp_instances = listing["instances"]
                # Auto-provisions default /{slug}-start/-stop/-restart commands for any instance
                # discovered here that doesn't have custom command names yet (e.g. a game added
                # to AMP after the bot's own on_ready already ran) - "wenn neue server dazu
                # kommen das der auch automatich das genau so macht". Resolved via
                # _bot_for_guild rather than the plain `amp_cog` above (which comes from
                # bot.cogs.get("AMP"), BotManager's dict.update()-merged view across all bot
                # instances - fine for the read-only _list_instances() call above since that
                # only talks to the external AMP API, but ensure_default_commands ultimately
                # touches self.bot.tree for a resync, which must be the bot instance actually
                # serving THIS guild, not an arbitrary one from the merge).
                guild_bot_for_sync = bot._bot_for_guild(guild_id)
                sync_cog = guild_bot_for_sync.cogs.get("AMP") if guild_bot_for_sync else None
                if sync_cog:
                    try:
                        await sync_cog.ensure_default_commands(guild_id, amp_instances)
                    except Exception:
                        pass  # best-effort - a failed auto-provision here shouldn't break page load
                cmd_names = {
                    r["instance_id"]: r
                    for r in await db_rows(
                        "SELECT instance_id, start_name, stop_name, restart_name FROM amp_instance_commands WHERE guild_id=?",
                        (str(guild_id),),
                    )
                }
                for inst in amp_instances:
                    inst["label"] = _amp_state_label(inst["state"], _tr_tickets)
                    row = cmd_names.get(inst["id"])
                    inst["cmd_start"] = row["start_name"] if row else ""
                    inst["cmd_stop"] = row["stop_name"] if row else ""
                    inst["cmd_restart"] = row["restart_name"] if row else ""
                    # Same slug ensure_default_commands() above actually uses for real default
                    # command names - server_config.html used to recompute its own rough
                    # approximation inline (lower + replace spaces/underscores only) just for the
                    # placeholder text shown in an empty command-name field, which diverged from
                    # the real one for any name with other special characters (parentheses,
                    # exclamation marks, "#", ...) - e.g. "Space Engineers (EU)" showed
                    # "space-engineers-(eu)-start" as the example, which _valid_command_name()
                    # would then reject outright if typed in verbatim. One source of truth now.
                    inst["slug"] = amp_cog._slugify(inst.get("name") or inst.get("instance_name") or "")
            elif listing.get("connection_error"):
                # A real timeout/connect/login failure, not "this connection has no ADS layer" -
                # reported live as confusing (User: "wenn der nicht richtig die Seite lädt lande
                # ich da [bei dem einzelnen Fallback-Bild]") - the old code treated this exactly
                # like a standalone connection and fell through to _fetch_status() below, which
                # then ALSO tried its own live AMP call and typically failed the same way,
                # showing an unrelated single-connection card instead of the admin's actual
                # multi-instance setup. Skip that redundant second doomed call entirely here.
                amp_connection_error = listing["error"]
            else:
                amp_instances_error = listing["error"]
                amp_status = await amp_cog._fetch_status(amp_cfg)

    # Fuer die Uebersichtstabelle werden die Rollen-IDs zu Namen aufgeloest - eine Zeile
    # mit "100,200" sagt niemandem etwas.
    _coop_rows = await db_rows(
        "SELECT * FROM coop_partners WHERE guild_id=? ORDER BY id", (str(guild_id),))
    _rollen_namen = {str(r.id): r.name for r in guild.roles} if guild else {}
    _coops = []
    for _r in _coop_rows:
        _d = dict(_r)
        for _feld, _ziel in (("share_role_ids", "share_names"), ("grant_role_ids", "grant_names")):
            _d[_ziel] = [_rollen_namen.get(x.strip(), x.strip())
                         for x in (_d.get(_feld) or "").split(",") if x.strip()]
        # Fuer die Auswahlreihe im Formular: id UND Name zusammen. Ueber zwei getrennte
        # Listen zu laufen und darauf zu bauen, dass die Reihenfolge passt, geht irgendwann
        # schief - eine Rolle, die es nicht mehr gibt, verschiebt sonst alles.
        _d["grant_list"] = [{"id": x.strip(), "name": _rollen_namen.get(x.strip(), x.strip())}
                            for x in (_d.get("grant_role_ids") or "").split(",") if x.strip()]
        _coops.append(_d)
    # Welche Rollen bei uns als Pruefung gelten, ist eine Eigenschaft DIESES Servers und
    # nicht des einzelnen Partners - die Oberflaeche fragt sie deshalb nur einmal ab. In der
    # Datenbank steht sie weiterhin je Partner (Schema unveraendert); hier wird daraus die
    # Vereinigung, damit eine aeltere Einrichtung mit abweichenden Saetzen nichts verliert.
    _coop_share_ids = []
    for _d in _coops:
        for _x in (_d.get("share_role_ids") or "").split(","):
            if _x.strip() and _x.strip() not in _coop_share_ids:
                _coop_share_ids.append(_x.strip())
    _coop_share = [{"id": _x, "name": _rollen_namen.get(_x, _x)} for _x in _coop_share_ids]
    # Die eigene Adresse zum Weitergeben: der Partner braucht sie zusammen mit dem
    # Schluessel, um hier anfragen zu koennen.
    _coop_eigene_adresse = await link_base_url()
    # Die Mitglieder als eigene, schlichte Liste. Die Vorlage bekommt `guild` nur als
    # Woerterbuch mit id/name/icon (siehe unten) - ein guild.members in der Vorlage laeuft
    # deshalb ins Leere und reisst beim Rendern die ganze Seite mit. Genau das war der
    # Internal Server Error in v1.17.42.
    _coop_members = []
    try:
        _coop_members = sorted(
            ({"id": str(m.id), "name": m.display_name} for m in guild.members if not m.bot),
            key=lambda m: m["name"].lower())[:500]
    except Exception as e:
        print(f"[coop] Mitgliederliste nicht verfuegbar: {e}")
    _coop_key_einmal = request.session.pop("coop_new_key", "")
    _coop_name_einmal = request.session.pop("coop_new_name", "")
    return templates.TemplateResponse("server_config.html", {
        **session(request), "request": request,
        "guild": {"id": str(guild.id), "name": guild.name,
                  "icon": str(guild.icon.url) if guild.icon else None},
        "cfg": cfg, "channels": channels, "embed_channels": embed_channels,
        "role_rules": role_rules, "all_guild_roles": _all_guild_roles,
        # Kooperationen mit fremden Installationen - eigener Abschnitt, eigene Tabelle, die
        # bestehenden Regeln oben bleiben davon unberuehrt.
        "coops": _coops, "coop_share": _coop_share,
        # Ein frisch erzeugter Schluessel wird genau einmal gezeigt und dabei aus der Sitzung
        # genommen: gespeichert ist nur sein Hash, ein zweites Mal gibt es ihn nicht.
        "coop_new_key": _coop_key_einmal, "coop_new_name": _coop_name_einmal,
        # Ein frisch erzeugter Schluessel fuer eine stillgelegte Kooperation wuerde
        # nichts oeffnen - dann wird er auch nicht angezeigt.
        "coop_getrennt": any((d.get("getrennt_at") or "") and d.get("name") == _coop_name_einmal
                             for d in _coops),
        "coop_eigene_adresse": _coop_eigene_adresse, "coop_members": _coop_members,
        "coop_owner_id": str(getattr(guild, "owner_id", "") or ""),
        "role_rule_target_guilds": role_rule_target_guilds,
        "role_rule_target_roles": role_rule_target_roles,
        "role_rules_interval": role_rules_interval,
        "role_rules_autocreate": role_rules_autocreate,
        "role_rules_debug_log": role_rules_debug_log,
        "role_rules_cog_missing": role_rules_cog_missing,
        "roles": roles, "categories": categories,
        # Die Plugins dieser Installation samt dem, was auf DIESEM Server davon angelegt
        # ist. Immer geladen, auch wenn der Reiter ausgeblendet ist: es sind zwei kleine
        # Abfragen, und ein halb gefuellter Kontext waere die unangenehmere Fehlerquelle.
        "plugins_liste": await _plugins_fuer_server(
            guild_id, request.session.get("lang", "de")),
        "token_set": token_set, "saved": saved,
        "active": f"server_{guild_id}",
        "guilds": await _guild_list(request),
        "tab": tab, "error": error, "success": success,
        # Seitentitel in der Sprache der Oberflaeche. tr gibt es in dieser Funktion nicht -
        # der Basiskontext aus session() bringt es erst spaeter dazu -, also wird es hier
        # ueber die Sprache der Sitzung geholt. Das Woerterbuch bleibt als Rueckfall, falls
        # ein Reiter dort steht, aber noch keinen i18n-Text hat.
        "tab_label": get_tr(request.session.get("lang", "de")).get(
            "tab_" + tab, _SERVER_CONFIG_TAB_LABELS.get(tab, _SERVER_CONFIG_TAB_LABELS["config"])),
        "rr_list": rr_list, "cmd_list": cmd_list,
        "leaderboard": lb, "warn_groups": warn_groups,
        "ticket_panels": ticket_panels, "ticket_list": ticket_list, "ga_list": ga_list,
        "poll_list": poll_list,
        "rating_list": rating_list, "ratings_channel_id": ratings_channel_id,
        "ratings_posted": ratings_posted,
        "embed_posts": embed_posts,
        "subs": subs, "twitch_configured": twitch_configured,
        "all_users": all_users, "server_perms": server_perms,
        "server_user_allowed_tabs": server_user_allowed_tabs,
        "server_user_admins": server_user_admins,
        "ist_server_admin": await _ist_server_admin(request, guild_id),
        "server_admin_count": server_admin_count,
        "automod_presets": automod_presets,
        "leveling_channels": leveling_channels,
        "level_roles": level_roles,
        "level_rewards": level_rewards,
        "auto_kick_reminders": auto_kick_reminders,
        "auto_thread_entries": await db_rows(
            "SELECT * FROM auto_thread_channels WHERE guild_id=? ORDER BY id ASC", (str(guild_id),)
        ),
        "auto_delete_entries": await db_rows(
            "SELECT * FROM auto_delete_channels WHERE guild_id=?", (str(guild_id),)
        ),
        "voice_channels": voice_channels,
        "tempvoice_configs": _tempvoice_configs,
        # Die Liste zeigt nur den Ausschnitt; gezaehlt wird ueber alle.
        "vrc_links": _vrc_sichtbar,
        # Fuer die Adresse, die in der VRChat-Welt eingetragen wird - ohne sie stuende dort
        # nur ein Pfad ohne Server davor.
        "base_url": await link_base_url(),
        "vrc_links_gesamt": len(_vrc_links),
        "vrc_links_gefunden": len(_vrc_gefiltert),
        "vrc_suche": _vrc_suche,
        "vrc_pro_seite": _vrc_pro_seite,
        "vrc_seite": _vrc_seite,
        "vrc_seiten": _vrc_seiten,
        "vrc_pending_count": sum(1 for v in _vrc_links if v["status"] != "approved"),
        "vrc_account": _vrc_account,
        "vrc_konten": _vrc_konten,
        "vrc_gewaehlt": _vrc_gewaehlt,
        # Everything else in the tab hangs off a working account, so the template only shows
        # it once there is one - settings that provably cannot do anything yet are noise.
        "vrc_connected": bool(_vrc_account and _vrc_account["vrc_user_id"]),
        "vrc_nickname_default": DEFAULT_VRC_NICKNAME_FORMAT,
        # Without a public address the bot cannot build a member link at all, so the tab says
        # so plainly instead of letting an admin post a panel whose button answers with an
        # error. Normally it is simply the address this dashboard is open at - see
        # link_base_url() - so this is only ever empty on a brand-new install.
        "vrc_link_base": await link_base_url(),
        # Die Standardtexte hinter den leeren Feldern in der Sprache, die DIESER SERVER fuer
        # seinen Bot eingestellt hat (_bot_sprache oben) - nicht in der des Dashboards. Im
        # Feld soll stehen, was tatsaechlich herausgeht, wenn man es leer laesst.
        "bot_sprache": _bot_sprache,
        "bot_sprachen": bot_sprachen(),
        # Vorbelegung der Willkommens- und Austrittsnachricht in der Sprache des Bots -
        # die Texte gehen an Discord-Mitglieder, richten sich also nach bot_lang und nicht
        # nach der Sprache des Dashboards.
        "welcome_message_default": bot_text("welcome_message", _bot_sprache),
        "leave_message_default": bot_text("leave_message", _bot_sprache),
        "vrc_panel_title_default": bot_text("vrc_panel_title", _bot_sprache),
        "vrc_panel_text_default": bot_text("vrc_panel_text", _bot_sprache),
        "vrc_panel_button_default": bot_text("vrc_panel_button", _bot_sprache),
        # Only show the group column when this server actually uses a group - an extra column
        # of dashes tells nobody anything.
        "vrc_group_on": bool((cfg.get("vrc_group_id") or "").strip()),
        "vrc_role_map": _vrc_role_map_rows,
        "vrc_instance_default": bot_text("vrc_instance_message", _bot_sprache),
        "vrc_instance_button_default": bot_text("vrc_instance_button", _bot_sprache),
        "vrc_instance_closed_default": bot_text("vrc_instance_closed_message", _bot_sprache),
        "vrc_instance_title_default": bot_text("vrc_instance_title", _bot_sprache),
        "vrc_instance_closed_title_default": bot_text("vrc_instance_closed_title", _bot_sprache),
        "vrc_instance_count_default": bot_text("vrc_instance_count_label", _bot_sprache),
        "vrc_instance_footer_default": bot_text("vrc_instance_footer", _bot_sprache),
        "vrc_instance_locked_default": bot_text("vrc_instance_locked_message", _bot_sprache),
        "vrc_instance_locked_title_default": bot_text("vrc_instance_locked_title", _bot_sprache),
        "vrc_dm_link_default": bot_text("vrc_dm_link_text", _bot_sprache),
        "vrc_dm_linked_default": bot_text("vrc_dm_linked_text", _bot_sprache),
        "vrc_dm_button_default": bot_text("vrc_dm_button", _bot_sprache),
        # Names for the live example under the format field. A real linked pair if there is
        # one - seeing the format applied to somebody who is actually on the server says more
        # than a made-up name - otherwise a stand-in, so the example is never empty.
        "vrc_example_vrchat": next((v["vrchat_name"] for v in _vrc_links if v["status"] == "approved"),
                                   "AlexInVR"),
        "vrc_example_discord": next((v["member_name"] for v in _vrc_links if v["status"] == "approved"),
                                    "alex"),
        "amp_cfg": amp_cfg, "amp_status": amp_status, "amp_instances": amp_instances,
        "amp_instances_error": amp_instances_error, "amp_connection_error": amp_connection_error,
        "amp_raw_debug": amp_raw_debug,
        "welcome_overlay_presets": _WELCOME_OVERLAY_PRESETS,
        "toggleable_features": _TOGGLEABLE_FEATURES,
        # Eingespielte Plugins ohne serverspezifische Felder - stehen bei den „Angezeigten
        # Funktionen" als eigene Haken, die das Plugin auf diesem Server an-/abschalten.
        "plugin_features": await _plugin_features(guild_id),
        "moderator_restrictable_tabs": _MODERATOR_RESTRICTABLE_TABS,
        "enabled_features": await _get_enabled_features(guild_id),
        "user_allowed_tabs": user_allowed_tabs,
        "plugin_nav": await _plugin_nav(guild_id),
        "scheduled_messages": _scheduled_messages,
        "birthdays": _birthdays,
        # The words that ACTUALLY take effect after parsing, not the raw string - shown back
        # on the tab so an admin can see at a glance what their input turned into (an empty
        # setting falls back to the defaults, which would otherwise be invisible).
        # Die Standardwoerter in der Sprache, die der Bot auf DIESEM Server spricht - sonst
        # zeigt die Seite "!geburtstag" an, waehrend der Bot laengst auf "!birthday" hoert.
        "birthday_triggers": parse_command_triggers(
            cfg.get("birthday_commands") or "", bot_worte("birthday_commands", _bot_sprache)),
        "birthday_delete_words": parse_command_triggers(
            cfg.get("birthday_delete_words") or "",
            bot_worte("birthday_delete_words", _bot_sprache)),
        # Defaults handed to the template so an empty field can show the text that is actually
        # being sent, rather than an empty box next to a bot that clearly answers something.
        "tempvoice_panel_defaults": {
            "title": bot_text("tempvoice_panel_title", _bot_sprache),
            "text": bot_text("tempvoice_panel_text", _bot_sprache),
            "labels": bot_labels(_bot_sprache),
        },
        "birthday_reply_defaults": {
            "saved": bot_text("birthday_reply_saved", _bot_sprache),
            "deleted": bot_text("birthday_reply_deleted", _bot_sprache),
            "error": bot_text("birthday_reply_error", _bot_sprache),
        },
        "events_list": sorted(guild.scheduled_events, key=lambda e: e.start_time),
        "event_reminders": await _event_reminders_by_event(guild_id),
        "event_series": await _event_series_list(guild_id),
    })


# pane-config, pane-leveling, pane-automod and pane-birthday all post to the same
# /servers/{guild_id} route via separate <form>s, one per tab. Each form carries a hidden
# "tab" field so this route only ever writes the keys that tab actually owns — writing every
# key regardless of which form was submitted would silently blank out every OTHER tab's
# settings on every single save (e.g. saving Leveling would reset Auto-Mod/Welcome to empty).
_TAB_TEXT_KEYS = {
    # Config owns exactly one text field: die Sprache, in der der Bot auf diesem Server mit
    # den Mitgliedern spricht. Die uebrigen Karten dieses Reiters (Funktionen an/aus,
    # Sicherung) gehen nicht durch diese Schleife.
    "config": ["bot_lang"],
    "welcome": [
        "welcome_channel", "welcome_message", "leave_channel", "leave_message", "autorole",
        "welcome_card_circle_color", "welcome_card_text_color", "welcome_card_username_color",
        "welcome_card_heading_text", "welcome_card_subtitle_text",
        "welcome_card_avatar_shape", "welcome_card_avatar_position", "welcome_ping_role",
    ],
    "leveling": [
        "level_channel", "leveling_voice_xp_per_min", "leveling_role_mode",
        "leveling_curve_quad", "leveling_curve_linear", "leveling_curve_base",
        "leveling_voice_curve_quad", "leveling_voice_curve_linear", "leveling_voice_curve_base",
    ],
    "automod": [
        "automod_spam_threshold", "automod_spam_window", "automod_timeout_minutes",
        "automod_banned_words", "automod_action", "automod_warn_message",
    ],
    "profile": ["profil_18_role", "profil_inspect_role", "profil_welt_key"],
    "vrclink": ["vrc_account", "vrc_linked_role", "vrc_nickname_format", "vrc_panel_channel",
                "vrc_panel_title", "vrc_panel_text", "vrc_panel_button", "vrc_dm_text",
                "vrc_group_id", "vrc_group_role", "vrc_link_minutes",
                "vrc_role_sync_minutes", "vrc_instance_channel", "vrc_instance_role",
                "vrc_instance_message", "vrc_instance_minutes", "vrc_instance_button",
                "vrc_instance_closed_message", "vrc_instance_delete_after",
                "vrc_instance_title", "vrc_instance_closed_title",
                "vrc_instance_count_label", "vrc_instance_footer",
                "vrc_instance_locked_title", "vrc_instance_locked_message",
                "vrc_dm_link_text", "vrc_dm_linked_text", "vrc_dm_button",
                "vrc_review_channel", "vrc_review_role"],
    "birthday": ["birthday_channel", "birthday_message", "birthday_commands",
                 "birthday_delete_words", "birthday_reply_saved",
                 "birthday_reply_deleted", "birthday_reply_error"],
    # The reminder DMs themselves (offset + message, plural) are a separate list managed via
    # their own add/delete routes below, not a fixed set of form fields - only the required
    # role and the single final kick delay go through the generic per-tab save here.
    "autokick": ["auto_kick_role_id", "auto_kick_kick_hours"],
}
_TAB_CHECKBOX_KEYS = {
    "config": [],
    "welcome": ["welcome_card_enabled"],
    "leveling": ["leveling_enabled", "leveling_voice_enabled"],
    "automod": ["automod_enabled", "automod_links"],
    "birthday": [],
    # vrc_require_ownership defaults to ON when absent, so an existing server keeps the
    # proof it already had - see the read in vrc_public_name().
    "profile": ["profil_enabled", "profil_welt_on"],
    "vrclink": ["vrc_enabled", "vrc_nickname_enabled", "vrc_auto_approve", "vrc_dm_on_join",
                "vrc_require_ownership", "vrc_group_invite", "vrc_auto_invite",
                "vrc_group_kick_on_leave", "vrc_panel_text_on",
                "vrc_require_18", "vrc_review_enabled", "vrc_decision_dm",
                "vrc_instance_cleanup", "vrc_instance_live_count", "vrc_instance_detail"],
    # auto_kick_enabled deliberately NOT here - it needs the previous saved value to detect an
    # off→on transition (see the dedicated handling in server_config_save below), the generic
    # loop below has no way to express that.
    "autokick": [],
}


@web.post("/servers/{guild_id}/features/save")
async def server_features_save(request: Request, guild_id: int):
    # Server-WIDE setting, same for every viewer of this server - the template already hides
    # this card's form from anyone but an admin, but the route itself must refuse it too
    # ("der mod kann die sachen die bei nutzer aus sind wieder an machen" - confirmed live: a
    # granted moderator could POST here directly and rewrite it, even fully restricted via
    # their own allowed_tabs, since that's a separate, per-viewer check this route never made).
    # Server-Admins duerfen das jetzt auch - aber nur fuer ihren eigenen Server, und die
    # Pruefung bleibt hier in der Route: die Vorlage versteckt den Kasten zwar, ein
    # Moderator ohne das Haekchen koennte sonst aber weiterhin direkt hierher schicken.
    if not await _ist_server_admin(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    form = await request.form()
    selected = set(form.getlist("features")) & set(_TOGGLEABLE_FEATURES.keys())
    # Deliberately allowed to be an empty string (every checkbox unticked, hide all optional
    # tabs) - _get_enabled_features() only falls back to "show everything" when the key was
    # NEVER saved at all, not when it was explicitly saved empty.
    await set_guild_config(guild_id, "enabled_features", ",".join(sorted(selected)))

    # Die Plugin-Haken in derselben Maske: angehakt = auf diesem Server angelegt, abgehakt =
    # entfernt. Nur die text-fähigen Plugins kommen überhaupt in die Liste (serverspezifische
    # bleiben beim Anlegen je Server) - gegen genau die wird geprüft, damit ein mitgeschickter
    # fremder Haken nichts bewirkt.
    moeglich = {str(p["id"]): p for p in await _plugin_features(guild_id)}
    gewuenscht = {pid for pid in form.getlist("plugin_an") if pid in moeglich}
    angelegt = await _plugin_angelegt_ids(guild_id)
    for pid, pf in moeglich.items():
        war = pid in angelegt
        soll = pid in gewuenscht
        if soll and not war:
            try:
                await _plugin_zentral_anlegen(guild_id, int(pid))
            except Exception as e:
                print(f"[plugins] Haken-Anlegen {pid} auf {guild_id}: {e}")
        elif war and not soll:
            await _plugin_vom_server(guild_id, int(pid))
    return RedirectResponse(f"/servers/{guild_id}?tab=config&success=Gespeichert", status_code=302)


async def _plugin_angelegt_ids(guild_id) -> set:
    return {str(z["plugin_id"]) for z in await db_rows(
        "SELECT plugin_id FROM plugin_guilds WHERE guild_id=?", (str(guild_id),))}


async def _plugin_zentral_anlegen(guild_id, plugin_id: int) -> None:
    """Ein Plugin mit seinen zentral gesetzten Werten auf einem Server anlegen.

    Die Werte stehen in plugins.werte (einmal gesetzt, gelten für alle Server). Fehlt dort
    etwas, springt der in den Einstellungen hinterlegte Standard ein - deshalb geht das
    Anlegen auch, bevor jemand die Werte das erste Mal angefasst hat.
    """
    zeile = await db_one("SELECT werte FROM plugins WHERE id=?", (plugin_id,))
    try:
        werte_roh = _djson.loads((zeile or {}).get("werte") or "{}")
    except Exception:
        werte_roh = {}
    await _plugin_anwenden(int(guild_id), plugin_id, werte_roh)


async def _plugin_vom_server(guild_id, plugin_id: int) -> None:
    zeile = await db_one("SELECT id FROM plugin_guilds WHERE plugin_id=? AND guild_id=?",
                         (plugin_id, str(guild_id)))
    if zeile:
        await plugin_mod.entfernen(zeile["id"])
        await db_exec("DELETE FROM plugin_guilds WHERE id=?", (zeile["id"],))


@web.post("/servers/{guild_id}")
async def server_config_save(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    raw_tab = str(form.get("tab", "config"))
    tab = raw_tab if raw_tab in _TAB_TEXT_KEYS else "config"

    # Dieselbe Sperre wie beim ANZEIGEN des Reiters, mit derselben Liste, damit die Namen
    # nicht auseinanderlaufen koennen. Bisher galt sie nur fuer GET: ein eingeschraenkter
    # Moderator konnte den Reiter nicht sehen, aber sehr wohl hineinschreiben, indem er das
    # Formular selbst abschickte.
    #
    # Geprueft werden BEIDE Namen: der abgeschickte - das ist der eigentliche Weg vorbei - und
    # der, unter dem am Ende wirklich geschrieben wird. Nur sieben Reiter haben ueberhaupt
    # eigene Textfelder, alle anderen fallen hier auf "config" zurueck; ohne den zweiten Blick
    # schriebe ein auf "Umfragen" beschraenkter Moderator ueber genau diesen Rueckfall die
    # Grundeinstellungen des Servers, die ihm verwehrt sind.
    #
    # Wer nie eingeschraenkt wurde - jeder Admin und jeder normale Moderator - laeuft komplett
    # daran vorbei: _viewer_allowed_tabs() liefert dann None, und nichts an diesem Verhalten
    # aendert sich fuer bestehende Installationen.
    user_allowed_tabs = await _viewer_allowed_tabs(request, guild_id)
    if user_allowed_tabs is not None:
        for _name in (raw_tab, tab):
            if _name in _MODERATOR_RESTRICTABLE_TABS and _name not in user_allowed_tabs:
                return _redirect_no_access(guild_id, user_allowed_tabs)

    # Der Schluessel, mit dem die VRChat-Welt Profile liest, ist das einzige Geheimnis
    # dieser Funktion - und er steht in der Adresse, also in jedem Proxy-Protokoll der Welt.
    # Zwei Dinge muessen deshalb beim Speichern stimmen, nicht erst beim Lesen:
    #
    # Laenge: ohne Mindestmass haette jemand "test" eintragen koennen, und die Adresse waere
    # in Minuten durchprobiert. 20 Zeichen sind die Untergrenze, und nur wenn die Anzeige
    # ueberhaupt eingeschaltet wird - wer sie aus laesst, soll nicht genoetigt werden.
    #
    # Eindeutigkeit: gesucht wird SPAETER ueber den Schluessel, nicht ueber den Server (die
    # Welt kennt keine Server-Kennung). Zwei Server mit demselben Schluessel wuerden also auf
    # dieselbe Zeile zeigen - der eine bekaeme die Profile des anderen zu sehen. Das ist
    # keine Unschoenheit, das waere ein Datenleck zwischen zwei Gemeinschaften.
    if tab == "profile":
        welt_key = str(form.get("profil_welt_key", "")).strip()
        if form.get("profil_welt_on") and len(welt_key) < 20:
            return RedirectResponse(
                f"/servers/{guild_id}?tab=profile&error=Für+die+Anzeige+in+der+Welt+braucht+es"
                f"+einen+Schlüssel+mit+mindestens+20+Zeichen", status_code=302)
        if welt_key:
            fremd = await db_one(
                "SELECT guild_id FROM guild_configs WHERE key='profil_welt_key' "
                "AND value=? AND guild_id<>?", (welt_key, guild_id))
            if fremd:
                return RedirectResponse(
                    f"/servers/{guild_id}?tab=profile&error=Diesen+Schlüssel+benutzt+schon+ein"
                    f"+anderer+Server+dieser+Installation+—+bitte+einen+eigenen+wählen",
                    status_code=302)

    # Channel-valued keys are validated against the guild's own channels before saving -
    # some are resolved later via a global bot.get_channel() (not guild-scoped), so an
    # unvalidated ID here could otherwise make the bot post into a channel in a different
    # guild served by the same token.
    channel_keys = ["welcome_channel", "leave_channel", "birthday_channel", "level_channel",
                    "vrc_panel_channel", "vrc_instance_channel"]
    valid_channel_ids = {str(c.id) for c in guild.text_channels}
    for key in channel_keys:
        value = str(form.get(key, ""))
        if value and value not in valid_channel_ids:
            return RedirectResponse(
                f"/servers/{guild_id}?tab={tab}&error=Ungültiger+Kanal+({key})", status_code=302
            )

    # autorole went through the generic save loop below with no validation at all - unlike the
    # channel keys above, it isn't even guild-scoped-safe by construction (get_role() degrades
    # to a silent no-op for a wrong ID, but a non-numeric value saved via a raw POST would raise
    # an unhandled ValueError in welcome.py's on_member_join for every future join).
    role_keys = ["autorole", "auto_kick_role_id", "vrc_linked_role", "vrc_group_role",
                 "vrc_instance_role", "welcome_ping_role",
                 "profil_18_role", "profil_inspect_role"]
    valid_role_ids = {str(ro.id) for ro in guild.roles if not ro.is_default()}
    for key in role_keys:
        value = str(form.get(key, ""))
        if value and value not in valid_role_ids:
            return RedirectResponse(
                f"/servers/{guild_id}?tab={tab}&error=Ungültige+Rolle+({key})", status_code=302
            )

    # A VRChat group id is checked for shape before it is stored - a typo here would otherwise
    # only surface later as "the bot cannot see this group", which points at the wrong thing.
    _group_id = str(form.get("vrc_group_id", "")).strip()
    if _group_id:
        from vrchat import looks_like_group_id
        if not looks_like_group_id(_group_id):
            return RedirectResponse(
                f"/servers/{guild_id}?tab={tab}&error=Gruppen-ID+muss+mit+grp_+beginnen",
                status_code=302)

    # (form key, min, max, error label)
    numeric_fields = [
        ("automod_spam_threshold", 2, 30, "Spam-Schwellenwert"),
        ("automod_spam_window", 1, 60, "Spam-Zeitfenster"),
        ("automod_timeout_minutes", 1, 40320, "Timeout-Dauer"),  # Discord's max timeout is 28 days
        ("leveling_voice_xp_per_min", 1, 100, "Voice-XP pro Minute"),
        # base must stay >= 1 - with quad=linear=base=0, xp_for_level(level) would always be 0
        # and level_from_xp() would loop forever on any non-negative xp.
        ("leveling_curve_quad", 0, 1000, "Level-Kurve (quadratisch)"),
        ("leveling_curve_linear", 0, 10000, "Level-Kurve (linear)"),
        ("leveling_curve_base", 1, 100000, "Level-Kurve (Basis-XP)"),
        ("leveling_voice_curve_quad", 0, 1000, "Voice-Level-Kurve (quadratisch)"),
        ("leveling_voice_curve_linear", 0, 10000, "Voice-Level-Kurve (linear)"),
        ("leveling_voice_curve_base", 1, 100000, "Voice-Level-Kurve (Basis-XP)"),
        # 720h = 30 days, same generous-but-bounded ceiling as automod_timeout_minutes above -
        # long enough for any realistic grace period, short enough to reject an obvious typo.
        ("auto_kick_kick_hours", 1, 720, "Kick-Frist (Auto-Kick)"),
        # How long a member's personal VRC-Link page stays open. One minute is enough for
        # somebody who is already standing at the keyboard; a day is the sensible ceiling for
        # a link that is, after all, the whole credential.
        ("vrc_link_minutes", 1, 1440, "Gültigkeit des VRC-Link-Links"),
        # 0 = nur beim Verknüpfen, sonst der Abstand zwischen zwei Rollen-Abgleichen.
        ("vrc_role_sync_minutes", 0, 1440, "Abgleich der VRChat-Rollen (Minuten)"),
        # 0 = aus. Eine Anfrage je Server und Durchlauf, deshalb sind kurze Abstände hier
        # vertretbar - anders als bei allem, was pro Mitglied fragt.
        ("vrc_instance_minutes", 0, 1440, "Instanz-Prüfung (Minuten)"),
        ("vrc_instance_delete_after", 0, 1440, "Meldung löschen nach (Minuten)"),
    ]
    for field, lo, hi, label in numeric_fields:
        value = str(form.get(field, "")).strip()
        if value:
            try:
                if not (lo <= int(value) <= hi):
                    raise ValueError
            except ValueError:
                return RedirectResponse(
                    f"/servers/{guild_id}?tab={tab}&error=Ungültiger+Wert+({label})", status_code=302
                )

    # The welcome card canvas is only 800px wide - an unbounded heading/subtitle would run
    # visibly off the edge, so both get a hard length cap here (mirroring numeric_fields'
    # pattern above, just for string length instead of numeric range). This only bounds the RAW
    # template, though - {server}/{user}/{count} can still expand a compliant 60/80-char template
    # well past the canvas width once substituted (a guild name alone can be up to 100 chars), so
    # cogs/welcome.py's _make_card() additionally fits the SUBSTITUTED text to the actual pixel
    # budget at render time (_fit_text()) as the real backstop - this cap is just an early,
    # cheap rejection of an obviously-too-long template, not the only thing preventing overflow.
    # Die Farben der Willkommenskarte gingen als Einzige ungeprueft durch den allgemeinen
    # Text-Loop - anders als Kanaele, Rollen und Textlaengen daruber. Ein krummer Wert
    # ("#GGGGGG" hat sechs Zeichen und sieht fuer eine Laengenpruefung richtig aus) landete
    # so in der Datenbank und machte die Karte bei JEDEM Beitritt zum Notfall-Embed.
    # cogs/welcome.py faengt das inzwischen ab und nimmt dann Weiss - aber still Weiss zu
    # bekommen, wo man eine Farbe gewaehlt hat, ist keine Antwort: hier wird es gesagt.
    color_fields = [
        ("welcome_card_circle_color", "Rahmenfarbe"),
        ("welcome_card_text_color", "Textfarbe"),
        ("welcome_card_username_color", "Namensfarbe"),
    ]
    for field, label in color_fields:
        wert = str(form.get(field, "")).strip()
        if wert and not _HEX_COLOR_RE.match(wert):
            return RedirectResponse(
                f"/servers/{guild_id}?tab={tab}&error=Ungültige+Farbe+({label})",
                status_code=302,
            )

    text_length_fields = [
        ("welcome_card_heading_text", 60, "Überschrift-Text"),
        ("welcome_card_subtitle_text", 80, "Untertitel-Text"),
    ]
    for field, max_len, label in text_length_fields:
        if len(str(form.get(field, ""))) > max_len:
            return RedirectResponse(
                f"/servers/{guild_id}?tab={tab}&error=Zu+langer+Wert+({label})", status_code=302
            )

    if tab == "autokick" and form.get("auto_kick_enabled"):
        # Every OTHER required-together-with-"enabled" case in this route (channel_keys,
        # role_keys above) only rejects an INVALID value, not a genuinely EMPTY one - correct
        # for those, since an empty channel/role there just means "not using that optional
        # feature". Here an empty role/kick-hours with the checkbox ticked would instead
        # silently do nothing at all: cogs/auto_kick.py's _get_config() already fails safe and
        # no-ops without both, so nothing crashes, but the admin would see the checkbox checked
        # and quietly get no reminders or kicks ever, with no error anywhere telling them why -
        # reject up front instead, before anything gets saved. kick_hours is normally always
        # pre-filled by the template's own default and has no "clear it" affordance in the UI
        # (unlike the role dropdown's empty placeholder option), so this half is defense in
        # depth against a hand-crafted request more than something the rendered form itself
        # can trigger - kept for the same reason the role check exists, not because it's
        # equally reachable by accident.
        if not str(form.get("auto_kick_role_id", "")).strip():
            return RedirectResponse(
                f"/servers/{guild_id}?tab={tab}&error=Bitte+eine+Rolle+für+Auto-Kick+auswählen", status_code=302
            )
        if not str(form.get("auto_kick_kick_hours", "")).strip():
            return RedirectResponse(
                f"/servers/{guild_id}?tab={tab}&error=Bitte+eine+Kick-Frist+für+Auto-Kick+angeben", status_code=302
            )

    for key in _TAB_TEXT_KEYS[tab]:
        await set_guild_config(guild_id, key, str(form.get(key, "")))
    for key in _TAB_CHECKBOX_KEYS[tab]:
        await set_guild_config(guild_id, key, "1" if form.get(key) else "0")
    if tab == "welcome":
        # File uploads can't go through the generic text-key loop above (form.get() would
        # return the UploadFile object itself, not a string) - handled separately here, only
        # reachable on the welcome tab's form which is the only one with enctype=multipart/
        # form-data. Same "leave untouched unless a new file is uploaded, explicit checkbox to
        # actually clear it" convention as the SMTP password field and the embed image feature.
        if form.get("remove_welcome_card_bg"):
            await set_guild_config(guild_id, "welcome_card_bg_image", "")
        else:
            try:
                new_bg = await _read_welcome_bg_upload(form.get("welcome_card_bg_image"))
            except ValueError as e:
                return RedirectResponse(f"/servers/{guild_id}?tab={tab}&error={e}", status_code=302)
            if new_bg is not None:
                await set_guild_config(guild_id, "welcome_card_bg_image", new_bg)
        try:
            new_overlay = await _read_welcome_overlay_upload(form.get("welcome_card_overlay_image"))
        except ValueError as e:
            return RedirectResponse(f"/servers/{guild_id}?tab={tab}&error={e}", status_code=302)
        if new_overlay is not None:
            # A freshly uploaded file always wins over the preset dropdown, same precedence as
            # the background image - and replaces whatever preset was active before, if any.
            await set_guild_config(guild_id, "welcome_card_overlay_image", new_overlay)
            await set_guild_config(guild_id, "welcome_card_overlay_preset", "")
        else:
            explicit, image_b64, marker = await _resolve_welcome_overlay_choice(
                str(form.get("welcome_card_overlay_choice", ""))
            )
            if explicit:
                await set_guild_config(guild_id, "welcome_card_overlay_image", image_b64)
                await set_guild_config(guild_id, "welcome_card_overlay_preset", marker)
    if tab == "leveling":
        # Multi-select, needs form.getlist() - can't go through the generic single-value loop above.
        leveling_channels = ",".join(c for c in form.getlist("leveling_channels") if c in valid_channel_ids)
        await set_guild_config(guild_id, "leveling_channels", leveling_channels)
    if tab == "autokick":
        # Only members who join AFTER this is turned on are ever subject to it (explicit
        # request - avoids sweeping up existing untagged members the instant this is enabled).
        # That means the "on" timestamp has to be tracked and only refreshed on a genuine
        # off→on transition, never on a save that just tweaks the role/kick delay while already
        # on - otherwise every settings tweak would silently exempt everyone who joined before
        # that particular save.
        was_enabled = await get_guild_config(guild_id, "auto_kick_enabled") == "1"
        now_enabled = bool(form.get("auto_kick_enabled"))
        if now_enabled and not was_enabled:
            await set_guild_config(
                guild_id, "auto_kick_enabled_at",
                datetime.datetime.now(datetime.timezone.utc).isoformat(),
            )
        await set_guild_config(guild_id, "auto_kick_enabled", "1" if now_enabled else "0")
    return RedirectResponse(f"/servers/{guild_id}?tab={tab}&saved=true", status_code=303)


# ── Auto-Kick reminders ──────────────────────────────────────────────────────
# One or more DM reminders at admin-configured offsets after joining, leading up to the single
# kick delay saved via the generic tab form above - user-requested ("mach das so das man mehrer
# zeiten einstelen kann") after the first version only supported one fixed warning.

@web.post("/servers/{guild_id}/auto-kick/reminders/add")
async def auto_kick_reminder_add(request: Request, guild_id: int, hours: str = Form(...), message: str = Form(...)):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    message = message.strip()
    if not message:
        return RedirectResponse(f"/servers/{guild_id}?tab=autokick&error=Nachricht+erforderlich", status_code=302)
    # Discord's hard limit for a normal (non-embed) message is 2000 characters. Unchecked, a
    # too-long reminder would fail on every single send - and completely silently: cogs/
    # auto_kick.py's _remind_if_needed() catches discord.HTTPException with a bare `pass`
    # (deliberately, so a member with DMs closed doesn't get retried forever) and marks the
    # reminder as sent regardless of whether it actually went out, so a too-long message would
    # never surface anywhere, for any member, ever - same bug class already fixed for custom
    # commands' response text and giveaway prize text elsewhere in this project.
    #
    # Capped well under 2000, not just barely under it - {server} alone can grow by up to ~92
    # characters once substituted with a real (up to 100-char) server name, {user} a further
    # ~15 as a real mention. A first attempt at this cap used 1900, which still isn't safe: a
    # message using BOTH placeholders once each can grow by ~107, landing at ~2007 - over the
    # limit despite the "margin". 1850 leaves real headroom for that combination instead of
    # just barely missing it - same "leave a safety margin for variable substitution" principle
    # already applied to ticket panel descriptions elsewhere in this project, just computed
    # more carefully here after the first pass undercounted it.
    if len(message) > 1850:
        return RedirectResponse(f"/servers/{guild_id}?tab=autokick&error=Nachricht+zu+lang+(max.+1850+Zeichen)", status_code=302)
    try:
        hours_int = int(hours)
        if not (1 <= hours_int <= 720):
            raise ValueError
    except ValueError:
        return RedirectResponse(f"/servers/{guild_id}?tab=autokick&error=Ungültige+Stundenzahl", status_code=302)
    await db_exec(
        "INSERT INTO auto_kick_reminders (guild_id, hours, message) VALUES (?,?,?)",
        (str(guild_id), hours_int, message),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=autokick&success=Erinnerung+hinzugefügt", status_code=303)


@web.post("/servers/{guild_id}/auto-kick/reminders/delete/{reminder_id}")
async def auto_kick_reminder_delete(request: Request, guild_id: int, reminder_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    await db_exec(
        "DELETE FROM auto_kick_reminders WHERE id=? AND guild_id=?", (reminder_id, str(guild_id))
    )
    # auto_kick_reminders.id is never reused (AUTOINCREMENT), so leaving these rows behind
    # couldn't cause a future reminder to wrongly inherit "already sent" tracking - but they'd
    # otherwise just sit there forever with nothing left to reference, pure leftover data for
    # a reminder that no longer exists (user-requested cleanup, "daten reste loss werden").
    await db_exec(
        "DELETE FROM auto_kick_sent WHERE guild_id=? AND reminder_id=?", (str(guild_id), reminder_id)
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=autokick&success=Erinnerung+entfernt", status_code=303)


# ── Auto-Mod word-list presets ──────────────────────────────────────────────────

@web.post("/servers/{guild_id}/automod-presets/create")
async def automod_preset_create(request: Request, guild_id: int, label: str = Form(...), words: str = Form(...)):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    label = label.strip()
    words = words.strip()
    if not label or not words:
        return RedirectResponse(f"/servers/{guild_id}?tab=automod&error=Name+und+Wörter+erforderlich", status_code=302)
    await db_exec(
        "INSERT INTO automod_word_presets (guild_id, label, words) VALUES (?,?,?)",
        (str(guild_id), label, words),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=automod&success=Kategorie+erstellt", status_code=303)


@web.post("/servers/{guild_id}/automod-presets/edit/{preset_id}")
async def automod_preset_edit(request: Request, guild_id: int, preset_id: int, label: str = Form(...), words: str = Form(...)):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    label = label.strip()
    words = words.strip()
    if not label or not words:
        return RedirectResponse(f"/servers/{guild_id}?tab=automod&error=Name+und+Wörter+erforderlich", status_code=302)
    await db_exec(
        "UPDATE automod_word_presets SET label=?, words=? WHERE id=? AND guild_id=?",
        (label, words, preset_id, str(guild_id)),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=automod&success=Kategorie+aktualisiert", status_code=303)


@web.post("/servers/{guild_id}/automod-presets/delete/{preset_id}")
async def automod_preset_delete(request: Request, guild_id: int, preset_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    await db_exec(
        "DELETE FROM automod_word_presets WHERE id=? AND guild_id=?", (preset_id, str(guild_id))
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=automod&success=Kategorie+gelöscht", status_code=303)


# ── Level roles ──────────────────────────────────────────────────────────────

async def _retroactive_level_role_sync(guild_id: int, level_int: int):
    # A newly added level-role should also reach members who already qualify, not just show up
    # on their next level-up - otherwise the "catches up on skipped levels" guarantee only holds
    # going forward. Runs as a background task (see call site) so adding a role doesn't block the
    # dashboard on however many Discord API calls a big member list turns into.
    b = bot._bot_for_guild(guild_id)
    if not b:
        return
    cog = b.get_cog("Leveling")
    guild = b.get_guild(guild_id)
    if not cog or not guild:
        return
    rows = await db_rows(
        "SELECT user_id FROM levels WHERE guild_id=? AND (level>=? OR voice_level>=?)",
        (guild_id, level_int, level_int),
    )
    for row in rows:
        member = guild.get_member(row["user_id"])
        if member:
            await cog._sync_level_roles(member)


@web.post("/servers/{guild_id}/level-roles/add")
async def level_role_add(request: Request, guild_id: int, level: str = Form(...), role_id: str = Form(...)):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    valid_role_ids = {str(ro.id) for ro in guild.roles if not ro.is_default()}
    if role_id not in valid_role_ids:
        return RedirectResponse(f"/servers/{guild_id}?tab=leveling&error=Ungültige+Rolle", status_code=302)
    try:
        level_int = int(level)
        if not (1 <= level_int <= 1000):
            raise ValueError
    except ValueError:
        return RedirectResponse(f"/servers/{guild_id}?tab=leveling&error=Ungültiges+Level", status_code=302)
    # A bare `except Exception` around the INSERT used to stand in for "level already has a
    # role" (the UNIQUE(guild_id, level) constraint) - too broad, since it would misattribute
    # any other, unrelated DB failure as "already assigned" too. Checked explicitly instead.
    if await db_one("SELECT 1 FROM level_roles WHERE guild_id=? AND level=?", (str(guild_id), level_int)):
        return RedirectResponse(
            f"/servers/{guild_id}?tab=leveling&error=Für+dieses+Level+ist+schon+eine+Rolle+vergeben",
            status_code=302,
        )
    await db_exec(
        "INSERT INTO level_roles (guild_id, level, role_id) VALUES (?,?,?)",
        (str(guild_id), level_int, role_id),
    )
    asyncio.create_task(_retroactive_level_role_sync(guild_id, level_int))
    return RedirectResponse(f"/servers/{guild_id}?tab=leveling&success=Level-Rolle+hinzugefügt", status_code=303)


@web.post("/servers/{guild_id}/level-roles/delete/{role_row_id}")
async def level_role_delete(request: Request, guild_id: int, role_row_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    await db_exec(
        "DELETE FROM level_roles WHERE id=? AND guild_id=?", (role_row_id, str(guild_id))
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=leveling&success=Level-Rolle+entfernt", status_code=303)


# ── Level rewards ────────────────────────────────────────────────────────────
# Free-text prizes (Discord Nitro, a game key, a subscription, ...) tied to a level - purely
# informational, the bot only announces them, fulfillment is always manual/off-platform.

@web.post("/servers/{guild_id}/level-rewards/add")
async def level_reward_add(request: Request, guild_id: int, level: str = Form(...), reward: str = Form(...)):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    reward = reward.strip()
    if not reward:
        return RedirectResponse(f"/servers/{guild_id}?tab=leveling&error=Belohnung+erforderlich", status_code=302)
    if len(reward) > 1000:
        # Goes straight into an embed field value in _announce_levelup() - Discord's hard limit
        # there is 1024 characters. That's already caught by that function's own try/except (it
        # would just log and silently skip the whole level-up announcement, not crash), but
        # rejecting it here up front matches the maxlength on the form field and gives the
        # admin an actual error instead of a level-up that silently never announces again.
        return RedirectResponse(f"/servers/{guild_id}?tab=leveling&error=Belohnung+zu+lang+(max.+1000+Zeichen)", status_code=302)
    try:
        level_int = int(level)
        if not (1 <= level_int <= 1000):
            raise ValueError
    except ValueError:
        return RedirectResponse(f"/servers/{guild_id}?tab=leveling&error=Ungültiges+Level", status_code=302)
    # Same fix as level_role_add above: an explicit existence check instead of a bare
    # `except Exception` standing in for the UNIQUE(guild_id, level) constraint, so an
    # unrelated DB failure can't get misreported as "already assigned".
    if await db_one("SELECT 1 FROM level_rewards WHERE guild_id=? AND level=?", (str(guild_id), level_int)):
        return RedirectResponse(
            f"/servers/{guild_id}?tab=leveling&error=Für+dieses+Level+ist+schon+eine+Belohnung+vergeben",
            status_code=302,
        )
    await db_exec(
        "INSERT INTO level_rewards (guild_id, level, reward) VALUES (?,?,?)",
        (str(guild_id), level_int, reward),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=leveling&success=Belohnung+hinzugefügt", status_code=303)


@web.post("/servers/{guild_id}/level-rewards/delete/{reward_row_id}")
async def level_reward_delete(request: Request, guild_id: int, reward_row_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    await db_exec(
        "DELETE FROM level_rewards WHERE id=? AND guild_id=?", (reward_row_id, str(guild_id))
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=leveling&success=Belohnung+entfernt", status_code=303)


# ── Reset a member's XP ──────────────────────────────────────────────────────
# Wipes the whole row (chat + voice XP/level, message/voice-minute counters) - unlike
# /setxp there's no way to reset just one track from the dashboard, matching how this is
# presented in the leaderboard table as one combined "remove this member" action.

@web.post("/servers/{guild_id}/levels/delete/{user_id}")
async def levels_delete(request: Request, guild_id: int, user_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/?error=Keine+Berechtigung", status_code=302)
    await db_exec(
        "DELETE FROM levels WHERE user_id=? AND guild_id=?", (user_id, guild_id)
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=leveling&success=XP+zurückgesetzt", status_code=303)


# ── Ticket Panels ────────────────────────────────────────────────────────────

def _parse_ticket_blocks(raw) -> list:
    """A ticket_panels.description/ticket_message value is either a legacy plain string
    (pre-dates the multi-embed "+" feature - treated as a single block) or a JSON array of
    block strings, each of which becomes its OWN Discord embed when sent ("es ist bewusst zwei
    einbettungen ... wenn ich bei den text + mache das es auch eine neuen einbettung ist" -
    explicit user request for "+" to add a genuinely separate embed, not just another line
    inside the same one). Always returns a list (possibly empty) - never raises on malformed
    JSON, a plain non-list value, or a list containing non-string items."""
    if not raw:
        return []
    try:
        data = _djson.loads(raw)
        if isinstance(data, list) and all(isinstance(b, str) for b in data):
            return [b for b in data if b.strip()]
    except (ValueError, TypeError):
        pass
    return [raw]


def _build_panel_embeds(name: str, emoji: str, description_raw) -> list:
    """One discord.Embed per block (see _parse_ticket_blocks) - only the first carries the
    panel's title/emoji, the rest are plain description-only cards. Capped at 10, Discord's own
    hard limit on embeds per message (also enforced at save time in tickets_panel_update, this
    is just defense in depth against stale/malformed data)."""
    blocks = _parse_ticket_blocks(description_raw) or ["Klicke unten um ein Ticket zu öffnen."]
    embeds = []
    for i, block in enumerate(blocks[:10]):
        e = discord.Embed(description=block, color=0x7C3AED)
        if i == 0:
            e.title = f"{emoji} {name}"
        embeds.append(e)
    return embeds


@web.post("/servers/{guild_id}/tickets/panels/create")
async def tickets_panel_create(request: Request, guild_id: int, name: str = Form(...)):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    name = name.strip()
    if not name:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Name+erforderlich", status_code=302)
    if len(name) > 100:
        # The name ends up as (part of) a Discord embed title ("{emoji} {name}") when the
        # panel is published - Discord's hard limit there is 256 characters, and until now
        # nothing enforced any limit here at all. A too-long name wouldn't just look bad, it
        # would make /publish's channel.send() raise and (before this fix) crash the whole
        # request with an unhandled 500 instead of a friendly error.
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Name+zu+lang+(max.+100+Zeichen)", status_code=302)
    await db_exec(
        "INSERT INTO ticket_panels (guild_id, name, button_label, description, ticket_message, emoji) VALUES (?,?,?,?,?,?)",
        (guild_id, name, "Ticket öffnen",
         _djson.dumps(["Klicke unten um ein Ticket zu öffnen."]),
         _djson.dumps(["Beschreibe dein Anliegen und wir helfen dir so schnell wie möglich."]), "🎫"),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets&success=Panel+erstellt", status_code=302)


@web.post("/servers/{guild_id}/tickets/panels/{panel_id}/update")
async def tickets_panel_update(request: Request, guild_id: int, panel_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    name = form.get("name", "")
    button_label = form.get("button_label", "Ticket öffnen")
    close_button_label = form.get("close_button_label", "Ticket schließen")
    emoji = form.get("emoji", "🎫")
    support_role_id = form.get("support_role_id", "")
    category_id = form.get("category_id", "")
    archive_category_id = form.get("archive_category_id", "")
    # Gespraechsverlauf beim Schliessen mitschreiben. Standard aus - siehe die Migration.
    transcript = 1 if form.get("transcript") else 0
    # Eigener Kanal fuer die Mitschriften; leer heisst weiterhin der normale Log-Kanal.
    transcript_channel_id = (form.get("transcript_channel_id") or "").strip()
    # Ohne Haken gilt die Grenze je Kategorie: ein offenes Verification-Ticket sperrt keine
    # Meldung mehr. Mit Haken wie frueher - ein Anliegen nach dem anderen.
    ein_ticket_gesamt = 1 if form.get("ein_ticket_gesamt") else 0
    # Each is a LIST of blocks now, one <textarea> per block in the form - "+" adds a genuinely
    # separate Discord embed, not just another line inside the same one ("es ist bewusst zwei
    # einbettungen ... wenn ich bei den text + mache das es auch eine neuen einbettung ist").
    # An earlier "+"-addable-LINES version (v1.14.57/59) turned out to mangle any already
    # richly formatted, multi-paragraph text pasted into a single block (every one of its own
    # newlines became a separate row) - each block here is its own free-form multi-line
    # textarea, shown/edited exactly as saved, only the block BOUNDARY is "+"-controlled.
    # ticket_message is independent of description (added right after, "das mann in den tiket
    # eine eigene nachricht verfassen kann") - previously the SAME description text was reused
    # verbatim inside every newly created ticket (cogs/tickets.py's _create_ticket), now it's
    # its own field so a long panel-advertisement text doesn't have to repeat inside the ticket.
    description_blocks = [b.strip() for b in form.getlist("description_block") if b.strip()]
    ticket_message_blocks = [b.strip() for b in form.getlist("ticket_message_block") if b.strip()]
    if support_role_id and support_role_id not in {str(ro.id) for ro in guild.roles}:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Ungültige+Rolle", status_code=302)
    if category_id and category_id not in {str(c.id) for c in guild.categories}:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Ungültige+Kategorie", status_code=302)
    if archive_category_id and archive_category_id not in {str(c.id) for c in guild.categories}:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Ungültige+Archiv-Kategorie", status_code=302)
    # Ein Kanal von einem anderen Server waere beim Schliessen nicht aufloesbar - die
    # Mitschrift fiele dann still aus, und niemand wuesste warum.
    if transcript_channel_id and transcript_channel_id not in {
            str(c.id) for c in guild.text_channels}:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=tickets&error=Ungültiger+Mitschrift-Kanal",
            status_code=302)
    if len(name.strip()) > 100:
        # Same reasoning as tickets_panel_create - ends up in the embed title.
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Name+zu+lang+(max.+100+Zeichen)", status_code=302)
    if len(button_label.strip()) > 80:
        # Discord's own hard limit for a button's label - exceeding it makes ch.send()/msg.edit()
        # raise, which (before this fix) would have crashed /publish's request with an
        # unhandled 500 instead of a friendly error.
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Button-Text+zu+lang+(max.+80+Zeichen)", status_code=302)
    if len(close_button_label.strip()) > 80:
        # Same Discord button-label limit as above, for the in-ticket close button.
        return RedirectResponse(
            f"/servers/{guild_id}?tab=tickets&error=Schließen-Button-Text+zu+lang+(max.+80+Zeichen)", status_code=302
        )
    # Discord's own hard cap on embeds per single message - a manually crafted POST could
    # otherwise submit more "+" blocks than the UI itself ever lets you add, which would make
    # every future channel.send(embeds=...) for this panel raise (caught, but with no
    # obvious cause for the admin - same reasoning as the per-block length checks below).
    if len(description_blocks) > 10:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Zu+viele+Beschreibungs-Embeds+(max.+10)", status_code=302)
    if len(ticket_message_blocks) > 10:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Zu+viele+Embeds+in+der+Ticket-Nachricht+(max.+10)", status_code=302)
    if any(len(b) > 3900 for b in description_blocks):
        # Each block becomes its OWN embed's description now - Discord's hard limit per embed
        # description is 4096 characters, kept at the same 3900-character cushion as before the
        # description/ticket_message split (this field carries no placeholder substitution).
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Ein+Beschreibungs-Embed+ist+zu+lang+(max.+3900+Zeichen)", status_code=302)
    if any(len(b) > 3900 for b in ticket_message_blocks):
        # Same per-embed 4096-character hard limit, cushioned to 3900 to leave room for
        # {user}/{server} placeholder substitution growth (cogs/tickets.py's
        # _fill_ticket_placeholders, applied per block at send time - can only ever GROW a
        # block, never shrink it). A too-long block wouldn't break /publish (that route doesn't
        # use this field at all), it would instead make channel.send() fail silently for every
        # future ticket creation from this panel - already caught by _create_ticket's own broad
        # try/except (cleanup + a generic "couldn't create ticket" message), but with no way for
        # the admin to tell WHY from that message alone. Rejecting it here is better than a
        # mystery failure at every ticket open attempt.
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Ein+Embed+in+der+Ticket-Nachricht+ist+zu+lang+(max.+3900+Zeichen)", status_code=302)
    panel_before = await db_one("SELECT * FROM ticket_panels WHERE id=? AND guild_id=?", (panel_id, guild_id))
    new_name = name.strip()
    new_label = button_label.strip() or "Ticket öffnen"
    new_close_label = close_button_label.strip() or "Ticket schließen"
    new_emoji = emoji.strip() or "🎫"
    new_description = _djson.dumps(description_blocks)
    new_ticket_message = _djson.dumps(ticket_message_blocks)
    await db_exec(
        "UPDATE ticket_panels SET name=?, button_label=?, close_button_label=?, description=?, ticket_message=?, emoji=?, "
        "support_role_id=?, category_id=?, archive_category_id=?, transcript=?, "
        "transcript_channel_id=?, ein_ticket_gesamt=? WHERE id=? AND guild_id=?",
        (new_name, new_label, new_close_label, new_description, new_ticket_message, new_emoji,
         support_role_id, category_id, archive_category_id, transcript,
         transcript_channel_id, ein_ticket_gesamt, panel_id, guild_id),
    )
    # A published panel's button/embed lives on an already-sent Discord message - saving name/
    # button_label/emoji/description here only touched the DB row until now, so the dashboard
    # showed the new values as "saved" while the live message kept showing the stale ones. If
    # the panel is currently published, edit the live message in place to match.
    if panel_before and panel_before.get("status") == "published" and panel_before.get("channel_id") and panel_before.get("message_id"):
        b = bot._bot_for_guild(guild_id)
        if b:
            try:
                ch = b.get_channel(int(panel_before["channel_id"]))
                if ch:
                    msg = await ch.fetch_message(int(panel_before["message_id"]))
                    embeds = _build_panel_embeds(new_name, new_emoji, new_description)
                    view = _TicketView(panel_id, new_label, new_emoji,
                                       await _panel_optionen(panel_id),
                                       await _tt(guild_id, "select_placeholder"))
                    await msg.edit(embeds=embeds, view=view)
                    b.add_view(view)
            except Exception:
                pass
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets&success=Panel+gespeichert", status_code=302)


async def _panel_nachricht_auffrischen(guild_id: int, panel_id: int) -> None:
    """Die bereits abgeschickte Panel-Nachricht an den aktuellen Stand anpassen.

    Ein veroeffentlichtes Panel haengt an einer Discord-Nachricht, die irgendwann einmal
    gesendet wurde. Wer einen Eintrag hinzufuegt oder loescht, aendert damit zunaechst nur
    die Datenbank - im Kanal stuende weiter die alte Auswahl, und ein geloeschter Eintrag
    liesse sich dort weiter anklicken. Deshalb nach jeder Aenderung an den Eintraegen.

    Jeder Fehler bleibt hier: die Nachricht kann geloescht, der Kanal weg oder die
    Berechtigung entzogen sein. Nichts davon ist ein Grund, das Speichern scheitern zu
    lassen - die Eintraege sind gesichert, nur die Anzeige hinkt dann hinterher.
    """
    panel = await db_one("SELECT * FROM ticket_panels WHERE id=? AND guild_id=?",
                         (panel_id, guild_id))
    if not panel or panel.get("status") != "published":
        return
    if not (panel.get("channel_id") and panel.get("message_id")):
        return
    b = bot._bot_for_guild(guild_id)
    if not b:
        return
    try:
        ch = b.get_channel(int(panel["channel_id"]))
        if not ch:
            return
        msg = await ch.fetch_message(int(panel["message_id"]))
        view = _TicketView(
            panel_id,
            panel.get("button_label") or await _tt(guild_id, "open_btn"),
            panel.get("emoji") or "🎫",
            await _panel_optionen(panel_id),
            await _tt(guild_id, "select_placeholder"))
        await msg.edit(view=view)
        b.add_view(view)
    except Exception as e:
        print(f"[Tickets] Panel-Nachricht {panel_id} nicht aufgefrischt: {e}")


@web.post("/servers/{guild_id}/tickets/panels/{panel_id}/options/create")
async def tickets_option_create(request: Request, guild_id: int, panel_id: int):
    """Einen Auswahleintrag anlegen."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    # Das Panel muss zu DIESEM Server gehoeren - sonst liesse sich ueber eine erratene
    # Panel-Nummer ein Eintrag an einem fremden Panel anlegen.
    panel = await db_one("SELECT id FROM ticket_panels WHERE id=? AND guild_id=?",
                         (panel_id, guild_id))
    if not panel:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Panel+nicht+gefunden",
                                status_code=302)
    # Discord zeigt hoechstens 25 Eintraege in einer Auswahlliste. Was darueber hinausgeht,
    # waere unsichtbar - besser gleich sagen, als es still zu verschlucken.
    vorhanden = await db_rows(
        "SELECT id FROM ticket_panel_options WHERE panel_id=?", (panel_id,))
    if len(vorhanden or []) >= 25:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=tickets&error=" + urllib.parse.quote_plus(
                "Mehr als 25 Einträge zeigt Discord in einer Auswahlliste nicht an."),
            status_code=302)
    form = await request.form()
    # "neu_label", weil das Anlegen inzwischen im selben Formular steckt wie die
    # bestehenden Eintraege - "label" allein gehoert dort einem von ihnen. Der alte
    # Name bleibt als Rueckfall, damit ein offener Browser-Tab mit der alten Seite
    # weiterhin funktioniert.
    label = " ".join((form.get("neu_label") or form.get("label") or "").split())[:100]
    if not label:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=tickets&error=Beschriftung+fehlt", status_code=302)
    # Ans Ende, damit ein neuer Eintrag die bestehende Reihenfolge nicht durcheinanderbringt.
    letzte = await db_one(
        "SELECT MAX(sortierung) AS m FROM ticket_panel_options WHERE panel_id=?", (panel_id,))
    await db_exec(
        "INSERT INTO ticket_panel_options (panel_id, label, sortierung) VALUES (?,?,?)",
        (panel_id, label, ((letzte["m"] if letzte and letzte["m"] is not None else 0) + 1)))
    await _panel_nachricht_auffrischen(guild_id, panel_id)
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets&success=Eintrag+angelegt",
                            status_code=302)


@web.post("/servers/{guild_id}/tickets/panels/{panel_id}/options/save")
async def tickets_options_save(request: Request, guild_id: int, panel_id: int):
    """Alle Auswahleintraege eines Panels auf einmal speichern.

    Vorher hatte jeder Eintrag seinen eigenen Knopf. Wer vier Kategorien einrichtete,
    musste viermal speichern und landete jedes Mal wieder oben in der Gesamtuebersicht -
    gemeldet aus der Community ("der wirft einen immer wieder in die gesamt übersicht
    wenn man ein multi ticket post einrichten will").

    Die Felder heissen label_<id>, emoji_<id> und so weiter. Welche Eintraege ueberhaupt
    dabei sind, sagen die mitgeschickten option_id-Werte - nicht die Feldnamen, die
    durchzugehen hiesse, dem Formular zu glauben, welche Zeilen es gibt.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    panel = await db_one("SELECT id FROM ticket_panels WHERE id=? AND guild_id=?",
                         (panel_id, guild_id))
    if not panel:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Panel+nicht+gefunden",
                                status_code=302)
    form = await request.form()

    # Nur Eintraege, die wirklich zu diesem Panel gehoeren. Eine erratene Nummer im
    # Formular darf keinen fremden Eintrag umschreiben.
    echte = {str(r["id"]) for r in (await db_rows(
        "SELECT id FROM ticket_panel_options WHERE panel_id=?", (panel_id,)) or [])}
    gewuenscht = [x for x in form.getlist("option_id") if str(x) in echte]

    rollen = {str(ro.id) for ro in guild.roles}
    kategorien = {str(c.id) for c in guild.categories}
    gespeichert = 0
    for oid in gewuenscht:
        label = " ".join((form.get(f"label_{oid}") or "").split())[:100]
        if not label:
            # Eine leere Beschriftung waere ein Eintrag, den man in der Auswahlliste
            # nicht lesen kann. Die uebrigen trotzdem speichern, statt alles abzulehnen.
            continue
        description = " ".join((form.get(f"description_{oid}") or "").split())[:100]
        emoji = (form.get(f"emoji_{oid}") or "").strip()[:8]
        support_role_id = (form.get(f"support_role_id_{oid}") or "").strip()
        category_id = (form.get(f"category_id_{oid}") or "").strip()
        ticket_message = (form.get(f"ticket_message_{oid}") or "").strip()[:3900]
        # Dieselben Pruefungen wie beim einzelnen Speichern: eine Rolle oder Kategorie
        # von einem anderen Server waere beim Ticketanlegen nicht aufloesbar.
        if support_role_id and support_role_id not in rollen:
            return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Ungültige+Rolle",
                                    status_code=302)
        if category_id and category_id not in kategorien:
            return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Ungültige+Kategorie",
                                    status_code=302)
        await db_exec(
            "UPDATE ticket_panel_options SET label=?, description=?, emoji=?, "
            "support_role_id=?, category_id=?, ticket_message=? WHERE id=? AND panel_id=?",
            (label, description, emoji, support_role_id, category_id, ticket_message,
             int(oid), panel_id))
        gespeichert += 1
    await _panel_nachricht_auffrischen(guild_id, panel_id)
    return RedirectResponse(
        f"/servers/{guild_id}?tab=tickets&success=" + urllib.parse.quote_plus(
            f"{gespeichert} Eintrag(e) gespeichert"), status_code=302)


@web.post("/servers/{guild_id}/tickets/panels/{panel_id}/options/{option_id}/update")
async def tickets_option_update(request: Request, guild_id: int, panel_id: int,
                                option_id: int):
    """Einen Auswahleintrag aendern."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    panel = await db_one("SELECT id FROM ticket_panels WHERE id=? AND guild_id=?",
                         (panel_id, guild_id))
    if not panel:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Panel+nicht+gefunden",
                                status_code=302)
    form = await request.form()
    label = " ".join((form.get("label") or "").split())[:100]
    if not label:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=tickets&error=Beschriftung+fehlt", status_code=302)
    # Discord schneidet beides hart ab; hier begrenzen heisst, dass im Dashboard steht, was
    # auch im Kanal ankommt.
    description = " ".join((form.get("description") or "").split())[:100]
    emoji = (form.get("emoji") or "").strip()[:8]
    support_role_id = (form.get("support_role_id") or "").strip()
    category_id = (form.get("category_id") or "").strip()
    ticket_message = (form.get("ticket_message") or "").strip()[:3900]
    # Dieselben Pruefungen wie beim Panel: eine Rolle oder Kategorie von einem anderen
    # Server waere beim Ticketanlegen nicht aufloesbar und faellt dann still aus.
    if support_role_id and support_role_id not in {str(ro.id) for ro in guild.roles}:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Ungültige+Rolle",
                                status_code=302)
    if category_id and category_id not in {str(c.id) for c in guild.categories}:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Ungültige+Kategorie",
                                status_code=302)
    await db_exec(
        "UPDATE ticket_panel_options SET label=?, description=?, emoji=?, support_role_id=?, "
        "category_id=?, ticket_message=? WHERE id=? AND panel_id=?",
        (label, description, emoji, support_role_id, category_id, ticket_message,
         option_id, panel_id))
    await _panel_nachricht_auffrischen(guild_id, panel_id)
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets&success=Eintrag+gespeichert",
                            status_code=302)


@web.post("/servers/{guild_id}/tickets/panels/{panel_id}/options/{option_id}/delete")
async def tickets_option_delete(request: Request, guild_id: int, panel_id: int,
                                option_id: int):
    """Einen Auswahleintrag entfernen."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    panel = await db_one("SELECT id FROM ticket_panels WHERE id=? AND guild_id=?",
                         (panel_id, guild_id))
    if not panel:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Panel+nicht+gefunden",
                                status_code=302)
    await db_exec("DELETE FROM ticket_panel_options WHERE id=? AND panel_id=?",
                  (option_id, panel_id))
    # Bleibt genau einer uebrig, wird aus der Auswahlliste wieder ein Knopf - das erledigt
    # die View von selbst, die Nachricht muss es nur erfahren.
    await _panel_nachricht_auffrischen(guild_id, panel_id)
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets&success=Eintrag+entfernt",
                            status_code=302)


async def _ticket_panel_entfernen(guild_id: int, panel_id: int) -> bool:
    """Ein Panel loeschen - samt der Nachricht, die es in den Kanal gestellt hat.

    Herausgeloest wie bei den Embed-Nachrichten: es gibt das jetzt einzeln und fuer alles
    Markierte, und die gepostete Nachricht darf in keinem der beiden Wege stehenbleiben.
    """
    panel = await db_one("SELECT * FROM ticket_panels WHERE id=? AND guild_id=?",
                         (panel_id, guild_id))
    if not panel:
        return False
    if panel.get("message_id") and panel.get("channel_id"):
        try:
            b = bot._bot_for_guild(guild_id)
            if b:
                ch = b.get_channel(int(panel["channel_id"]))
                if ch:
                    msg = await ch.fetch_message(int(panel["message_id"]))
                    await msg.delete()
        except Exception:
            pass
    await db_exec("DELETE FROM ticket_panels WHERE id=? AND guild_id=?", (panel_id, guild_id))
    return True


@web.post("/servers/{guild_id}/tickets/panels/{panel_id}/delete")
async def tickets_panel_delete(request: Request, guild_id: int, panel_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    await _ticket_panel_entfernen(guild_id, panel_id)
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets&success=Panel+gelöscht", status_code=302)


# ── Markieren und Sortieren im Ticket-Reiter ─────────────────────────────────────────
# Gewuenscht am 18.11.2026: "das bei einbetten nachrichten das mit den auswählen auch rein
# machen in tikets". Zwei Listen, zwei verschiedene Beduerfnisse:
#   Panels  - loeschen und umsortieren, wie die Embed-Nachrichten
#   Tickets - schliessen oder loeschen; umsortieren ergaebe hier keinen Sinn, die stehen
#             nach Eingang.

@web.post("/servers/{guild_id}/tickets/panels/markierte-loeschen")
async def ticket_panels_bulk_delete(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    ids = _markierte_ids(await request.form())
    if not ids:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=tickets&error=Nichts+markiert", status_code=302)
    weg = 0
    for panel_id in ids:
        if await _ticket_panel_entfernen(guild_id, panel_id):
            weg += 1
    return RedirectResponse(
        f"/servers/{guild_id}?tab=tickets&success={weg}+Panels+gelöscht", status_code=302)


@web.post("/servers/{guild_id}/tickets/panels/{panel_id}/verschieben")
async def ticket_panel_move(request: Request, guild_id: int, panel_id: int,
                            richtung: str = ""):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    if richtung not in ("hoch", "runter"):
        richtung = "hoch"
    await _neu_sortieren("ticket_panels", guild_id, panel_id, richtung)
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets", status_code=302)


@web.post("/servers/{guild_id}/tickets/panels/reihenfolge")
async def ticket_panels_order(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    ids = [int(t) for t in
           [s.strip() for s in (form.get("reihenfolge") or "").split(",")[:500]]
           if t.isdigit()]
    if ids:
        await _reihenfolge_setzen("ticket_panels", guild_id, ids)
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets", status_code=302)


@web.post("/servers/{guild_id}/tickets/panels/{panel_id}/publish")
async def tickets_panel_publish(
    request: Request, guild_id: int, panel_id: int,
    channel_id: str = Form(...),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    panel = await db_one("SELECT * FROM ticket_panels WHERE id=? AND guild_id=?", (panel_id, guild_id))
    if not panel:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Panel+nicht+gefunden", status_code=302)
    b = bot._bot_for_guild(guild_id)
    if not b:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Bot+nicht+verbunden", status_code=302)
    try:
        ch = b.get_channel(int(channel_id))
    except (ValueError, TypeError):
        ch = None
    if not ch or ch.guild.id != guild_id:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Kanal+nicht+gefunden", status_code=302)
    # Remove old panel message if any
    if panel.get("message_id") and panel.get("channel_id"):
        try:
            old_ch = b.get_channel(int(panel["channel_id"]))
            if old_ch:
                old_msg = await old_ch.fetch_message(int(panel["message_id"]))
                await old_msg.delete()
        except Exception:
            pass
    label = panel.get("button_label") or "Ticket öffnen"
    emoji = panel.get("emoji") or "🎫"
    embeds = _build_panel_embeds(panel["name"], emoji, panel.get("description"))
    try:
        view = _TicketView(panel_id, label, emoji,
                           await _panel_optionen(panel_id),
                           await _tt(guild_id, "select_placeholder"))
        msg = await ch.send(embeds=embeds, view=view)
    except Exception as e:
        # Nothing here was guarded before - an invalid emoji string (view construction itself
        # can raise), a name/label that's since grown past Discord's title/button-label limits,
        # or the bot simply missing "Embed Links"/"Send Messages" in the target channel would
        # all have crashed this request with an unhandled 500 instead of a normal error redirect.
        print(f"[Tickets] publish failed for panel {panel_id}: {e}")
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Veröffentlichen+fehlgeschlagen", status_code=302)
    b.add_view(view)
    await db_exec(
        "UPDATE ticket_panels SET status='published', channel_id=?, message_id=? WHERE id=?",
        (str(channel_id), str(msg.id), panel_id),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets&success=Panel+veröffentlicht", status_code=302)


@web.post("/servers/{guild_id}/tickets/panels/{panel_id}/unpublish")
async def tickets_panel_unpublish(request: Request, guild_id: int, panel_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    # This only ever flipped the DB status - the live Discord message (with its still-fully-
    # working button) was never touched, so "deactivating" a panel here had zero effect on
    # what users actually saw/could click in Discord. Now deleted like publish/delete already do.
    panel = await db_one("SELECT * FROM ticket_panels WHERE id=? AND guild_id=?", (panel_id, guild_id))
    if panel and panel.get("message_id") and panel.get("channel_id"):
        try:
            b = bot._bot_for_guild(guild_id)
            if b:
                ch = b.get_channel(int(panel["channel_id"]))
                if ch:
                    msg = await ch.fetch_message(int(panel["message_id"]))
                    await msg.delete()
        except Exception:
            pass
    await db_exec(
        "UPDATE ticket_panels SET status='draft', message_id='' WHERE id=? AND guild_id=?",
        (panel_id, guild_id),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets&success=Panel+deaktiviert", status_code=302)


@web.post("/servers/{guild_id}/tickets/{ticket_id}/close")
async def ticket_close(request: Request, guild_id: int, ticket_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    ticket = await db_one("SELECT * FROM tickets WHERE id=? AND guild_id=?", (ticket_id, guild_id))
    if not ticket:
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Ticket+nicht+gefunden", status_code=302)
    b = bot._bot_for_guild(guild_id)
    if not b:
        # Without a live bot instance we can't tell whether the channel still exists, let
        # alone delete it - marking the ticket closed anyway would leave the channel orphaned
        # with no way to retry the deletion later (the dashboard ticket list only shows
        # status='open' rows), same failure mode already fixed for giveaway_end_web.
        return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Bot+nicht+online", status_code=302)
    ch = b.get_channel(ticket["channel_id"])
    if ch:
        guild_obj = b.get_guild(guild_id)
        panel = await db_one(
            # Vollstaendig: _close_ticket_channel() reicht die Zeile an die Mitschrift
            # weiter, die transcript und transcript_channel_id daraus liest. Nur die
            # Archiv-Kategorie zu holen hiess, dass nie eine Mitschrift entstand.
            "SELECT * FROM ticket_panels WHERE id=?", (ticket["panel_id"],)
        ) if ticket.get("panel_id") else None
        # Same reasoning as the "bot not online" branch above: if the channel is still there and
        # we couldn't actually close it (e.g. missing permission right now), don't mark the
        # ticket closed - that would hide it from the open-tickets list with no way to retry.
        if not await _close_ticket_channel(ch, guild_obj, panel, "Ticket via Dashboard geschlossen"):
            return RedirectResponse(f"/servers/{guild_id}?tab=tickets&error=Ticket+konnte+nicht+geschlossen+werden", status_code=302)
    await db_exec(
        "UPDATE tickets SET status='closed' WHERE id=? AND guild_id=?",
        (ticket_id, guild_id),
    )
    await _log_bot_event(
        bot, guild_id, "🔒", "Ticket geschlossen", "ticket",
        plain=f"#{ch.name} · über Dashboard" if ch else "über Dashboard",
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets&success=Ticket+geschlossen", status_code=302)


@web.post("/servers/{guild_id}/tickets/{ticket_id}/delete")
async def ticket_delete(request: Request, guild_id: int, ticket_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    await db_exec("DELETE FROM tickets WHERE id=? AND guild_id=?", (ticket_id, guild_id))
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets&success=Ticket+gelöscht", status_code=302)


@web.post("/servers/{guild_id}/tickets/markierte-schliessen")
async def tickets_bulk_close(request: Request, guild_id: int):
    """Mehrere Tickets auf einmal schliessen.

    Jedes einzeln und unabhaengig: scheitert eines - fehlende Rechte, Kanal schon weg -,
    laufen die anderen trotzdem durch, und am Ende steht da, wie viele es waren. Alles
    abzubrechen, weil eines klemmt, waere bei zwanzig markierten Tickets die schlechtere
    Haelfte der Arbeit.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    ids = _markierte_ids(await request.form())
    if not ids:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=tickets&error=Nichts+markiert", status_code=302)
    b = bot._bot_for_guild(guild_id)
    if not b:
        # Ohne laufenden Bot laesst sich nicht feststellen, ob der Kanal noch existiert -
        # als geschlossen zu markieren hiesse, ihn verwaist zurueckzulassen.
        return RedirectResponse(
            f"/servers/{guild_id}?tab=tickets&error=Bot+nicht+online", status_code=302)

    zu, klemmte = 0, 0
    guild_obj = b.get_guild(guild_id)
    for ticket_id in ids:
        ticket = await db_one("SELECT * FROM tickets WHERE id=? AND guild_id=? "
                              "AND status='open'", (ticket_id, guild_id))
        if not ticket:
            continue
        ch = b.get_channel(ticket["channel_id"])
        if ch:
            panel = await db_one("SELECT * FROM ticket_panels WHERE id=?",
                                 (ticket["panel_id"],)) if ticket.get("panel_id") else None
            if not await _close_ticket_channel(ch, guild_obj, panel,
                                               "Ticket via Dashboard geschlossen"):
                klemmte += 1
                continue
        await db_exec("UPDATE tickets SET status='closed' WHERE id=? AND guild_id=?",
                      (ticket_id, guild_id))
        zu += 1
    await _log_bot_event(bot, guild_id, "🔒", "Tickets geschlossen", "ticket",
                         plain=f"{zu} Stück · über Dashboard")
    text = f"{zu}+geschlossen"
    if klemmte:
        text += f",+{klemmte}+ging+nicht"
    return RedirectResponse(f"/servers/{guild_id}?tab=tickets&success={text}",
                            status_code=302)


@web.post("/servers/{guild_id}/tickets/markierte-loeschen")
async def tickets_bulk_delete(request: Request, guild_id: int):
    """Markierte Tickets aus der Liste nehmen.

    Loescht nur den Eintrag, nicht den Kanal - genau wie das einzelne Loeschen daneben.
    Wer den Kanal weghaben will, schliesst das Ticket.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    ids = _markierte_ids(await request.form())
    if not ids:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=tickets&error=Nichts+markiert", status_code=302)
    weg = 0
    for ticket_id in ids:
        weg += await db_exec_rowcount("DELETE FROM tickets WHERE id=? AND guild_id=?",
                                      (ticket_id, guild_id))
    return RedirectResponse(
        f"/servers/{guild_id}?tab=tickets&success={weg}+Tickets+gelöscht", status_code=302)


# ── Embed Posts ──────────────────────────────────────────────────────────────
# User-requested ("ich will damit texte in schanels dort eintragen im bot ist es einfacher die
# zu bearbeiten also in dc selber deswegen sowas wo ich die chanels auswählen kann und der das
# dan einbettet") - a standalone rich-text/embed poster, independent of tickets/events/anything
# else: pick a channel, write one or more embed blocks (same "+"-adds-a-separate-embed model as
# ticket_panels' description/ticket_message, same JSON-array-of-blocks storage via
# _parse_ticket_blocks), the bot posts it - and unlike a manual Discord message, it stays
# editable from the dashboard afterward (the actual point: editing multi-line rich text in a
# browser textarea beats Discord's own message box, which has no native embed authoring at all).

def _build_freeform_embeds(content_raw, image_url: str = "", footer_text: str = "", image_filename: str = "") -> list:
    """Like _build_panel_embeds, but with no forced title/emoji on the first embed - this
    feature has no "name" concept baked into the posted content itself (unlike a ticket panel,
    which always shows its configured name+emoji as a title), it's meant to stay fully
    freeform. Capped at 10 blocks, same Discord hard limit as everywhere else blocks are used.
    image/footer are per-POST, not per-block (confirmed by explicit user answer - Discord
    itself only supports them per individual embed, so they land on the LAST embed rather than
    needing one field per "+"-added block). image_filename (set only when the image came from
    an upload, not a pasted URL) takes precedence over image_url and points the embed at
    "attachment://<filename>" instead - the caller is responsible for actually attaching a
    matching discord.File with that same filename, see _embed_post_files()."""
    blocks = _parse_ticket_blocks(content_raw) or [""]
    embeds = [discord.Embed(description=block, color=0x7C3AED) for block in blocks[:10]]
    if image_filename:
        embeds[-1].set_image(url=f"attachment://{image_filename}")
    elif image_url:
        embeds[-1].set_image(url=image_url)
    if footer_text:
        embeds[-1].set_footer(text=footer_text)
    return embeds


# No app-level size cap by design (explicit user request: "mach die grenze weg mach nur eine
# warung hin ab wann dc sich dan beschwert und es nicht klapen könnte") - Discord itself is the
# real, sole size enforcement (its actual limit varies by the target guild's boost level, from
# 10 MB up to 500 MB), surfaced to the admin via the existing discord.HTTPException handler in
# embed_post_create/_update if a given upload turns out to be too big for that specific server.
# The dashboard hint text next to the file field spells this out instead of guessing a number.
# (Referenced below as "the module-level comment above" from _read_embed_image_upload's
# docstring - kept distinct from the unrelated format-mapping comment right underneath.)

# Discord's embed `set_image()` only ever actually RENDERS these four formats - anything else
# (bmp, tiff, ico, ...) Pillow can perfectly well open/verify() as a real, undamaged image, but
# posting it would produce a broken, non-rendering embed image with no error anywhere to explain
# why. Keyed by Pillow's own Image.format string (set by whichever plugin actually decoded the
# file), NOT the filename extension the browser happened to send - a renamed/extension-less file
# must not be trusted to describe its own real content.
_PIL_FORMAT_TO_EXT = {"PNG": "png", "JPEG": "jpg", "GIF": "gif", "WEBP": "webp"}


async def _read_embed_image_upload(image_file):
    """Validates and reads an uploaded embed image (User-requested: "mus das eine bild url
    sein kanst du nicht beides machen eins reinladen und die url" - upload as an alternative
    to pasting a URL). Returns (base64_data, filename) if a real file was provided, or
    (None, None) if the field was empty/no file was chosen - callers treat that the same as
    "no upload happened". Raises ValueError(message) with a dashboard-ready error string on an
    invalid upload (not a real image, or a real image format Discord's embeds don't render -
    see _PIL_FORMAT_TO_EXT above), same pattern as every other validation error in this feature.
    No size check here - see the module-level comment above.
    Deliberately does NOT re-encode the image through Pillow before storing it - only opens it
    to confirm it's a real, undamaged image. Re-encoding would strip an animated GIF down to
    its first frame and flatten PNG transparency, both real losses for something meant to be
    posted as-is to Discord."""
    if not image_file or not getattr(image_file, "filename", ""):
        return None, None
    data = await image_file.read()
    if not data:
        return None, None
    if len(data) > MAX_BILD_UPLOAD:
        raise ValueError(f"Bild zu groß (max. {MAX_BILD_UPLOAD // (1024*1024)} MB)")
    try:
        img = Image.open(io.BytesIO(data))
        img.verify()
        real_format = img.format or ""
    except Exception:
        raise ValueError("Ungültiges Bildformat")
    ext = _PIL_FORMAT_TO_EXT.get(real_format)
    if not ext:
        raise ValueError("Ungültiges Bildformat")
    return base64.b64encode(data).decode("ascii"), f"image.{ext}"


def _embed_post_files(image_data_b64: str, image_filename: str) -> list:
    """Rebuilds the discord.File attachment list from the stored base64 image, if any - called
    fresh on every send/edit rather than trusting Discord to have kept a prior attachment
    around, so switching between an uploaded image / a URL / no image at all always ends up in
    the exact state just saved, deterministically."""
    if not image_data_b64 or not image_filename:
        return []
    try:
        raw = base64.b64decode(image_data_b64)
    except Exception:
        return []
    return [discord.File(io.BytesIO(raw), filename=image_filename)]


# Open Graph / Twitter Card image auto-fetch for poll options ("kannst du aus den link das bild
# raus nehmen automatich" - user explicitly picked automatic-on-save over a manual fetch
# button). A <meta> tag's property/content attributes can appear in either order
# (<meta property="og:image" content="...">  vs  <meta content="..." property="og:image">), so
# _META_TAG_RE first isolates each whole tag and then _OG_PROP_RE/_CONTENT_RE search WITHIN that
# tag's text independently of attribute order, rather than trying to match both in one fixed
# sequence. No HTML-parser dependency added for this - a full DOM isn't needed just to read a
# handful of <head> meta tags.
_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_OG_PROP_RE = re.compile(
    r'(?:property|name)\s*=\s*["\'](og:image(?::secure_url)?|twitter:image(?::src)?)["\']',
    re.IGNORECASE,
)
_CONTENT_RE = re.compile(r'content\s*=\s*["\']([^"\']*)["\']', re.IGNORECASE)
_OG_FETCH_TIMEOUT = aiohttp.ClientTimeout(total=8)
# NOT 500 KB as the "meta tags live in <head>" reasoning would suggest - verified live against
# youtube.com, whose og:image tag sits past byte 700,000 (a huge inline state blob comes before
# it in the actual markup) - a smaller cap would silently miss a very common real link target.
# Still bounded rather than unlimited, caps worst-case time/memory for a huge/malicious response.
_OG_FETCH_MAX_BYTES = 2_000_000


def _extract_og_image(html: str, base_url: str) -> str:
    best_og, best_twitter = "", ""
    for tag in _META_TAG_RE.findall(html):
        prop_m = _OG_PROP_RE.search(tag)
        if not prop_m:
            continue
        content_m = _CONTENT_RE.search(tag)
        if not content_m or not content_m.group(1).strip():
            continue
        url = urllib.parse.urljoin(base_url, content_m.group(1).strip())
        prop_name = prop_m.group(1).lower()
        if prop_name.startswith("og:image") and not best_og:
            best_og = url
        elif prop_name.startswith("twitter:image") and not best_twitter:
            best_twitter = url
    return best_og or best_twitter


def _extract_image_candidates(html: str, base_url: str) -> list:
    """Every distinct Open Graph/Twitter Card image URL declared in the page (not just the
    single best guess _extract_og_image makes) - a page can legitimately declare more than one
    (og:image plus a separately-cropped twitter:image, or even multiple og:image tags for a
    gallery), and the automatic best-guess used at save time isn't always the one an admin
    actually wants ("mach mal andere Varianten rein so das mann sich das selber ausuchen kann").
    Kept in document order, deduplicated, capped at a small number - this is a manual picker
    for a human to glance at, not an exhaustive image scrape of the whole page."""
    seen, candidates = [], []
    for tag in _META_TAG_RE.findall(html):
        prop_m = _OG_PROP_RE.search(tag)
        if not prop_m:
            continue
        content_m = _CONTENT_RE.search(tag)
        if not content_m or not content_m.group(1).strip():
            continue
        url = urllib.parse.urljoin(base_url, content_m.group(1).strip())[:500]
        # Anfuehrungszeichen, spitze Klammern und Leerraum gehoeren in keine Bild-Adresse -
        # echte sind an diesen Stellen prozentkodiert. Ungeprueft kaeme so etwas hier durch:
        #   <meta property="og:image" content='https://x/y.png" onerror="...'>
        # Die Adresse beginnt mit https://, besteht die Pruefung unten also, und landete im
        # Dashboard in einem src="..." - ein fremder Server haette damit Code im Browser
        # desjenigen ausgefuehrt, der seinen Link in eine Umfrage einfuegt.
        if any(z in url for z in '"\'<>`\\') or any(z.isspace() for z in url):
            continue
        if url.startswith(("http://", "https://")) and url not in seen:
            seen.append(url)
            candidates.append(url)
        if len(candidates) >= 6:
            break
    return candidates


def _is_public_http_url(url: str) -> bool:
    """Whether this address is safe for the server itself to fetch.

    The poll preview lets anyone with a dashboard login hand the server a URL to open. Without
    this, that URL could just as well be http://127.0.0.1:8080 or a cloud provider's metadata
    service - the server sits inside the network, so it can reach things the person asking
    never could. Reported by an external test, and correct.

    Only http(s) to a name that resolves entirely to public addresses passes. Every name the
    host resolves to is checked, not just the first: a name that answers with one public and
    one loopback address would otherwise slip through on the public one.
    """
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    import ipaddress
    import socket as _sock
    try:
        infos = _sock.getaddrinfo(parsed.hostname, parsed.port or
                                  (443 if parsed.scheme == "https" else 80),
                                  proto=_sock.IPPROTO_TCP)
    except Exception:
        # Unresolvable is not reachable either, so refusing costs nothing and keeps this from
        # becoming a way to ask the server what does and does not resolve inside the network.
        return False
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            return False
    return True


async def _hole_geprueft(session, url: str, headers: dict, hops: int = 4):
    """GET, bei dem JEDE Adresse der Kette geprueft wird - auch die aus einer Umleitung.

    _is_public_http_url an der Aufrufstelle prueft nur die erste Adresse. aiohttp folgt
    Umleitungen aber von sich aus, und eine fremde Seite darf selbst bestimmen, wohin sie
    umleitet: "https://beispiel.example/bild.png" -> "http://127.0.0.1:8080/..." und der
    Server hat die Verbindung nach innen schon aufgebaut, bevor irgendjemand hinsieht.
    Gemeldet am 16.11.2026 aus einer fremden Installation ("image fetching can reach
    loopback despite the public-URL guard").

    Deshalb hier: allow_redirects=False, Location selbst auflesen, vor JEDEM Schritt wieder
    pruefen. Gibt die Antwort zurueck (der Aufrufer schliesst sie) oder None, wenn eine
    Adresse der Kette nicht oeffentlich ist, zu oft umgeleitet wird oder der Abruf scheitert.

    Was damit NICHT behoben ist: loest ein Name beim Pruefen auf eine oeffentliche und beim
    Verbinden auf eine interne Adresse (DNS-Rebinding), hilft keine Pruefung der Adresse -
    dagegen hilft nur, die geprueffte IP selbst zu verbinden. Das waere ein eigener Umbau
    mit eigenem TLS-Thema; hier steht es, damit es niemand fuer erledigt haelt.
    """
    schleife = asyncio.get_running_loop()
    for _ in range(hops):
        if not await schleife.run_in_executor(None, _is_public_http_url, url):
            return None
        resp = await session.get(url, headers=headers, allow_redirects=False)
        if resp.status in (301, 302, 303, 307, 308):
            ziel = resp.headers.get("Location") or ""
            resp.release()
            if not ziel:
                return None
            url = urllib.parse.urljoin(url, ziel)
            continue
        return resp
    return None


# Womit wir uns beim Holen von Vorschaubildern melden.
#
# Frueher stand hier "Mozilla/5.0 (compatible; PhobosBot/1.0; ...)" - ehrlich, aber unbrauchbar:
# api.vrchat.cloud liefert darauf 403 und gibt dasselbe Bild an eine gewoehnliche
# Browser-Kennung ohne Weiteres heraus (nachgemessen, nicht vermutet). VRChat ist damit nicht
# allein; das Abweisen unbekannter Kennungen ist bei Bild-CDNs die Regel. Das Ergebnis war,
# dass eine Umfrage-Option mit VRChat-Link nie ein Bild bekam, obwohl im og:image der Seite
# eines stand und die Seite selbst sich problemlos lesen liess.
_BILD_ABRUF_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

async def _fetch_og_quelle(url: str) -> tuple:
    """Holt die Adresse EINMAL und sagt, was dort steht: (html, bild_adresse).

    Zeigt der Link auf eine Seite, kommt ihr HTML zurueck und die Bildadresse ist leer - der
    Aufrufer sucht darin wie bisher nach og:image. Zeigt er dagegen direkt auf ein BILD, ist
    es umgekehrt: kein HTML, dafuer die Adresse selbst als Bild.

    Der zweite Fall fehlte, und er ist der naheliegendste ueberhaupt - Bildadresse kopieren,
    einfuegen. Die Pruefung "kein html im Content-Type -> nichts gefunden" hat ihn wortlos
    verworfen, und die Vorschau zeigte fuer eine vollkommen gueltige Bildadresse "kein Bild
    gefunden". Beim Bild wird der Inhalt nicht gelesen: die Kopfzeile genuegt, und die Datei
    kann gross sein.

    Gibt bei jedem Fehler ("", "") zurueck - eine langsame oder kaputte fremde Seite darf
    weder das Speichern der Umfrage noch die Vorschau aufhalten."""
    # Hier geprueft und nicht bei jedem Aufrufer, damit es keiner vergessen kann - und
    # ueber _hole_geprueft, damit auch jede Umleitung geprueft wird.
    try:
        async with aiohttp.ClientSession(timeout=_OG_FETCH_TIMEOUT) as session:
            headers = {"User-Agent": _BILD_ABRUF_UA}
            resp = await _hole_geprueft(session, url, headers)
            if resp is None:
                return "", ""
            async with resp:
                if resp.status != 200:
                    return "", ""
                typ = resp.headers.get("Content-Type", "").lower()
                if typ.startswith("image/"):
                    return "", str(resp.url)  # str(resp.url): nach etwaigen Umleitungen
                if "html" not in typ:
                    return "", ""
                chunks, total = [], 0
                async for chunk in resp.content.iter_chunked(8192):
                    chunks.append(chunk)
                    total += len(chunk)
                    if total >= _OG_FETCH_MAX_BYTES:
                        break
                return b"".join(chunks).decode("utf-8", errors="ignore"), ""
    except Exception:
        return "", ""


async def _fetch_html_for_og(url: str) -> str:
    """Nur das HTML einer Seite - fuer Aufrufer, die mit einem direkten Bild nichts anfangen
    koennen. Siehe _fetch_og_quelle()."""
    html, _ = await _fetch_og_quelle(url)
    return html


async def _fetch_og_image(url: str) -> str:
    """Best-effort single-best-guess image for a poll option's link, used automatically on
    save when the option has a link but no image of its own. Zeigt der Link direkt auf ein
    Bild, ist das die Antwort - siehe _fetch_og_quelle()."""
    html, direkt = await _fetch_og_quelle(url)
    if direkt:
        return direkt[:500]
    if not html:
        return ""
    image_url = _extract_og_image(html, url)
    if image_url and image_url.startswith(("http://", "https://")):
        return image_url[:500]
    return ""


async def _fetch_og_image_candidates(url: str) -> list:
    """Every candidate image for the live preview - see _extract_image_candidates for why this
    can return more than one. Zeigt der Link direkt auf ein Bild, ist es der einzige."""
    html, direkt = await _fetch_og_quelle(url)
    if direkt:
        return [direkt]
    if not html:
        return []
    return _extract_image_candidates(html, url)


# Dieselbe Adresse wird beim Speichern zweimal gebraucht (einmal um zu sehen, ob sie eine
# Seite ist, einmal um ihr Bild zu holen), und oft steht sie in mehreren Optionen. Ein
# kurzes Gedaechtnis spart der fremden Seite die Abrufe und uns die Wartezeit.
_BILDADRESSE_CACHE: dict = {}
_BILDADRESSE_CACHE_TTL = 120


async def _bildadresse_aufloesen(url: str) -> str:
    """Was im Bildfeld steht, muss kein Bild sein.

    Neben dem Bildfeld steht ein Linkfeld, und welches wofuer da ist, muss man raten. In der
    Diagnose sah das so aus:

        image=https://vrchat.com/home/world/wrld_...   link=-
        Bild NICHT ladbar: https://vrchat.com/home/world/wrld_.../info

    Die Seitenadresse stand im Bildfeld und wurde unveraendert in ein <img src> gesetzt - eine
    HTML-Seite laedt dort nie. Statt den Benutzer raten zu lassen, welches Feld er nehmen
    muss, wird die Adresse hier aufgeloest: ist sie ein Bild, bleibt sie; ist sie eine Seite,
    kommt deren og:image zurueck; ist beides nicht zu holen, ein leerer Text - dann bleibt die
    Eingabe unveraendert stehen, wie zuvor auch."""
    jetzt = time.time()
    merk = _BILDADRESSE_CACHE.get(url)
    if merk and jetzt - merk[0] < _BILDADRESSE_CACHE_TTL:
        return merk[1]

    def merken(wert):
        if len(_BILDADRESSE_CACHE) > 200:
            _BILDADRESSE_CACHE.clear()
        _BILDADRESSE_CACHE[url] = (jetzt, wert)
        return wert

    html, direkt = await _fetch_og_quelle(url)
    if direkt:
        return merken(direkt[:500])
    if html:
        gefunden = _extract_og_image(html, url)
        if gefunden and gefunden.startswith(("http://", "https://")):
            return merken(gefunden[:500])
    return merken("")


async def _linkfeld_aus_bildfeld(options: list, i_bild: int, i_link: int) -> list:
    """Steht im Bildfeld eine SEITE, ist sie auch als Link gemeint.

    Gewuenscht war, die Namen ueber dem Bild anklickbar zu haben - genau das sind die Zeilen
    "🔗 [Beschriftung](Adresse)", die build_poll_embed() in die Beschreibung setzt (und die
    bei Discord ueber dem Bild steht). Sie erscheinen nur, wenn eine Adresse im LINKfeld
    steht. Wer eine Weltseite ins Bildfeld schreibt, meint aber beides: das Bild von dort,
    und den Weg dorthin.

    Nur fuer Seiten, nicht fuer Bilder: eine reine Bildadresse als Link waere ein Link auf
    eine nackte Bilddatei, das will niemand. Unterschieden wird daran, ob die Aufloesung
    etwas ANDERES zurueckgibt als die Eingabe - dann lag hinter der Adresse eine Seite mit
    einem og:image. Ein bereits gefuelltes Linkfeld wird nie ueberschrieben."""
    async def einzeln(o):
        img, link = o[i_bild], o[i_link]
        if link or not img.startswith(("http://", "https://")):
            return o
        aufgeloest = await _bildadresse_aufloesen(img)
        if not aufgeloest or aufgeloest == img:
            return o
        neu = list(o)
        neu[i_link] = img
        return tuple(neu)
    return list(await asyncio.gather(*[einzeln(o) for o in options]))


async def _resolve_poll_option_image(
    image_url: str, has_upload: bool, upload_data: str, upload_filename: str,
    link_url: str, remove_checked: bool, existing_row,
) -> tuple:
    """Single source of truth for what a poll option's image ends up being, shared by
    poll_create_web (always existing_row=None, remove_checked=False) and poll_edit_web - so the
    two routes can never drift on this precedence. Mirrors embed_post_update's established
    "blank field on a normal re-submit means unchanged, not removed" convention (a file input
    can never be pre-filled, so an empty upload field must not be read as removal either) with
    ONE new case added: an option that has no image at all yet but does have a link gets an
    auto-fetch attempt. Returns (image_url, image_data_b64, image_filename)."""
    if remove_checked:
        return "", "", ""
    if has_upload:
        return "", upload_data or "", upload_filename or ""
    if image_url:
        return image_url, "", ""
    if existing_row and (existing_row.get("image_data") or existing_row.get("image_url")):
        return (
            existing_row.get("image_url") or "",
            existing_row.get("image_data") or "",
            existing_row.get("image_filename") or "",
        )
    if link_url:
        fetched = await _fetch_og_image(link_url)
        return fetched, "", ""
    return "", "", ""




_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _clamp_poll_bar_color(raw_color: str) -> str:
    """Sanitizes the poll bar-color picker's submitted value - a real <input type="color"> always
    submits a strict lowercase #rrggbb per the HTML5 spec, so this is mainly defense against a
    manipulated raw POST rather than something a normal browser submission would ever trip."""
    if raw_color and _HEX_COLOR_RE.match(raw_color):
        return raw_color
    return _DEFAULT_BAR_COLOR


_POLL_IMAGE_FETCH_TIMEOUT = aiohttp.ClientTimeout(total=8)
_POLL_IMAGE_FETCH_MAX_BYTES = 8_000_000
# So breit zeichnet cogs/polls.py eine Spalte des kombinierten Umfragebildes
# ("spaltenbreite = 440"). Breitere Bilder verkleinert es dort ohnehin - dann koennen sie
# auch gleich verkleinert gespeichert werden, statt die Datenbank vollzuschreiben.
_POLL_IMAGE_CANVAS_WIDTH = 440


async def _fetch_image_bytes(url: str) -> bytes:
    """Downloads a poll option's image so it can be resized (see _resize_image_bytes) instead
    of just referencing the external URL directly - only needed for the 'custom' width size
    mode, where the whole point is that Discord must receive an already-correctly-sized
    attachment rather than the original, whatever-size image. Never raises: any failure
    (timeout, non-200, non-image response, oversized body) yields b"", and the caller falls
    back to leaving the image as a plain URL at its original size rather than losing it."""
    # Hier fehlte die Adresspruefung ganz: wer eine Umfrage-Option mit eigener Bildbreite
    # anlegt, liess den Server jede Adresse abrufen, die er hineinschrieb - auch
    # http://127.0.0.1:8080. Gemeldet am 16.11.2026 (F06).
    try:
        async with aiohttp.ClientSession(timeout=_POLL_IMAGE_FETCH_TIMEOUT) as session:
            headers = {"User-Agent": _BILD_ABRUF_UA}
            resp = await _hole_geprueft(session, url, headers)
            if resp is None:
                return b""
            async with resp:
                if resp.status != 200:
                    return b""
                chunks, total = [], 0
                async for chunk in resp.content.iter_chunked(8192):
                    chunks.append(chunk)
                    total += len(chunk)
                    if total > _POLL_IMAGE_FETCH_MAX_BYTES:
                        return b""
                return b"".join(chunks)
    except Exception:
        return b""


def _resize_image_bytes(data: bytes, target_width: int) -> tuple:
    """Resizes raw image bytes to exactly target_width pixels wide (aspect ratio preserved,
    LANCZOS resampling) and re-encodes as PNG - the actual mechanism behind the 'custom' poll
    option image size: Discord renders an attached image at its real pixel dimensions (not
    stretched to fill the embed), so shrinking the file itself is the only way to get a size
    between the fixed ~80px thumbnail and the full-width large image. Keeps RGBA if the source
    has transparency, RGB otherwise. Returns (resized_bytes, "") on success, ("", error) on
    failure (not a real image, corrupt data) - caller decides the fallback, same "return instead
    of raise" convention as the rest of this file's image helpers.
    Deliberately does NOT try to preserve GIF animation - a resized frame is always a static
    PNG, an acceptable trade-off for a feature whose whole point is an exact pixel size."""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        img = img.convert("RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB")
    except Exception:
        return "", "Ungültiges Bildformat"
    if img.width <= 0:
        return "", "Ungültiges Bildformat"
    target_height = max(1, round(img.height * (target_width / img.width)))
    img = img.resize((target_width, target_height), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue(), ""


async def _apply_poll_option_custom_width(image_url: str, image_data_b64: str, image_filename: str,
                                            target_width: int, index: int) -> tuple:
    """Second pass after _resolve_poll_option_image(): if a target width was given, turns
    whatever image the option ended up with (an uploaded/kept attachment, or a plain URL -
    typed, auto-fetched, or picked from the link preview gallery) into a resized attachment at
    exactly that width, since Discord can only render an image at an arbitrary size via a real
    attachment's actual pixel dimensions, never via a URL alone. Used to be gated behind a
    'large'/'small'/'custom' size picker - removed on explicit request ("ich wil die gröse nur
    nuch mit px machen nix andeeres") once cogs/polls.py stopped needing that distinction for
    where the poll's progress bar goes (build_poll_embed() now only cares whether an option HAS
    an image at all, not what size it is) - a width of 0 (nothing entered) just means "leave
    the image at whatever size it already is", same effective behavior as the old 'large' mode.
    A download/resize failure falls back to the image exactly as _resolve_poll_option_image left
    it (still a working URL or attachment, just not resized) rather than losing the image
    entirely - same "never let an image feature break the rest of saving" principle as
    _fetch_og_image returning "" on failure instead of raising."""
    if target_width <= 0:
        # Ohne Breitenangabe blieb ein Link-Bild bisher eine blosse URL - und genau die kann
        # _render_combined_poll_image() nicht zeichnen: es laeuft synchron in der
        # Ereignisschleife des Bots und darf nichts nachladen. Die Umfrage zeigte dann nur
        # Balken, obwohl im Dashboard ein Bild stand. Also einmal hier holen, wo ein await
        # erlaubt ist. Schlaegt das fehl, bleibt alles wie zuvor - ein Bild darf das
        # Speichern nie verhindern.
        if image_url and not image_data_b64:
            echte = await _bildadresse_aufloesen(image_url) or image_url
            roh = await _fetch_image_bytes(echte)
            if roh:
                try:
                    with Image.open(io.BytesIO(roh)) as probe:
                        zu_breit = probe.width > _POLL_IMAGE_CANVAS_WIDTH
                except Exception:
                    zu_breit = None  # kein lesbares Bild - dann lieber gar nichts anfassen
                if zu_breit is False:
                    return "", base64.b64encode(roh).decode("ascii"), f"opt{index}_link.png"
                if zu_breit:
                    verkleinert, fehler = _resize_image_bytes(roh, _POLL_IMAGE_CANVAS_WIDTH)
                    if not fehler:
                        return "", base64.b64encode(verkleinert).decode("ascii"), f"opt{index}_link.png"
        return image_url, image_data_b64, image_filename
    if image_data_b64:
        try:
            raw = base64.b64decode(image_data_b64)
        except Exception:
            return image_url, image_data_b64, image_filename
    elif image_url:
        # Auch hier kann im Bildfeld eine Seite statt eines Bildes stehen.
        raw = await _fetch_image_bytes(await _bildadresse_aufloesen(image_url) or image_url)
        if not raw:
            return image_url, image_data_b64, image_filename
    else:
        return image_url, image_data_b64, image_filename
    resized, err = _resize_image_bytes(raw, target_width)
    if err:
        return image_url, image_data_b64, image_filename
    return "", base64.b64encode(resized).decode("ascii"), f"opt{index}_custom.png"


async def _read_welcome_bg_upload(upload_file, max_dim: int = 1600) -> str | None:
    """Validates and reads an uploaded welcome-card background image. Unlike
    _read_embed_image_upload above, this ALWAYS re-encodes to PNG and downscales if needed -
    the upload here is only ever used as compositing input for a freshly-generated 800x280 card
    image on every future join, never forwarded to Discord in its original form, so there's no
    reason to preserve animation/original resolution and every reason to keep the stored value
    small (it lives in guild_configs as base64 TEXT, dumped wholesale into every backup export).
    Returns a base64 PNG string, or None if no file was submitted (the "leave the existing value
    untouched" case - same convention as the SMTP password field and the embed image feature).
    Raises ValueError(message) on an invalid upload, same pattern as _read_embed_image_upload."""
    if not upload_file or not getattr(upload_file, "filename", ""):
        return None
    data = await upload_file.read()
    if not data:
        return None
    if len(data) > MAX_BILD_UPLOAD:
        raise ValueError(f"Bild+zu+groß+(max.+{MAX_BILD_UPLOAD // (1024*1024)}+MB)")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        img = img.convert("RGB")
    except Exception:
        raise ValueError("Ungültiges+Bildformat")
    # Frueher wurde nur auf 1600px laengste Kante begrenzt. Ein quadratisches Foto landete
    # damit als 1600x1600 in der Datenbank - und in jeder Sicherung -, obwohl cogs/welcome.py
    # es beim Zeichnen ohnehin mittig auf 800x280 beschneidet. Das sind elfmal so viele
    # Pixel wie je gebraucht werden. Der Zuschnitt passiert jetzt schon hier, auf die
    # doppelte Kartengroesse: dasselbe Bildergebnis, etwas Reserve nach oben, ein Bruchteil
    # des Platzes. Bereits gespeicherte Bilder bleiben unangetastet.
    img = _cover_crop_pil(img, _KARTE_BREITE * 2, _KARTE_HOEHE * 2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _cover_crop_pil(img, ziel_b: int, ziel_h: int):
    """Skaliert so, dass das Bild die Zielflaeche gerade ausfuellt, und schneidet mittig ab.

    Dasselbe Vorgehen wie _cover_crop() in cogs/welcome.py, nur schon beim Hochladen - wird
    ein Bild kleiner als die Zielflaeche hochgeladen, bleibt es unveraendert, statt
    kuenstlich aufgeblasen zu werden.
    """
    b, h = img.size
    if b <= ziel_b and h <= ziel_h:
        return img
    faktor = max(ziel_b / b, ziel_h / h)
    neu_b, neu_h = max(1, round(b * faktor)), max(1, round(h * faktor))
    img = img.resize((neu_b, neu_h), Image.LANCZOS)
    links, oben = (neu_b - ziel_b) // 2, (neu_h - ziel_h) // 2
    return img.crop((links, oben, links + ziel_b, oben + ziel_h))


async def _read_welcome_overlay_upload(upload_file, max_dim: int = 1600) -> str | None:
    """Validates and reads an uploaded welcome-card OVERLAY image - a separate function from
    _read_welcome_bg_upload() above rather than a shared one with a flag, same "different
    requirements deserve their own clearly-named function" precedent that already separates
    _read_embed_image_upload() from _read_welcome_bg_upload(). The one thing that actually
    differs: this converts to RGBA, not RGB, so the overlay keeps its transparency - the whole
    point of an overlay (e.g. a "shattered glass" crack texture) is to sit on top of the
    finished card with see-through areas, which _read_welcome_bg_upload's RGB conversion would
    destroy. Same downscale-to-1600px-max and base64 PNG return convention otherwise."""
    if not upload_file or not getattr(upload_file, "filename", ""):
        return None
    data = await upload_file.read()
    if not data:
        return None
    if len(data) > MAX_BILD_UPLOAD:
        raise ValueError(f"Bild+zu+groß+(max.+{MAX_BILD_UPLOAD // (1024*1024)}+MB)")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        img = img.convert("RGBA")
    except Exception:
        raise ValueError("Ungültiges+Bildformat")
    # Der Aufleger wird beim Zeichnen auf die Kartenflaeche gestreckt, nicht beschnitten -
    # also hier dieselbe Streckung, nur in doppelter Groesse. Das Bild sieht am Ende genau
    # so aus wie vorher, braucht in der Datenbank aber einen Bruchteil des Platzes.
    ziel = (_KARTE_BREITE * 2, _KARTE_HOEHE * 2)
    if img.size != ziel and (img.width > ziel[0] or img.height > ziel[1]):
        img = img.resize(ziel, Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _embed_channel_is_valid(guild, channel_id: str) -> bool:
    """Whether channel_id is a real text channel OR forum channel of this guild - the two
    target types Embed-Nachrichten supports posting to."""
    return channel_id in {str(c.id) for c in guild.text_channels} | {str(c.id) for c in guild.forums}


def _resolve_forum_tags(forum, tag_ids: list) -> list:
    """Looks up the actual discord.ForumTag objects a forum post should carry, from the ids
    submitted by the dashboard form - create_thread()/Thread.edit() both want real ForumTag
    objects, not bare ids. Silently drops any id that no longer matches one of the forum's
    currently available tags (e.g. an admin deleted that tag in Discord after this post was
    last saved) rather than erroring - same "don't fail on stale references" spirit as the
    rest of this feature."""
    wanted = set(tag_ids)
    return [t for t in forum.available_tags if str(t.id) in wanted]


async def _post_embed_content(channel, name: str, embeds: list, files: list, applied_tags: list | None = None):
    """Sends embed content to a target that's either a normal text channel (plain
    channel.send) or a forum channel. A forum has no "send a message" concept - posting there
    always means creating a new thread ("post"), which requires a title (Discord's own forum
    thread name limit is 100 chars, matching the name field's existing max length here, so no
    separate truncation surprises the admin) and, if the forum is configured to require one,
    at least one tag (ForumChannel.flags.require_tag - callers validate this before calling
    here, since it needs a dashboard-friendly error message rather than a raw Discord
    rejection). Returns (message_id, thread_id) as strings - thread_id is '' for a text
    channel. Raises discord.HTTPException on failure exactly like channel.send() would, so
    every existing caller's error handling keeps working unchanged."""
    if isinstance(channel, discord.ForumChannel):
        result = await channel.create_thread(
            name=name[:100], embeds=embeds, files=files, applied_tags=applied_tags or [],
        )
        return str(result.message.id), str(result.thread.id)
    msg = await channel.send(embeds=embeds, files=files)
    return str(msg.id), ""


async def _fetch_embed_thread(guild, thread_id: int):
    """Resolves a forum post's thread, trying the guild's cache first and falling back to a
    live fetch (archived threads in particular tend to fall out of cache) - raises
    discord.NotFound if the thread is genuinely gone, same as fetch_message() would for a
    regular message, so callers can keep using one shared except-branch for both post types."""
    thread = guild.get_thread(thread_id)
    if thread is not None:
        return thread
    return await guild.fetch_channel(thread_id)


async def _fetch_embed_starter_message(thread):
    """A forum post's editable content lives on its thread's starter message, not on the
    thread object itself (Thread.edit() only touches thread metadata like name/archived/locked,
    never content/embeds/attachments) - starter_message is cache-dependent, fetching by the
    thread's own id (a forum thread's id IS its starter message's id in Discord's data model)
    is the reliable fallback."""
    return thread.starter_message or await thread.fetch_message(thread.id)


def _discord_error_text(e: Exception) -> str:
    """Human-readable text for an exception raised by a Discord send/edit call - discord.py's
    HTTPException carries the actual API error message on .text, but a genuine network-level
    failure (DNS/connection-reset/refused) surfaces as a bare OSError instead: confirmed by
    reading discord.py 2.3.2's own http.py, whose request() retry loop only retries a caught
    OSError on macOS/Windows-specific errno codes (54/10054) and re-raises it unwrapped
    otherwise - on Linux (this project's actual runtime) that's every realistic connection
    failure. OSError has no .text attribute, so building the message via e.text unconditionally
    would itself raise AttributeError for that case - str(e) covers it instead."""
    return getattr(e, "text", None) or str(e)


@web.post("/servers/{guild_id}/embeds/create")
async def embed_post_create(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Server+nicht+gefunden", status_code=302)
    form = await request.form()
    name = form.get("name", "").strip()
    channel_id = form.get("channel_id", "")
    blocks = [b.strip() for b in form.getlist("content_block") if b.strip()]
    image_url = form.get("image_url", "").strip()
    footer_text = form.get("footer_text", "").strip()
    image_file = form.get("image_file")
    has_upload = bool(image_file and getattr(image_file, "filename", ""))
    if not name:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Name+erforderlich", status_code=302)
    if len(name) > 100:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Name+zu+lang+(max.+100+Zeichen)", status_code=302)
    if not _embed_channel_is_valid(guild, channel_id):
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Ungültiger+Kanal", status_code=302)
    if not blocks:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Mindestens+ein+Embed+erforderlich", status_code=302)
    if len(blocks) > 10:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Zu+viele+Embeds+(max.+10)", status_code=302)
    if any(len(b) > 3900 for b in blocks):
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Ein+Embed+ist+zu+lang+(max.+3900+Zeichen)", status_code=302)
    # Discord's per-embed 4096-char description limit (cushioned to 3900 above) is separate
    # from its OTHER hard limit: title+description+footer+field text summed across ALL embeds
    # in one message must stay under 6000 - easily reachable here since up to 10 blocks are
    # each allowed close to 3900 chars (10*3900 far exceeds 6000). Without this check, Discord
    # would reject the send() call outright and the admin would see a raw, confusing
    # "Discord-Fehler:" instead of a clear cause - checked with a safety margin (5900) for the
    # footer text that also counts toward the same combined total.
    if sum(len(b) for b in blocks) + len(footer_text) > 5900:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Alle+Embeds+zusammen+sind+zu+lang+(max.+5900+Zeichen+insgesamt)", status_code=302)
    if image_url and has_upload:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Bitte+nur+Bild-URL+ODER+Datei+hochladen,+nicht+beides", status_code=302)
    if image_url and not image_url.startswith(("http://", "https://")):
        # Discord's API rejects a non-URL image value outright - caught here with a clear
        # cause instead of a raw "Discord-Fehler:" surfacing the API's own wording.
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Bild-URL+muss+mit+http(s)://+beginnen", status_code=302)
    if len(footer_text) > 2048:
        # Discord's own hard limit for embed footer text.
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Footer-Text+zu+lang+(max.+2048+Zeichen)", status_code=302)
    try:
        image_data_b64, image_filename = await _read_embed_image_upload(image_file)
    except ValueError as msg:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error={urllib.parse.quote(str(msg))}", status_code=302)
    channel = guild.get_channel(int(channel_id))
    if not channel:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Kanal+nicht+gefunden", status_code=302)
    is_forum = isinstance(channel, discord.ForumChannel)
    tag_ids = form.getlist("tag_ids") if is_forum else []
    applied_tags = _resolve_forum_tags(channel, tag_ids) if is_forum else []
    if is_forum and channel.flags.require_tag and not applied_tags:
        # Caught here with a clear cause instead of letting create_thread() fail with a raw
        # Discord rejection - found live ("der sagt das der tag fehlt ich kan keinen
        # eintragen"): this forum requires at least one tag on every new post.
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Dieses+Forum+erfordert+mindestens+einen+Tag", status_code=302)
    if is_forum and len(applied_tags) > 5:
        # Same "catch it here with a clear cause" spirit as the require_tag check just above,
        # for the OTHER end of the same limit - discord.py's own Thread.edit() docstring states
        # it outright ("There can only be up to 5 tags applied to a thread") but never actually
        # enforces it client-side, so selecting more than 5 from a forum that happens to offer
        # more than 5 tags would otherwise only surface as a raw, confusing Discord API
        # rejection at create_thread() time instead of a clear dashboard message.
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Maximal+5+Tags+pro+Forum-Beitrag+erlaubt", status_code=302)
    content = _djson.dumps(blocks)
    embeds = _build_freeform_embeds(content, image_url, footer_text, image_filename or "")
    files = _embed_post_files(image_data_b64 or "", image_filename or "")
    try:
        new_message_id, new_thread_id = await _post_embed_content(channel, name, embeds, files, applied_tags)
    except (discord.HTTPException, OSError) as e:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Discord-Fehler:+{urllib.parse.quote(_discord_error_text(e))}", status_code=302)
    await db_exec(
        "INSERT INTO embed_posts (guild_id, name, channel_id, content, message_id, image_url, footer_text, image_data, image_filename, thread_id, applied_tags) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (str(guild_id), name, channel_id, content, new_message_id, image_url, footer_text,
         image_data_b64 or "", image_filename or "", new_thread_id, ",".join(str(t.id) for t in applied_tags)),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=embeds&success=Gepostet", status_code=302)


@web.post("/servers/{guild_id}/embeds/{post_id}/update")
async def embed_post_update(request: Request, guild_id: int, post_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Server+nicht+gefunden", status_code=302)
    post = await db_one("SELECT * FROM embed_posts WHERE id=? AND guild_id=?", (post_id, guild_id))
    if not post:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Nicht+gefunden", status_code=302)
    form = await request.form()
    name = form.get("name", "").strip()
    channel_id = form.get("channel_id", "")
    blocks = [b.strip() for b in form.getlist("content_block") if b.strip()]
    image_url = form.get("image_url", "").strip()
    footer_text = form.get("footer_text", "").strip()
    image_file = form.get("image_file")
    has_upload = bool(image_file and getattr(image_file, "filename", ""))
    remove_image = form.get("remove_image") == "1"
    if not name:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Name+erforderlich", status_code=302)
    if len(name) > 100:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Name+zu+lang+(max.+100+Zeichen)", status_code=302)
    if not _embed_channel_is_valid(guild, channel_id):
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Ungültiger+Kanal", status_code=302)
    if not blocks:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Mindestens+ein+Embed+erforderlich", status_code=302)
    if len(blocks) > 10:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Zu+viele+Embeds+(max.+10)", status_code=302)
    if any(len(b) > 3900 for b in blocks):
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Ein+Embed+ist+zu+lang+(max.+3900+Zeichen)", status_code=302)
    # Same combined-total check as embed_post_create - see the comment there.
    if sum(len(b) for b in blocks) + len(footer_text) > 5900:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Alle+Embeds+zusammen+sind+zu+lang+(max.+5900+Zeichen+insgesamt)", status_code=302)
    if image_url and has_upload:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Bitte+nur+Bild-URL+ODER+Datei+hochladen,+nicht+beides", status_code=302)
    # Unlike the file input, the URL field IS pre-filled with the post's current image_url - so
    # a "remove_image" checkbox submitted alongside that SAME unchanged value just means the
    # admin ticked the box without also touching the URL text (the far more common case, since
    # there's no reason to manually clear a field you're already asking to remove) and
    # remove_image should win exactly as before. Only a genuinely NEW/different URL typed in
    # alongside it is an actual conflict worth rejecting - same "reject an ambiguous combo
    # instead of silently picking one" spirit as the check just above, which would otherwise
    # have that new image silently discarded by remove_image with no indication why.
    if remove_image and (has_upload or (image_url and image_url != (post.get("image_url") or ""))):
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Entweder+Bild+entfernen+ODER+ein+neues+Bild+angeben,+nicht+beides", status_code=302)
    if image_url and not image_url.startswith(("http://", "https://")):
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Bild-URL+muss+mit+http(s)://+beginnen", status_code=302)
    if len(footer_text) > 2048:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Footer-Text+zu+lang+(max.+2048+Zeichen)", status_code=302)
    target_channel = guild.get_channel(int(channel_id))
    if not target_channel:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Kanal+nicht+gefunden", status_code=302)
    is_forum = isinstance(target_channel, discord.ForumChannel)
    tag_ids = form.getlist("tag_ids") if is_forum else []
    applied_tags = _resolve_forum_tags(target_channel, tag_ids) if is_forum else []
    if is_forum and target_channel.flags.require_tag and not applied_tags:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Dieses+Forum+erfordert+mindestens+einen+Tag", status_code=302)
    if is_forum and len(applied_tags) > 5:
        # Same as the identical check in embed_post_create - see the comment there.
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Maximal+5+Tags+pro+Forum-Beitrag+erlaubt", status_code=302)
    try:
        new_image_data_b64, new_image_filename = await _read_embed_image_upload(image_file)
    except ValueError as msg:
        return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error={urllib.parse.quote(str(msg))}", status_code=302)
    # A file input can never be pre-filled with "the image already on this post" (browsers
    # don't allow that, for security reasons) - so an empty file field on a normal re-submit
    # must NOT be read as "remove the image", or every text-only edit would silently wipe out
    # a previously uploaded image. Same "leave blank to keep the existing value" convention
    # already used for e.g. the SMTP password field. Removal instead needs the explicit
    # "🗑 Bild entfernen" checkbox (edit form only, nothing to remove yet when creating).
    if remove_image:
        final_image_url, final_image_data, final_image_filename = "", "", ""
    elif has_upload:
        final_image_url, final_image_data, final_image_filename = "", new_image_data_b64 or "", new_image_filename or ""
    elif image_url:
        final_image_url, final_image_data, final_image_filename = image_url, "", ""
    else:
        final_image_url = post.get("image_url") or ""
        final_image_data = post.get("image_data") or ""
        final_image_filename = post.get("image_filename") or ""
    content = _djson.dumps(blocks)
    embeds = _build_freeform_embeds(content, final_image_url, footer_text, final_image_filename)
    files = _embed_post_files(final_image_data, final_image_filename)
    new_message_id = post["message_id"]
    new_thread_id = post.get("thread_id") or ""
    if channel_id != post["channel_id"]:
        # Moved to a different channel/forum - an embed post lives on a specific message (or,
        # for a forum, a specific thread) in a specific channel, there's no "move to another
        # channel" API for either, so this deletes the old one (best-effort, it may already be
        # gone) and posts fresh in the new target instead.
        old_ch = guild.get_channel(int(post["channel_id"])) if post["channel_id"] else None
        try:
            if post.get("thread_id"):
                old_thread = await _fetch_embed_thread(guild, int(post["thread_id"]))
                await old_thread.delete()
            elif old_ch and post["message_id"]:
                old_msg = await old_ch.fetch_message(int(post["message_id"]))
                await old_msg.delete()
        except Exception:
            pass
        new_ch = target_channel
        try:
            new_message_id, new_thread_id = await _post_embed_content(new_ch, name, embeds, files, applied_tags)
        except (discord.HTTPException, OSError) as e:
            return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Discord-Fehler:+{urllib.parse.quote(_discord_error_text(e))}", status_code=302)
    else:
        ch = target_channel
        if post.get("thread_id"):
            try:
                thread = await _fetch_embed_thread(guild, int(post["thread_id"]))
                starter = await _fetch_embed_starter_message(thread)
                await starter.edit(embeds=embeds, attachments=files)
                # The forum post's title is the thread's own name, and its applied tags are
                # also thread-level metadata - both separate from the message content, kept in
                # sync with what the admin just edited here. Requires "Manage Threads", same
                # permission the bot already needs to have created the thread in the first
                # place. Tags always passed explicitly (even as []) for the same reason
                # attachments are - otherwise a removed tag would just silently stick around.
                thread_updates = {}
                if thread.name != name[:100]:
                    thread_updates["name"] = name[:100]
                if {t.id for t in thread.applied_tags} != {t.id for t in applied_tags}:
                    thread_updates["applied_tags"] = applied_tags
                if thread_updates:
                    await thread.edit(**thread_updates)
            except discord.NotFound:
                # The thread or its starter message was deleted directly in Discord - repost a
                # fresh thread instead of silently leaving the saved content with nothing live.
                try:
                    new_message_id, new_thread_id = await _post_embed_content(ch, name, embeds, files, applied_tags)
                except (discord.HTTPException, OSError) as e:
                    return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Discord-Fehler:+{urllib.parse.quote(_discord_error_text(e))}", status_code=302)
            except Exception as e:
                return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Discord-Fehler:+{urllib.parse.quote(str(e))}", status_code=302)
        elif post["message_id"]:
            try:
                msg = await ch.fetch_message(int(post["message_id"]))
                # attachments is always passed explicitly (even as []) rather than left out -
                # otherwise Discord would keep whatever attachment the message already had,
                # which breaks the moment an admin switches away from an uploaded image (to a
                # URL, or removes it) since the stale attachment would just sit there unused.
                await msg.edit(embeds=embeds, attachments=files)
            except discord.NotFound:
                # The live message was deleted directly in Discord - repost it fresh instead of
                # silently leaving the saved content with no actual message behind it.
                try:
                    new_message_id, new_thread_id = await _post_embed_content(ch, name, embeds, files, applied_tags)
                except (discord.HTTPException, OSError) as e:
                    return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Discord-Fehler:+{urllib.parse.quote(_discord_error_text(e))}", status_code=302)
            except Exception as e:
                return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Discord-Fehler:+{urllib.parse.quote(str(e))}", status_code=302)
        else:
            # No live message/thread yet - e.g. a post restored from a backup (message_id/
            # thread_id are never trusted across a restore, same as ticket_panels). Post it
            # fresh instead of silently saving the new content with nothing live behind it.
            try:
                new_message_id, new_thread_id = await _post_embed_content(ch, name, embeds, files, applied_tags)
            except (discord.HTTPException, OSError) as e:
                return RedirectResponse(f"/servers/{guild_id}?tab=embeds&error=Discord-Fehler:+{urllib.parse.quote(_discord_error_text(e))}", status_code=302)
    await db_exec(
        "UPDATE embed_posts SET name=?, channel_id=?, content=?, message_id=?, image_url=?, footer_text=?, image_data=?, image_filename=?, thread_id=?, applied_tags=? "
        "WHERE id=? AND guild_id=?",
        (name, channel_id, content, new_message_id, final_image_url, footer_text,
         final_image_data, final_image_filename, new_thread_id,
         ",".join(str(t.id) for t in applied_tags), post_id, guild_id),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=embeds&success=Gespeichert", status_code=302)


async def _embed_entfernen(guild_id: int, post_id: int) -> bool:
    """Eine Embed-Nachricht loeschen - in Discord und in der Datenbank.

    Herausgeloest, weil es das jetzt zweimal gibt: einzeln ueber das X in der Zeile und in
    einem Rutsch fuer alles Markierte. Zwei Kopien desselben Ablaufs waeren zwei Stellen,
    an denen man das Loeschen der echten Nachricht vergessen kann.
    """
    post = await db_one("SELECT * FROM embed_posts WHERE id=? AND guild_id=?",
                        (post_id, guild_id))
    if not post:
        return False
    try:
        guild = bot.get_guild(guild_id)
        if guild and post.get("thread_id"):
            # A forum post's live content IS the thread - deleting just the starter message
            # isn't a thing Discord distinguishes from deleting the whole thread anyway, so
            # go straight for the thread itself.
            thread = await _fetch_embed_thread(guild, int(post["thread_id"]))
            await thread.delete()
        elif guild and post.get("message_id") and post.get("channel_id"):
            ch = guild.get_channel(int(post["channel_id"]))
            if ch:
                msg = await ch.fetch_message(int(post["message_id"]))
                await msg.delete()
    except Exception:
        pass
    await db_exec("DELETE FROM embed_posts WHERE id=? AND guild_id=?", (post_id, guild_id))
    return True


@web.post("/servers/{guild_id}/embeds/{post_id}/delete")
async def embed_post_delete(request: Request, guild_id: int, post_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    await _embed_entfernen(guild_id, post_id)
    return RedirectResponse(f"/servers/{guild_id}?tab=embeds&success=Gelöscht", status_code=302)


# ── Markieren, in einem Rutsch loeschen, verschieben ──────────────────────────────────
# Gewuenscht am 18.11.2026: "ich will bei einträgen zb auch die möglichkeit haben das mann
# sachen makieren kann und makierte löchen zu können" - und verschieben.
#
# Die Zeilen bleiben, wie sie sind: das Markieren haengt an Kaestchen, die ueber das
# form-Attribut zu einem Formular AUSSERHALB der Tabelle gehoeren. Ein Formular um die
# Tabelle herum ginge nicht, weil in den Zeilen schon welche stehen und HTML keine
# verschachtelten Formulare kennt.

def _markierte_ids(form) -> list:
    """Die angekreuzten Zeilen - nur Zahlen, hoechstens 200 auf einmal."""
    roh = form.getlist("markiert") if hasattr(form, "getlist") else []
    aus = []
    for wert in roh[:200]:
        try:
            aus.append(int(str(wert)))
        except (TypeError, ValueError):
            continue
    return aus


async def _neu_sortieren(tabelle: str, guild_id, zeile_id: int, richtung: str) -> bool:
    """Eine Zeile einen Platz nach oben oder unten - und die ganze Liste neu durchnummerieren.

    Nicht nur die zwei betroffenen Zeilen tauschen: bestehende Eintraege stehen alle auf 0,
    ein Tausch zweier Nullen waere wirkungslos. Nach dem ersten Verschieben hat die Liste
    feste Plaetze 1..n, und ab da ist jeder weitere Schritt eindeutig.

    Der Tabellenname kommt aus dem Aufruf im Code, nie aus einer Anfrage.
    """
    zeilen = await db_rows(
        f"SELECT id FROM {tabelle} WHERE guild_id=? ORDER BY sortierung, id DESC",
        (str(guild_id),))
    ids = [z["id"] for z in zeilen]
    if zeile_id not in ids:
        return False
    i = ids.index(zeile_id)
    j = i - 1 if richtung == "hoch" else i + 1
    if j < 0 or j >= len(ids):
        return False          # schon ganz oben oder ganz unten - kein Fehler, nur nichts zu tun
    ids[i], ids[j] = ids[j], ids[i]
    for platz, kennung in enumerate(ids, start=1):
        await db_exec(f"UPDATE {tabelle} SET sortierung=? WHERE id=? AND guild_id=?",
                      (platz, kennung, str(guild_id)))
    return True


async def _reihenfolge_setzen(tabelle: str, guild_id, ids: list) -> int:
    """Eine ganze Reihenfolge auf einmal festschreiben - das Gegenstueck zum Ziehen.

    Gegen die Liste des Servers abgeglichen, nicht blind uebernommen: was die Seite
    mitschickt, kann veraltet sein oder gar nicht hierher gehoeren. Fremde Nummern fliegen
    raus, Doppelte auch, und was der Browser nicht kannte (in einem anderen Fenster
    angelegt), haengt hinten an, statt verloren zu gehen.
    """
    vorhanden = [z["id"] for z in await db_rows(
        f"SELECT id FROM {tabelle} WHERE guild_id=? ORDER BY sortierung, id DESC",
        (str(guild_id),))]
    bekannt = set(vorhanden)
    neu = [i for i in dict.fromkeys(ids) if i in bekannt]
    neu += [i for i in vorhanden if i not in set(neu)]
    for platz, zeile_id in enumerate(neu, start=1):
        await db_exec(f"UPDATE {tabelle} SET sortierung=? WHERE id=? AND guild_id=?",
                      (platz, zeile_id, str(guild_id)))
    return len(neu)


@web.post("/servers/{guild_id}/embeds/reihenfolge")
async def embed_posts_order(request: Request, guild_id: int):
    """Nach dem Ziehen: die neue Reihenfolge am Stueck."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    ids = []
    for teil in (form.get("reihenfolge") or "").split(",")[:500]:
        teil = teil.strip()
        if teil.isdigit():
            ids.append(int(teil))
    if ids:
        await _reihenfolge_setzen("embed_posts", guild_id, ids)
    return RedirectResponse(f"/servers/{guild_id}?tab=embeds", status_code=302)


@web.post("/servers/{guild_id}/embeds/markierte-loeschen")
async def embed_posts_bulk_delete(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    ids = _markierte_ids(await request.form())
    if not ids:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=embeds&error=Nichts+markiert", status_code=302)
    weg = 0
    for post_id in ids:
        if await _embed_entfernen(guild_id, post_id):
            weg += 1
    return RedirectResponse(
        f"/servers/{guild_id}?tab=embeds&success={weg}+gelöscht", status_code=302)


@web.post("/servers/{guild_id}/embeds/{post_id}/verschieben")
async def embed_post_move(request: Request, guild_id: int, post_id: int, richtung: str = ""):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    if richtung not in ("hoch", "runter"):
        richtung = "hoch"
    await _neu_sortieren("embed_posts", guild_id, post_id, richtung)
    return RedirectResponse(f"/servers/{guild_id}?tab=embeds", status_code=302)


_EMBED_IMAGE_MEDIA_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "gif": "image/gif", "webp": "image/webp",
}


@web.get("/servers/{guild_id}/embeds/{post_id}/image")
async def embed_post_image(request: Request, guild_id: int, post_id: int):
    """Serves an uploaded embed image for the dashboard's OWN edit-form preview only - never
    used as the actual Discord embed URL (that goes via a real message attachment instead, see
    _embed_post_files()). Same auth/guild-access gate as every other route here, so this never
    needs to be reachable from outside the dashboard."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    post = await db_one(
        "SELECT image_data, image_filename FROM embed_posts WHERE id=? AND guild_id=?",
        (post_id, guild_id),
    )
    if not post or not post.get("image_data"):
        raise HTTPException(status_code=404)
    try:
        raw = base64.b64decode(post["image_data"])
    except Exception:
        raise HTTPException(status_code=404)
    ext = (post.get("image_filename") or "").rsplit(".", 1)[-1].lower()
    media_type = _EMBED_IMAGE_MEDIA_TYPES.get(ext, "application/octet-stream")
    return Response(content=raw, media_type=media_type)


@web.get("/servers/{guild_id}/welcome-card/bg-image")
async def welcome_card_bg_image(request: Request, guild_id: int):
    """Serves the stored welcome-card background image for the dashboard's own preview <img> -
    same admin-preview-only pattern as embed_post_image() above, never used as anything Discord
    itself sees (the background is composited server-side into the generated card PNG)."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    # Die Reiterliste gilt auch hier. Serverzugriff allein genuegt nicht: wer auf "Umfragen"
    # beschraenkt ist, soll das Hintergrundbild des Willkommensreiters nicht abrufen koennen,
    # nur weil diese Route ihren eigenen Weg an der Reiteransicht vorbei nimmt.
    erlaubte = await _viewer_allowed_tabs(request, guild_id)
    if erlaubte is not None and "welcome" not in erlaubte:
        raise HTTPException(status_code=404)
    bg_b64 = await get_guild_config(guild_id, "welcome_card_bg_image")
    if not bg_b64:
        raise HTTPException(status_code=404)
    try:
        raw = base64.b64decode(bg_b64)
    except Exception:
        raise HTTPException(status_code=404)
    return Response(content=raw, media_type="image/png")


# Built-in overlay presets shipped with the bot itself (app/assets/), so admins have something
# to pick from a menu instead of needing to source their own transparent overlay image first -
# user request: "am besten mach da im bot ein menü teil dafür für vorgefertigte sachen wo die
# leute sich da was einfach auswählen können". Keyed by a short, fixed id (never taken from
# request input) so the serving/apply routes below can validate against this dict instead of
# trusting an arbitrary filename - adding a future preset is just one more dict entry plus its
# image file, nothing else needs to change. The one shipped preset was provided by the user for
# this exact purpose (confirmed they hold the rights to redistribute it here).
_ASSETS_DIR = Path(__file__).parent / "assets"
_WELCOME_OVERLAY_PRESETS = {
    "shattered_glass": {"label": "Zersprungenes Glas", "file": "welcome_card_overlay_example.png"},
    "hearts": {"label": "Herzen", "file": "welcome_card_overlay_hearts.png"},
    "pub": {"label": "Kneipe", "file": "welcome_card_overlay_pub.png"},
    "tropical": {"label": "Sommer/Tropisch", "file": "welcome_card_overlay_tropical.png"},
}


async def _resolve_welcome_overlay_choice(choice: str):
    """Resolves the welcome_card_overlay_choice <select> value - shared by server_config_save()
    (actually saving it) and welcome_card_preview() (showing it live before saving) so both stay
    in sync automatically. Returns (explicit, image_b64, preset_marker):
    - choice == "none" -> (True, "", "") - the admin explicitly chose "no overlay".
    - choice is a known preset id -> (True, <base64 PNG>, choice) - reads the bundled file
      (already pre-processed at <=1600px RGBA, see the asset's own generation), no need to run
      it back through _read_welcome_overlay_upload().
    - choice is empty/unrecognized (the placeholder option, or nothing submitted) -> (False,
      None, None) - "no explicit choice was made this submission", caller should fall through to
      whatever else already determines the overlay (a freshly uploaded file, or the guild's
      currently saved value) rather than overwriting it."""
    if choice == "none":
        return True, "", ""
    preset = _WELCOME_OVERLAY_PRESETS.get(choice)
    if preset:
        try:
            raw = (_ASSETS_DIR / preset["file"]).read_bytes()
        except OSError:
            return True, "", ""  # bundled file missing somehow - fail safe to "no overlay"
        return True, base64.b64encode(raw).decode("ascii"), choice
    return False, None, None


class _PreviewAvatar:
    """Stands in for discord.Member.display_avatar - only the one call _make_card() actually
    makes (.replace(format=, size=) then str(...)) needs to work, always resolving to Discord's
    own public default-avatar CDN asset. No real member lookup, no privacy question."""
    def replace(self, format=None, size=None):
        return self

    def __str__(self):
        return "https://cdn.discordapp.com/embed/avatars/0.png"


class _PreviewMember:
    """A minimal stand-in for discord.Member, used only by welcome_card_preview() below so the
    dashboard's live preview can call the exact same _make_card()/fill() the bot uses for a real
    join, without an actual member ever joining. Exposes only the handful of attributes those
    two functions touch - display_avatar/display_name for the card itself, guild.member_count
    so the default "Mitglied #X" subtitle looks realistic even before anything is typed in. No
    .mention attribute - the preview always calls fill(..., plain_mention=True) since card text
    never uses a real Discord mention (see fill()'s own docstring), so nothing here ever reads
    .mention in the first place."""
    def __init__(self, guild):
        self.display_name = "Preview User"
        self.guild = guild
        self.display_avatar = _PreviewAvatar()

    def __str__(self):
        return "Preview User"


@web.post("/servers/{guild_id}/welcome-card/preview")
async def welcome_card_preview(request: Request, guild_id: int):
    """Live preview for the welcome card - renders whatever is CURRENTLY in the dashboard form
    (not yet saved) using the exact same _make_card() the bot calls on a real join, so the
    preview can never visually drift from the real thing. Pure read/render, no guild_configs
    write - safe to call on every debounced keystroke from the frontend."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    # Wie beim Hintergrundbild darueber: die Vorschau zeichnet das gespeicherte Hintergrund-
    # und Aufleger-Bild mit, ein auf andere Reiter beschraenkter Moderator bekaeme sie hier
    # also trotzdem zu sehen.
    erlaubte = await _viewer_allowed_tabs(request, guild_id)
    if erlaubte is not None and "welcome" not in erlaubte:
        raise HTTPException(status_code=404)
    guild = bot.get_guild(guild_id)
    if not guild:
        raise HTTPException(status_code=404)
    form = await request.form()

    # Mirrors server_config_save()'s background-image precedence exactly, just without writing
    # anything: a file picked in THIS request wins, then an explicit removal checkbox, else
    # whatever is already saved for this guild. An invalid upload falls back silently instead of
    # erroring - a live preview shouldn't interrupt someone mid-edit with a failed request.
    try:
        new_bg = await _read_welcome_bg_upload(form.get("welcome_card_bg_image"))
    except ValueError:
        new_bg = None
    if form.get("remove_welcome_card_bg"):
        bg_image_b64 = None
    elif new_bg is not None:
        bg_image_b64 = new_bg
    else:
        bg_image_b64 = await get_guild_config(guild_id, "welcome_card_bg_image")

    # Same precedence for the overlay image, extended with the preset dropdown: a freshly
    # uploaded file wins, then an explicit dropdown choice (see _resolve_welcome_overlay_choice),
    # else whatever is already saved for this guild.
    try:
        new_overlay = await _read_welcome_overlay_upload(form.get("welcome_card_overlay_image"))
    except ValueError:
        new_overlay = None
    if new_overlay is not None:
        overlay_image_b64 = new_overlay
    else:
        explicit, choice_image_b64, _marker = await _resolve_welcome_overlay_choice(
            str(form.get("welcome_card_overlay_choice", ""))
        )
        if explicit:
            overlay_image_b64 = choice_image_b64
        else:
            overlay_image_b64 = await get_guild_config(guild_id, "welcome_card_overlay_image")

    member = _PreviewMember(guild)
    heading_raw = str(form.get("welcome_card_heading_text", ""))
    subtitle_raw = str(form.get("welcome_card_subtitle_text", ""))
    heading_text = _welcome_fill(heading_raw, member, plain_mention=True) if heading_raw else None
    subtitle_text = _welcome_fill(subtitle_raw, member, plain_mention=True) if subtitle_raw else None

    try:
        buf = await _welcome_make_card(
            member,
            str(form.get("welcome_card_circle_color") or "#5865F2"),
            str(form.get("welcome_card_text_color") or "#FFFFFF"),
            str(form.get("welcome_card_username_color") or "#FFDA85"),
            bg_image_b64=bg_image_b64,
            heading_text=heading_text,
            subtitle_text=subtitle_text,
            avatar_shape=str(form.get("welcome_card_avatar_shape") or ""),
            avatar_position=str(form.get("welcome_card_avatar_position") or ""),
            overlay_image_b64=overlay_image_b64,
        )
    except Exception:
        raise HTTPException(status_code=500)
    return Response(content=buf.getvalue(), media_type="image/png")


# ── Role Rules ──────────────────────────────────────────────────────────────
# "IF a member has/lacks certain roles, THEN add/remove roles", live-evaluated by
# cogs/role_rules.py. An action can target a different guild for cross-server sync, but only
# one served by the SAME bot token as the source guild - see _role_rule_target_guilds() and the
# module docstring of cogs/role_rules.py for why that's the only reachable case at evaluation
# time, and why the dropdown below therefore never offers anything else in the first place.

async def _role_rule_target_guilds(request: Request, guild_id: int) -> list:
    guild_bot = bot._bot_for_guild(guild_id)
    if not guild_bot:
        return []
    same_token_ids = {g.id for g in guild_bot.guilds}
    return [g for g in await _guild_list(request) if int(g["id"]) in same_token_ids]


# Upper bound on action blocks per rule - purely a guard against a replayed/hand-crafted
# request submitting thousands of action_idx values, each costing a guild+role validation pass.
# Far above anything the "+ UND.." button is realistically used for.
MAX_RULE_ACTIONS = 25


def _role_rule_match_type_valid(v: str) -> bool:
    return v in ("any", "all", "none")


async def _role_rule_form_data(request: Request, guild: discord.Guild, form) -> tuple[dict | None, str | None]:
    """Shared validation for role-rules/add and .../edit - returns (row_dict, None) on success
    or (None, error_message) on the first validation failure, same "fail with a clear message
    instead of a silent fallback" convention as level_role_add."""
    name = form.get("name", "").strip()[:100]
    match_type = form.get("match_type", "any")
    if not _role_rule_match_type_valid(match_type):
        return None, "Ungültige+Bedingung"
    valid_role_ids = {str(ro.id) for ro in guild.roles if not ro.is_default()}
    # dict.fromkeys(...) dedupes while keeping first-seen order - a normal checkbox list can
    # never submit the same value twice on its own, but a hand-crafted/replayed request could,
    # and without this a duplicate id lands in the stored comma-list verbatim: harmless for
    # _matches()'s own set-based evaluation (which dedupes implicitly), but the dashboard's
    # read-only summary row builds its role-name list from a plain list comprehension over the
    # same string, so a stored "500,500" visibly renders as "@Member, @Member" twice.
    match_role_ids = list(dict.fromkeys(r for r in form.getlist("match_role_ids") if r in valid_role_ids))
    if not match_role_ids:
        return None, "Mindestens+eine+Bedingungs-Rolle+erforderlich"
    # One rule carries a LIST of action blocks ("gib Rolle A" UND "nimm Rolle B"), each with
    # its own action, target server and roles - the form submits one hidden action_idx per
    # block plus that block's own suffixed fields, so a block deleted in the browser simply
    # stops submitting anything and needs no separate bookkeeping.
    allowed_targets = {g["id"] for g in await _role_rule_target_guilds(request, guild.id)}
    block_indices = list(dict.fromkeys(form.getlist("action_idx")))
    if not block_indices:
        return None, "Mindestens+eine+Aktion+erforderlich"
    if len(block_indices) > MAX_RULE_ACTIONS:
        # Rejected, not silently truncated: quietly dropping the blocks past the limit would
        # save a rule that does LESS than what the form showed, and the redirect would still
        # say "saved" - the one outcome an admin has no way to notice.
        return None, f"Höchstens+{MAX_RULE_ACTIONS}+Aktionen+pro+Regel"
    actions = []
    for idx in block_indices:
        action = form.get(f"action_{idx}", "add")
        if action not in ("add", "remove"):
            return None, "Ungültige+Aktion"
        action_guild_id = form.get(f"action_guild_id_{idx}", "")
        if action_guild_id not in allowed_targets:
            return None, "Ungültiger+Zielserver"
        target_guild = bot.get_guild(int(action_guild_id))
        if not target_guild:
            return None, "Zielserver+nicht+gefunden"
        valid_action_role_ids = {str(ro.id) for ro in target_guild.roles if not ro.is_default()}
        action_role_ids = list(dict.fromkeys(
            r for r in form.getlist(f"action_role_ids_{idx}") if r in valid_action_role_ids))
        if not action_role_ids:
            return None, "Mindestens+eine+Aktions-Rolle+je+Aktion+erforderlich"
        # Snapshot of what each picked role looks like RIGHT NOW, so cogs/role_rules.py can
        # recreate it on the target guild if it gets deleted later (a bare id resolves to
        # nothing once the role is gone - no name to recreate it under). Taken here rather than
        # in the cog because this is the only moment the role is guaranteed to still exist: the
        # ids above were just validated against target_guild.roles. Refreshed on every save, so
        # renaming a role in Discord and re-saving the rule updates the snapshot too.
        _t_roles = {str(ro.id): ro for ro in target_guild.roles}
        actions.append({
            "action": action,
            "guild_id": action_guild_id,
            "role_ids": action_role_ids,
            "meta": {
                rid: {
                    "name": _t_roles[rid].name,
                    "color": _t_roles[rid].colour.value,
                    "hoist": _t_roles[rid].hoist,
                    "mentionable": _t_roles[rid].mentionable,
                }
                for rid in action_role_ids if rid in _t_roles
            },
        })
    # The legacy single-action columns mirror the FIRST block - see database.py's migration
    # note for why they are kept written rather than retired.
    _first = actions[0]
    action, action_guild_id = _first["action"], _first["guild_id"]
    action_role_ids = _first["role_ids"]
    action_role_meta = _djson.dumps(_first["meta"])
    try:
        priority = int(form.get("priority", "100"))
        if not (1 <= priority <= 1000):
            raise ValueError
    except ValueError:
        return None, "Ungültige+Priorität+(1-1000)"
    enabled = 1 if form.get("enabled") == "1" else 0
    return {
        "name": name, "match_type": match_type, "match_role_ids": ",".join(match_role_ids),
        "action": action, "action_guild_id": action_guild_id,
        "action_role_ids": ",".join(action_role_ids), "action_role_meta": action_role_meta,
        "actions": _djson.dumps(actions), "priority": priority, "enabled": enabled,
        # Die Nachricht, die DIESE Regel schickt, und ob sie ueberhaupt eine schickt.
        # Beides gehoert zur Regel: bei mehreren Regeln will man je Anlass etwas anderes
        # schreiben - und die eine melden, die andere nicht. 1800 statt 2000, weil die
        # Platzhalter erst beim Senden eingesetzt werden und den Text laenger machen
        # koennen, als er hier aussieht.
        "dm_text": (form.get("dm_text") or "").strip()[:1800],
        "dm_enabled": 1 if form.get("dm_enabled") else 0,
        # Nimmt die Regel ihre Rolle wieder weg, wenn die Voraussetzung wegfaellt?
        # Standardmaessig aus: wer die Zielrollen bisher auch von Hand vergeben hat,
        # saehe sie sonst nach dem naechsten Durchgang verschwinden.
        "revoke_on_loss": 1 if form.get("revoke_on_loss") else 0,
    }, None


@web.post("/servers/{guild_id}/role-rules/add")
async def role_rule_add(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    data, error = await _role_rule_form_data(request, guild, form)
    if error:
        return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&error={error}", status_code=302)
    await db_exec(
        "INSERT INTO role_rules (guild_id,name,match_type,match_role_ids,action,action_guild_id,action_role_ids,action_role_meta,actions,priority,enabled,dm_text,dm_enabled,revoke_on_loss) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (str(guild_id), data["name"], data["match_type"], data["match_role_ids"], data["action"],
         data["action_guild_id"], data["action_role_ids"], data["action_role_meta"],
         data["actions"], data["priority"], data["enabled"], data["dm_text"],
         data["dm_enabled"], data["revoke_on_loss"]),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Regel+hinzugefügt", status_code=303)


@web.post("/servers/{guild_id}/role-rules/edit/{rule_id}")
async def role_rule_edit(request: Request, guild_id: int, rule_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    data, error = await _role_rule_form_data(request, guild, form)
    if error:
        return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&error={error}", status_code=302)
    await db_exec(
        "UPDATE role_rules SET name=?, match_type=?, match_role_ids=?, action=?, action_guild_id=?, "
        "action_role_ids=?, action_role_meta=?, actions=?, priority=?, enabled=?, dm_text=?, "
        "dm_enabled=?, revoke_on_loss=? "
        "WHERE id=? AND guild_id=?",
        (data["name"], data["match_type"], data["match_role_ids"], data["action"],
         data["action_guild_id"], data["action_role_ids"], data["action_role_meta"],
         data["actions"], data["priority"], data["enabled"], data["dm_text"],
         data["dm_enabled"], data["revoke_on_loss"], rule_id, str(guild_id)),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Regel+gespeichert", status_code=303)


@web.post("/servers/{guild_id}/role-rules/delete/{rule_id}")
async def role_rule_delete(request: Request, guild_id: int, rule_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    await db_exec("DELETE FROM role_rules WHERE id=? AND guild_id=?", (rule_id, str(guild_id)))
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Regel+entfernt", status_code=303)


@web.post("/servers/{guild_id}/role-rules/toggle/{rule_id}")
async def role_rule_toggle(request: Request, guild_id: int, rule_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    await db_exec(
        "UPDATE role_rules SET enabled = 1 - enabled WHERE id=? AND guild_id=?",
        (rule_id, str(guild_id)),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Aktualisiert", status_code=303)


@web.post("/servers/{guild_id}/role-rules/save-interval")
async def role_rule_save_interval(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    try:
        interval = int(form.get("interval_minutes", "0"))
        if not (0 <= interval <= 1440):
            raise ValueError
    except ValueError:
        return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&error=Ungültiges+Intervall+(0-1440)", status_code=302)
    await set_guild_config(guild_id, "role_rules_interval_minutes", str(interval))
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Intervall+gespeichert", status_code=303)


@web.post("/servers/{guild_id}/role-rules/save-autocreate")
async def role_rule_save_autocreate(request: Request, guild_id: int):
    """Whether cogs/role_rules.py may recreate an action role that no longer exists on the
    target server. Stored as "1"/"0" with an ABSENT key meaning on - the behaviour was
    user-requested as what the feature should simply do, so an install that never touches this
    switch gets it, and only an explicit opt-out writes "0"."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    await set_guild_config(guild_id, "role_rules_autocreate",
                           "1" if form.get("autocreate") == "1" else "0")
    return RedirectResponse(f"/servers/{guild_id}?tab=rolerules&success=Gespeichert", status_code=303)


# ── Server User Access ────────────────────────────────────────────────────────

@web.post("/servers/{guild_id}/users/{user_id}/grant")
async def server_grant_user(request: Request, guild_id: int, user_id: int):
    if r := admin_redirect(request): return r
    await db_exec(
        "INSERT OR IGNORE INTO user_guild_permissions (user_id, guild_id) VALUES (?,?)",
        (user_id, str(guild_id)),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=users&success=Zugriff+gewährt", status_code=302)


@web.post("/servers/{guild_id}/users/{user_id}/revoke")
async def server_revoke_user(request: Request, guild_id: int, user_id: int):
    if r := admin_redirect(request): return r
    await db_exec(
        "DELETE FROM user_guild_permissions WHERE user_id=? AND guild_id=?",
        (user_id, str(guild_id)),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=users&success=Zugriff+entzogen", status_code=302)


@web.post("/servers/{guild_id}/users/{user_id}/admin")
async def server_user_admin_toggle(request: Request, guild_id: int, user_id: int):
    """Macht einen freigegebenen Moderator zum Admin DIESES Servers - oder wieder zurueck."""
    if r := admin_redirect(request): return r
    row = await db_one(
        "SELECT is_admin FROM user_guild_permissions WHERE user_id=? AND guild_id=?",
        (user_id, str(guild_id)),
    )
    if not row:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=users&error=Kein+Zugriff+gewährt", status_code=302)
    neu = 0 if row["is_admin"] else 1
    await db_exec(
        "UPDATE user_guild_permissions SET is_admin=? WHERE user_id=? AND guild_id=?",
        (neu, user_id, str(guild_id)),
    )
    meldung = "Server-Admin+gesetzt" if neu else "Server-Admin+entfernt"
    return RedirectResponse(f"/servers/{guild_id}?tab=users&success={meldung}", status_code=302)


@web.post("/servers/{guild_id}/users/{user_id}/tabs")
async def server_user_tabs_save(request: Request, guild_id: int, user_id: int):
    """User-requested ("manche brauchen nur umfragen oder tikets") - narrows an ALREADY-granted
    moderator down to only some of this server's tabs, without touching whether they have
    access to the server at all (that stays user_guild_permissions' own grant/revoke above)."""
    if r := admin_redirect(request): return r
    row = await db_one(
        "SELECT 1 FROM user_guild_permissions WHERE user_id=? AND guild_id=?", (user_id, str(guild_id))
    )
    if not row:
        return RedirectResponse(f"/servers/{guild_id}?tab=users&error=Kein+Zugriff+gewährt", status_code=302)
    form = await request.form()
    submitted = {t for t in form.getlist("tabs") if t in _MODERATOR_RESTRICTABLE_TABS}
    # Every toggleable tab checked is equivalent to no restriction at all - stored as an empty
    # string so it reads the exact same way as "never restricted" everywhere else (an admin who
    # later ADDS a brand-new feature tab shouldn't have it silently stay blocked for a moderator
    # who was simply granted "everything" back when fewer tabs existed).
    allowed_tabs = "" if submitted == set(_MODERATOR_RESTRICTABLE_TABS.keys()) else ",".join(sorted(submitted))
    await db_exec(
        "UPDATE user_guild_permissions SET allowed_tabs=? WHERE user_id=? AND guild_id=?",
        (allowed_tabs, user_id, str(guild_id)),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=users&success=Rechte+gespeichert", status_code=302)


# ── Reaction Roles ────────────────────────────────────────────────────────────

@web.post("/servers/{guild_id}/reaction_roles/add")
async def rr_add(request: Request, guild_id: int):
    """Adds ONE OR MORE emoji->role mappings to the same message in one go.

    User-requested ("waere cool und einfacher wenn man mehrere reactionroles auf einmal
    hinzufuegen kann anstatt immer nur eine.... das wird naemlich dann sehr schnell
    unuebersichtlich") - a role-picker message typically carries a dozen mappings, and the
    channel and message id are identical for every one of them. The form therefore asks for
    those once and submits a parallel list of emoji/role pairs: the channel lookup, the role
    validation and - the expensive part - the message fetch happen ONCE for the whole batch
    instead of once per mapping.
    """
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    channel_id = form.get("channel_id", "")
    message_id = form.get("message_id", "")
    # Parallel lists rather than indexed field names: a row always submits BOTH its text input
    # and its select (an untouched one as empty strings), and a row deleted in the browser
    # submits neither - so the two lists can only ever line up.
    emojis = form.getlist("emoji")
    role_ids = form.getlist("role_id")
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Bot+nicht+verbunden", status_code=302)
    try:
        channel_id_i, message_id_i = int(channel_id), int(message_id)
    except (ValueError, TypeError):
        return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Ungültige+Eingabe", status_code=302)
    # Neither the target channel nor the role were ever checked against this guild's actual
    # channels/roles before - the same cross-guild validation gap fixed for practically every
    # other channel/role picker in the project.
    channel = guild.get_channel(channel_id_i)
    if not channel:
        return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Kanal+nicht+gefunden", status_code=302)

    # Everything is validated BEFORE the first reaction is placed: a batch that turns out to be
    # half-wrong would otherwise leave some reactions already sitting on the message in Discord
    # with nothing in the database behind them, and no hint which ones.
    pairs = []
    seen_emojis = set()
    for raw_emoji, raw_role in zip(emojis, role_ids):
        # Normalized before anything else looks at it - see normalize_reaction_emoji() for why
        # a custom emoji stored in a looser spelling produces a reaction that is placed,
        # looks clickable, and silently never grants a role.
        one_emoji, one_role = normalize_reaction_emoji(raw_emoji), raw_role.strip()
        if not one_emoji and not one_role:
            continue  # an empty row the admin added and never filled in
        if not one_emoji or not one_role:
            return RedirectResponse(
                f"/servers/{guild_id}?tab=rr&error=Jede+Zeile+braucht+Emoji+UND+Rolle", status_code=302)
        if one_emoji in seen_emojis:
            # Discord allows one reaction per emoji per message, so two rows with the same
            # emoji cannot both work - the second would just overwrite the first. Rejected
            # instead of silently dropping one of the two roles the admin picked.
            return RedirectResponse(
                f"/servers/{guild_id}?tab=rr&error=Emoji+"
                f"{urllib.parse.quote_plus(one_emoji)}+doppelt+vergeben", status_code=302)
        seen_emojis.add(one_emoji)
        try:
            role_id_i = int(one_role)
        except (ValueError, TypeError):
            return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Ungültige+Eingabe", status_code=302)
        if not guild.get_role(role_id_i):
            return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Rolle+nicht+gefunden", status_code=302)
        pairs.append((one_emoji, role_id_i))
    if not pairs:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=rr&error=Mindestens+eine+Zuordnung+erforderlich", status_code=302)
    try:
        msg = await channel.fetch_message(message_id_i)
    except Exception:
        return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Nachricht+nicht+gefunden", status_code=302)

    # Roles the bot provably cannot hand out: either it lacks "Manage Roles" entirely, or the
    # role sits at or above its own top role in the hierarchy. Both fail only at CLICK time,
    # deep inside the gateway handler, where the sole trace is a console line nobody watching
    # the dashboard will ever see. Reported here instead - but the rows are still saved rather
    # than rejected: fixing the role order in Discord afterwards makes them work as configured,
    # and refusing the save would just mean typing everything in again later.
    me = guild.me

    added, failed, blocked = 0, [], []
    for one_emoji, role_id_i in pairs:
        try:
            # This route never actually placed the reaction on the message at all - it only
            # wrote a DB row. /reactionrole-add in Discord does this already; without it, a
            # reaction role configured via the dashboard has nothing for anyone to click in
            # Discord at all, unless someone happens to react with that exact emoji first.
            await msg.add_reaction(one_emoji)
        except (discord.HTTPException, discord.NotFound):
            # One unusable emoji must not discard the rest of the batch - collected and named
            # in the result message instead, so the admin knows exactly which one to fix.
            failed.append(one_emoji)
            continue
        # Same de-dup fix as the Discord command: without this, adding a second mapping for the
        # same message+emoji (e.g. to change the granted role) would silently never take
        # effect, since _handle_reaction only ever reads the first matching row.
        existing = await db_one(
            "SELECT id FROM reaction_roles WHERE guild_id=? AND message_id=? AND emoji=?",
            (guild_id, message_id_i, one_emoji),
        )
        if existing:
            await db_exec("UPDATE reaction_roles SET role_id=?, channel_id=? WHERE id=?",
                           (role_id_i, channel_id_i, existing["id"]))
        else:
            await db_exec(
                "INSERT INTO reaction_roles (guild_id,channel_id,message_id,emoji,role_id) VALUES (?,?,?,?,?)",
                (guild_id, channel_id_i, message_id_i, one_emoji, role_id_i),
            )
        added += 1
        # Only checked for mappings that actually made it in: warning about a role whose
        # reaction Discord just rejected would point at the wrong problem entirely.
        role_obj = guild.get_role(role_id_i)
        if me is not None and role_obj is not None and (
                not me.guild_permissions.manage_roles or role_obj >= me.top_role):
            blocked.append(role_obj.name)
    if failed:
        note = urllib.parse.quote_plus(" ".join(failed))
        if not added:
            return RedirectResponse(
                f"/servers/{guild_id}?tab=rr&error=Ungültiger+Emoji:+{note}", status_code=302)
        msg = f"{added}+hinzugefügt,+ungültiger+Emoji:+{note}"
        if blocked:
            msg += ("+—+ACHTUNG:+der+Bot+kann+diese+Rolle(n)+nicht+vergeben:+"
                    + urllib.parse.quote_plus(", ".join(dict.fromkeys(blocked))))
        return RedirectResponse(f"/servers/{guild_id}?tab=rr&success={msg}", status_code=302)
    label = "Reaction+Role" if added == 1 else "Reaction+Roles"
    msg = f"{added}+{label}+hinzugefügt"
    if blocked:
        names = urllib.parse.quote_plus(", ".join(dict.fromkeys(blocked)))
        msg += f"+—+ACHTUNG:+der+Bot+kann+diese+Rolle(n)+nicht+vergeben:+{names}+(Rolle+in+Discord+über+die+Bot-Rolle+ziehen+bzw.+„Rollen+verwalten“+geben)"
    return RedirectResponse(f"/servers/{guild_id}?tab=rr&success={msg}", status_code=302)


@web.post("/servers/{guild_id}/reaction_roles/{rr_id}/delete")
async def rr_delete(request: Request, guild_id: int, rr_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    row = await db_one("SELECT * FROM reaction_roles WHERE id=? AND guild_id=?", (rr_id, guild_id))
    if row:
        # Best-effort: remove the bot's own reaction too, otherwise the emoji stays on the
        # message looking just as clickable as before, but silently does nothing afterwards.
        guild = bot.get_guild(guild_id)
        channel = guild.get_channel(row["channel_id"]) if guild else None
        if channel:
            try:
                msg = await channel.fetch_message(row["message_id"])
                # guild.me can be None when the bot's own member object is not in the cache,
                # and remove_reaction(emoji, None) then raises inside this best-effort block -
                # the reaction silently stays on the message, still looking clickable. The
                # per-guild bot's own user works just as well as the target here.
                await msg.remove_reaction(row["emoji"], guild.me or bot._bot_for_guild(guild_id).user)
            except Exception:
                pass
    await db_exec("DELETE FROM reaction_roles WHERE id=? AND guild_id=?", (rr_id, guild_id))
    return RedirectResponse(f"/servers/{guild_id}?tab=rr&success=Reaction+Role+gelöscht", status_code=302)


@web.post("/servers/{guild_id}/reaction_roles/{rr_id}/edit")
async def rr_edit(
    request: Request, guild_id: int, rr_id: int,
    channel_id: str = Form(...), message_id: str = Form(...),
    emoji: str = Form(...), role_id: str = Form(...),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    row = await db_one("SELECT * FROM reaction_roles WHERE id=? AND guild_id=?", (rr_id, guild_id))
    if not row:
        return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Nicht+gefunden", status_code=302)
    emoji = normalize_reaction_emoji(emoji)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Bot+nicht+verbunden", status_code=302)
    try:
        channel_id_i, message_id_i, role_id_i = int(channel_id), int(message_id), int(role_id)
    except (ValueError, TypeError):
        return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Ungültige+Eingabe", status_code=302)
    channel = guild.get_channel(channel_id_i)
    if not channel:
        return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Kanal+nicht+gefunden", status_code=302)
    role = guild.get_role(role_id_i)
    if not role:
        return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Rolle+nicht+gefunden", status_code=302)

    target_changed = (channel_id_i, message_id_i, emoji) != (row["channel_id"], row["message_id"], row["emoji"])
    if target_changed:
        # Editing into a combo another row already owns would leave two DB rows for the same
        # message+emoji, only one of which _handle_reaction ever reads - reject instead of
        # silently shadowing it.
        conflict = await db_one(
            "SELECT id FROM reaction_roles WHERE guild_id=? AND message_id=? AND emoji=? AND id!=?",
            (guild_id, message_id_i, emoji, rr_id),
        )
        if conflict:
            return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Kombination+existiert+bereits", status_code=302)
        try:
            new_msg = await channel.fetch_message(message_id_i)
        except Exception:
            return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Nachricht+nicht+gefunden", status_code=302)
        try:
            await new_msg.add_reaction(emoji)
        except (discord.HTTPException, discord.NotFound):
            return RedirectResponse(f"/servers/{guild_id}?tab=rr&error=Ungültiger+Emoji", status_code=302)
        # Best-effort: remove the reaction from the OLD message/emoji so it doesn't keep looking
        # clickable there while silently doing nothing anymore.
        old_channel = guild.get_channel(row["channel_id"])
        if old_channel:
            try:
                old_msg = await old_channel.fetch_message(row["message_id"])
                # Same guild.me fallback as in rr_delete.
                await old_msg.remove_reaction(row["emoji"], guild.me or bot._bot_for_guild(guild_id).user)
            except Exception:
                pass

    await db_exec(
        "UPDATE reaction_roles SET channel_id=?, message_id=?, emoji=?, role_id=? WHERE id=? AND guild_id=?",
        (channel_id_i, message_id_i, emoji, role_id_i, rr_id, guild_id),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=rr&success=Reaction+Role+aktualisiert", status_code=302)


# ── Custom Commands ───────────────────────────────────────────────────────────

@web.post("/servers/{guild_id}/commands/add")
async def cmd_add(
    request: Request, guild_id: int,
    trigger: str = Form(...), response: str = Form(...),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    trigger = trigger.lower().strip("!").strip()
    if not trigger:
        return RedirectResponse(f"/servers/{guild_id}?tab=commands&error=Trigger+darf+nicht+leer+sein", status_code=302)
    b = bot._bot_for_guild(guild_id)
    # Same addition as in the /addcommand slash command: the birthday command left
    # b.commands when it became per-guild configurable, so it has to be checked separately.
    birthday_words = parse_command_triggers(
        await get_guild_config(guild_id, "birthday_commands") or "",
        bot_worte("birthday_commands", await bot_lang(guild_id)))
    if (b and trigger in {c.name for c in b.commands}) or trigger in birthday_words:
        # Same reasoning as the /addcommand slash command: this cog's on_message and
        # discord.py's own classic-command dispatcher (command_prefix="!") both run
        # independently for every message - a trigger matching a real command's name
        # (currently only "geburtstag") would fire both, sending two unrelated responses.
        return RedirectResponse(f"/servers/{guild_id}?tab=commands&error=Reservierter+Befehlsname", status_code=302)
    if len(response) > 2000:
        # Discord's hard limit for a plain message - on_message sends this as-is when the
        # command is triggered, so anything longer would silently never work (now also
        # caught defensively there, but rejecting it here lets the admin fix it immediately).
        return RedirectResponse(f"/servers/{guild_id}?tab=commands&error=Antwort+zu+lang+(max.+2000+Zeichen)", status_code=302)
    # Same fix as the /addcommand slash command: a bare `except Exception` around the INSERT
    # used to stand in for "trigger already exists", which could just as easily swallow an
    # unrelated DB error and still report success. Atomic upsert instead.
    await db_exec(
        "INSERT INTO custom_commands (guild_id,trigger,response) VALUES (?,?,?) "
        "ON CONFLICT(guild_id,trigger) DO UPDATE SET response=excluded.response",
        (guild_id, trigger, response),
    )
    return RedirectResponse(f"/servers/{guild_id}?tab=commands&success=Command+gespeichert", status_code=302)


@web.post("/servers/{guild_id}/commands/{cmd_id}/delete")
async def cmd_delete(request: Request, guild_id: int, cmd_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    await db_exec("DELETE FROM custom_commands WHERE id=? AND guild_id=?", (cmd_id, guild_id))
    return RedirectResponse(f"/servers/{guild_id}?tab=commands&success=Command+gelöscht", status_code=302)


# ── Giveaways ─────────────────────────────────────────────────────────────────

@web.post("/servers/{guild_id}/giveaways/start")
async def giveaway_start_web(
    request: Request, guild_id: int,
    channel_id: str = Form(...), prize: str = Form(...),
    duration: int = Form(...), winners: int = Form(1),
):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    if winners < 1:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=giveaways&error=Anzahl+Gewinner+muss+mindestens+1+sein", status_code=302
        )
    if duration < 1:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=giveaways&error=Dauer+muss+mindestens+1+Minute+sein", status_code=302
        )
    if len(prize) > 240:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=giveaways&error=Preis+darf+max.+240+Zeichen+lang+sein", status_code=302
        )
    try:
        channel = bot.get_channel(int(channel_id))
    except (ValueError, TypeError):
        channel = None
    if not channel or channel.guild.id != guild_id:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=giveaways&error=Kanal+nicht+gefunden", status_code=302
        )
    ends_at = datetime.datetime.utcnow() + datetime.timedelta(minutes=duration)
    embed = discord.Embed(
        title=f"🎉 GIVEAWAY: {prize}",
        description=(
            f"Reagiere mit 🎉 um teilzunehmen!\n\n"
            f"**Gewinner:** {winners}\n"
            f"**Endet:** {discord.utils.format_dt(ends_at, 'R')}"
        ),
        color=0x7c3aed,
    )
    embed.set_footer(text=f"Endet am {ends_at.strftime('%d.%m.%Y %H:%M')} UTC")
    msg = await channel.send(embed=embed)
    await msg.add_reaction("🎉")

    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO giveaways (guild_id,channel_id,message_id,prize,winners,ends_at,created_by) "
            "VALUES (?,?,?,?,?,?,?)",
            (guild_id, channel.id, msg.id, prize, winners,
             ends_at.isoformat(), request.session.get("user_id") or 0),
        )
        await db.commit()
        gid = cur.lastrowid

    g = await db_one("SELECT * FROM giveaways WHERE id=?", (gid,))
    b = bot._bot_for_guild(guild_id)
    cog = b.cogs.get("Giveaways") if b else None
    if cog and g:
        cog._schedule(g)
    await _log_bot_event(
        bot, guild_id, "🎉", "Giveaway gestartet", "giveaway",
        plain=f"{prize} · #{channel.name} · {winners} Gewinner",
    )

    return RedirectResponse(
        f"/servers/{guild_id}?tab=giveaways&success=Giveaway+gestartet", status_code=302
    )


@web.post("/servers/{guild_id}/giveaways/{gid}/end")
async def giveaway_end_web(request: Request, guild_id: int, gid: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    g = await db_one("SELECT id FROM giveaways WHERE id=? AND guild_id=?", (gid, guild_id))
    if not g:
        return RedirectResponse(f"/servers/{guild_id}?tab=giveaways&error=Giveaway+nicht+gefunden", status_code=302)
    b = bot._bot_for_guild(guild_id)
    cog = b.cogs.get("Giveaways") if b else None
    if not cog:
        return RedirectResponse(f"/servers/{guild_id}?tab=giveaways&error=Bot+nicht+online", status_code=302)
    await cog._end_giveaway(gid)
    return RedirectResponse(f"/servers/{guild_id}?tab=giveaways", status_code=302)


@web.post("/servers/{guild_id}/giveaways/{gid}/reroll")
async def giveaway_reroll_web(request: Request, guild_id: int, gid: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    b = bot._bot_for_guild(guild_id)
    cog = b.cogs.get("Giveaways") if b else None
    if not cog:
        return RedirectResponse(f"/servers/{guild_id}?tab=giveaways&error=Bot+nicht+online", status_code=302)
    await db_exec("UPDATE giveaways SET ended=0 WHERE id=? AND guild_id=?", (gid, guild_id))
    await cog._end_giveaway(gid)
    return RedirectResponse(f"/servers/{guild_id}?tab=giveaways", status_code=302)


# ── Polls ─────────────────────────────────────────────────────────────────────

@web.post("/servers/{guild_id}/polls/create")
async def poll_create_web(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    # Manual form parsing (not typed Form(...) params) since this route also needs a file
    # upload + form.getlist() for the variable option count - same style as embed_post_create,
    # which has the identical "image URL or upload" field.
    form = await request.form()
    channel_id = form.get("channel_id", "")
    question = form.get("question", "").strip()
    # Per-option label/image-url/image-file/link fields are submitted as four PARALLEL lists
    # (one dashboard row per option, always all four slots present even when empty since
    # they're plain text/url/file inputs) - zipped together BEFORE filtering so a row's image/
    # link never end up misaligned with a different row's label. A row only survives if it has
    # a non-empty LABEL (a picture with no button text makes no sense); its image/link may be
    # empty or absent.
    raw_labels = form.getlist("option")
    raw_images = form.getlist("option_image")
    raw_image_files = form.getlist("option_image_file")
    raw_links = form.getlist("option_link")
    raw_images += [""] * (len(raw_labels) - len(raw_images))
    raw_image_files += [None] * (len(raw_labels) - len(raw_image_files))
    raw_links += [""] * (len(raw_labels) - len(raw_links))
    options = [
        (lbl.strip(), img.strip(), img_file, link.strip(), MAX_BILD_BREITE)
        for lbl, img, img_file, link in zip(raw_labels, raw_images, raw_image_files, raw_links)
        if lbl.strip()
    ]
    multiple = bool(form.get("multiple_choice", ""))
    show_started = bool(form.get("show_started", ""))
    show_ranking = bool(form.get("show_ranking", ""))
    # 2 = nebeneinander, alles andere untereinander. Bewusst eng gefasst: was hier
    # ankommt, geht ungeprueft in die Bildberechnung.
    layout_spalten = 1 if str(form.get("layout_spalten", "2")).strip() == "1" else 2
    bild_verhaeltnis = ""   # kein Feld mehr - der Bot waehlt das Format selbst
    bar_color = _clamp_poll_bar_color(form.get("bar_color", ""))
    try:
        duration_minutes = int(form.get("duration_minutes") or 0)
    except (ValueError, TypeError):
        duration_minutes = 0
    starts_at_raw = form.get("starts_at", "").strip()
    end_mode = form.get("end_mode", "duration")
    if end_mode not in ("duration", "fixed"):
        end_mode = "duration"
    ends_at_fixed_raw = form.get("ends_at_fixed", "").strip()

    if len(options) < 2:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Mindestens+2+Optionen+nötig", status_code=302)
    if len(options) > 25:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Maximal+25+Optionen+erlaubt", status_code=302)
    if len({o[0].casefold() for o in options}) != len(options):
        # Case-insensitive on purpose - "dwad" and "Dwad" as two separate buttons would look just
        # as duplicated/confusing to a voter as two literal "dwad"s (the reported bug: three
        # buttons all reading "dwad", no way to tell which is which - screenshot showed a real
        # poll in exactly this state).
        return RedirectResponse(
            f"/servers/{guild_id}?tab=polls&error=Optionen+müssen+unterschiedliche+Namen+haben", status_code=302
        )
    if len(question) > 200:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Frage+zu+lang+(max.+200+Zeichen)", status_code=302)
    if duration_minutes < 0 or duration_minutes > 10080:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Ungültige+Dauer", status_code=302)

    # Optional scheduled start ("ich will angeben können wann die anfängt") + a toggle between
    # a relative duration or a fixed absolute end datetime ("entweder dauer oder mit datum unt
    # uhrzeit"). Both raw datetime-local values are interpreted in the viewer's own dashboard
    # timezone (same _aware()/_request_tz pattern events_create uses) and then converted to a
    # NAIVE UTC isoformat string for storage - matching cogs/polls.py's own existing convention
    # for ends_at (built from datetime.utcnow(), compared against datetime.utcnow() again in
    # _schedule/_start_poll), not the separate Europe/Berlin-normalized convention scheduled
    # messages/events use elsewhere in this file.
    tz = _request_tz.get()
    now_utc = datetime.datetime.utcnow()
    starts_at_store = ""
    starts_dt_utc = None
    if starts_at_raw:
        try:
            starts_dt = _aware(datetime.datetime.fromisoformat(starts_at_raw), tz)
        except ValueError:
            return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Ungültiger+Startzeitpunkt", status_code=302)
        starts_dt_utc = starts_dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        if starts_dt_utc <= now_utc:
            return RedirectResponse(
                f"/servers/{guild_id}?tab=polls&error=Startzeitpunkt+muss+in+der+Zukunft+liegen", status_code=302
            )
        starts_at_store = starts_dt_utc.isoformat()

    ends_at_fixed_store = ""
    if end_mode == "fixed":
        if not ends_at_fixed_raw:
            return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Enddatum+erforderlich", status_code=302)
        try:
            ends_dt = _aware(datetime.datetime.fromisoformat(ends_at_fixed_raw), tz)
        except ValueError:
            return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Ungültiges+Enddatum", status_code=302)
        ends_dt_utc = ends_dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        reference_utc = starts_dt_utc if starts_dt_utc is not None else now_utc
        if ends_dt_utc <= reference_utc:
            return RedirectResponse(
                f"/servers/{guild_id}?tab=polls&error=Enddatum+muss+nach+dem+Start+liegen", status_code=302
            )
        ends_at_fixed_store = ends_dt_utc.isoformat()

    for lbl, img, img_file, link, width in options:
        opt_has_upload = bool(img_file and getattr(img_file, "filename", ""))
        if opt_has_upload and img:
            return RedirectResponse(
                f"/servers/{guild_id}?tab=polls&error=Option+({urllib.parse.quote(lbl)}):+Entweder+Bild-URL+ODER+Datei,+nicht+beides",
                status_code=302,
            )
        if img and not img.startswith(("http://", "https://")):
            return RedirectResponse(
                f"/servers/{guild_id}?tab=polls&error=Options-Bild-URL+({urllib.parse.quote(lbl)})+muss+mit+http(s)://+beginnen",
                status_code=302,
            )
        if link and not link.startswith(("http://", "https://")):
            return RedirectResponse(
                f"/servers/{guild_id}?tab=polls&error=Options-Link+({urllib.parse.quote(lbl)})+muss+mit+http(s)://+beginnen",
                status_code=302,
            )
    try:
        channel = bot.get_channel(int(channel_id))
    except (ValueError, TypeError):
        channel = None
    if not channel or channel.guild.id != guild_id:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Kanal+nicht+gefunden", status_code=302)
    try:
        # Read all per-option uploads up front (before anything gets written to the DB) so a
        # single bad option image rejects the whole request cleanly, same as every other
        # validation above - not a partially-created poll with only some images accepted.
        # Each attachment filename must be made unique (_read_embed_image_upload always
        # returns a generic "image.<ext>") since Discord requires distinct filenames once more
        # than one file rides on the same message - prefixed by option index.
        option_uploads = []
        for i, (lbl, img, img_file, link, width) in enumerate(options):
            opt_data_b64, opt_filename = await _read_embed_image_upload(img_file)
            if opt_filename:
                opt_filename = f"opt{i}_{opt_filename}"
            option_uploads.append((opt_data_b64 or "", opt_filename or ""))
    except ValueError as msg:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error={urllib.parse.quote(str(msg))}", status_code=302)
    # No poll-wide image anymore ("bild zwei brauchen wir glaube ich nicht mehr" - removed once
    # every option got its own auto-fetched image, making one shared banner image redundant).
    # polls.image_url/image_data/image_filename stay in the schema (never dropped, same
    # convention as every other retired column in this project) purely so an ALREADY-existing
    # poll from before this change keeps rendering whatever image it already had - there's just
    # no more way to set/change one through either form now.
    final_image_url, final_image_data, final_image_filename = "", "", ""
    # An option with a link but no image/upload of its own gets an automatic Open Graph
    # preview-image lookup (user explicitly picked "automatic on save" over a manual fetch
    # button) - resolved for every option CONCURRENTLY via gather() rather than one at a time,
    # so up to 25 options each doing a real network fetch adds only ~one fetch's worth of
    # latency to this request instead of their sum. existing_row=None/remove_checked=False
    # always apply here (a brand-new poll has nothing to keep or remove yet) - see
    # _resolve_poll_option_image's docstring for the full precedence shared with editing.
    options = await _linkfeld_aus_bildfeld(options, 1, 3)
    resolved_options = await asyncio.gather(*[
        _resolve_poll_option_image(img, bool(opt_filename), opt_data_b64, opt_filename, link, False, None)
        for (lbl, img, img_file, link, width), (opt_data_b64, opt_filename) in zip(options, option_uploads)
    ])
    # Second pass: an option with a width set gets its resolved image downloaded/resized to
    # that exact pixel width (see _apply_poll_option_custom_width) - kept as its own gather()
    # rather than folded into the one above so a resize failure can never affect the already-
    # correct precedence result of the first pass.
    resolved_options = await asyncio.gather(*[
        _apply_poll_option_custom_width(url, data, filename, width, i)
        for i, ((lbl, img, img_file, link, width), (url, data, filename)) in enumerate(zip(options, resolved_options))
    ])

    created_at = datetime.datetime.utcnow().isoformat()
    duration_minutes_store = duration_minutes if end_mode == "duration" else 0
    if end_mode == "fixed":
        # A fixed absolute end datetime doesn't depend on when the poll actually starts, so it
        # can be resolved right away regardless of whether starts_at_store is set.
        ends_at = ends_at_fixed_store
    elif not starts_at_store:
        # Immediate start + duration mode: resolve relative to "now" same as before this
        # feature existed.
        ends_at = (
            (datetime.datetime.utcnow() + datetime.timedelta(minutes=duration_minutes)).isoformat()
            if duration_minutes > 0 else ""
        )
    else:
        # Scheduled start + duration mode: the real start moment is still in the future, so the
        # duration can't be resolved into an absolute ends_at yet - _start_poll does that once
        # the poll actually goes live, using duration_minutes_store.
        ends_at = ""

    pid = await db_insert(
        "INSERT INTO polls (guild_id,channel_id,question,multiple_choice,ends_at,created_by,"
        "image_url,image_data,image_filename,bar_color,starts_at,duration_minutes,show_started,show_ranking,layout_spalten,"
        "bild_verhaeltnis) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (str(guild_id), str(channel.id), question, int(multiple), ends_at, request.session.get("user_id") or 0,
         final_image_url, final_image_data, final_image_filename, bar_color, starts_at_store,
         duration_minutes_store, int(show_started), int(show_ranking), layout_spalten,
         bild_verhaeltnis),
    )
    for i, (label, opt_image, opt_image_file, opt_link, opt_width) in enumerate(options):
        opt_final_url, opt_final_data, opt_final_filename = resolved_options[i]
        await db_exec(
            "INSERT INTO poll_options (poll_id,option_index,label,image_url,link_url,image_data,image_filename,image_size,image_width) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            # image_size is a retired column (never dropped, see database.py's schema comment) -
            # 'custom' is written unconditionally now that px width is the only sizing mechanism,
            # kept only so an already-restored backup row still has SOMETHING recognizable there.
            (pid, i, label[:80], opt_final_url[:500], opt_link[:500], opt_final_data, opt_final_filename, "custom", opt_width),
        )

    if starts_at_store:
        # Scheduled poll - don't post anything now, cogs.polls.Polls._start_poll() does the
        # actual channel.send()/embed-build/duration-resolution when the moment arrives (or on
        # the next bot restart, if it was already due - see cog_load()'s pending-start resume).
        b = bot._bot_for_guild(guild_id)
        cog = b.cogs.get("Polls") if b else None
        if cog:
            poll_row = await db_one("SELECT * FROM polls WHERE id=?", (pid,))
            cog._schedule_start(poll_row)
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&success=Umfrage+geplant", status_code=302)

    # An option's own uploaded picture is NOT separately attached here - _build_poll_embed's
    # chart_files is now the complete, authoritative attachment list (the one combined image
    # holding every option's own picture/bar, see cogs/polls.py's _render_combined_poll_image) -
    # attaching an option's raw upload again here as well would create a stray, UNREFERENCED
    # duplicate attachment (Discord shows an attachment nobody's embed points to as its own
    # extra inline image at the bottom of the message).
    files = _embed_post_files(final_image_data, final_image_filename)
    opt_rows = await db_rows("SELECT * FROM poll_options WHERE poll_id=? ORDER BY option_index", (pid,))
    embeds, chart_files, inhalt = _build_poll_embed(
        question, multiple, opt_rows, {}, image_url=final_image_url, image_filename=final_image_filename,
        ends_at=ends_at, created_at=created_at, bar_color=bar_color, show_started=show_started,
        show_ranking=show_ranking, spalten=layout_spalten,
        verhaeltnis=bild_verhaeltnis,
    )
    files.extend(chart_files)
    view = _PollView(pid, opt_rows)
    try:
        msg = await channel.send(content=inhalt, embeds=embeds, view=view, files=files)
    except (discord.HTTPException, OSError):
        await db_exec("DELETE FROM polls WHERE id=?", (pid,))
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Umfrage+konnte+nicht+gepostet+werden", status_code=302)
    await db_exec("UPDATE polls SET message_id=? WHERE id=?", (str(msg.id), pid))
    await _log_bot_event(
        bot, guild_id, "🗳️", "Umfrage gepostet", "poll",
        plain=f"{question} · #{channel.name} · {len(opt_rows)} Optionen",
    )
    if ends_at:
        b = bot._bot_for_guild(guild_id)
        cog = b.cogs.get("Polls") if b else None
        if cog:
            poll_row = await db_one("SELECT * FROM polls WHERE id=?", (pid,))
            cog._schedule(poll_row)
    return RedirectResponse(f"/servers/{guild_id}?tab=polls&success=Umfrage+gestartet", status_code=302)


@web.post("/servers/{guild_id}/polls/{poll_id}/end")
async def poll_end_web(request: Request, guild_id: int, poll_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    poll = await db_one("SELECT id FROM polls WHERE id=? AND guild_id=?", (poll_id, str(guild_id)))
    if not poll:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Umfrage+nicht+gefunden", status_code=302)
    b = bot._bot_for_guild(guild_id)
    cog = b.cogs.get("Polls") if b else None
    if not cog:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Bot+nicht+online", status_code=302)
    await cog._end_poll(poll_id)
    return RedirectResponse(f"/servers/{guild_id}?tab=polls", status_code=302)


@web.post("/servers/{guild_id}/polls/{poll_id}/delete")
async def poll_delete_web(request: Request, guild_id: int, poll_id: int):
    """Distinct from /end - ending keeps the poll's message around with its final results and
    just stops further votes (build_poll_embed(ended=True) + view=None, see _end_poll), while
    this removes the poll entirely: the live Discord message too (best-effort, same "channel/
    message/bot-offline could all be gone already" tolerance as poll_edit_web's live-edit
    block), not just the dashboard row - user-requested explicitly ("wenn ich das lösche dann
    will ich auch das es in dc auch gelöscht wirt")."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    poll = await db_one("SELECT * FROM polls WHERE id=? AND guild_id=?", (poll_id, str(guild_id)))
    if not poll:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Umfrage+nicht+gefunden", status_code=302)
    if poll["message_id"]:
        # The whole block - including the int(channel_id) conversion, not just the actual
        # network calls - is inside this one try/except: a malformed channel_id (DB corruption
        # or manual tampering, channel_id is always a validated str(channel.id) under normal
        # operation) would otherwise raise OUTSIDE any handler and crash this whole route with
        # an unhandled 500, even though the DB rows get deleted just fine below regardless of
        # whether this Discord-side cleanup succeeds.
        try:
            channel = bot.get_channel(int(poll["channel_id"])) if poll["channel_id"] else None
            if channel:
                msg = await channel.fetch_message(int(poll["message_id"]))
                await msg.delete()
        except Exception:
            # Already deleted directly in Discord, channel gone, or bot offline for this
            # guild's token - the dashboard/DB side of the delete below must not depend on
            # this succeeding, same best-effort principle as every other live-message
            # touch-point in this file.
            pass
    await db_exec("DELETE FROM poll_votes WHERE poll_id=?", (poll_id,))
    await db_exec("DELETE FROM poll_options WHERE poll_id=?", (poll_id,))
    await db_exec("DELETE FROM polls WHERE id=?", (poll_id,))
    return RedirectResponse(f"/servers/{guild_id}?tab=polls&success=Umfrage+gelöscht", status_code=302)


@web.post("/servers/{guild_id}/polls/preview-image")
async def poll_preview_image(request: Request, guild_id: int):
    """Baut das Umfragebild genau so, wie der Bot es spaeter postet, und gibt es zurueck.

    Die Vorschau im Dashboard hat bis hierher eine Discord-Nachbildung aus HTML gezeigt -
    aehnlich, aber eben nicht dasselbe: Anordnung, Seitenverhaeltnis und Balken entstehen
    erst beim Zeichnen im Bot, und davon war in der Nachbildung nichts zu sehen. Gemeldet
    als "das soll dann auch im forschau bild angezeigt werden das tad der nie bis her".

    Gerendert wird mit derselben Funktion wie im Cog - eine zweite Umsetzung fuer die
    Vorschau wuerde frueher oder spaeter abweichen, und dann zeigt die Vorschau wieder
    etwas anderes als die Umfrage.

    Die Bilder der Optionen kommen auf demselben Weg wie beim Speichern (Adresse aufloesen,
    holen, verkleinern), damit auch dort kein Unterschied entsteht. Ohne Bild bleibt die
    Option eine reine Balkenzeile - genauso wie spaeter."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"image": ""}, status_code=403)
    form = await request.form()
    labels = [l.strip() for l in form.getlist("option")]
    bilder = form.getlist("option_image")
    bilder += [""] * (len(labels) - len(bilder))
    try:
        spalten = int(str(form.get("layout_spalten", "0")).strip() or 0)
    except ValueError:
        spalten = 0
    farbe = _clamp_poll_bar_color(str(form.get("bar_color", "")).strip())

    async def bytes_fuer(adresse: str):
        adresse = (adresse or "").strip()
        if not adresse.startswith(("http://", "https://")):
            return None
        roh = await _fetch_image_bytes(await _bildadresse_aufloesen(adresse) or adresse)
        if not roh:
            return None
        try:
            with Image.open(io.BytesIO(roh)) as probe:
                zu_breit = probe.width > MAX_BILD_BREITE
        except Exception:
            return None
        if not zu_breit:
            return roh
        verkleinert, fehler = _resize_image_bytes(roh, MAX_BILD_BREITE)
        return None if fehler else verkleinert

    geholt = await asyncio.gather(*[bytes_fuer(b) for b in bilder[:len(labels)]])
    rows = [{"label": lbl or "—", "n": 0, "pct": 0.0, "image_bytes": roh}
            for lbl, roh in zip(labels, geholt) if lbl]
    if not rows:
        return JSONResponse({"image": ""})
    try:
        roh = await asyncio.get_event_loop().run_in_executor(
            None, _poll_bild_bauen, rows, farbe, spalten, "")
    except Exception as e:
        return JSONResponse({"image": "", "fehler": str(e)[:120]})
    return JSONResponse({
        "image": "data:image/png;base64," + base64.b64encode(roh).decode("ascii"),
        "spalten": (_poll_bestes_layout(len(rows))[0] if not spalten else spalten),
    })


@web.post("/servers/{guild_id}/polls/preview-link-image")
async def poll_preview_link_image(request: Request, guild_id: int):
    """Live, save-nothing Open Graph image lookup for the create/edit forms' automatic
    background preview (schedulePollPreviewAutoFetch/pollPreviewAutoFetch, fires ~600ms after
    a link field stops changing) - the manual "🔍" button that used to trigger this on demand
    was removed in v1.15.41 once the automatic fetch made it redundant, this route stayed as
    its sole remaining caller. Returns EVERY candidate image found (see
    _extract_image_candidates), the frontend just uses the first one for the live preview - the
    single best-guess the automatic fetch ON SAVE uses (_resolve_poll_option_image/
    _fetch_og_image) is a separate, independent code path that never calls this route. Same
    access level as creating or ending a poll - no poll_id binding needed since this also runs
    on the create form, before any poll exists yet."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return JSONResponse({"image_urls": []}, status_code=403)
    form = await request.form()
    url = form.get("url", "").strip()
    if not url.startswith(("http://", "https://")):
        return JSONResponse({"image_urls": []})
    image_urls = await _fetch_og_image_candidates(url)
    # Die Adresse allein genuegt dem Browser nicht immer: api.vrchat.cloud etwa liefert ihr
    # Bild nur an eine gewoehnliche Browser-Kennung, andere CDNs gehen nach dem Referrer.
    # Dann zeigte die Vorschau nichts, obwohl das Bild gefunden war und in der Umfrage
    # spaeter sehr wohl erscheint. Hier ist es ohnehin schon in Reichweite - also gleich
    # mitschicken, verkleinert auf die Breite, mit der die Umfrage es am Ende zeichnet.
    # image_urls bleibt daneben stehen: faellt das Holen aus, hat die Vorschau weiter etwas.
    bild_daten = ""
    if image_urls:
        roh = await _fetch_image_bytes(image_urls[0])
        if roh:
            klein, fehler = _resize_image_bytes(roh, _POLL_IMAGE_CANVAS_WIDTH)
            nutzbar = roh if fehler else klein
            if len(nutzbar) <= _POLL_IMAGE_FETCH_MAX_BYTES:
                bild_daten = "data:image/png;base64," + base64.b64encode(nutzbar).decode("ascii")
    return JSONResponse({"image_urls": image_urls, "image_data": bild_daten})


@web.get("/servers/{guild_id}/polls/{poll_id}/option/{option_id}/image")
async def poll_option_image_web(request: Request, guild_id: int, poll_id: int, option_id: int):
    """Serves a single option's uploaded image for the dashboard's OWN edit-form preview only -
    never the actual Discord embed URL (that goes via a real message attachment, see
    _embed_post_files()). poll_id is checked in the WHERE clause too, not just option_id, so an
    option belonging to a DIFFERENT poll (even one in the same guild) can never be served here."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    row = await db_one(
        "SELECT o.image_data, o.image_filename FROM poll_options o "
        "JOIN polls p ON p.id=o.poll_id WHERE o.id=? AND o.poll_id=? AND p.guild_id=?",
        (option_id, poll_id, str(guild_id)),
    )
    if not row or not row.get("image_data"):
        raise HTTPException(status_code=404)
    try:
        raw = base64.b64decode(row["image_data"])
    except Exception:
        raise HTTPException(status_code=404)
    ext = (row.get("image_filename") or "").rsplit(".", 1)[-1].lower()
    media_type = _EMBED_IMAGE_MEDIA_TYPES.get(ext)
    if not media_type:
        # Ein Bild, das aus einem Link geholt wurde, hat gar keinen Dateinamen - dann stand
        # hier application/octet-stream, und der Browser zeigte in der Vorschau nichts an,
        # obwohl das Bild vorhanden war. Die ersten Bytes sagen ohnehin, was es ist.
        media_type = ("image/png" if raw[:8] == b"\x89PNG\r\n\x1a\n"
                      else "image/jpeg" if raw[:3] == b"\xff\xd8\xff"
                      else "image/gif" if raw[:6] in (b"GIF87a", b"GIF89a")
                      else "image/webp" if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
                      else "application/octet-stream")
    return Response(content=raw, media_type=media_type)


def _safe_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@web.post("/servers/{guild_id}/polls/{poll_id}/edit")
async def poll_edit_web(request: Request, guild_id: int, poll_id: int):
    """Full edit (question, multiple-choice, every option's label/image/link, add/remove
    options) - user explicitly chose the unrestricted "edit everything, regardless of vote
    count" option over a votes==0-only or images/links-only alternative. Channel, the auto-end
    duration, and the poll-wide image are deliberately NOT editable here - the poll-wide image
    field was removed from both forms entirely (see poll_create_web's comment), the other two
    were never in scope of the request that led to this route ("Frage, Optionen, Bilder/Links")."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    poll = await db_one("SELECT * FROM polls WHERE id=? AND guild_id=?", (poll_id, str(guild_id)))
    if not poll:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Umfrage+nicht+gefunden", status_code=302)
    existing_options = await db_rows("SELECT * FROM poll_options WHERE poll_id=? ORDER BY option_index", (poll_id,))
    existing_by_id = {o["id"]: o for o in existing_options}

    form = await request.form()
    question = form.get("question", "").strip()
    # Same four-parallel-lists shape as poll_create_web, plus two more: option_id (empty for an
    # option newly added during THIS edit) and option_remove_image - a checkbox list whose
    # VALUE is the option's id rather than a fixed "1", the standard trick for knowing which of
    # several same-named checkboxes were actually checked (form.getlist() on a checkbox field
    # only ever returns the checked ones, with nothing to say which row each came from unless
    # the value itself identifies it).
    raw_ids = form.getlist("option_id")
    raw_labels = form.getlist("option")
    raw_images = form.getlist("option_image")
    raw_image_files = form.getlist("option_image_file")
    raw_links = form.getlist("option_link")
    removed_image_ids = set(form.getlist("option_remove_image"))
    raw_ids += [""] * (len(raw_labels) - len(raw_ids))
    raw_images += [""] * (len(raw_labels) - len(raw_images))
    raw_image_files += [None] * (len(raw_labels) - len(raw_image_files))
    raw_links += [""] * (len(raw_labels) - len(raw_links))
    options = [
        (_safe_int(oid), lbl.strip(), img.strip(), img_file, link.strip(), MAX_BILD_BREITE)
        for oid, lbl, img, img_file, link in zip(raw_ids, raw_labels, raw_images, raw_image_files, raw_links)
        if lbl.strip()
    ]
    multiple = bool(form.get("multiple_choice", ""))
    show_started = bool(form.get("show_started", ""))
    show_ranking = bool(form.get("show_ranking", ""))
    # 2 = nebeneinander, alles andere untereinander. Bewusst eng gefasst: was hier
    # ankommt, geht ungeprueft in die Bildberechnung.
    layout_spalten = 1 if str(form.get("layout_spalten", "2")).strip() == "1" else 2
    bild_verhaeltnis = ""   # kein Feld mehr - der Bot waehlt das Format selbst
    bar_color = _clamp_poll_bar_color(form.get("bar_color", ""))

    if len(options) < 2:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Mindestens+2+Optionen+nötig", status_code=302)
    if len(options) > 25:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Maximal+25+Optionen+erlaubt", status_code=302)
    if len({o[1].casefold() for o in options}) != len(options):
        # Same case-insensitive dedup as poll_create_web - see its own comment for why.
        return RedirectResponse(
            f"/servers/{guild_id}?tab=polls&error=Optionen+müssen+unterschiedliche+Namen+haben", status_code=302
        )
    if len(question) > 200:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error=Frage+zu+lang+(max.+200+Zeichen)", status_code=302)
    for oid, lbl, img, img_file, link, width in options:
        opt_has_upload = bool(img_file and getattr(img_file, "filename", ""))
        if opt_has_upload and img:
            return RedirectResponse(
                f"/servers/{guild_id}?tab=polls&error=Option+({urllib.parse.quote(lbl)}):+Entweder+Bild-URL+ODER+Datei,+nicht+beides",
                status_code=302,
            )
        if img and not img.startswith(("http://", "https://")):
            return RedirectResponse(
                f"/servers/{guild_id}?tab=polls&error=Options-Bild-URL+({urllib.parse.quote(lbl)})+muss+mit+http(s)://+beginnen",
                status_code=302,
            )
        if link and not link.startswith(("http://", "https://")):
            return RedirectResponse(
                f"/servers/{guild_id}?tab=polls&error=Options-Link+({urllib.parse.quote(lbl)})+muss+mit+http(s)://+beginnen",
                status_code=302,
            )

    try:
        option_uploads = []
        for i, (oid, lbl, img, img_file, link, width) in enumerate(options):
            opt_data_b64, opt_filename = await _read_embed_image_upload(img_file)
            if opt_filename:
                opt_filename = f"opt{i}_{opt_filename}"
            option_uploads.append((opt_data_b64 or "", opt_filename or ""))
    except ValueError as msg:
        return RedirectResponse(f"/servers/{guild_id}?tab=polls&error={urllib.parse.quote(str(msg))}", status_code=302)

    # No poll-wide image field in either form anymore (see poll_create_web's identical
    # comment) - editing just leaves whatever an already-existing poll happened to have
    # untouched, there's no more input to change it from.
    final_image_url = poll.get("image_url") or ""
    final_image_data = poll.get("image_data") or ""
    final_image_filename = poll.get("image_filename") or ""

    options = await _linkfeld_aus_bildfeld(options, 2, 4)
    resolved_options = await asyncio.gather(*[
        _resolve_poll_option_image(
            img, bool(opt_filename), opt_data_b64, opt_filename, link,
            str(oid) in removed_image_ids if oid is not None else False,
            existing_by_id.get(oid) if oid is not None else None,
        )
        for (oid, lbl, img, img_file, link, width), (opt_data_b64, opt_filename) in zip(options, option_uploads)
    ])
    # Same second pass as poll_create_web: only actually resizes anything for an option with a
    # width set, everything else passes through unchanged.
    resolved_options = await asyncio.gather(*[
        _apply_poll_option_custom_width(url, data, filename, width, i)
        for i, ((oid, lbl, img, img_file, link, width), (url, data, filename)) in enumerate(zip(options, resolved_options))
    ])

    submitted_ids = {oid for oid, *_ in options if oid is not None}
    # An option the admin removed from the edit form entirely (its whole row deleted client-
    # side) never gets submitted at all - anything left in existing_by_id afterward was dropped
    # on purpose. Its votes are removed right along with it; a vote for an option that no
    # longer exists wouldn't mean anything.
    for removed_id in set(existing_by_id.keys()) - submitted_ids:
        await db_exec("DELETE FROM poll_options WHERE id=?", (removed_id,))
        await db_exec("DELETE FROM poll_votes WHERE poll_id=? AND option_id=?", (poll_id, removed_id))

    for i, (oid, label, opt_image, opt_image_file, opt_link, opt_width) in enumerate(options):
        opt_final_url, opt_final_data, opt_final_filename = resolved_options[i]
        # image_size is a retired column (never dropped, see database.py's schema comment) -
        # 'custom' is written unconditionally now that px width is the only sizing mechanism.
        if oid is not None and oid in existing_by_id:
            await db_exec(
                "UPDATE poll_options SET option_index=?, label=?, image_url=?, link_url=?, image_data=?, image_filename=?, image_size=?, image_width=? WHERE id=?",
                (i, label[:80], opt_final_url[:500], opt_link[:500], opt_final_data, opt_final_filename, "custom", opt_width, oid),
            )
        else:
            await db_exec(
                "INSERT INTO poll_options (poll_id,option_index,label,image_url,link_url,image_data,image_filename,image_size,image_width) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (poll_id, i, label[:80], opt_final_url[:500], opt_link[:500], opt_final_data, opt_final_filename, "custom", opt_width),
            )

    # Deliberately not cleaned up: if multiple_choice is switched off while a user already has
    # more than one vote recorded from when it was on, those extra votes just stay - only
    # nudges the displayed total vote count slightly, never a crash or a wrong option tally.
    await db_exec(
        "UPDATE polls SET question=?, multiple_choice=?, image_url=?, image_data=?, image_filename=?, bar_color=?, show_started=?, show_ranking=?, layout_spalten=?, bild_verhaeltnis=? WHERE id=?",
        (question, int(multiple), final_image_url, final_image_data, final_image_filename, bar_color, int(show_started), int(show_ranking), layout_spalten, bild_verhaeltnis, poll_id),
    )

    opt_rows = await db_rows("SELECT * FROM poll_options WHERE poll_id=? ORDER BY option_index", (poll_id,))
    vote_rows = await db_rows("SELECT option_id, COUNT(*) c FROM poll_votes WHERE poll_id=? GROUP BY option_id", (poll_id,))
    counts = {r["option_id"]: r["c"] for r in vote_rows}
    embeds, chart_files, inhalt = _build_poll_embed(
        question, multiple, opt_rows, counts, ended=bool(poll["ended"]),
        image_url=final_image_url, image_filename=final_image_filename,
        ends_at=poll.get("ends_at") or "", created_at=poll.get("created_at") or "", bar_color=bar_color,
        show_started=show_started, show_ranking=show_ranking, spalten=layout_spalten,
        verhaeltnis=bild_verhaeltnis,
    )
    # An option's own uploaded picture is NOT separately attached here - chart_files is now the
    # complete, authoritative attachment list (the one combined image holding every option's
    # own picture/bar, see cogs/polls.py's _render_combined_poll_image) - attaching an option's
    # raw upload again here as well would create a stray, UNREFERENCED duplicate attachment (see
    # _build_poll_embed's docstring).
    files = _embed_post_files(final_image_data, final_image_filename)
    files.extend(chart_files)
    # The int(channel_id) conversion sits INSIDE this try/except too, not just the network
    # calls after it - the DB save above already succeeded regardless of what happens here (a
    # malformed channel_id, DB corruption or manual tampering since it's always a validated
    # str(channel.id) under normal operation, would otherwise crash this whole route with an
    # unhandled 500 AFTER the save already went through - directly contradicting this block's
    # own "best-effort, doesn't matter if it fails" comment below).
    try:
        channel = bot.get_channel(int(poll["channel_id"])) if poll["channel_id"] else None
        if channel and poll["message_id"]:
            msg = await channel.fetch_message(int(poll["message_id"]))
            # Buttons can change (an option was renamed/added/removed) so, unlike a plain vote,
            # view= is passed explicitly here rather than omitted - same reasoning as
            # attachments= below. None for an already-ended poll keeps its buttons removed.
            view = None if poll["ended"] else _PollView(poll_id, opt_rows)
            # attachments= always passed explicitly (even as []), never left out - otherwise
            # Discord keeps whatever attachment the message already had, which breaks the
            # moment an image is swapped/removed during this edit (same reasoning as
            # embed_post_update's identical attachments= usage above).
            await msg.edit(content=inhalt, embeds=embeds, view=view, attachments=files)
    except Exception:
        # Best-effort - the DB save above already succeeded regardless of whether the live
        # Discord message could still be found/edited (channel or message deleted, bot
        # offline for this guild's token, etc.).
        pass
    return RedirectResponse(f"/servers/{guild_id}?tab=polls&success=Umfrage+aktualisiert", status_code=302)


# ── Ratings ───────────────────────────────────────────────────────────────────
# Admin-curated catalog (maps/sites/games/...) managed entirely here on the dashboard - the
# Discord-facing half (/bewerten, /bewertungen) lives in cogs/ratings.py. See that module's own
# docstring for why this is a separate feature from polls rather than a poll variant.

@web.post("/servers/{guild_id}/ratings/add")
async def rating_item_add(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    label = form.get("label", "").strip()
    url = form.get("url", "").strip()
    image_url = form.get("image_url", "").strip()
    if not label:
        return RedirectResponse(f"/servers/{guild_id}?tab=ratings&error=Name+erforderlich", status_code=302)
    if len(label) > 100:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=ratings&error=Name+zu+lang+(max.+100+Zeichen)", status_code=302
        )
    if url and not url.startswith(("http://", "https://")):
        return RedirectResponse(f"/servers/{guild_id}?tab=ratings&error=Ungültige+URL", status_code=302)
    try:
        upload_data, upload_filename = await _read_embed_image_upload(form.get("image_file"))
    except ValueError as msg:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=ratings&error={urllib.parse.quote(str(msg))}", status_code=302
        )
    if upload_data and image_url:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=ratings&error=Entweder+Bild-URL+ODER+Datei,+nicht+beides", status_code=302
        )
    if image_url and not image_url.startswith(("http://", "https://")):
        return RedirectResponse(f"/servers/{guild_id}?tab=ratings&error=Ungültige+Bild-URL", status_code=302)
    final_image_url = "" if upload_data else image_url
    await db_exec(
        "INSERT INTO rating_items (guild_id,label,url,image_url,image_data,image_filename) VALUES (?,?,?,?,?,?)",
        (str(guild_id), label, url[:500], final_image_url, upload_data or "", upload_filename or ""),
    )
    await _refresh_ratings_list(bot, guild_id)
    return RedirectResponse(f"/servers/{guild_id}?tab=ratings&success=Eintrag+hinzugefügt", status_code=302)


@web.post("/servers/{guild_id}/ratings/edit/{item_id}")
async def rating_item_edit(request: Request, guild_id: int, item_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    item = await db_one("SELECT * FROM rating_items WHERE id=? AND guild_id=?", (item_id, str(guild_id)))
    if not item:
        return RedirectResponse(f"/servers/{guild_id}?tab=ratings&error=Eintrag+nicht+gefunden", status_code=302)
    form = await request.form()
    label = form.get("label", "").strip()
    url = form.get("url", "").strip()
    image_url = form.get("image_url", "").strip()
    remove_image = bool(form.get("remove_image", ""))
    recommended = bool(form.get("recommended", ""))
    if not label:
        return RedirectResponse(f"/servers/{guild_id}?tab=ratings&error=Name+erforderlich", status_code=302)
    if len(label) > 100:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=ratings&error=Name+zu+lang+(max.+100+Zeichen)", status_code=302
        )
    if url and not url.startswith(("http://", "https://")):
        return RedirectResponse(f"/servers/{guild_id}?tab=ratings&error=Ungültige+URL", status_code=302)
    try:
        upload_data, upload_filename = await _read_embed_image_upload(form.get("image_file"))
    except ValueError as msg:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=ratings&error={urllib.parse.quote(str(msg))}", status_code=302
        )
    if upload_data and image_url:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=ratings&error=Entweder+Bild-URL+ODER+Datei,+nicht+beides", status_code=302
        )
    if image_url and not image_url.startswith(("http://", "https://")):
        return RedirectResponse(f"/servers/{guild_id}?tab=ratings&error=Ungültige+Bild-URL", status_code=302)
    # Same "leave a blank field alone on a normal re-submit, only an explicit checkbox actually
    # removes it" precedent as embed_post_update's own image handling - a file input can never
    # be pre-filled, so an empty image_file/image_url on this edit must mean "keep the existing
    # picture", not "delete it".
    if remove_image:
        final_image_url, final_image_data, final_image_filename = "", "", ""
    elif upload_data:
        final_image_url, final_image_data, final_image_filename = "", upload_data, upload_filename
    elif image_url:
        final_image_url, final_image_data, final_image_filename = image_url, "", ""
    else:
        final_image_url = item.get("image_url") or ""
        final_image_data = item.get("image_data") or ""
        final_image_filename = item.get("image_filename") or ""
    await db_exec(
        "UPDATE rating_items SET label=?, url=?, recommended=?, image_url=?, image_data=?, image_filename=? WHERE id=?",
        (label, url[:500], int(recommended), final_image_url, final_image_data, final_image_filename, item_id),
    )
    await _refresh_ratings_list(bot, guild_id)
    return RedirectResponse(f"/servers/{guild_id}?tab=ratings&success=Eintrag+gespeichert", status_code=302)


@web.post("/servers/{guild_id}/ratings/delete/{item_id}")
async def rating_item_delete(request: Request, guild_id: int, item_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    # poll_votes-style cascade: an item's ratings have no meaning once the item itself is gone,
    # deleted explicitly here rather than left as orphaned rows (rating_votes has no FK/CASCADE
    # of its own, same convention as every other comma-list/child-row relationship in this app).
    await db_exec("DELETE FROM rating_votes WHERE item_id IN (SELECT id FROM rating_items WHERE id=? AND guild_id=?)",
                  (item_id, str(guild_id)))
    await db_exec("DELETE FROM rating_items WHERE id=? AND guild_id=?", (item_id, str(guild_id)))
    await _refresh_ratings_list(bot, guild_id)
    return RedirectResponse(f"/servers/{guild_id}?tab=ratings&success=Eintrag+gelöscht", status_code=302)


@web.post("/servers/{guild_id}/ratings/post")
async def rating_list_post(request: Request, guild_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    guild = bot.get_guild(guild_id)
    if not guild:
        return RedirectResponse("/servers", status_code=302)
    form = await request.form()
    channel_id = form.get("channel_id", "").strip()
    if not channel_id or channel_id not in {str(c.id) for c in guild.text_channels}:
        return RedirectResponse(f"/servers/{guild_id}?tab=ratings&error=Ungültiger+Kanal", status_code=302)
    # Read the PREVIOUS channel/message BEFORE overwriting ratings_channel_id below - reading
    # them after would always see the just-written NEW channel_id, making the "did the channel
    # actually change" check below permanently true and skipping the fresh-post path even on a
    # real channel switch.
    old_channel_id = await get_guild_config(guild_id, "ratings_channel_id")
    old_message_id = await get_guild_config(guild_id, "ratings_message_id")
    await set_guild_config(guild_id, "ratings_channel_id", channel_id)
    items = await db_rows(
        "SELECT i.*, "
        "(SELECT COUNT(*) FROM rating_votes v WHERE v.item_id=i.id) AS vote_count, "
        "(SELECT AVG(stars) FROM rating_votes v WHERE v.item_id=i.id) AS avg_stars "
        "FROM rating_items i WHERE i.guild_id=? "
        "ORDER BY i.recommended DESC, avg_stars DESC, i.label COLLATE NOCASE",
        (str(guild_id),),
    )
    embed, chart_files = await _build_ratings_embed(guild_id)
    view = _RatingsListView(items)
    b = bot._bot_for_guild(guild_id)
    try:
        # Same "edit the existing message in place unless the channel changed or it's gone"
        # precedent as tickets_panel_update's own live-message handling above - a channel switch
        # just means the OLD post is orphaned where it sits (not deleted automatically, an admin
        # who moves the list to a different channel likely wants the old one either way, exactly
        # like ticket panels behave on the same kind of channel change).
        msg = None
        if old_message_id and old_channel_id == channel_id:
            old_channel = b.get_channel(int(channel_id)) if b else None
            if old_channel:
                try:
                    msg = await old_channel.fetch_message(int(old_message_id))
                except discord.NotFound:
                    msg = None
        if msg:
            await msg.edit(embed=embed, view=view, attachments=chart_files)
        else:
            channel = b.get_channel(int(channel_id)) if b else None
            if not channel:
                return RedirectResponse(f"/servers/{guild_id}?tab=ratings&error=Bot+nicht+online", status_code=302)
            msg = await channel.send(embed=embed, view=view, files=chart_files)
        if b:
            b.add_view(view)
    except Exception as e:
        return RedirectResponse(
            f"/servers/{guild_id}?tab=ratings&error=Discord-Fehler:+{urllib.parse.quote(str(e))}", status_code=302
        )
    await set_guild_config(guild_id, "ratings_message_id", str(msg.id))
    return RedirectResponse(f"/servers/{guild_id}?tab=ratings&success=Liste+gepostet", status_code=302)


@web.get("/servers/{guild_id}/ratings/{item_id}/image")
async def rating_item_image_web(request: Request, guild_id: int, item_id: int):
    """Serves an uploaded rating item's image for the dashboard's OWN edit-form preview only -
    never the actual Discord embed URL (that goes via a real message attachment, see
    build_ratings_embed's chart_files). Same pattern as poll_option_image_web above."""
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    row = await db_one(
        "SELECT image_data, image_filename FROM rating_items WHERE id=? AND guild_id=?",
        (item_id, str(guild_id)),
    )
    if not row or not row.get("image_data"):
        raise HTTPException(status_code=404)
    try:
        raw = base64.b64decode(row["image_data"])
    except Exception:
        raise HTTPException(status_code=404)
    ext = (row.get("image_filename") or "").rsplit(".", 1)[-1].lower()
    media_type = _EMBED_IMAGE_MEDIA_TYPES.get(ext, "application/octet-stream")
    return Response(content=raw, media_type=media_type)


# ── Warnings ──────────────────────────────────────────────────────────────────

@web.post("/servers/{guild_id}/warnings/{user_id}/clear")
async def warnings_clear(request: Request, guild_id: int, user_id: int):
    if r := auth_redirect(request): return r
    if not await _guild_access(request, guild_id):
        return RedirectResponse("/servers", status_code=302)
    await db_exec("DELETE FROM warnings WHERE user_id=? AND guild_id=?", (user_id, guild_id))
    return RedirectResponse(
        f"/servers/{guild_id}?tab=warnings&success=Warnungen+gelöscht", status_code=302
    )


# ── API ───────────────────────────────────────────────────────────────────────

@web.get("/api/actions")
async def api_actions(request: Request):
    if r := admin_redirect(request):
        return JSONResponse({"error": "Keine Berechtigung"}, status_code=401)
    return await db_rows("SELECT * FROM mod_actions ORDER BY timestamp DESC LIMIT 100")


@web.get("/api/guilds")
async def api_guilds(request: Request):
    if r := admin_redirect(request):
        return JSONResponse({"error": "Keine Berechtigung"}, status_code=401)
    return [{"id": str(g.id), "name": g.name, "members": g.member_count} for g in bot.guilds]


# ── Startup ───────────────────────────────────────────────────────────────────

async def main():
    await init_db()
    stored_name = await get_config("app_name")
    if stored_name:
        _set_app_name(stored_name)

    user_count = (await db_one("SELECT COUNT(*) as c FROM users") or {}).get("c", 0)
    if user_count == 0:
        await db_exec(
            "INSERT INTO users (username,password_hash,role) VALUES (?,?,?)",
            ("admin", hash_pw("admin"), "admin"),
        )
        print("Standard-Admin erstellt: admin / admin")

    server = uvicorn.Server(uvicorn.Config(web, host="0.0.0.0", port=8080, log_level="warning"))
    # Bot runs as independent background task — crashes there never kill the web server
    asyncio.create_task(run_bot())
    await server.serve()


asyncio.run(main())
