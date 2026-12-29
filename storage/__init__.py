"""Persistent storage: SQLite on this machine, Neon Postgres behind it (local-first).

The code is split by job: engine (connection), models, site_meta, users, schema, seed, accounts, community, cleaning_logs, settings,
cache_store and usage_store. This file re-exports every name the rest of the app uses, so `from storage import x` keeps working.
To patch connection state in a test (SQLITE_PATH, DATA_DIR, _schema_ready, ...), patch it on storage.engine, where it is read.
"""

from __future__ import annotations

from storage.engine import (
    DATA_DIR,
    DB_STATS,
    OWNER_WORKSPACE,
    PROJECT_ROOT,
    SQLITE_PATH,
    _CountingCursor,
    _FORCE_REMOTE,
    _POOL_MAX_IDLE,
    _POOL_TRUST_SECONDS,
    _PooledConnection,
    _connect,
    _engine_mode,
    _normalized_db_url,
    _open_postgres,
    _outbox_ready,
    _placeholder,
    _pool,
    _pool_lock,
    _schema_lock,
    _schema_ready,
    _stats_lock,
    get_storage_mode,
    load_project_env,
    workspace_id,
    psycopg,
    dict_row,
)
from storage.models import (
    DEFAULT_SETTINGS,
    StoredAccount,
    _parse_optional_float,
)
from storage.site_meta import (
    _CARDINAL_DEGREES,
    _SLOPE_DEGREES,
    _compass_cardinal,
    format_array_spec,
    normalize_site_meta,
)
from storage.users import (
    _hash_password,
    _verify_password,
    export_vault_snapshot,
    get_login_record,
    list_workspace_ids,
    restore_vault_snapshot,
    upsert_foxess_workspace_login,
    workspace_account_count,
)
from storage.schema import (
    _initialize_storage,
    check_storage,
    init_storage,
)
from storage.seed import (
    _seed_from_env,
    _seed_known_site_defaults,
)
from storage.accounts import (
    _sync_missing_owner_links,
    _upsert_plant_link,
    create_or_link_stored_account,
    create_stored_account,
    delete_or_unlink_stored_account,
    delete_stored_account,
    list_stored_accounts,
    set_link_overrides,
    update_account_primary_sn,
    update_stored_account,
)
from storage.community import (
    COMMUNITY_LOCK_HOURS,
    _community_suggestion,
    _same_value,
    contribute_plant_details,
    resolve_community_suggestion,
)
from storage.cleaning_logs import (
    create_cleaning_log,
    delete_cleaning_log,
    list_cleaning_logs,
)
from storage.settings import (
    export_config_snapshot,
    get_settings,
    import_config_snapshot,
    update_settings,
)
from storage.cache_store import (
    _pack_series,
    _unpack_series,
    get_history_day,
    get_history_days,
    get_weather_cache,
    get_weather_cache_many,
    drop_answers,
    drop_old_results,
    put_history_day,
    drop_history_day,
    put_weather_cache,
    put_weather_cache_many,
)
from storage.prediction_store import (
    get_predictions,
    log_prediction,
    save_outcome,
)
from storage.usage_store import (
    add_foxess_usage,
    add_usage_log,
    get_foxess_usage,
    get_usage_log,
)
