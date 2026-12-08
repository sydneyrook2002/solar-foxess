"""Creating the tables and starting the storage (local-first sync included)."""

from __future__ import annotations

from contextlib import closing

from storage.engine import _connect, _engine_mode, _placeholder, get_storage_mode, load_project_env
from storage.models import DEFAULT_SETTINGS
from storage.seed import _seed_from_env, _seed_known_site_defaults
from storage import engine


def init_storage() -> None:
    if engine._schema_ready:
        return
    with engine._schema_lock:
        if not engine._schema_ready:
            if get_storage_mode() == "postgres":  # local-first: prepare Neon and pull before anyone is served from the local copy
                import local_first

                if local_first.enabled():
                    mark = local_first.outbox_mark()
                    _initialize_storage()
                    local_first.discard_after(mark)  # set-up and seeding of the local file are not data to send to Neon
                    local_first.start()
                else:
                    _initialize_storage()
            else:
                _initialize_storage()
            engine._schema_ready = True


def check_storage() -> None:
    init_storage()
    with closing(_connect()) as conn:
        conn.execute("SELECT 1").fetchone()


def _initialize_storage() -> None:
    """Create tables if missing and seed from .env/config env when empty."""
    load_project_env()
    mode = _engine_mode()
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                api_key TEXT NOT NULL,
                base_url TEXT NOT NULL,
                dc_capacity_kwp DOUBLE PRECISION,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                array_spec TEXT,
                site_meta TEXT,
                workspace_id TEXT NOT NULL DEFAULT 'owner'
            )
            """
        )
        if mode == "postgres":
            cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS array_spec TEXT")
            cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS site_meta TEXT")
            cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS workspace_id TEXT NOT NULL DEFAULT 'owner'")
            cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS primary_sn TEXT")
        else:
            cur.execute("PRAGMA table_info(accounts)")
            cols = {r["name"] for r in cur.fetchall()}
            if "array_spec" not in cols:
                cur.execute("ALTER TABLE accounts ADD COLUMN array_spec TEXT")
            if "site_meta" not in cols:
                cur.execute("ALTER TABLE accounts ADD COLUMN site_meta TEXT")
            if "workspace_id" not in cols:
                cur.execute("ALTER TABLE accounts ADD COLUMN workspace_id TEXT NOT NULL DEFAULT 'owner'")
            if "primary_sn" not in cols:
                cur.execute("ALTER TABLE accounts ADD COLUMN primary_sn TEXT")
        # Details any linked user may contribute for a plant nobody (or not the owner) has described. The owner's own
        # fields always win; these only fill gaps and are labelled as unverified.
        for col, typ in (("community_site_meta", "TEXT"), ("community_dc", "DOUBLE PRECISION" if mode == "postgres" else "REAL"),
                         ("community_by", "TEXT"), ("community_at", "TEXT"), ("community_reviewed_at", "TEXT")):
            if mode == "postgres":
                cur.execute(f"ALTER TABLE accounts ADD COLUMN IF NOT EXISTS {col} {typ}")
            else:
                cur.execute("PRAGMA table_info(accounts)")
                if col not in {r["name"] for r in cur.fetchall()}:
                    cur.execute(f"ALTER TABLE accounts ADD COLUMN {col} {typ}")
        cur.execute("""CREATE TABLE IF NOT EXISTS plant_details_history (
            id TEXT PRIMARY KEY, account_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
            site_meta TEXT, dc_kwp DOUBLE PRECISION, created_at TEXT NOT NULL
        )""")
        cur.execute("CREATE INDEX IF NOT EXISTS accounts_workspace_idx ON accounts (workspace_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS accounts_primary_sn_idx ON accounts (primary_sn)")
        cur.execute("""CREATE TABLE IF NOT EXISTS plant_share_invites (
            digest TEXT PRIMARY KEY, account_id TEXT NOT NULL, owner_scope TEXT NOT NULL,
            expires_at BIGINT NOT NULL
        )""")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_plant_links (
                workspace_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'viewer',
                alias_name TEXT,
                is_primary INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                PRIMARY KEY (workspace_id, account_id)
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS user_plant_links_acc_idx ON user_plant_links (account_id)")
        # A viewer's own notes about a comparison plant (location, tilt, facing, kWp). They never change the owner's record.
        if mode == "postgres":
            cur.execute("ALTER TABLE user_plant_links ADD COLUMN IF NOT EXISTS site_meta_override TEXT")
            cur.execute("ALTER TABLE user_plant_links ADD COLUMN IF NOT EXISTS dc_override DOUBLE PRECISION")
        else:
            cur.execute("PRAGMA table_info(user_plant_links)")
            lcols = {r["name"] for r in cur.fetchall()}
            if "site_meta_override" not in lcols:
                cur.execute("ALTER TABLE user_plant_links ADD COLUMN site_meta_override TEXT")
            if "dc_override" not in lcols:
                cur.execute("ALTER TABLE user_plant_links ADD COLUMN dc_override REAL")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        cur.execute("""CREATE TABLE IF NOT EXISTS workspace_settings (
            workspace_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
            PRIMARY KEY (workspace_id, key)
        )""")
        cur.execute("""CREATE TABLE IF NOT EXISTS workspace_users (
            id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
            auth_source TEXT NOT NULL DEFAULT 'local'
        )""")
        if mode == "postgres":
            cur.execute("ALTER TABLE workspace_users ADD COLUMN IF NOT EXISTS auth_source TEXT NOT NULL DEFAULT 'local'")
        else:
            cur.execute("PRAGMA table_info(workspace_users)")
            if "auth_source" not in {row["name"] for row in cur.fetchall()}:
                cur.execute("ALTER TABLE workspace_users ADD COLUMN auth_source TEXT NOT NULL DEFAULT 'local'")
        cur.execute("""CREATE TABLE IF NOT EXISTS workspace_email_tokens (
            digest TEXT PRIMARY KEY, purpose TEXT NOT NULL, email TEXT NOT NULL,
            expires_at BIGINT NOT NULL
        )""")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS cleaning_logs (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL DEFAULT 'owner',
                account_id TEXT NOT NULL,
                cleaned_date TEXT NOT NULL,
                note TEXT,
                created_at TEXT NOT NULL
            )
        """)
        # Washes are assumed to happen after sunset (clean panels from the next day); a morning wash counts from that day.
        if mode == "postgres":
            cur.execute("ALTER TABLE cleaning_logs ADD COLUMN IF NOT EXISTS wash_time TEXT")
        else:
            cur.execute("PRAGMA table_info(cleaning_logs)")
            if "wash_time" not in {r["name"] for r in cur.fetchall()}:
                cur.execute("ALTER TABLE cleaning_logs ADD COLUMN wash_time TEXT")
        cur.execute("CREATE INDEX IF NOT EXISTS cleaning_logs_ws_idx ON cleaning_logs (workspace_id, account_id, cleaned_date)")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS weather_cache (
                cache_key TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                fetched_at BIGINT NOT NULL
            )
        """)
        # Finished days of inverter readings, kept as they came from FoxESS so a day is only ever fetched once.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS device_history (
                device_sn TEXT NOT NULL,
                day TEXT NOT NULL,
                variable TEXT NOT NULL,
                payload TEXT NOT NULL,
                fetched_at BIGINT NOT NULL,
                PRIMARY KEY (device_sn, day, variable)
            )
        """)
        # How many FoxESS calls were made, per day, plant, purpose and endpoint, so the real spend can be followed over time.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS foxess_usage (
                day TEXT NOT NULL,
                plant TEXT NOT NULL,
                purpose TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                n INTEGER NOT NULL,
                PRIMARY KEY (day, plant, purpose, endpoint)
            )
        """)
        # Why requests happen: one row per day, source (foxess or db), plant, reason and detail (FoxESS operation, or "request").
        # n = requests made, skipped = FoxESS calls avoided, queries and ms = database round trips and time.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS usage_log (
                day TEXT NOT NULL,
                source TEXT NOT NULL,
                plant TEXT NOT NULL,
                reason TEXT NOT NULL,
                detail TEXT NOT NULL,
                n INTEGER NOT NULL DEFAULT 0,
                skipped INTEGER NOT NULL DEFAULT 0,
                queries INTEGER NOT NULL DEFAULT 0,
                ms INTEGER NOT NULL DEFAULT 0,
                slowest_ms INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, source, plant, reason, detail)
            )
        """)
        # One row per FoxESS call: what was asked, for which day, who asked and whether it was a waste (see call_log.py).
        cur.execute("""
            CREATE TABLE IF NOT EXISTS foxess_calls (
                id TEXT PRIMARY KEY,
                at BIGINT NOT NULL,
                day TEXT NOT NULL,
                plant TEXT NOT NULL,
                op TEXT NOT NULL,
                sn TEXT NOT NULL,
                period TEXT NOT NULL,
                vars TEXT NOT NULL,
                past INTEGER NOT NULL,
                reason TEXT NOT NULL,
                ok INTEGER NOT NULL,
                empty INTEGER NOT NULL,
                requests INTEGER NOT NULL,
                ms INTEGER NOT NULL,
                note TEXT NOT NULL,
                why TEXT NOT NULL
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS foxess_calls_day ON foxess_calls (day)")
        cur.execute("CREATE INDEX IF NOT EXISTS foxess_calls_asked ON foxess_calls (plant, sn, period)")
        # What the app predicted (said) and, once the day was over, how it turned out (outcome). Both JSON.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS prediction_log (
                workspace_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                day TEXT NOT NULL,
                kind TEXT NOT NULL,
                slot INTEGER NOT NULL,
                made_at BIGINT NOT NULL,
                said TEXT NOT NULL,
                outcome TEXT,
                PRIMARY KEY (workspace_id, account_id, day, kind, slot)
            )
        """)
        if mode == "sqlite":
            conn.commit()

        cur.execute("SELECT COUNT(*) AS cnt FROM accounts WHERE workspace_id = 'owner'")
        row = cur.fetchone()
        count = row["cnt"] if isinstance(row, dict) else row[0]
        if count == 0:
            _seed_from_env(cur, mode)

        for k, v in DEFAULT_SETTINGS.items():
            ph = _placeholder(mode)
            if mode == "postgres":
                cur.execute(
                    f"INSERT INTO settings (key, value) VALUES ({ph}, {ph}) ON CONFLICT (key) DO NOTHING",
                    (k, v),
                )
            else:
                cur.execute(
                    f"INSERT OR IGNORE INTO settings (key, value) VALUES ({ph}, {ph})",
                    (k, v),
                )

        # One-time backfill of verified owner site metadata when upgrading existing accounts
        ph = _placeholder(mode)
        cur.execute(f"SELECT value FROM settings WHERE key = {ph}", ("seeded_known_site_meta_v1",))
        if not cur.fetchone():
            _seed_known_site_defaults(cur, mode)
            if mode == "postgres":
                cur.execute(
                    f"INSERT INTO settings (key, value) VALUES ({ph}, {ph}) ON CONFLICT (key) DO NOTHING",
                    ("seeded_known_site_meta_v1", "1"),
                )
            else:
                cur.execute(
                    f"INSERT OR IGNORE INTO settings (key, value) VALUES ({ph}, {ph})",
                    ("seeded_known_site_meta_v1", "1"),
                )

        if mode == "sqlite":
            conn.commit()
    finally:
        conn.close()
