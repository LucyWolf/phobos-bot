"""SQLite access layer - a handful of generic query helpers, then init_db() which both
creates the schema on a fresh install AND runs every later migration on an existing one.

Layout of this file, top to bottom:
  - db_rows/db_one/db_exec/db_exec_rowcount/db_insert - generic query helpers used
    everywhere else in the app instead of raw aiosqlite calls
  - get_config/set_config, get_guild_config/set_guild_config/get_all_guild_config -
    thin wrappers around the "config" (global) and "guild_configs" (per-server) key/value
    tables that most features store their settings in
  - init_db() - the original CREATE TABLE statements (two executescript() blocks, then a
    few standalone db.execute() calls) for the tables that existed from early on, followed
    by a long list of ALTER TABLE / later CREATE TABLE statements, each run individually in
    its own try/except so an already-applied migration on an existing install is a silent
    no-op instead of crashing startup. New tables/columns always go at the END of that list,
    never edited into the original CREATE TABLE - that's what keeps this idempotent across
    every existing deployment. Most entries carry their own comment explaining which user
    request/feature they belong to - grep for a feature name (e.g. "embed_posts") to find it.
  - log_mod_action() - shared helper for writing to "mod_actions", used by every
    moderation-style command across the cogs (warn/kick/ban/timeout/...)
"""
import json
import os
import re

import aiosqlite
from pathlib import Path
from typing import Optional

# Defaults to the Docker container path - override via PHOBOS_DB_PATH for non-Docker setups
# (e.g. running directly under Termux on Android, where /app/data doesn't exist/isn't writable).
DB_PATH = Path(os.environ.get("PHOBOS_DB_PATH", "/app/data/phobos.db"))
# Harmless no-op under Docker (the volume mount already provides /app/data) - needed for a
# non-Docker PHOBOS_DB_PATH pointing at a directory nothing else has created yet.
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


async def db_rows(query: str, params: tuple = ()):
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(query, params)
            return [dict(r) for r in await cur.fetchall()]
    except Exception:
        return []


async def db_one(query: str, params: tuple = ()):
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(query, params)
            row = await cur.fetchone()
            return dict(row) if row else None
    except Exception:
        return None


async def db_exec(query: str, params: tuple = ()):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(query, params)
        await db.commit()


async def db_exec_rowcount(query: str, params: tuple = ()) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(query, params)
        await db.commit()
        return cur.rowcount


async def db_insert(query: str, params: tuple = ()) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(query, params)
        await db.commit()
        return cur.lastrowid


async def get_config(key: str) -> Optional[str]:
    row = await db_one("SELECT value FROM config WHERE key = ?", (key,))
    return row["value"] if row else None


async def set_config(key: str, value: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO config (key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        await db.commit()


async def get_guild_config(guild_id: int, key: str) -> Optional[str]:
    row = await db_one(
        "SELECT value FROM guild_configs WHERE guild_id=? AND key=?", (guild_id, key)
    )
    return row["value"] if row else None


async def set_guild_config(guild_id: int, key: str, value: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO guild_configs (guild_id,key,value) VALUES (?,?,?) ON CONFLICT(guild_id,key) DO UPDATE SET value=excluded.value",
            (guild_id, key, value),
        )
        await db.commit()


async def get_all_guild_config(guild_id: int) -> dict:
    rows = await db_rows("SELECT key, value FROM guild_configs WHERE guild_id=?", (guild_id,))
    return {r["key"]: r["value"] for r in rows}


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            -- Core dashboard state: global settings, dashboard accounts, per-guild settings
            CREATE TABLE IF NOT EXISTS config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'moderator',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS guild_configs (
                guild_id INTEGER NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (guild_id, key)
            );

            -- Moderation: /warn, /kick, /ban etc. all log to mod_actions; warnings is just /warn
            CREATE TABLE IF NOT EXISTS mod_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL,
                target_id INTEGER NOT NULL,
                target_name TEXT NOT NULL,
                moderator_id INTEGER NOT NULL,
                moderator_name TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                reason TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS warnings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                moderator_id INTEGER NOT NULL,
                reason TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            -- Leveling (cogs/leveling.py): one row per member per guild, chat XP only here -
            -- voice_xp/voice_level/voice_minutes were added much later, see the migration list
            CREATE TABLE IF NOT EXISTS levels (
                user_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                xp INTEGER DEFAULT 0,
                level INTEGER DEFAULT 0,
                messages INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, guild_id)
            );

            -- Reaction Roles (cogs/reaction_roles.py)
            CREATE TABLE IF NOT EXISTS reaction_roles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                emoji TEXT NOT NULL,
                role_id INTEGER NOT NULL
            );

            -- Custom Commands (cogs/custom_commands.py): admin-defined "!trigger" -> response
            CREATE TABLE IF NOT EXISTS custom_commands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                trigger TEXT NOT NULL,
                response TEXT NOT NULL,
                UNIQUE(guild_id, trigger)
            );

            -- Tickets (cogs/tickets.py): one row per open/closed ticket channel; the panel
            -- config itself (name/description/button/etc.) is ticket_panels, added later
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                status TEXT DEFAULT 'open',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            -- Giveaways (cogs/giveaways.py)
            CREATE TABLE IF NOT EXISTS giveaways (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_id INTEGER,
                prize TEXT NOT NULL,
                winners INTEGER DEFAULT 1,
                ends_at TEXT NOT NULL,
                ended INTEGER DEFAULT 0,
                created_by INTEGER NOT NULL
            );

            -- Free Stuff (cogs/freestuff.py): free-game alerts; deal-related columns
            -- (deal_max_price/deal_channel_id/...) were added later, see migration list
            CREATE TABLE IF NOT EXISTS freestuff_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL UNIQUE,
                channel_id TEXT NOT NULL,
                platforms TEXT DEFAULT 'epic'
            );
            CREATE TABLE IF NOT EXISTS freestuff_posted (
                guild_id TEXT NOT NULL,
                game_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                PRIMARY KEY (guild_id, game_id, platform)
            );

            -- Notifications (cogs/notifications.py): Twitch live-stream alerts
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                discord_channel_id TEXT NOT NULL,
                target TEXT NOT NULL,
                target_name TEXT DEFAULT '',
                last_id TEXT DEFAULT '',
                live INTEGER DEFAULT 0,
                custom_message TEXT DEFAULT '',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
        """)
        await db.executescript("""
            -- Server Log (cogs/logging_cog.py): one row per logged Discord event
            CREATE TABLE IF NOT EXISTS server_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                icon TEXT NOT NULL DEFAULT '📋',
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            -- Dashboard auth / multi-bot-token / access control
            CREATE TABLE IF NOT EXISTS password_reset_tokens (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                expires_at DATETIME NOT NULL
            );
            CREATE TABLE IF NOT EXISTS email_changes (
                user_id INTEGER PRIMARY KEY,
                neue_email TEXT NOT NULL,
                code_hash TEXT NOT NULL,
                versuche INTEGER NOT NULL DEFAULT 0,
                expires_at DATETIME NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bot_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL DEFAULT 'Bot',
                token TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            -- Von welchen Adressen aus sich ein Konto schon einmal erfolgreich angemeldet
            -- hat. Dient nur der Frage "ist das hier neu?" - deshalb reicht der Hash, die
            -- Adresse selbst muss dafuer nirgends gespeichert werden.
            CREATE TABLE IF NOT EXISTS login_orte (
                user_id INTEGER NOT NULL,
                ip_hash TEXT NOT NULL,
                zuerst DATETIME DEFAULT CURRENT_TIMESTAMP,
                zuletzt DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, ip_hash)
            );
            CREATE TABLE IF NOT EXISTS user_guild_permissions (
                user_id INTEGER NOT NULL,
                guild_id TEXT NOT NULL,
                PRIMARY KEY (user_id, guild_id)
            );
        """)
        # Migrate legacy discord_token config to bot_tokens table
        try:
            legacy = await db.execute("SELECT value FROM config WHERE key='discord_token'")
            legacy = await legacy.fetchone()
            if legacy:
                count = await db.execute("SELECT COUNT(*) FROM bot_tokens")
                count = (await count.fetchone())[0]
                if count == 0:
                    await db.execute(
                        "INSERT INTO bot_tokens (label, token) VALUES (?, ?)",
                        ("Hauptbot", legacy[0]),
                    )
        except Exception:
            pass
        # Feature tables added after the two executescript() blocks above, each as its own
        # db.execute() call - one CREATE TABLE per statement, in the order the feature shipped:
        # invite_codes, ticket_panels, auto_delete_channels/_pending, automod_word_presets,
        # level_roles, level_rewards, temp_voice_config/_active, scheduled_messages,
        # birthdays/_sent, twitch_apis/_access. The actual ALTER TABLE column migrations start
        # further down, at "for col in [".
        await db.execute("""
            CREATE TABLE IF NOT EXISTS invite_codes (
                code TEXT PRIMARY KEY,
                expires_at TEXT NOT NULL,
                used INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_panel_options (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                panel_id INTEGER NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                emoji TEXT NOT NULL DEFAULT '',
                support_role_id TEXT NOT NULL DEFAULT '',
                category_id TEXT NOT NULL DEFAULT '',
                ticket_message TEXT NOT NULL DEFAULT '',
                sortierung INTEGER NOT NULL DEFAULT 0
            )
        """)
        # Jedes Panel fragt seine Eintraege einzeln ab - ohne Index waere das ein voller
        # Durchlauf der Tabelle, jedes Mal wenn jemand ein Ticket-Panel oeffnet.
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_tpo_panel ON ticket_panel_options(panel_id)")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_panels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                description TEXT DEFAULT 'Klicke unten um ein Ticket zu öffnen.',
                button_label TEXT DEFAULT 'Ticket öffnen',
                emoji TEXT DEFAULT '🎫',
                support_role_id TEXT DEFAULT '',
                category_id TEXT DEFAULT '',
                log_channel_id TEXT DEFAULT '',
                channel_id TEXT DEFAULT '',
                message_id TEXT DEFAULT '',
                status TEXT DEFAULT 'draft',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS auto_delete_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                delay_seconds INTEGER NOT NULL,
                UNIQUE(guild_id, channel_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS auto_delete_pending (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                delete_at DATETIME NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS automod_word_presets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                label TEXT NOT NULL,
                words TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS level_roles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                level INTEGER NOT NULL,
                role_id TEXT NOT NULL,
                UNIQUE(guild_id, level)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS level_rewards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                level INTEGER NOT NULL,
                reward TEXT NOT NULL,
                UNIQUE(guild_id, level)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS temp_voice_config (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                trigger_channel_id TEXT NOT NULL,
                category_id TEXT DEFAULT '',
                name_template TEXT DEFAULT '{user}''s Channel',
                user_limit INTEGER DEFAULT 0,
                UNIQUE(guild_id, trigger_channel_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS temp_voice_active (
                channel_id TEXT PRIMARY KEY,
                guild_id TEXT NOT NULL,
                owner_id TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS scheduled_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                message TEXT NOT NULL,
                send_at TEXT NOT NULL,
                sent INTEGER DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS birthdays (
                user_id TEXT NOT NULL,
                guild_id TEXT NOT NULL,
                birthday TEXT NOT NULL,
                PRIMARY KEY (user_id, guild_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS birthday_sent (
                user_id TEXT NOT NULL,
                guild_id TEXT NOT NULL,
                year INTEGER NOT NULL,
                PRIMARY KEY (user_id, guild_id, year)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS twitch_apis (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER,
                label TEXT NOT NULL DEFAULT 'Standard',
                client_id TEXT NOT NULL,
                client_secret TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS twitch_api_access (
                api_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                PRIMARY KEY (api_id, user_id)
            )
        """)
        # Migrate legacy single Twitch credentials into twitch_apis
        try:
            old_id   = await db.execute("SELECT value FROM config WHERE key='twitch_client_id'")
            old_id   = await old_id.fetchone()
            old_sec  = await db.execute("SELECT value FROM config WHERE key='twitch_client_secret'")
            old_sec  = await old_sec.fetchone()
            count    = await db.execute("SELECT COUNT(*) FROM twitch_apis")
            count    = (await count.fetchone())[0]
            if old_id and old_sec and count == 0:
                await db.execute(
                    "INSERT INTO twitch_apis (label, client_id, client_secret) VALUES (?,?,?)",
                    ("Standard", old_id[0], old_sec[0]),
                )
        except Exception:
            pass
        # ── Migration list ──────────────────────────────────────────────────────────
        # Everything from here on is ALTER TABLE (add a column to an existing table) or
        # CREATE TABLE (a whole new feature table) mixed together in chronological order -
        # each entry runs individually in its own try/except a few lines below, so an
        # already-applied one on an existing install just fails silently and moves on. Add
        # new entries at the END of this list, never edit an earlier one in place - most
        # carry their own short comment naming the feature/user-request they belong to.
        for col in [
            "ALTER TABLE tickets ADD COLUMN panel_id INTEGER",
            "ALTER TABLE freestuff_channels ADD COLUMN deal_max_price REAL",
            "ALTER TABLE freestuff_channels ADD COLUMN deal_min_discount INTEGER DEFAULT 75",
            "ALTER TABLE freestuff_channels ADD COLUMN deal_channel_id TEXT",
            "ALTER TABLE freestuff_channels ADD COLUMN deal_platforms TEXT",
            "ALTER TABLE users ADD COLUMN email TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN custom_role_id INTEGER",
            "ALTER TABLE bot_tokens ADD COLUMN owner_id INTEGER",
            "ALTER TABLE users ADD COLUMN display_name TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN position TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN language TEXT DEFAULT 'de'",
            "ALTER TABLE users ADD COLUMN timezone TEXT DEFAULT ''",
            "DROP TABLE IF EXISTS roles",
            "ALTER TABLE users ADD COLUMN active INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE twitch_apis ADD COLUMN owner_id INTEGER",
            "ALTER TABLE scheduled_messages ADD COLUMN event_id TEXT",
            "ALTER TABLE users ADD COLUMN totp_secret TEXT",
            "ALTER TABLE users ADD COLUMN totp_enabled INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN totp_fail_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN log_limit INTEGER NOT NULL DEFAULT 200",
            "ALTER TABLE users ADD COLUMN totp_locked_until TEXT",
            """CREATE TABLE IF NOT EXISTS bot_token_users (
                token_id INTEGER NOT NULL,
                user_id  INTEGER NOT NULL,
                PRIMARY KEY (token_id, user_id)
            )""",
            """CREATE TABLE IF NOT EXISTS totp_backup_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                code_hash TEXT NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )""",
            "DROP TABLE IF EXISTS admin_logs",
            "ALTER TABLE users ADD COLUMN admin_log_limit INTEGER NOT NULL DEFAULT 200",
            "ALTER TABLE users ADD COLUMN sidebar_collapsed INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN nav_settings_open INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE levels ADD COLUMN voice_minutes INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE levels ADD COLUMN voice_xp INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE levels ADD COLUMN voice_level INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE giveaways ADD COLUMN winner_ids TEXT DEFAULT ''",
            # reaction_roles never had a DB-level uniqueness guarantee on (guild_id,
            # message_id, emoji) - the application layer (rr_add/rr_remove in main.py) has
            # deduplicated new inserts since v1.7.6, but backup restore writes directly via
            # INSERT OR IGNORE with no matching index to ignore against, so restoring the same
            # (or an overlapping) server backup more than once silently piles up duplicate
            # rows - confirmed live by actually restoring a test backup twice. Existing
            # duplicates have to be cleaned up BEFORE the unique index below can even be
            # created (SQLite refuses to build a unique index over data that already violates
            # it) - keeps the highest id (most recently inserted/most likely most current) per
            # group, discards the rest.
            """DELETE FROM reaction_roles WHERE id NOT IN (
                SELECT MAX(id) FROM reaction_roles GROUP BY guild_id, message_id, emoji
            )""",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_reaction_roles_unique ON reaction_roles(guild_id, message_id, emoji)",
            """CREATE TABLE IF NOT EXISTS amp_configs (
                guild_id TEXT PRIMARY KEY,
                label TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                password TEXT NOT NULL DEFAULT ''
            )""",
            "ALTER TABLE amp_configs ADD COLUMN command_channel_id TEXT DEFAULT ''",
            """CREATE TABLE IF NOT EXISTS amp_instance_commands (
                guild_id TEXT NOT NULL,
                instance_id TEXT NOT NULL,
                prefix TEXT NOT NULL,
                PRIMARY KEY (guild_id, instance_id)
            )""",
            # A single shared prefix (generating {prefix}-start/-stop/-restart) turned out not
            # to be what was wanted - "ich kann dort nur start befehl anpassen ich will aber
            # auch getrent vom start auch stop und restart befehl anpassen können" - replaced by
            # three fully independent, freely-named columns. `prefix` itself is left in place,
            # unused (same "don't drop columns" convention as elsewhere in this file) - every
            # future write always supplies '' for it since the column is still NOT NULL. The old
            # per-prefix unique index no longer makes sense once every row's prefix is just ''
            # (would reject a second instance's row outright) - name collisions across the three
            # new columns are checked at the application level in main.py instead, since a
            # single-column UNIQUE INDEX can't express "unique across any of these 3 columns".
            "DROP INDEX IF EXISTS idx_amp_cmd_prefix",
            "ALTER TABLE amp_instance_commands ADD COLUMN start_name TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE amp_instance_commands ADD COLUMN stop_name TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE amp_instance_commands ADD COLUMN restart_name TEXT NOT NULL DEFAULT ''",
            # Renamed from age_verify_* to auto_kick_* (v1.14.50 shipped under the old name for
            # under a day before the rename request came in) - the single warn_hours/message
            # pair also became a full list of admin-managed reminders at that same rename, so
            # the old age_verify_warned tracking table's shape no longer fits either. Nothing
            # to migrate forward (the feature had just shipped, not yet in real use) - dropped
            # outright rather than left behind as a permanently dead table.
            "DROP TABLE IF EXISTS age_verify_warned",
            # One row per configured reminder DM for a guild - hours is the offset after join it
            # fires at, admin-managed via the dashboard (add/delete rows), same list-of-rows
            # pattern as level_roles/automod_word_presets elsewhere in this file.
            """CREATE TABLE IF NOT EXISTS auto_kick_reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                hours INTEGER NOT NULL,
                message TEXT NOT NULL
            )""",
            # Tracks which specific reminder(s) a member has already received, keyed together
            # with the exact member.joined_at each row was sent for - if that no longer matches
            # the member's CURRENT joined_at (they left and rejoined), the row is stale and
            # cogs/auto_kick.py treats it as if that reminder was never sent, so a rejoin always
            # gets a fresh reminder/kick cycle instead of silently inheriting leftover rows from
            # a previous membership.
            """CREATE TABLE IF NOT EXISTS auto_kick_sent (
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                reminder_id INTEGER NOT NULL,
                joined_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id, reminder_id)
            )""",
            # User-requested ("ich will bei den events wiederholende sachen da auch eintragen
            # können") - Discord's own native recurring-event field (recurrence_rule) is still
            # unsupported by discord.py even as of its latest release (Rapptz/discord.py#9685,
            # open since 2024, unmerged) - checked directly against the library's GitHub repo
            # before building this, an upgrade would not have helped. This table instead drives
            # a bot-side workaround: cogs/scheduler.py periodically creates a fresh one-off
            # Discord scheduled event whenever `next_start_at` is reached, then advances it by
            # one recurrence interval - functionally recurring, without ever depending on
            # Discord's own (nonexistent) recurrence support. Everything needed to recreate the
            # NEXT occurrence's `create_scheduled_event()` call lives here; `duration_minutes`
            # (not an absolute end_at) so a fresh end_time can be derived relative to each new
            # occurrence's own start instead of drifting toward a single fixed original end.
            """CREATE TABLE IF NOT EXISTS event_series (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                entity_type TEXT NOT NULL,
                channel_id TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                duration_minutes INTEGER,
                announce_channel_id TEXT NOT NULL DEFAULT '',
                notify_end INTEGER NOT NULL DEFAULT 0,
                recurrence TEXT NOT NULL,
                next_start_at TEXT NOT NULL,
                last_discord_event_id TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1
            )""",
            # Reminder TEMPLATES (offset+message), copied from the series' first occurrence at
            # creation time - re-instantiated as fresh scheduled_messages rows (with a fresh
            # event_id) for every future occurrence the series creates, per explicit request
            # ("Ja, automatisch mitübernehmen").
            """CREATE TABLE IF NOT EXISTS event_series_reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                series_id INTEGER NOT NULL,
                offset_minutes INTEGER NOT NULL,
                message TEXT NOT NULL
            )""",
            # User-requested ("ich wil halt auch tikets damit aufbewahren die wichtig sind") -
            # optional per-panel category a closed ticket's channel gets MOVED to instead of
            # being deleted, so important tickets can be kept for later reference. Empty =
            # unchanged default behavior (delete on close).
            "ALTER TABLE ticket_panels ADD COLUMN archive_category_id TEXT NOT NULL DEFAULT ''",
            # User-requested ("ich will damit texte in schanels dort eintragen im bot ist es
            # einfacher die zu bearbeiten also in dc selber ... wo ich die chanels auswählen
            # kann und der das dan einbettet") - standalone, admin-composed rich-text posts
            # (one or more embeds each, same "+"-adds-a-separate-embed block model as
            # ticket_panels' description/ticket_message) that get posted to a chosen channel
            # and stay editable afterward from the dashboard - the actual point of the request,
            # editing a multi-line embed in a browser textarea beats doing it in Discord's own
            # message box, which has no native rich-embed authoring at all. `content` mirrors
            # ticket_panels' JSON-array-of-blocks storage format exactly (same
            # _parse_ticket_blocks()-style parsing, reused rather than reinvented).
            """CREATE TABLE IF NOT EXISTS embed_posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                name TEXT NOT NULL,
                channel_id TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL DEFAULT '',
                message_id TEXT NOT NULL DEFAULT '',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )""",
            # User-requested ("bei den einbettungen wäre es cool noch bilder an hängen zu
            # können und einen so genannten footer hinzu zu fügen") - per confirmed answer, ONE
            # image + ONE footer per whole post (not per "+" block) - Discord's image/footer are
            # per-embed properties, applied to the LAST embed in the post's block list.
            "ALTER TABLE embed_posts ADD COLUMN image_url TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE embed_posts ADD COLUMN footer_text TEXT NOT NULL DEFAULT ''",
            # User-requested ("mus das eine bild url sein kanst du nicht beides machen eins
            # reinladen und die url") - an uploaded file and a pasted URL are mutually
            # exclusive per post (only one of image_url / image_data ever populated at once),
            # enforced in main.py's embed_post_create/embed_post_update. image_data is TEXT,
            # not BLOB - stores the raw uploaded bytes base64-encoded, deliberately NOT re-
            # encoded through Pillow so animated GIFs/transparency survive untouched. TEXT
            # instead of BLOB matters here: every backup/restore path (_build_full_backup/
            # _build_guild_backup) does a blanket "SELECT *" per table and dumps the result
            # straight to JSON - a real BLOB/bytes value would crash json.dumps() the moment
            # any guild has an uploaded image, for EVERY table in that same backup, not just
            # this one. Sent to Discord as a real message attachment
            # (embed.set_image(url="attachment://" + image_filename)) rather than a URL, which
            # works regardless of whether this dashboard is itself publicly reachable (Discord
            # hosts the file once it's attached, unlike a self-served URL Discord would need to
            # be able to fetch).
            "ALTER TABLE embed_posts ADD COLUMN image_data TEXT",
            "ALTER TABLE embed_posts ADD COLUMN image_filename TEXT NOT NULL DEFAULT ''",
            # User-requested ("wäre cool wenn der bot embeded nachrichten auch in einem discord
            # forum posten könnte") - a forum channel isn't directly messageable like a text
            # channel; posting there creates a new THREAD (a "post"), and the actual embed
            # content lives on that thread's starter message, not on the forum channel itself.
            # thread_id is only ever populated when channel_id resolves to a discord.ForumChannel
            # - '' means "channel_id is/was a normal text channel", exactly like message_id
            # already means "no live message yet" when empty. Kept as a separate column rather
            # than overloading message_id, since a forum post needs BOTH the thread id (to find
            # it again / delete the whole post) and the starter message id (which happens to
            # equal the thread id in Discord's own data model, but storing it explicitly avoids
            # relying on that implementation detail staying true forever).
            "ALTER TABLE embed_posts ADD COLUMN thread_id TEXT NOT NULL DEFAULT ''",
            # Follow-up fix, found live: a forum can be configured to REQUIRE at least one tag
            # on every new post (ForumChannel.flags.require_tag) - create_thread() without
            # applied_tags then gets rejected outright by Discord's own API ("der sagt das der
            # tag fehlt ich kan keinen eintragen" - no UI existed yet to pick one). Comma-
            # separated ForumTag ids, applied via Thread.edit(applied_tags=...) - a thread's
            # tags are metadata on the THREAD, not on its starter message like the embed
            # content is, so this is edited through a different call than the message content.
            "ALTER TABLE embed_posts ADD COLUMN applied_tags TEXT NOT NULL DEFAULT ''",
            # User-requested ("ich will das du das einbaust", role-management screenshots of a
            # competing bot's dashboard) - admin-defined "IF a member has/lacks certain roles,
            # THEN add/remove roles" rules, evaluated live on every role change
            # (on_member_update in cogs/role_rules.py) or on a configurable periodic interval
            # instead (guild_configs key role_rules_interval_minutes, 0 = live). The action can
            # target a DIFFERENT guild than the one the condition was checked against
            # (action_guild_id != guild_id) for cross-server role sync between servers sharing
            # the same bot token - see cogs/role_rules.py for why that's the only reachable
            # cross-server case. match_role_ids/action_role_ids are comma-separated Discord role
            # ids, resolved defensively at evaluation time (a since-deleted role id is just
            # skipped, same convention as every other comma-list-of-ids column in this project).
            """CREATE TABLE IF NOT EXISTS role_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                match_type TEXT NOT NULL DEFAULT 'any',
                match_role_ids TEXT NOT NULL DEFAULT '',
                action TEXT NOT NULL DEFAULT 'add',
                action_guild_id TEXT NOT NULL,
                action_role_ids TEXT NOT NULL DEFAULT '',
                priority INTEGER NOT NULL DEFAULT 100,
                enabled INTEGER NOT NULL DEFAULT 1
            )""",
            # Kooperationen mit FREMDEN Phobos-Installationen. Bewusst neben den role_rules
            # und nicht darin: eine Regel wirkt innerhalb dieser Installation, eine
            # Kooperation reicht ueber sie hinaus zu jemandem, dem man vertraut, aber den man
            # nicht verwaltet. Beides zu vermischen haette die bestehenden Regeln angefasst -
            # und die laufen.
            #
            # Eine Zeile beschreibt BEIDE Richtungen derselben Partnerschaft, weil eine
            # Kooperation genau das ist: was ich hergebe und was ich anerkenne.
            #   share_role_ids  - meine Rollen, die dem Partner als "geprueft" gelten
            #   key_in_hash     - der Schluessel, mit dem der Partner mich fragen darf.
            #                     GEHASHT, wie jedes andere reine Vergleichs-Geheimnis hier:
            #                     wer die Datenbank liest, kann damit keine Anfragen stellen.
            #   base_url/key_out- wohin ICH frage und womit. Der Schluessel des Partners liegt
            #                     im Klartext, weil er mitgeschickt werden muss.
            #   grant_role_ids  - was jemand bei mir bekommt, wenn der Partner "ja" sagt
            """CREATE TABLE IF NOT EXISTS coop_partners (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                share_role_ids TEXT NOT NULL DEFAULT '',
                key_in_hash TEXT NOT NULL DEFAULT '',
                base_url TEXT NOT NULL DEFAULT '',
                key_out TEXT NOT NULL DEFAULT '',
                grant_role_ids TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT '',
                last_in TEXT NOT NULL DEFAULT '',
                last_out TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT ''
            )""",
            "CREATE INDEX IF NOT EXISTS idx_coop_guild ON coop_partners(guild_id)",
            # Opt-in per-channel flag: when set, Auto-Delete also deletes messages posted BY
            # THE BOT ITSELF in that channel (not other bots) - off by default, since the
            # existing "message.author.bot" early-return in on_message has always exempted
            # every bot's own messages, and the user asked for this to stay off unless
            # explicitly enabled.
            "ALTER TABLE auto_delete_channels ADD COLUMN include_bot_messages INTEGER NOT NULL DEFAULT 0",
            # Polls (cogs/polls.py) - user-requested "Abstimmungen verwalten" feature. One
            # button per option (poll_options), one row per (poll, user, option) vote so a
            # multiple-choice poll's per-user toggle and a single-choice poll's "replace the
            # whole vote" both just become simple DELETE/INSERT pairs against poll_votes,
            # no separate "current choice" column to keep in sync. Deliberately NOT added to
            # _BACKUP_FEATURE_TABLES in main.py - same reasoning as giveaways (also absent
            # there): a poll is a time-bound live event, not reusable admin configuration like
            # a ticket panel.
            """CREATE TABLE IF NOT EXISTS polls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                message_id TEXT NOT NULL DEFAULT '',
                question TEXT NOT NULL,
                multiple_choice INTEGER NOT NULL DEFAULT 0,
                ends_at TEXT NOT NULL DEFAULT '',
                ended INTEGER NOT NULL DEFAULT 0,
                created_by INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )""",
            """CREATE TABLE IF NOT EXISTS poll_options (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                poll_id INTEGER NOT NULL,
                option_index INTEGER NOT NULL,
                label TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS poll_votes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                poll_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                option_id INTEGER NOT NULL,
                UNIQUE(poll_id, user_id, option_id)
            )""",
            # Optional per-poll image, dashboard-only (not settable via /poll-create - a file
            # upload doesn't fit a slash command, and one more text param felt like scope creep
            # for a chat-quick-poll command). Same three-column shape as embed_posts
            # (image_url XOR image_data+image_filename) so the already-existing
            # _read_embed_image_upload()/_embed_post_files() helpers in main.py can be reused
            # as-is instead of duplicating that validation/encoding logic.
            "ALTER TABLE polls ADD COLUMN image_url TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE polls ADD COLUMN image_data TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE polls ADD COLUMN image_filename TEXT NOT NULL DEFAULT ''",
            # Per-OPTION image + link (e.g. a VRChat world's cover image + its world page URL,
            # one per map/option in the same poll) - user-requested follow-up, distinct from the
            # per-POLL image above which is one shared banner for the whole poll.
            "ALTER TABLE poll_options ADD COLUMN image_url TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE poll_options ADD COLUMN link_url TEXT NOT NULL DEFAULT ''",
            # Follow-up to the above: per-option upload was initially left out (25 option rows
            # each with their own file input seemed unwieldy) but the user asked for it anyway
            # right after shipping URL-only - same image_url XOR image_data+image_filename
            # shape as the per-poll image, reusing the identical upload/attachment helpers.
            "ALTER TABLE poll_options ADD COLUMN image_data TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE poll_options ADD COLUMN image_filename TEXT NOT NULL DEFAULT ''",
            # User-requested per-option image size toggle - Discord's embeds only offer two
            # actual size variants for an image (there's no continuous scale): a large one
            # (Embed.set_image, full embed width, rendered below the text) or a small one
            # (Embed.set_thumbnail, a small square in the embed's top-right corner). Default
            # 'large' preserves the exact existing look for every option created before this.
            "ALTER TABLE poll_options ADD COLUMN image_size TEXT NOT NULL DEFAULT 'large'",
            # Follow-up: 'large'/'small' only expose Discord's two native embed-image variants,
            # with no size in between - user asked for a real adjustable in-between size after
            # finding 'small' (the fixed ~80x80px thumbnail) too small for what they wanted.
            # image_size gains a third value 'custom': when set, the image is actually resized
            # server-side (via Pillow, see _resize_image_bytes in main.py) to image_width pixels
            # wide before being attached, so Discord renders it at that real pixel size via
            # set_image() instead of being locked to the thumbnail's fixed square. 0 (default)
            # means "no custom width set" - only meaningful when image_size == 'custom'.
            "ALTER TABLE poll_options ADD COLUMN image_width INTEGER NOT NULL DEFAULT 0",
            # User liked the emoji vote bar (v1.15.26) and asked for several selectable variants
            # instead of the one fixed purple-square look - one style PER POLL (set at creation,
            # changeable when editing), not a single server-wide default. 'purple_square' as the
            # default is deliberately the exact style that already shipped, so an existing poll's
            # bar keeps looking exactly the same after this migration - selectable emoji pairs
            # used to live in a BAR_STYLES dict in cogs/polls.py, since removed (see below).
            "ALTER TABLE polls ADD COLUMN bar_style TEXT NOT NULL DEFAULT 'purple_square'",
            # bar_style above was rejected on sight ("so meinte ich das nicht ... ich meinte ein
            # Slider") in favor of a genuine RGB color picker whose bar is rendered to actually
            # LOOK smoothly colored (see cogs/polls.py's _render_combined_poll_image) - column
            # kept per this project's "never drop a column" convention, but now unused/superseded
            # by bar_color below; every current codepath ignores it.
            "ALTER TABLE polls ADD COLUMN bar_color TEXT NOT NULL DEFAULT '#7c3aed'",
            # User-requested: schedule a poll to start in the future instead of always posting
            # immediately on creation ("ich will angeben können wann die anfängt und wann die
            # aufhärt"). '' means "start immediately" (the only behavior that existed before
            # this column) - a set value is a Europe/Berlin-normalized ISO datetime string,
            # same storage convention as scheduled_messages.send_at/event_series.next_start_at.
            "ALTER TABLE polls ADD COLUMN starts_at TEXT NOT NULL DEFAULT ''",
            # Paired with starts_at: when the end mode is "duration" rather than a fixed
            # ends_at datetime, the actual duration (in minutes) is persisted here so it can be
            # resolved into a real ends_at at the moment the poll actually starts (which, for a
            # scheduled poll, is later than poll-creation time - ends_at itself can't be
            # precomputed at creation for that mode). 0 = no duration set (poll never
            # auto-ends). For an immediately-started poll this is resolved into ends_at right
            # away, same as before this column existed.
            "ALTER TABLE polls ADD COLUMN duration_minutes INTEGER NOT NULL DEFAULT 0",
            # User-requested: the "Gestartet: vor X" line is now OFF by default ("das gestartet
            # brauche wir nicht") - only shown when this is explicitly turned on per poll ("mach
            # die möglichkeit rein das mann das aktivieren kann"), hence defaulting to 0/off for
            # both brand-new polls and every already-existing one.
            "ALTER TABLE polls ADD COLUMN show_started INTEGER NOT NULL DEFAULT 0",
            # User-requested: a per-poll opt-in ranking list ("Spiel 1: X", "Spiel 2: Y", ...)
            # sorted by vote count, for game-night-style polls with 3+ options - off by default
            # ("nur wenn ich das dann aktiviere"), shown alongside the existing bar chart, live
            # (updates with every vote, not just once the poll ends).
            "ALTER TABLE polls ADD COLUMN show_ranking INTEGER NOT NULL DEFAULT 0",
            # Ratings (cogs/ratings.py) - separate, persistent feature from polls: an admin-
            # curated catalog of maps/sites/games/whatever ("die maps oder seiten in eine liste
            # eintragen") that members can star-rate at any time via /bewerten, not a one-shot
            # time-boxed vote. One row per item, one row per (item, user) star rating - a re-
            # rating REPLACES the user's previous one rather than accumulating (confirmed:
            # "pro map/link/spiel ... hat einer nur 1 stern"), so a plain UNIQUE(item_id,user_id)
            # + INSERT OR REPLACE is enough, no separate "current rating" bookkeeping needed.
            # `recommended` is a manual per-item admin flag, independent of the star average -
            # both signals ("automatisch die best-bewerteten" AND "Admin markiert manuell") are
            # meant to coexist side by side, not be an either/or choice (confirmed: "beides
            # einstellbar") - the average is simply computed on read from rating_votes, never
            # stored redundantly on rating_items itself.
            # Profile (cogs/profile.py): was jemand ueber sich selbst hinterlegt - Bio und,
            # hinter einer 18+-Pruefung, kinks/triggers/limits. Ein Eintrag je Person und
            # Feld, deshalb UNIQUE: ein zweites /bio ersetzt den Text, es haeuft sich nichts
            # an. `welt` ist die Freigabe fuer die Anzeige in der VRChat-Welt und steht
            # absichtlich auf 0, bis die Person sie selbst setzt - geschrieben heisst nicht
            # veroeffentlicht.
            """CREATE TABLE IF NOT EXISTS profil_eintraege (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                feld TEXT NOT NULL,
                text TEXT NOT NULL DEFAULT '',
                welt INTEGER NOT NULL DEFAULT 0,
                geaendert TEXT NOT NULL DEFAULT '',
                UNIQUE(guild_id, user_id, feld)
            )""",
            """CREATE TABLE IF NOT EXISTS rating_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                label TEXT NOT NULL,
                url TEXT NOT NULL DEFAULT '',
                recommended INTEGER NOT NULL DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )""",
            """CREATE TABLE IF NOT EXISTS rating_votes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                stars INTEGER NOT NULL,
                UNIQUE(item_id, user_id)
            )""",
            # User-reported: "der button zum schließen von tickets sollte einfach umbenennbar
            # sein weil englisch und so" - the in-ticket "Ticket schließen" close button
            # (cogs/tickets.py's CloseTicketView) was the only remaining hardcoded-label button
            # in the whole ticket flow; the panel's OWN open-ticket button already got this via
            # `button_label` back when tickets first shipped. Default matches the previous
            # hardcoded text exactly, so an already-published panel's behavior is unchanged
            # until an admin explicitly edits it.
            "ALTER TABLE ticket_panels ADD COLUMN close_button_label TEXT DEFAULT 'Ticket schließen'",
            # User-requested ("wäre cool wenn man da auch ein bild rein machen könnte genau wie
            # bei umfragen") - same three-column URL-XOR-upload shape as poll_options'
            # image_url/image_data/image_filename, so main.py can reuse the same
            # _read_embed_image_upload()/_embed_post_files() validation/encoding helpers as-is
            # instead of duplicating that logic a third time.
            "ALTER TABLE rating_items ADD COLUMN image_url TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE rating_items ADD COLUMN image_data TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE rating_items ADD COLUMN image_filename TEXT NOT NULL DEFAULT ''",
            # User-requested ("es wäre schön wenn mann den moderatoren nur zu bestimmte rechte
            # geben kann mansche brauchen nur umfragen oder tikets") - a per-moderator, per-
            # server restriction ON TOP OF the existing user_guild_permissions grant (that one
            # is all-or-nothing: this whole server's dashboard, or none of it). Empty/unset
            # means UNRESTRICTED (every tab the server itself has enabled) - the opposite
            # default of guild_configs' own "enabled_features" column, since this is an opt-in
            # NARROWING an admin applies to an already-granted moderator, not an opt-in
            # enabling - an existing grant keeps working exactly as before until an admin
            # explicitly restricts it on the "👥 Nutzer" tab.
            "ALTER TABLE user_guild_permissions ADD COLUMN allowed_tabs TEXT NOT NULL DEFAULT ''",
            # User-requested ("ich brauche einen einstelbaren filter was ich im log sehen
            # will") - a stable, machine-readable category per server_logs row so the
            # dashboard Log page can filter by event type. Needed because the existing
            # `icon` column alone can't disambiguate: multiple event types share the same
            # icon (✏️ covers nickname/message-edit/channel-rename, 🗑️ covers message-
            # delete/bulk-delete/channel-delete, ✅ covers unban/timeout-lifted) - filtering
            # on icon would group unrelated events together. Empty default keeps every
            # already-logged row matching "show all" until the next event writes a real
            # category (cogs/logging_cog.py backfills nothing retroactively - old rows
            # simply always pass an active filter, same "don't touch history" precedent as
            # ticket_panels.status/message_id on backup restore).
            "ALTER TABLE server_logs ADD COLUMN category TEXT NOT NULL DEFAULT ''",
            # Per-user display preference (same mechanism as the existing log_limit column
            # from v1.4.15) - which of the 9 event categories to show on the Log page.
            # Empty = show everything (unrestricted), same "empty = all" convention as
            # user_guild_permissions.allowed_tabs above - a user who's never touched the
            # filter, or who re-checks every box, sees the full log exactly like before
            # this feature existed.
            "ALTER TABLE users ADD COLUMN log_categories TEXT NOT NULL DEFAULT ''",
            # User-requested ("🗓️ Events pausierbar machen") - a recurring event series'
            # existing `active` column is never actually set to 0 anywhere in the code (the
            # delete route hard-DELETEs the row instead) - reusing it for pause/resume would
            # have meant a paused series either vanishes from _event_series_list's own
            # `WHERE active=1` filter (no way to see/resume it) or that query would need
            # loosening in a way that risks conflating "paused" with a future real soft-delete
            # need. A dedicated column keeps both concepts separate: `_check_recurring` skips
            # paused series (no new occurrence gets created while paused), but the dashboard
            # list keeps showing them so there's something to click "Fortsetzen" on. Resuming
            # an overdue series fires its next occurrence immediately on the next 5-minute
            # tick - same "catch up on what was missed" behavior already used everywhere else
            # in this project for a bot that was offline/paused past a due time (giveaways,
            # polls), not silently skipped.
            "ALTER TABLE event_series ADD COLUMN paused INTEGER NOT NULL DEFAULT 0",
            # User-requested ("dass auch wenn die role fehlt das dann die role auf der anderen
            # seite automatisch erstellt wird") - action_role_ids alone is not enough to
            # RECREATE a since-deleted role: an id that no longer resolves carries no name,
            # colour or any other trace of what the role once was, so cogs/role_rules.py could
            # only ever skip it silently. This column stores a snapshot of exactly that, taken
            # at save time from the target guild's real roles:
            # {"<role_id>": {"name": ..., "color": int, "hoist": bool, "mentionable": bool}}.
            # JSON rather than a parallel comma-list because a Discord role name may itself
            # contain a comma, which every other comma-list-of-ids column in this project gets
            # away with only because those hold ids, never free text.
            "ALTER TABLE role_rules ADD COLUMN action_role_meta TEXT NOT NULL DEFAULT ''",
            # User-requested (screenshot of a competing bot's rule editor: one IF block, then
            # "THEN.. Assign roles" with a "+ AND.." button adding a second "Remove roles"
            # block) - "dass er ihm rolle A gibt und rolle B weg nimmt", in ONE rule. The four
            # action_* columns above can only ever express a SINGLE action, so giving and
            # taking at the same time needed two separate rules that had to be kept in sync by
            # hand. This column holds the full list instead:
            # [{"action":"add"|"remove","guild_id":str,"role_ids":[str],"meta":{id:{...}}}].
            # The old columns are still written (mirroring the FIRST block) rather than
            # retired: they keep older backups, a downgrade, and every existing row readable,
            # and role_rule_actions() below falls back to them whenever this column is empty.
            "ALTER TABLE role_rules ADD COLUMN actions TEXT NOT NULL DEFAULT ''",
            # User-requested ("dass er in dem zugewiesenen channel automatisch threads zu allen
            # nachrichten erstellt") - one row per channel that should get a thread on every
            # message. Deliberately its OWN feature rather than part of Embed-Nachrichten: that
            # one creates a forum POST on demand from the dashboard, this reacts to what members
            # post. name_template is rendered per message ({user}/{text}/{date}), archive_minutes
            # is one of Discord's four allowed auto-archive values, and starter_message is an
            # optional first post inside the new thread (same idea as a ticket's opening text).
            # User-requested with a screenshot of a competing bot's in-channel control panel
            # ("ich will den auch umbennen koennen und so aber aktivier bar und den text wil
            # ich selber erstellen koennen") - an embed posted into each freshly created temp
            # channel that lets its OWNER rename it, set a user limit, lock/hide it and manage
            # who may join, without ever opening the dashboard. Off by default: a server that
            # just wants auto-created channels should not suddenly get a bot message in every
            # one of them. panel_title/panel_text empty = the built-in German default text.
            "ALTER TABLE temp_voice_config ADD COLUMN panel_enabled INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE temp_voice_config ADD COLUMN panel_title TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE temp_voice_config ADD COLUMN panel_text TEXT NOT NULL DEFAULT ''",
            # User-requested ("die buttons die will ich auch umbenenen koennen fuer freie
            # auswahl und sprachen") - the six button captions as a JSON object keyed by
            # button, so a server can run the panel in its own wording or language. One column
            # rather than six: the set of buttons is the kind of thing that grows, and a new
            # one then needs no migration. An absent or unusable key falls back to the German
            # default, so a half-filled object is fine.
            "ALTER TABLE temp_voice_config ADD COLUMN panel_labels TEXT NOT NULL DEFAULT ''",
            # User-requested ("mach ein neues funktion vrc link", with screenshots of a
            # third-party VRChat-linking service) - members state their VRChat name, a
            # moderator approves it, and the approved link then drives a role and the Discord
            # nickname.
            #
            # Approval is a PERSON, not an API call, on purpose: VRChat has no open API. The
            # community one needs real account credentials plus 2FA and using it for automation
            # is a bannable offence for the account doing it, and profile pages are not
            # readable without a login - so there is no way for this bot to verify ownership by
            # itself, and no honest way to fill in "18+ verified" or a trust rank either.
            """CREATE TABLE IF NOT EXISTS vrc_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                vrchat_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                requested_at TEXT NOT NULL DEFAULT '',
                decided_at TEXT NOT NULL DEFAULT '',
                decided_by TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                UNIQUE(guild_id, user_id)
            )""",
            # The other direction of "one VRChat profile per Discord profile": one VRChat name
            # can likewise belong to only one member per server. /vrc-link checks this in the
            # application layer, but a backup restore writes straight into the table with an
            # ON CONFLICT on (guild_id,user_id) only - two members carrying the same VRChat
            # name would sail right through it, which is precisely the situation this rule
            # exists to prevent. Exactly the gap reaction_roles had until its own unique index
            # was added, and fixed the same way: deduplicate first (SQLite refuses to build a
            # unique index over data that already violates it), keeping the highest id per
            # group, then create the index.
            #
            # COLLATE NOCASE so "BobVR" and "bobvr" count as the same claim, matching the
            # LOWER() comparison the command already uses. That folding is ASCII-only, so two
            # names differing solely in the case of a non-ASCII letter still pass - the command
            # catches those, this is the safety net underneath it.
            """DELETE FROM vrc_links WHERE id NOT IN (
                SELECT MAX(id) FROM vrc_links GROUP BY guild_id, LOWER(vrchat_name)
            )""",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_vrc_links_name ON vrc_links(guild_id, vrchat_name COLLATE NOCASE)",
            # The VRChat account a link actually points at, once the bot has resolved the typed
            # name against VRChat. Display names can be changed by their owner, so the id is the
            # only stable handle - a link stored by name alone silently stops meaning anything
            # the day somebody renames themselves.
            "ALTER TABLE vrc_links ADD COLUMN vrc_user_id TEXT NOT NULL DEFAULT ''",
            # The VRChat account the bot signs in as, one per Discord server. Deliberately NOT
            # in _BACKUP_FEATURE_TABLES: these are login credentials for somebody's VRChat
            # account, and a server backup exists to be handed to other people. They are also
            # installation-specific - a restored server on a different bot would want its own
            # account anyway, not the previous owner's.
            #
            # auth_cookie / two_factor_cookie are cached on purpose. VRChat rate-limits logins
            # hard and repeated password logins get an account flagged, so the session is
            # reused until it stops working and only then renewed.
            """CREATE TABLE IF NOT EXISTS vrc_accounts (
                guild_id TEXT PRIMARY KEY,
                username TEXT NOT NULL DEFAULT '',
                password TEXT NOT NULL DEFAULT '',
                totp_secret TEXT NOT NULL DEFAULT '',
                auth_cookie TEXT NOT NULL DEFAULT '',
                two_factor_cookie TEXT NOT NULL DEFAULT '',
                vrc_user_id TEXT NOT NULL DEFAULT '',
                vrc_display_name TEXT NOT NULL DEFAULT '',
                last_check TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT ''
            )""",
            # One VRChat bot account for the whole installation, not one per Discord server:
            # the bot signs in as itself, and doing that once per server would mean the same
            # credentials typed in again and again - and VRChat counting each as another login
            # from the same machine. The row is kept under the sentinel guild_id below rather
            # than in a new table, so nothing that already reads this table has to change.
            #
            # Hier standen bis v1.19.24 zwei Anweisungen, die eine Zeile je Server auf den
            # Sentinel umzogen und alle uebrigen loeschten. Diese Liste laeuft bei JEDEM
            # Start - solange es nur ein Konto gab, fiel das nicht auf. Seit es mehrere
            # VRChat-Konten gibt (vrc_accounts_list, Zuordnung je Server), loeschte der
            # naechste Neustart jedes Konto ausser dem Standardkonto wieder weg. Gemeldet
            # am 16.11.2026 aus einer fremden Installation ("a second VRChat account is
            # deleted by the next init_db/startup") und hier nachgestellt.
            #
            # Ersatzlos entfernt statt hinter einen Einmal-Merker gelegt: der Umzug lief
            # bei jedem Start jeder Installation, seit es ihn gibt. Es kann keine Datenbank
            # mehr geben, die ihn noch braucht - eine, die ihn noch braucht, haette seither
            # nie gestartet.
            """CREATE TABLE IF NOT EXISTS auto_thread_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                name_template TEXT NOT NULL DEFAULT '{user}',
                archive_minutes INTEGER NOT NULL DEFAULT 1440,
                skip_bots INTEGER NOT NULL DEFAULT 1,
                require_attachment INTEGER NOT NULL DEFAULT 0,
                starter_message TEXT NOT NULL DEFAULT '',
                UNIQUE(guild_id, channel_id)
            )""",
            # Rethought after the member-facing half turned out not to work at all
            # ("das klapt immernoch nicht ... ueberdenken wir das mal ein user geht auf den
            # server wil sich an melden dann soll dann ein link erstelt werden"): instead of
            # typing a VRChat name into a slash command, the member gets a personal LINK and
            # does everything on a web page - which is also the only place a proper
            # ownership check can happen (see vrc_links.verify_code below).
            #
            # One row per handed-out link. The token is the only credential the page has, so
            # it is short-lived and single-purpose: it names exactly one member on exactly one
            # server and can do nothing else. Old tokens for the same member are deleted when
            # a new one is handed out rather than kept around.
            """CREATE TABLE IF NOT EXISTS vrc_link_tokens (
                token TEXT PRIMARY KEY,
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT '',
                expires_at TEXT NOT NULL DEFAULT ''
            )""",
            # Proof that the VRChat account is actually the member's: they put this code into
            # their VRChat bio, the bot reads the profile back and compares. That is the whole
            # reason the flow moved to a web page - a slash command cannot walk somebody
            # through "paste this, then come back". Deliberately NOT a password prompt for
            # their VRChat account: asking members to type third-party credentials into
            # somebody's self-hosted bot is exactly the habit that makes phishing work.
            "ALTER TABLE vrc_links ADD COLUMN verify_code TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE vrc_links ADD COLUMN verified_at TEXT NOT NULL DEFAULT ''",
            # Read off the VRChat profile at verification time so the page can show the badges
            # the member expects to see there. Stored rather than fetched per page view: every
            # read is a request against an interface that rate-limits hard, and a trust rank
            # that is a few days old is not worth a ban.
            "ALTER TABLE vrc_links ADD COLUMN vrc_trust TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE vrc_links ADD COLUMN vrc_age_verified INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE vrc_links ADD COLUMN vrc_supporter INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE vrc_links ADD COLUMN vrc_avatar TEXT NOT NULL DEFAULT ''",
            # One row per active dashboard login, so that signing out can actually END a
            # session. Until now the session lived entirely inside the signed cookie: clearing
            # it told THAT browser to forget it, while a copy taken from anywhere else kept
            # working for the full two weeks of the cookie's life. Reported from an external
            # test as "Logout invalidiert die Session nicht" - correct, and confirmed here.
            #
            # The session cookie now also carries an "sid" that must be present in this table.
            # Signing out deletes exactly that row, so the device that signed out is the only
            # one affected - a stolen copy of ITS cookie dies with it, and a login on another
            # device is left alone.
            """CREATE TABLE IF NOT EXISTS user_sessions (
                sid TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT '',
                last_seen TEXT NOT NULL DEFAULT ''
            )""",
            "CREATE INDEX IF NOT EXISTS idx_user_sessions_user ON user_sessions(user_id)",
            # VRChat group membership, requested next ("wenn der sol sich selber einladen
            # können oder anfragen können wen das geüprüft hat ob der zur gruppe gehört").
            #
            # Stored rather than asked for on demand: every check is one request against an
            # interface that rate-limits hard, so the answer is written down when it is
            # actually fetched (after the link is confirmed, or when the member refreshes) and
            # the per-minute loop then keeps the Discord role in step with THIS column without
            # touching VRChat at all - the same arrangement the rest of the feature already
            # uses, and for the same reason.
            "ALTER TABLE vrc_links ADD COLUMN vrc_group_member INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE vrc_links ADD COLUMN vrc_group_checked TEXT NOT NULL DEFAULT ''",
            # When the bot last sent this member a group invite, so the page can say "already
            # on its way" instead of firing another one at VRChat on every impatient click.
            "ALTER TABLE vrc_links ADD COLUMN vrc_group_invited TEXT NOT NULL DEFAULT ''",
            # Discord-Rolle -> VRChat-Gruppenrolle, auf Wunsch ("Wenn user A auf dem Discord
            # Server eine spezifisch festgelegte gruppe hat soll dieser in vrchat ... eine
            # spezifische rolle in der vrchat gruppe bekommen"). Eine Zeile je Zuordnung; ein
            # Discord-Rolle darf auf mehrere VRChat-Rollen zeigen und umgekehrt, deshalb ist
            # nur das PAAR eindeutig.
            """CREATE TABLE IF NOT EXISTS vrc_role_map (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                discord_role_id TEXT NOT NULL,
                vrc_role_id TEXT NOT NULL,
                vrc_role_name TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT '',
                UNIQUE(guild_id, discord_role_id, vrc_role_id)
            )""",
            # Welche VRChat-Gruppenrollen dieses Mitglied zuletzt hatte, als JSON-Liste. Der
            # Abgleich vergleicht den SOLL-Stand aus Discord damit und ruft VRChat nur an, wenn
            # sich etwas unterscheidet - sonst waere ein Abgleich alle paar Minuten eine
            # Anfrage pro Mitglied pro Durchlauf, also genau der Verkehr, fuer den VRChat
            # Konten sperrt.
            "ALTER TABLE vrc_links ADD COLUMN vrc_group_roles TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE vrc_links ADD COLUMN vrc_roles_synced TEXT NOT NULL DEFAULT ''",
            # Welche Gruppen-Instanzen der Bot schon gemeldet hat. Ohne diese Zeilen wuerde
            # jeder Durchlauf dieselbe offene Instanz erneut ankuendigen - der Abgleich
            # vergleicht die Liste von VRChat gegen das hier und meldet nur, was neu ist.
            # Geschlossene Instanzen werden wieder geloescht, damit dieselbe Welt spaeter
            # erneut angekuendigt werden kann.
            """CREATE TABLE IF NOT EXISTS vrc_instances (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                location TEXT NOT NULL,
                world_name TEXT NOT NULL DEFAULT '',
                first_seen TEXT NOT NULL DEFAULT '',
                message_id TEXT NOT NULL DEFAULT '',
                UNIQUE(guild_id, location)
            )""",
            "CREATE INDEX IF NOT EXISTS idx_vrc_instances_guild ON vrc_instances(guild_id)",
            # Wann die Instanz zugegangen ist. Leer heisst "laeuft noch". Die Zeile bleibt nach
            # dem Schliessen bewusst stehen, bis die Meldung tatsaechlich geloescht ist -
            # vorher wusste niemand mehr, welche Nachricht zu welcher Instanz gehoerte.
            #
            # Eine geschlossene Zeile blockiert das erneute Melden NICHT: gepruefet wird nur
            # gegen die, die noch offen sind. Macht dieselbe Welt in der Frist wieder auf,
            # kommt trotzdem eine neue Meldung.
            "ALTER TABLE vrc_instances ADD COLUMN closed_at TEXT NOT NULL DEFAULT ''",
            # Zuletzt gemeldete Personenzahl, damit die Meldung nur dann bearbeitet wird,
            # wenn sich wirklich etwas geaendert hat.
            "ALTER TABLE vrc_instances ADD COLUMN last_count INTEGER NOT NULL DEFAULT 0",
            # Rolle anpingen, getrennt schaltbar - auf Wunsch fuer Willkommen, Streaming und
            # Free Stuff genauso wie bei den VRChat-Instanzen ("ich wil auch so einen
            # schalter"). Bisher pingte keine dieser drei: Willkommen und Free Stuff
            # verschicken reine Karten, und in einer Karte loest eine Erwaehnung bei Discord
            # keine Benachrichtigung aus. Es braucht also beides - eine Rolle UND den
            # Schalter -, sonst waere der Schalter allein ohne Wirkung.
            #
            # Free Stuff bekommt zwei Saetze, weil Gratis-Spiele und Angebote schon getrennte
            # Kanaele haben und der Nutzer sie ausdruecklich getrennt haben wollte.
            "ALTER TABLE freestuff_channels ADD COLUMN ping_role_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE freestuff_channels ADD COLUMN ping_enabled INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE freestuff_channels ADD COLUMN deal_ping_role_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE freestuff_channels ADD COLUMN deal_ping_enabled INTEGER NOT NULL DEFAULT 1",
            # Streaming: je Abo, denn jedes hat schon seinen eigenen Kanal und seinen eigenen
            # Text. Ein Ping fuer alle waere die falsche Koernung.
            "ALTER TABLE notifications ADD COLUMN ping_role_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE notifications ADD COLUMN ping_enabled INTEGER NOT NULL DEFAULT 1",
            # Der zusaetzliche Haken "Wirklich anpingen" ist wieder entfallen: neben einer
            # Auswahl, die schon "— Niemanden anpingen —" anbietet, war er doppelt gemoppelt
            # ("wen sowas da ist dann barauche ich den Wirklich anpingen nicht").
            #
            # Damit niemand ploetzlich doch gepingt wird, wird die Absicht einmalig
            # uebersetzt: wer den Haken AUS hatte, verliert die Rolle - das ist dasselbe
            # Ergebnis, nur ueber den einen verbliebenen Weg ausgedrueckt. Die Spalten selbst
            # bleiben stehen; sie zu entfernen braeuchte ein SQLite, das nicht auf jedem
            # Android-Geraet liegt, und sie stoeren niemanden.
            "UPDATE freestuff_channels SET ping_role_id='' WHERE ping_enabled=0",
            "UPDATE freestuff_channels SET deal_ping_role_id='' WHERE deal_ping_enabled=0",
            "UPDATE notifications SET ping_role_id='' WHERE ping_enabled=0",
            """UPDATE guild_configs SET value='' WHERE key='welcome_ping_role' AND guild_id IN
               (SELECT guild_id FROM guild_configs WHERE key='welcome_ping' AND value='0')""",
            """UPDATE guild_configs SET value='' WHERE key='vrc_instance_role' AND guild_id IN
               (SELECT guild_id FROM guild_configs WHERE key='vrc_instance_ping' AND value='0')""",
            # Der Zwischenzustand "geschlossen". locked_at haelt fest, dass die Meldung schon
            # darauf umgeschrieben wurde - sonst wuerde sie jede Minute erneut bearbeitet.
            # inst_name merkt sich den selbst vergebenen Instanznamen, damit {name} auch im
            # Abschiedstext noch stimmt, wenn VRChat die Instanz gar nicht mehr kennt.
            "ALTER TABLE vrc_instances ADD COLUMN locked_at TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE vrc_instances ADD COLUMN inst_name TEXT NOT NULL DEFAULT ''",
            # Was die Gegenseite ueber sich mitteilt, damit man beim Einrichten nicht raten
            # muss, wie deren Rollen heissen. Wird beim "Verbindung pruefen" geholt und hier
            # abgelegt - so steht es auch beim naechsten Oeffnen der Seite da, ohne dass
            # dafuer jedes Mal der Partner angefragt werden muss.
            "ALTER TABLE coop_partners ADD COLUMN partner_name TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE coop_partners ADD COLUMN partner_roles TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE coop_partners ADD COLUMN partner_checked TEXT NOT NULL DEFAULT ''",
            # Wann die Gegenseite unseren Schluessel zurueckgewiesen hat (HTTP 403). Leer
            # heisst "nichts bekannt" - der Normalfall. Gesetzt wird es dort, wo wir es
            # erfahren: beim Abgleich und beim Verbindungstest. Die Kooperation wird dann
            # stillgelegt (enabled=0), womit auch der Schluessel, den der Partner von uns
            # hat, nicht mehr durchkommt: /coop/check verlangt enabled=1. Stilllegen und
            # nicht loeschen, weil ein versehentlich neu erzeugter Schluessel drueben sonst
            # beide Seiten zur Neueinrichtung zwingen wuerde.
            "ALTER TABLE coop_partners ADD COLUMN getrennt_at TEXT NOT NULL DEFAULT ''",
            # Eine eigene Nachricht je Regel ("das soll einzelnt sein also wen mann eine
            # erstelt dass mann dan darin den text angeben kann"). Leer heisst: nimm den
            # Text, der fuer den ganzen Server hinterlegt ist - so bleibt eine bestehende
            # Einrichtung genau so, wie sie war.
            "ALTER TABLE role_rules ADD COLUMN dm_text TEXT NOT NULL DEFAULT ''",
            # Der Schalter gehoert zur Regel, nicht zum Server ("instead there should be an
            # option that a message get send to an user for each rule"). Eine Regel, die
            # aus v1.17.63 schon einen Text traegt, bekommt ihn dabei angeschaltet - sonst
            # verstummte sie beim Update, ohne dass jemand etwas geaendert haette.
            "ALTER TABLE role_rules ADD COLUMN dm_enabled INTEGER NOT NULL DEFAULT 0",
            # Wie die Optionen einer Umfrage angeordnet werden: 1 = untereinander (wie
            # bisher und weiterhin Standard), 2 = nebeneinander in zwei Spalten. Bei sechs
            # Optionen mit Bildern ist das der Unterschied zwischen "passt auf den Schirm"
            # und "man scrollt durch die halbe Nachricht".
            "ALTER TABLE polls ADD COLUMN layout_spalten INTEGER NOT NULL DEFAULT 1",
            "UPDATE role_rules SET dm_enabled=1 WHERE TRIM(dm_text) != ''",
            # Seitenverhaeltnis der Options-Bilder: leer = so lassen, wie das Bild ist
            # (wie bisher), sonst "16:9", "4:3" oder "1:1". Das Bild wird dabei nicht
            # beschnitten, sondern eingepasst - was ueberbleibt, faerbt sich wie der
            # Hintergrund der Karte, damit nichts vom Bild verlorengeht.
            "ALTER TABLE polls ADD COLUMN bild_verhaeltnis TEXT NOT NULL DEFAULT ''",
            # Eigene Zaehler fuer den Weg "Passwort vergessen". Wer dort einen 2FA- oder
            # Backup-Code falsch eingibt, darf nicht den Zaehler der Anmeldung fuellen und
            # damit das Konto an der Anmeldemaske sperren - und umgekehrt soll eine Sperre
            # hier nicht davon abhaengen, ob gerade jemand am Login herumprobiert.
            "ALTER TABLE users ADD COLUMN reset_fail_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN reset_locked_until TEXT",
            # Admin NUR fuer diesen einen Server ("das der jenige dann auch admin zu diesen
            # gewaerten server hat aber nicht zu anderen"). Haengt bewusst an der Freigabe
            # und nicht am Konto: wird der Zugriff entzogen, faellt die Zeile weg und damit
            # auch dieses Recht. Standard 0, bestehende Freigaben bleiben also Moderatoren.
            "ALTER TABLE user_guild_permissions ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0",
            # Moderator auf ALLEN Servern, ohne jede einzeln freizugeben - die vierte Stufe
            # neben Master-Admin (role='admin'), Server-Admin (Freigabe mit is_admin) und
            # Server-Moderator (Freigabe ohne). Standard 0, bestehende Moderatoren bleiben
            # also genau auf den Servern, fuer die sie freigegeben sind.
            "ALTER TABLE users ADD COLUMN alle_server INTEGER NOT NULL DEFAULT 0",
            # Warn-Mails bei Anmeldevorgaengen. Standard 1 - wer eine Adresse hinterlegt
            # hat, soll erfahren, wenn an seinem Konto gerueckt wird; abschalten laesst es
            # sich im Profil. Ohne Adresse und ohne SMTP passiert ohnehin nichts.
            "ALTER TABLE users ADD COLUMN warn_mails INTEGER NOT NULL DEFAULT 1",
            # Mehrere VRChat-Bot-Konten. Die Spalte guild_id ist schon Primaerschluessel und
            # lag bisher fest auf VRC_ACCOUNT_KEY ("0") - sie wird jetzt als Kontoschluessel
            # benutzt, umbenannt wird nichts. Die vorhandene Zeile "0" bleibt damit Konto
            # Nummer eins, und ein Server ohne eigene Zuweisung greift weiter genau darauf
            # zu: nach dem Update laeuft eine bestehende Installation unveraendert weiter.
            # label ist nur der Anzeigename in der Liste; leer heisst "nimm den
            # VRChat-Benutzernamen", damit auch die Altzeile ohne Zutun sinnvoll dasteht.
            "ALTER TABLE vrc_accounts ADD COLUMN label TEXT NOT NULL DEFAULT ''",
            # Verlangt dieses VRChat-Konto ueberhaupt eine Zwei-Faktor-Anmeldung? Steht
            # erst nach der ersten echten Anmeldung fest, deshalb Standard 1: lieber
            # "laeuft monatlich ab" melden und sich beim naechsten Login korrigieren, als
            # eine Dauerhaftigkeit zu behaupten, die sich noch nicht zeigen konnte.
            "ALTER TABLE vrc_accounts ADD COLUMN needs_2fa INTEGER NOT NULL DEFAULT 1",
            # Fruehester naechster Anmeldeversuch des Minutenlaufs. Ohne diese Bremse
            # versucht er es nach einem Fehlschlag jede Minute erneut - und weil VRChat pro
            # NETZ zaehlt ("too many failed login attempts from network", HTTP 429), haelt
            # der Bot die Sperre damit selbst aufrecht, die er gerade abwarten muesste.
            # Leer heisst "jederzeit", bestehende Installationen aendern sich dadurch nicht.
            "ALTER TABLE vrc_accounts ADD COLUMN retry_after TEXT NOT NULL DEFAULT ''",
            # Erwartet dieses Konto den Code, den VRChat bei einer Anmeldung von einer
            # unbekannten Adresse per E-Mail schickt? Standard 1, weil VRChat das bei jedem
            # neuen Server tut. Abschalten laesst sich damit nicht VRChats Verhalten - nur
            # die Erwartung des Bots und die Meldung, die sonst stehen bleibt.
            "ALTER TABLE vrc_accounts ADD COLUMN needs_email INTEGER NOT NULL DEFAULT 1",
            # Gespraechsverlauf beim Schliessen als Datei in den Log-Kanal. Standard 0:
            # ein Ticket kann Bewerbungen oder Beschwerden enthalten, und was bisher nicht
            # mitgeschrieben wurde, soll nicht durch ein Update anfangen mitgeschrieben zu
            # werden. Wer es will, schaltet es je Panel ein.
            "ALTER TABLE ticket_panels ADD COLUMN transcript INTEGER NOT NULL DEFAULT 0",
            # Eigener Kanal fuer die Mitschriften. Leer heisst: der normale Log-Kanal, so
            # wie es bisher war. Getrennt, weil beides verschieden gelesen wird - im Log
            # ueberfliegt man, was passiert ist, eine Mitschrift liest man nach, und
            # zwischen laufenden Meldungen findet man sie spaeter nicht wieder.
            "ALTER TABLE ticket_panels ADD COLUMN transcript_channel_id TEXT NOT NULL DEFAULT ''",
            # Rueckbau: nimmt die Regel ihre Rolle wieder weg, wenn die Voraussetzung
            # wegfaellt? Gemeldet als "leute die server 1 verlassen hatten ... werden
            # trotzdem auf server 2 verified" - eine Regel war bis hierher eine
            # Einbahnstrasse: trifft zu -> Rolle, trifft nicht mehr zu -> gar nichts.
            #
            # Standard 0, also aus. Nicht aus Vorsicht vor dem Code, sondern weil sich
            # sonst das Verhalten bestehender Installationen durch ein Update aendert:
            # wer die Rollen bisher von Hand verwaltet hat, saehe sie nach dem Neustart
            # reihenweise verschwinden. Wer den Rueckbau will, schaltet ihn je Regel ein.
            "ALTER TABLE role_rules ADD COLUMN revoke_on_loss INTEGER NOT NULL DEFAULT 0",
            # Ein Sitzungs-Handle gehoert zu genau einem Browser an genau einem Anschluss.
            # Kommt dasselbe Handle von woanders, ist es unterwegs weitergegeben worden -
            # siehe _sitzung_geraet_ok in main.py. Leer heisst "noch nicht bekannt" und wird
            # beim naechsten Seitenaufruf nachgetragen, damit ein Update niemanden auswirft.
            "ALTER TABLE user_sessions ADD COLUMN geraet TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE user_sessions ADD COLUMN ort TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE user_sessions ADD COLUMN ort_vor TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE user_sessions ADD COLUMN ort_zeit TEXT NOT NULL DEFAULT ''",
            # Die Nachricht im Freigabe-Kanal, damit sie nach der Entscheidung umgeschrieben
            # werden kann statt stehen zu bleiben. Leer heisst: nie eine gepostet.
            "ALTER TABLE vrc_links ADD COLUMN review_message_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE vrc_links ADD COLUMN review_channel_id TEXT NOT NULL DEFAULT ''",
            # Welche Kategorie jemand gewaehlt hat. Bisher merkte sich ein Ticket nur sein
            # Panel - damit sperrte ein offenes Verification-Ticket auch Report, Bewerbung
            # und alles andere im selben Panel, obwohl das verschiedene Anliegen sind.
            # 0 heisst "ohne Kategorie": alte Tickets und Panels mit einem einfachen Knopf.
            "ALTER TABLE tickets ADD COLUMN option_id INTEGER NOT NULL DEFAULT 0",
            # Fuer alle, die es weiterhin streng wollen: ein offenes Ticket je Person und
            # Panel, egal welche Kategorie. Standard aus - die Trennung nach Kategorie ist
            # das, was die Leute erwarten.
            "ALTER TABLE ticket_panels ADD COLUMN ein_ticket_gesamt INTEGER NOT NULL DEFAULT 0",
            # ── Plugins ──────────────────────────────────────────────────────────────────
            # Gewuenscht am 18.11.2026: Pakete aus Einstellungen, die man bauen, exportieren,
            # weitergeben und auf einem Server hinzufuegen kann. Kein Code - siehe plugins.py
            # fuer das Warum.
            #
            # Das ganze Paket steht als JSON in "inhalt" und nicht in Einzeltabellen: es wird
            # immer als Ganzes gelesen, geprueft und exportiert, und eine Tabelle je
            # Inhaltsart muesste bei jeder neuen Art mitwachsen. Die Kennung ist eindeutig -
            # dieselbe Datei nochmal hochzuladen ist ein Aktualisieren, kein Zweitplugin.
            """CREATE TABLE IF NOT EXISTS plugins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kennung TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                version TEXT NOT NULL DEFAULT '',
                autor TEXT NOT NULL DEFAULT '',
                beschreibung TEXT NOT NULL DEFAULT '',
                inhalt TEXT NOT NULL,
                angelegt TEXT NOT NULL DEFAULT '',
                geaendert TEXT NOT NULL DEFAULT ''
            )""",
            # Ein Plugin auf einem Server: welche Werte dort fuer die Platzhalter gelten und
            # mit welcher Fassung es zuletzt angewendet wurde. "version" steht hier nochmal,
            # damit die Seite zeigen kann, dass ein Server noch auf der alten Fassung steht.
            """CREATE TABLE IF NOT EXISTS plugin_guilds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plugin_id INTEGER NOT NULL,
                guild_id TEXT NOT NULL,
                einstellungen TEXT NOT NULL DEFAULT '{}',
                version TEXT NOT NULL DEFAULT '',
                angelegt TEXT NOT NULL DEFAULT '',
                geaendert TEXT NOT NULL DEFAULT '',
                UNIQUE(plugin_id, guild_id)
            )""",
            # Die Buchfuehrung: welche Zeile in welcher Tabelle stammt aus welchem Plugin.
            # Ohne sie muesste das Entfernen raten - nach Namen oder Inhalt suchen - und
            # wuerde frueher oder spaeter etwas loeschen, das jemand von Hand angelegt hat.
            """CREATE TABLE IF NOT EXISTS plugin_eintraege (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plugin_guild_id INTEGER NOT NULL,
                tabelle TEXT NOT NULL,
                zeile_id INTEGER NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_plugin_eintraege ON plugin_eintraege(plugin_guild_id)",
            # Ein Plugin darf sagen, wo seine neueste Fassung liegt - dann laesst es sich
            # ueber das Dashboard aktualisieren, statt dass der Autor allen eine neue Datei
            # schicken muss. "geprueft" und "neue_version" halten das Ergebnis der letzten
            # Nachfrage fest, damit die Seite es zeigen kann, ohne bei jedem Aufruf eine
            # fremde Adresse abzufragen.
            "ALTER TABLE plugins ADD COLUMN quelle TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE plugins ADD COLUMN homepage TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE plugins ADD COLUMN geprueft TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE plugins ADD COLUMN neue_version TEXT NOT NULL DEFAULT ''",
            # ── Backups: laufende Nummer und Schutz gegen doppeltes Einspielen ───────────
            # Gemeldet am 18.11.2026: "ausversehen 3 mal das selbe backup eingespielt".
            # Das Einspielen legt Zeilen an - dreimal dieselbe Datei heisst dreimal
            # dieselben Reaction Roles, Befehle und Panels, und man sieht es erst hinterher.
            #
            # Jede exportierte Datei bekommt deshalb eine Kennung und eine laufende Nummer
            # (die auch im Dateinamen steht, damit zwei Dateien im Download-Ordner
            # unterscheidbar sind). Wer sie einspielt, wird hier vermerkt.
            """CREATE TABLE IF NOT EXISTS backup_nummern (
                bereich TEXT PRIMARY KEY,
                nummer INTEGER NOT NULL DEFAULT 0
            )""",
            # Der Schluessel ist Kennung UND Server, nicht die Kennung allein: dieselbe
            # Datei auf einem ANDEREN Server einzuspielen ist der eigentliche Zweck des
            # Server-Backups ("einen Server an jemand anderen uebergeben"). Verhindert wird
            # nur, was wirklich doppelt ist - dieselbe Datei nochmal auf denselben Server.
            # Ein volles Backup hat keinen Server und traegt hier einen leeren Eintrag.
            """CREATE TABLE IF NOT EXISTS backup_einspielungen (
                kennung TEXT NOT NULL,
                guild_id TEXT NOT NULL DEFAULT '',
                art TEXT NOT NULL DEFAULT '',
                nummer TEXT NOT NULL DEFAULT '',
                datei TEXT NOT NULL DEFAULT '',
                eingespielt TEXT NOT NULL DEFAULT '',
                von TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (kennung, guild_id)
            )""",
            # Eigene Reihenfolge fuer die Embed-Nachrichten. Gewuenscht am 18.11.2026
            # zusammen mit dem Markieren: eine Liste, die sich nur nach Anlagedatum
            # sortiert, laesst sich nicht aufraeumen.
            # 0 fuer alles Bestehende - danach sortiert es wie bisher (nach id absteigend),
            # bis jemand das erste Mal verschiebt. Dann bekommt die ganze Liste des Servers
            # feste Plaetze 1..n.
            "ALTER TABLE embed_posts ADD COLUMN sortierung INTEGER NOT NULL DEFAULT 0",
            # Was ein Plugin auf DIESEM Server lesen darf, und womit. Beides leer heisst:
            # nichts geht nach draussen - der Standard, auch wenn das Plugin Daten
            # anfragt. Siehe DATENQUELLEN in plugins.py.
            "ALTER TABLE plugin_guilds ADD COLUMN daten_an TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE plugin_guilds ADD COLUMN daten_key TEXT NOT NULL DEFAULT ''",
            # Dieselbe eigene Reihenfolge wie bei den Embed-Nachrichten, jetzt auch fuer
            # die Ticket-Panels - gewuenscht zusammen mit dem Markieren.
            "ALTER TABLE ticket_panels ADD COLUMN sortierung INTEGER NOT NULL DEFAULT 0",
            # Zentrale Werte eines Plugins, gesetzt unter Einstellungen → Plugins. Gewuenscht
            # am 19.11.2026: ein Plugin wird je Server nur noch an- oder abgehakt (in den
            # "Angezeigten Funktionen"), die Werte setzt man einmal zentral statt pro Server.
            # Gilt nur fuer Plugins ohne serverspezifische Felder (Rolle/Kanal) - die
            # brauchen weiter eine Auswahl je Server und laufen nicht ueber diese Spalte.
            "ALTER TABLE plugins ADD COLUMN werte TEXT NOT NULL DEFAULT '{}'",
            # Wann der Verknuepfungslink zum ersten Mal geoeffnet wurde. Leer heisst: noch
            # nie. Gewuenscht am 18.11.2026 nach einer Meldung von aussen - "der link zum
            # registrieren solte nur einmal benutzt werden dann wieder schliessen".
            #
            # Bis dahin blieb die Adresse die volle Stunde offen, auch wenn die Person
            # laengst fertig war: wer sie in dem Fenster in die Finger bekam, sah die
            # Abschluss-Seite mit Discord-Name, VRChat-Name, Spitzname und Pruefmerkmalen.
            #
            # Bestehende Links gelten weiter wie bisher: sie stehen auf '' und werden beim
            # naechsten Oeffnen einmal verbraucht, statt sofort tot zu sein.
            "ALTER TABLE vrc_link_tokens ADD COLUMN used_at TEXT NOT NULL DEFAULT ''",
        ]:
            try:
                await db.execute(col)
            except Exception:
                pass
        # Migrate legacy owner_id → bot_token_users (idempotent)
        try:
            await db.execute("""
                INSERT OR IGNORE INTO bot_token_users (token_id, user_id)
                SELECT id, owner_id FROM bot_tokens WHERE owner_id IS NOT NULL
            """)
        except Exception:
            pass
        # User-requested ("das mann es einstelen kann das mann in den tiket eine eigene
        # nachricht verfassen kann") - the panel's own posted message and the message shown
        # inside a newly created ticket used to share the single `description` column
        # (cogs/tickets.py's _create_ticket() reused it verbatim). Splitting them into two
        # independent columns must not silently blank the in-ticket text for panels that were
        # already configured - the ALTER + backfill sit in the SAME try block so the backfill
        # only ever runs once, exactly when the column is first added: on every later restart
        # the ALTER TABLE fails first (column already exists), so this whole block is skipped
        # and a since-cleared ticket_message is never overwritten again.
        try:
            await db.execute("ALTER TABLE ticket_panels ADD COLUMN ticket_message TEXT NOT NULL DEFAULT ''")
            await db.execute("UPDATE ticket_panels SET ticket_message=description")
        except Exception:
            pass
        # Die Namen der Server, in denen der Bot ist, dauerhaft ablegen. Discord liefert sie
        # nur zur Laufzeit (discord.py haelt sie im Speicher, das Dashboard zeigt sie von dort) -
        # auf der Platte stand bisher nur die guild_id. Damit der Hoster nachlesen kann, WAS auf
        # einer Instanz laeuft, ohne das laufende Dashboard oder einen Token zu brauchen, merkt
        # der Bot hier Name und Mitgliederzahl mit. Nur oeffentliche Angaben (jeder im Server
        # sieht sie ohnehin), nichts Personenbezogenes. Gefuettert aus on_ready/on_guild_join.
        try:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS guild_names (
                    guild_id      TEXT PRIMARY KEY,
                    name          TEXT NOT NULL DEFAULT '',
                    member_count  INTEGER NOT NULL DEFAULT 0,
                    token_id      INTEGER NOT NULL DEFAULT 0,
                    updated_at    TEXT NOT NULL DEFAULT ''
                )
            """)
        except Exception:
            pass
        await db.commit()


async def set_guild_name(guild_id, name: str, member_count: int = 0, token_id: int = 0):
    """Merkt sich den (oeffentlichen) Namen eines Servers, in dem der Bot ist, in guild_names -
    damit der Hoster nachlesen kann, was auf einer Instanz laeuft, ohne Dashboard oder Token.
    Fehler werden geschluckt: dieser Komfort darf den Bot nie aufhalten."""
    try:
        import datetime as _dt
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """INSERT OR REPLACE INTO guild_names
                       (guild_id, name, member_count, token_id, updated_at)
                   VALUES (?,?,?,?,?)""",
                (str(guild_id), name or "", int(member_count or 0), int(token_id or 0),
                 _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
            await db.commit()
    except Exception:
        pass


async def guild_names_list():
    """Alle gemerkten Server (Name, Mitgliederzahl, zuletzt gesehen), neueste zuerst."""
    return await db_rows(
        "SELECT guild_id, name, member_count, token_id, updated_at "
        "FROM guild_names ORDER BY updated_at DESC, name ASC"
    )


# Upper bound on how many words may trigger one configurable prefix command. Far above any
# realistic number of languages a single server runs, and keeps a pasted essay from turning
# every message into a list scan.
MAX_COMMAND_TRIGGERS = 10

# What "!geburtstag" accepts as its "clear my birthday" argument when the server has not
# configured its own words.
DEFAULT_BIRTHDAY_TRIGGERS = ["geburtstag"]
DEFAULT_BIRTHDAY_DELETE_WORDS = ["löschen", "entfernen", "delete", "remove"]

# What the bot answers to the birthday command when the server has not written its own texts.
# Configurable for the same reason the command words are (guild_configs keys
# birthday_reply_saved / _deleted / _error): a server that runs the command as "!birthday"
# should not get a German confirmation back. Placeholders are substituted in the cog:
#   {date}    the stored date as TT.MM  (saved reply only)
#   {user}    the member, as a mention
#   {command} the word the member actually typed, with its "!"
#   {delete}  the server's first configured word for clearing a birthday
DEFAULT_BIRTHDAY_REPLY_SAVED = "✅ Geburtstag gespeichert: **{date}**"
DEFAULT_BIRTHDAY_REPLY_DELETED = "✅ Geburtstag gelöscht."
# Default wording of the temp-voice control panel, used when a server leaves the fields empty.
# Placeholders substituted in the cog: {user} (the owner, as a mention), {channel} (the channel
# mention) and {server}.
DEFAULT_TEMPVOICE_PANEL_TITLE = "🔊 Dein temporärer Sprachkanal"
DEFAULT_TEMPVOICE_PANEL_TEXT = (
    "{user}, dieser Kanal gehört dir, solange du drin bist.\n\n"
    "Über die Knöpfe unten kannst du ihn umbenennen, ein Teilnehmer-Limit setzen, "
    "ihn sperren oder verstecken und einzelne Leute zulassen oder rauswerfen.\n\n"
    "Sobald der Kanal leer ist, verschwindet er von selbst."
)

# The panel's six buttons, in the order they appear, with their default captions. The keys are
# the stable part - they are what parse_panel_labels() and the dashboard form agree on, and
# what the cog matches against each button's custom_id ("tv:<key>").
# Placeholders substituted into the nickname format: {vrchatName} and {discordName}.
DEFAULT_VRC_NICKNAME_FORMAT = "{vrchatName}"

# Discord's hard limit for a member nickname.
MAX_NICKNAME = 32


def vrc_nickname(fmt: str, vrchat_name: str, discord_name: str) -> str:
    """Render a member's nickname from the server's format.

    Clamped to Discord's 32 characters at the END, after substitution: a format well within the
    limit still overshoots once a long VRChat name goes in, and member.edit() then rejects the
    whole change - so the nickname silently stayed wrong for exactly the members whose name
    made it worth setting.
    """
    # Whitespace-only counts as unset, like an empty field: "   " is truthy in Python, so a
    # plain `fmt or DEFAULT` took it as the format, rendered it down to nothing and set no
    # nickname at all - while the dashboard's live example, which trims first, promised the
    # default. Either behaviour alone is defensible; the two disagreeing is not.
    text = fmt if (fmt or "").strip() else DEFAULT_VRC_NICKNAME_FORMAT
    text = text.replace("{vrchatName}", vrchat_name or "").replace("{discordName}", discord_name or "")
    text = " ".join(text.split()).strip()
    # Nach dem Kappen noch einmal: schneidet die Grenze mitten in einem Leerzeichen, bliebe
    # eines am Ende stehen. Discord speichert den Spitznamen dann ohne - und apply_link()
    # vergleicht danach "Name " mit "Name", findet ewig einen Unterschied und schickt jede
    # Minute dieselbe Aenderung los, die nichts aendert.
    return text[:MAX_NICKNAME].strip()


DEFAULT_TEMPVOICE_LABELS = {
    "rename": "Umbenennen",
    "limit": "Limit",
    "lock": "Sperren",
    "hide": "Verstecken",
    "permit": "Zulassen",
    "kick": "Rauswerfen",
}

# Discord's hard limit for a button caption.
MAX_BUTTON_LABEL = 80


def parse_panel_labels(raw: str) -> dict:
    """The six button captions, always complete.

    Every key missing from the stored object - or holding something that is not a string -
    falls back to its German default, so a partially filled form, an older row without the
    column, and a corrupted backup all still produce a usable panel instead of a button with
    no caption at all.

    An empty string is honoured rather than replaced: every button also carries an emoji, so ""
    is a valid icon-only caption. The dashboard form cannot produce one (it strips whitespace
    and treats the result as "unset"), so this only ever comes from a hand-edited row or a
    restored backup - worth keeping working, not worth advertising.
    """
    labels = dict(DEFAULT_TEMPVOICE_LABELS)
    try:
        stored = json.loads(raw or "{}")
    except ValueError:
        return labels
    if not isinstance(stored, dict):
        return labels
    for key in DEFAULT_TEMPVOICE_LABELS:
        value = stored.get(key)
        if isinstance(value, str):
            labels[key] = value[:MAX_BUTTON_LABEL]
    return labels


DEFAULT_BIRTHDAY_REPLY_ERROR = (
    "❌ Format: `{command} TT.MM` (z.B. `{command} 15.06`) · Löschen: `{command} {delete}`"
)


def parse_command_triggers(raw: str, default: list) -> list:
    """Turn a comma/whitespace separated list of prefix-command words into a clean list.

    User-requested for the birthday command ("ich will den befehl selber machen koennen ...
    was ist wenn man andere sprachen hat also das mann mehrsprachrige befehle geben kann") -
    a server that isn't German has no use for "!geburtstag", and a mixed-language server wants
    several words to work side by side.

    Deliberately permissive about the characters themselves: the whole point is other
    languages, so "cumpleanos", "anniversaire" and "生日" all have to survive. Only the things
    that would actually break command matching are normalised away - a leading "!", surrounding
    whitespace, and case. Returns `default` when nothing usable is left, so an empty setting can
    never leave a server with no way to reach the command at all.

    Lives here next to the other shared storage-format helpers: main.py validates what the
    dashboard saves, the cog matches incoming messages against it, and the two must agree.
    """
    words = []
    for chunk in re.split(r"[,\s]+", raw or ""):
        word = chunk.strip().lstrip("!").strip().lower()
        # A word containing whitespace could never match a first token anyway, and an empty one
        # would match every message that is just "!".
        if not word or any(c.isspace() for c in word):
            continue
        if word not in words:
            words.append(word)
        if len(words) >= MAX_COMMAND_TRIGGERS:
            break
    return words or list(default)


def normalize_reaction_emoji(raw: str) -> str:
    """The canonical storage form of a reaction_roles.emoji value.

    cogs/reaction_roles.py matches an incoming reaction by comparing str(payload.emoji) against
    this column, and for a custom server emoji Discord always renders that as "<:name:id>"
    (or "<a:name:id>" when animated). discord.py's add_reaction() is far more forgiving: it
    accepts "name:id" and ":name:id" just as happily and places the reaction. Stored unchanged,
    those looser spellings produce the worst kind of failure - the reaction sits on the message
    looking exactly as clickable as a working one, and clicking it does nothing at all, with no
    error anywhere, because the stored string can never equal what the gateway sends back.

    Lives here, next to role_rule_actions(), for the same reason: main.py and the cog both
    depend on agreeing about what is in that column, and a cog importing main.py is circular.

    Anything that is not recognisably a custom-emoji spelling (a plain unicode emoji, above all)
    is returned unchanged apart from surrounding whitespace.
    """
    text = (raw or "").strip()
    # The leading colon is optional so the bare "name:id" spelling - the one the Discord API
    # docs themselves use, and therefore the one people type - is recognised too.
    m = re.fullmatch(r"<?(a?):?([A-Za-z0-9_]{2,32}):(\d{15,25})>?", text)
    if not m:
        return text
    animated, name, emoji_id = m.groups()
    return f"<{animated}:{name}:{emoji_id}>"


# Der Schluessel des ersten VRChat-Bot-Kontos. Frueher war es das EINZIGE; seit es mehrere
# geben kann, ist es nur noch der Standard - ein Server ohne eigene Zuweisung greift darauf
# zu. "0" kann mit keiner echten Discord-Server-Kennung kollidieren, die sind alle weit
# groesser. Der Wert darf sich nie aendern: bestehende Installationen haben genau diese
# Zeile, und ein anderer Standard liesse sie ins Leere greifen.
VRC_ACCOUNT_KEY = "0"


async def vrc_accounts_list() -> list:
    """Alle hinterlegten VRChat-Bot-Konten, das erste zuerst.

    Das erste ist VRC_ACCOUNT_KEY, danach nach Anzeigename - damit die Liste sich nicht
    umsortiert, sobald jemand ein Konto umbenennt, und das Standardkonto oben bleibt.
    """
    rows = await db_rows(
        "SELECT * FROM vrc_accounts ORDER BY CASE WHEN guild_id=? THEN 0 ELSE 1 END, "
        "COALESCE(NULLIF(label,''), username), guild_id", (VRC_ACCOUNT_KEY,))
    return rows or []


async def vrc_standard_konto() -> str:
    """Welches Konto die Standardrolle hat - die eine Stelle, die das entscheidet.

    Normalerweise VRC_ACCOUNT_KEY. Wird genau diese Zeile geloescht, waehrend andere
    bestehen bleiben, uebernimmt der in der Konfiguration vermerkte Nachfolger; fehlt der,
    das erste der Liste. Den Nachfolger zu errechnen statt ihn festzuhalten waere unstabil:
    die Liste ist nach Anzeigename sortiert, also waere nach jedem Umbenennen ein anderes
    Konto Standard - und alle Server ohne eigene Wahl sprangen mit.
    """
    if await db_one("SELECT guild_id FROM vrc_accounts WHERE guild_id=?", (VRC_ACCOUNT_KEY,)):
        return VRC_ACCOUNT_KEY
    gesetzt = (await get_config("vrc_standard_konto") or "").strip()
    if gesetzt and await db_one("SELECT guild_id FROM vrc_accounts WHERE guild_id=?",
                                (gesetzt,)):
        return gesetzt
    liste = await vrc_accounts_list()
    return liste[0]["guild_id"] if liste else VRC_ACCOUNT_KEY


async def vrc_account_for_guild(guild_id) -> str:
    """Welches Bot-Konto dieser Discord-Server benutzt.

    Leere oder unbekannte Zuweisung faellt auf VRC_ACCOUNT_KEY zurueck. Das ist der Grund,
    weshalb bestehende Installationen von alldem nichts merken: niemand hat eine Zuweisung,
    also greifen alle weiter auf dieselbe Zeile wie vorher. Der Rueckfall gilt auch fuer ein
    geloeschtes Konto - sonst stuende ein Server ploetzlich ohne VRChat da, ohne dass an ihm
    etwas geaendert wurde.
    """
    wahl = ""
    if guild_id is not None:
        wahl = (await get_guild_config(guild_id, "vrc_account") or "").strip()
    if wahl and wahl != VRC_ACCOUNT_KEY:
        da = await db_one("SELECT guild_id FROM vrc_accounts WHERE guild_id=?", (wahl,))
        if da:
            return wahl
    # Ohne (gueltige) Wahl das Standardkonto - aber nur, wenn es das noch gibt. Wird es
    # geloescht, waehrend ein anderes bestehen bleibt, zeigten sonst ALLE Server auf eine
    # Zeile, die es nicht mehr gibt: die Seite listet ein Konto, und benutzen kann es
    # keiner.
    return await vrc_standard_konto()


def vrc_account_name(row) -> str:
    """Der Anzeigename eines Kontos: eigener Name, sonst der VRChat-Name, sonst die Kennung."""
    if not row:
        return ""
    return ((row["label"] if "label" in row.keys() else "") or "").strip() \
        or (row["vrc_display_name"] or "").strip() \
        or (row["username"] or "").strip() \
        or str(row["guild_id"])

# How long a handed-out VRC-Link page stays usable. Long enough to fetch the code, alt-tab
# into VRChat, edit the bio and come back; short enough that a link pasted somewhere public by
# accident is worthless by the time anybody finds it. Getting a fresh one costs one command.
VRC_TOKEN_TTL_MINUTES = 60

# The three states a row in vrc_links can be in, in the order a member passes through them.
#   unverified - a VRChat name is claimed, ownership not proven yet
#   pending    - proven (or proof switched off), waiting for a moderator
#   approved   - role and nickname are applied
# "pending" keeps the exact spelling it had before this flow existed, so links made by the old
# command keep their meaning and the dashboard's approve button still finds them.
VRC_STATE_UNVERIFIED = "unverified"
VRC_STATE_PENDING = "pending"
VRC_STATE_APPROVED = "approved"

# Characters the ownership code is built from: digits and uppercase letters minus the pairs
# that look alike in most fonts (0/O, 1/I/L, 5/S, 8/B). The code gets typed by hand into a
# VRChat bio and read back off a screenshot often enough that this matters - a code nobody can
# transcribe is a support ticket, not a security measure.
_VRC_CODE_ALPHABET = "234679ACDEFGHJKMNPQRTUVWXYZ"


def vrc_verify_code() -> str:
    """A fresh ownership code, e.g. "PHOBOS-K7M2QD".

    The prefix is there so somebody who finds this string in a VRChat bio can tell what it is
    and that it is safe to delete. Six random characters out of 27 is about 29 bits - far
    beyond guessing for something that is valid for an hour and tied to one named account.
    """
    import secrets
    return "PHOBOS-" + "".join(secrets.choice(_VRC_CODE_ALPHABET) for _ in range(6))


# Default wording of the message the bot posts so members can start a link without knowing any
# command. Placeholders substituted in the cog: {server}.
DEFAULT_VRC_PANEL_TITLE = "🔗 VRChat-Konto verknüpfen"
DEFAULT_VRC_PANEL_TEXT = (
    "Verbinde dein VRChat-Konto mit deinem Discord-Konto auf **{server}**.\n\n"
    "Klick auf den Knopf unten — du bekommst einen persönlichen Link, der nur für dich gilt. "
    "Alles Weitere passiert auf der Seite."
)
DEFAULT_VRC_PANEL_BUTTON = "VRChat verknüpfen"

# Standardtext der Instanz-Meldung. Platzhalter werden im Cog ersetzt:
#   {world}    Name der Welt        {count}  Leute drin
#   {group}    Name der Gruppe      {link}   Link zum Beitreten
# Weltname, Anzahl und der Beitritts-Link stecken in der Karte bzw. im Knopf darunter - der
# Text hier ist der freie Teil daneben. Die Platzhalter funktionieren trotzdem alle, falls
# jemand sie doch im Text haben will.
DEFAULT_VRC_INSTANCE_MESSAGE = "Eine Instanz der Gruppe ist offen — schau vorbei!"
DEFAULT_VRC_INSTANCE_BUTTON = "In VRChat öffnen"

# Was aus der Meldung wird, wenn die Instanz BEENDET ist - also aus der Gruppenliste
# verschwunden und niemand mehr drin. "Geschlossen" (keiner kommt mehr rein, die Drinnen
# bleiben) ist ein eigener Zustand mit eigenen Bausteinen weiter unten; die Schluesselnamen
# hier heissen aus Bestandsgruenden weiterhin "closed", gemeint ist beendet.
# Platzhalter wie beim Eroeffnungstext, dazu {duration} - wie lange sie offen war.
DEFAULT_VRC_INSTANCE_CLOSED = "🏁 Diese Instanz ist beendet. War {duration} offen — bis zum nächsten Mal!"

# Die restlichen Bausteine der Meldung, ebenfalls frei schreibbar ("die anderen sachen will
# ich auch selber schreiben können"). Ueberall dieselben Platzhalter wie im Text; leer
# gelassen gilt der Standard hier.
DEFAULT_VRC_INSTANCE_TITLE = "{world}"
DEFAULT_VRC_INSTANCE_CLOSED_TITLE = "{world}"

# Der Zwischenzustand: zu fuer neue Leute, die Drinnen bleiben. Er wird nur erkannt, wenn
# "genauer nachsehen" eingeschaltet ist - siehe vrchat.instance_state(). Eigene Bausteine,
# weil es ein anderer Moment ist als das Ende: die Instanz laeuft ja noch.
DEFAULT_VRC_INSTANCE_LOCKED = ("🔒 Diese Instanz ist geschlossen — es kommt niemand mehr rein, "
                               "die Drinnen bleiben. Offen seit {duration}.")
DEFAULT_VRC_INSTANCE_LOCKED_TITLE = "{world}"
DEFAULT_VRC_INSTANCE_COUNT_LABEL = "Gerade drin"
DEFAULT_VRC_INSTANCE_FOOTER = "{group}"


def human_duration(seconds: float, lang: str = "de") -> str:
    """Eine Dauer, wie ein Mensch sie sagt: "3 Min", "2 Std 15 Min", "1 Tag 4 Std".

    Keine Sekunden ab einer Minute und keine Minuten ab einem Tag - wer liest, wie lange eine
    Instanz offen war, will eine Groessenordnung, keine Stoppuhr.

    lang="en" sagt dasselbe auf Englisch ("3 min", "2 hrs 15 min", "1 day 4 hrs"). Die Sprache
    kommt vom Server (bot_lang), nicht vom Dashboard: die Dauer steht in einer Nachricht an
    die Mitglieder, nicht in der Verwaltungsoberflaeche.
    """
    seconds = max(0, int(seconds))
    en = str(lang).lower().startswith("en")
    sek, mn, std = ("sec", "min", "hrs") if en else ("Sek", "Min", "Std")
    if seconds < 60:
        return f"{seconds} {sek}"
    minuten = seconds // 60
    if minuten < 60:
        return f"{minuten} {mn}"
    stunden, minuten = divmod(minuten, 60)
    if stunden < 24:
        return f"{stunden} {std} {minuten} {mn}" if minuten else f"{stunden} {std}"
    tage, stunden = divmod(stunden, 24)
    tag = (("day" if tage == 1 else "days") if en else ("Tag" if tage == 1 else "Tage"))
    return f"{tage} {tag} {stunden} {std}" if stunden else f"{tage} {tag}"


# ── Was der Bot sagt, wenn ein Server nichts eigenes geschrieben hat ──────────────
#
# Dieselben Texte wie in den DEFAULT_*-Konstanten oben, nur nach Sprache sortiert. Die
# Konstanten bleiben unveraendert und sind weiterhin das Deutsch daraus - jeder bestehende
# Import laeuft also unveraendert weiter.
#
# Die Sprache haengt am SERVER (guild_configs/bot_lang), nicht am Dashboard: diese Texte
# gehen an die Mitglieder. Ein deutscher Server, dessen Verwalter das Dashboard auf Englisch
# fuehrt, soll seinen Leuten weiter auf Deutsch schreiben. Ohne Eintrag gilt "de" - damit
# aendert sich fuer bestehende Installationen nichts.
#
# Die Schluessel heissen wie die Felder in guild_configs, damit an der Stelle, wo ein
# geschriebener Text geholt wird, derselbe Name fuer den Standard steht.
BOT_TEXTE = {
    "de": {
        "vrc_panel_title":            DEFAULT_VRC_PANEL_TITLE,
        "vrc_panel_text":             DEFAULT_VRC_PANEL_TEXT,
        "vrc_panel_button":           DEFAULT_VRC_PANEL_BUTTON,
        "vrc_instance_message":       DEFAULT_VRC_INSTANCE_MESSAGE,
        "vrc_instance_button":        DEFAULT_VRC_INSTANCE_BUTTON,
        "vrc_instance_title":         DEFAULT_VRC_INSTANCE_TITLE,
        "vrc_instance_closed_message": DEFAULT_VRC_INSTANCE_CLOSED,
        "vrc_instance_closed_title":  DEFAULT_VRC_INSTANCE_CLOSED_TITLE,
        "vrc_instance_locked_message": DEFAULT_VRC_INSTANCE_LOCKED,
        "vrc_instance_locked_title":  DEFAULT_VRC_INSTANCE_LOCKED_TITLE,
        "vrc_instance_count_label":   DEFAULT_VRC_INSTANCE_COUNT_LABEL,
        "vrc_instance_footer":        DEFAULT_VRC_INSTANCE_FOOTER,
        # Was der Bot antwortet, wenn jemand den Verknuepfen-Knopf drueckt. Stand bis
        # v1.17.73 hart im Cog, obwohl das Panel daneben schon frei schreibbar war.
        # {minutes} = wie lange der Link gilt, {name} = der verknuepfte VRChat-Name.
        "vrc_review_titel":           "🔗 Neue VRChat-Verknüpfung wartet",
        "vrc_review_discord":         "Discord",
        "vrc_review_vrchat":          "VRChat",
        "vrc_review_alter":           "18+",
        "vrc_review_trust":           "Trust-Rang",
        "vrc_review_profil":          "Profil",
        "vrc_review_18_ja":           "✅ bestätigt",
        "vrc_review_18_nein":         "❌ nicht bestätigt",
        "vrc_review_btn_ok":          "Annehmen",
        "vrc_review_btn_nein":        "Ablehnen",
        "vrc_review_ergebnis":        "Entschieden",
        "vrc_review_von":             "von {wer}",
        "vrc_review_grund_zeile":     "Grund: {grund}",
        "vrc_review_grund_titel":     "Ablehnen",
        "vrc_review_grund_label":     "Grund (freiwillig)",
        "vrc_review_kein_recht":      "Darüber entscheidet jemand anderes.",
        "vrc_review_schon_weg":       "Diese Anfrage ist schon entschieden.",
        "vrc_dm_ja":                  "✅ Deine VRChat-Verknüpfung auf **{server}** wurde angenommen — **{name}**.",
        "vrc_dm_nein":                "❌ Deine VRChat-Verknüpfung auf **{server}** wurde abgelehnt.\n{grund}",
        "vrc_dm_kein_grund":          "Es wurde kein Grund angegeben.",
        "vrc_log_ja":                 "{name} freigegeben von {wer}",
        "vrc_log_nein":               "{name} abgelehnt von {wer}",
        "vrc_dm_link_text":           "\U0001f517 Hier entlang \u2014 auf der Seite verkn\u00fcpfst du dein VRChat-Konto.\nDer Link gilt nur f\u00fcr dich und l\u00e4uft in {minutes} Minuten ab.",
        "vrc_dm_linked_text":         "\U0001f517 Du bist bereits mit **{name}** verkn\u00fcpft.\nAuf deiner Seite kannst du die Verkn\u00fcpfung ansehen, auffrischen oder l\u00f6sen.",
        "vrc_dm_button":              "Meine Seite \u00f6ffnen",
        "birthday_reply_saved":       DEFAULT_BIRTHDAY_REPLY_SAVED,
        "birthday_reply_deleted":     DEFAULT_BIRTHDAY_REPLY_DELETED,
        "birthday_reply_error":       DEFAULT_BIRTHDAY_REPLY_ERROR,
        "tempvoice_panel_title":      DEFAULT_TEMPVOICE_PANEL_TITLE,
        "tempvoice_panel_text":       DEFAULT_TEMPVOICE_PANEL_TEXT,
        # Die Vorbelegung der beiden Felder im Willkommensreiter. Stand hart deutsch in der
        # Vorlage - ein englisch eingestellter Server bekam also deutschen Text ins Feld
        # geschrieben und speicherte ihn beim ersten Sichern gleich mit ab.
        "welcome_message":            "Willkommen {user} auf {server}! Du bist Mitglied #{count}.",
        "leave_message":              "{username} hat den Server verlassen.",
    },
    "en": {
        "vrc_panel_title":            "\U0001f517 Link your VRChat account",
        "vrc_panel_text": (
            "Connect your VRChat account to your Discord account on **{server}**.\n\n"
            "Hit the button below \u2014 you get a personal link that only works for you. "
            "Everything else happens on that page."
        ),
        "vrc_panel_button":           "Link VRChat",
        "vrc_instance_message":       "A group instance is open \u2014 come and join!",
        "vrc_instance_button":        "Open in VRChat",
        "vrc_instance_title":         "{world}",
        "vrc_instance_closed_message": "\U0001f3c1 This instance has ended. It was open for {duration} \u2014 see you next time!",
        "vrc_instance_closed_title":  "{world}",
        "vrc_instance_locked_message": ("\U0001f512 This instance is closed \u2014 nobody new gets in, "
                                        "everyone inside stays. Open for {duration}."),
        "vrc_instance_locked_title":  "{world}",
        "vrc_instance_count_label":   "Currently inside",
        "vrc_instance_footer":        "{group}",
        "vrc_review_titel":           "🔗 New VRChat link waiting",
        "vrc_review_discord":         "Discord",
        "vrc_review_vrchat":          "VRChat",
        "vrc_review_alter":           "18+",
        "vrc_review_trust":           "Trust rank",
        "vrc_review_profil":          "Profile",
        "vrc_review_18_ja":           "✅ verified",
        "vrc_review_18_nein":         "❌ not verified",
        "vrc_review_btn_ok":          "Accept",
        "vrc_review_btn_nein":        "Deny",
        "vrc_review_ergebnis":        "Decided",
        "vrc_review_von":             "by {wer}",
        "vrc_review_grund_zeile":     "Reason: {grund}",
        "vrc_review_grund_titel":     "Deny",
        "vrc_review_grund_label":     "Reason (optional)",
        "vrc_review_kein_recht":      "Somebody else decides this one.",
        "vrc_review_schon_weg":       "This request has already been decided.",
        "vrc_dm_ja":                  "✅ Your VRChat link on **{server}** was accepted — **{name}**.",
        "vrc_dm_nein":                "❌ Your VRChat link on **{server}** was denied.\n{grund}",
        "vrc_dm_kein_grund":          "No reason was given.",
        "vrc_log_ja":                 "{name} approved by {wer}",
        "vrc_log_nein":               "{name} denied by {wer}",
        "vrc_dm_link_text":           "\U0001f517 This way \u2014 the page links your VRChat account.\nThe link is yours alone and expires in {minutes} minutes.",
        "vrc_dm_linked_text":         "\U0001f517 You are already linked with **{name}**.\nOn your page you can view, refresh or undo the link.",
        "vrc_dm_button":              "Open my page",
        "birthday_reply_saved":       "\u2705 Birthday saved: **{date}**",
        "birthday_reply_deleted":     "\u2705 Birthday cleared.",
        "birthday_reply_error": (
            "\u274c Format: `{command} DD.MM` (e.g. `{command} 15.06`) \u00b7 to clear: `{command} {delete}`"
        ),
        "tempvoice_panel_title":      "\U0001f50a Your temporary voice channel",
        "tempvoice_panel_text": (
            "{user}, this channel is yours for as long as you are in it.\n\n"
            "The buttons below let you rename it, set a member limit, lock or hide it, "
            "and let individual people in or throw them out.\n\n"
            "Once the channel is empty it disappears by itself."
        ),
        "welcome_message":            "Welcome {user} to {server}! You are member #{count}.",
        "leave_message":              "{username} has left the server.",
    },
}

# Die Knopfbeschriftungen des Temp-Voice-Panels - eigenes Woerterbuch, weil sie als Objekt
# zusammengehoeren (parse_panel_labels fuellt Fehlendes auf).
BOT_LABELS = {
    "de": DEFAULT_TEMPVOICE_LABELS,
    "en": {"rename": "Rename", "limit": "Limit", "lock": "Lock",
           "hide": "Hide", "permit": "Allow", "kick": "Kick out"},
}

# Die Befehlswoerter, auf die der Geburtstags-Befehl hoert. Auf einem englischen Server ist
# "geburtstag" kein Wort, das jemand tippt.
BOT_WORTE = {
    "de": {"birthday_commands": DEFAULT_BIRTHDAY_TRIGGERS,
           "birthday_delete_words": DEFAULT_BIRTHDAY_DELETE_WORDS},
    "en": {"birthday_commands": ["birthday"],
           "birthday_delete_words": ["delete", "remove", "clear"]},
}


def bot_sprachen() -> list:
    """Die Sprachen, die der Bot sprechen kann - dieselben wie das Dashboard."""
    return ["de", "en"]


def bot_text(schluessel: str, lang: str = "de") -> str:
    """Der Standardtext zu einem Feld in der Sprache dieses Servers.

    Faellt auf Deutsch zurueck, wenn die Sprache unbekannt ist oder ein Text dort (noch)
    fehlt - lieber ein deutscher Satz als ein leeres Feld.
    """
    sprache = BOT_TEXTE.get((lang or "de").lower(), BOT_TEXTE["de"])
    return sprache.get(schluessel) or BOT_TEXTE["de"].get(schluessel, "")


def bot_labels(lang: str = "de") -> dict:
    """Die sechs Knopfbeschriftungen des Temp-Voice-Panels."""
    return dict(BOT_LABELS.get((lang or "de").lower(), BOT_LABELS["de"]))


def bot_worte(schluessel: str, lang: str = "de") -> list:
    """Die Standard-Befehlswoerter zu einem Feld."""
    sprache = BOT_WORTE.get((lang or "de").lower(), BOT_WORTE["de"])
    return list(sprache.get(schluessel) or BOT_WORTE["de"].get(schluessel, []))


async def bot_lang(guild_id) -> str:
    """Die Sprache, in der der Bot auf DIESEM Server schreibt.

    Getrennt von der Sprache des Dashboards: die eine richtet sich an die Verwaltung, die
    andere an die Mitglieder. Ohne Eintrag Deutsch, damit ein Update nichts umstellt, was
    niemand umgestellt hat.
    """
    wert = (await get_guild_config(guild_id, "bot_lang") or "").strip().lower()
    return wert if wert in BOT_TEXTE else "de"


def role_rule_actions(rule) -> list:
    """A CrossVerification rule's action blocks, normalized to
    [{"action": "add"|"remove", "guild_id": str, "role_ids": [str], "meta": {id: {...}}}].

    Lives here rather than in main.py or cogs/role_rules.py because BOTH need to read the
    column and must agree byte for byte on what it means - and a cog importing main.py would
    be circular (see the cogs/role_rules.py module docstring). Takes an aiosqlite.Row or a
    plain dict.

    Every failure mode degrades to the single pre-multi-action columns instead of raising: a
    row from a database that predates the `actions` migration, a rule saved before the feature
    existed (empty column), and a hand-edited or corrupted backup all land on the same
    fallback, which is exactly the behaviour those rules had before.
    """
    def col(name, default=""):
        try:
            value = rule[name]
        except (IndexError, KeyError):
            return default
        return default if value is None else value

    blocks = []
    try:
        parsed = json.loads(col("actions") or "[]")
    except ValueError:
        parsed = []
    if isinstance(parsed, list):
        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            # isinstance(list) rather than a bare `or []`: a JSON value of "21" (a bare string
            # instead of a list, easy to produce by hand-editing a backup) would otherwise be
            # ITERATED - yielding the role ids "2" and "1" and silently granting two roles
            # nobody configured - and an int would raise TypeError straight out of this
            # function, taking down the whole evaluation pass rather than one bad rule.
            raw_ids = entry.get("role_ids")
            if not isinstance(raw_ids, list):
                continue
            # Digits only, because every consumer treats these as Discord snowflakes: the cog
            # does int(x) on them and main.py resolves them against a guild's roles. A
            # non-numeric id would raise inside the cog's per-rule try/except (survivable) but
            # is never anything but corruption, so it is dropped here once instead of being
            # re-discovered at every call site.
            role_ids = [str(r).strip() for r in raw_ids if str(r).strip().isdigit()]
            if not role_ids:
                continue
            # Same reasoning for the target guild id - and this one is NOT survivable at the
            # call site: cogs/role_rules.py resolves it with int(action_guild_id) in its
            # cross-guild loop, which sits OUTSIDE the per-rule try/except, so an empty or
            # non-numeric value there aborts the entire evaluation for that member instead of
            # skipping one broken block.
            guild_id = str(entry.get("guild_id") or "").strip()
            if not guild_id.isdigit():
                continue
            meta = entry.get("meta")
            blocks.append({
                # Anything other than an explicit "remove" is treated as "add", the same
                # defaulting the single-action column has always used.
                "action": "remove" if entry.get("action") == "remove" else "add",
                "guild_id": guild_id,
                "role_ids": role_ids,
                "meta": meta if isinstance(meta, dict) else {},
            })
    if blocks:
        return blocks
    role_ids = [r.strip() for r in str(col("action_role_ids")).split(",") if r.strip().isdigit()]
    guild_id = str(col("action_guild_id")).strip()
    if not role_ids or not guild_id.isdigit():
        return []
    try:
        meta = json.loads(col("action_role_meta") or "{}")
    except ValueError:
        meta = {}
    return [{
        "action": "remove" if col("action") == "remove" else "add",
        "guild_id": guild_id,
        "role_ids": role_ids,
        "meta": meta if isinstance(meta, dict) else {},
    }]


async def log_mod_action(action: str, target, moderator, guild_id: int, reason: str = None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO mod_actions (action,target_id,target_name,moderator_id,moderator_name,guild_id,reason) VALUES (?,?,?,?,?,?,?)",
            (action, target.id, str(target), moderator.id, str(moderator), guild_id, reason),
        )
        await db.commit()
