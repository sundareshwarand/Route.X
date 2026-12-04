import logging
import threading
import time
from pathlib import Path
from fastapi import HTTPException, status
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker
from .config import settings

logger = logging.getLogger("routex.database")

# Normalize database URL (e.g. handle Render/Heroku postgres:// -> postgresql://)
raw_db_url = settings.DATABASE_URL
if not raw_db_url or not str(raw_db_url).strip():
    raw_db_url = "sqlite:///./routex.db"
if raw_db_url.startswith("postgres://"):
    raw_db_url = raw_db_url.replace("postgres://", "postgresql+psycopg2://", 1)
elif raw_db_url.startswith("postgresql://") and not raw_db_url.startswith("postgresql+"):
    raw_db_url = raw_db_url.replace("postgresql://", "postgresql+psycopg2://", 1)

# If SQLite, ensure directory exists and check_same_thread=False
connect_args = {}
if raw_db_url.startswith("sqlite"):
    connect_args = {"check_same_thread": False}
    # Auto-create parent directory if path is specified (e.g. /data/routex.db for Render persistent disks)
    if "sqlite:///" in raw_db_url:
        db_path_str = raw_db_url.replace("sqlite:///", "", 1)
        if db_path_str and db_path_str != ":memory:":
            try:
                db_file = Path(db_path_str)
                if db_file.parent and str(db_file.parent) != ".":
                    db_file.parent.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass

engine_kwargs = {"pool_pre_ping": True}
if not raw_db_url.startswith("sqlite"):
    connect_args["connect_timeout"] = 10
    engine_kwargs.update({
        "pool_size": 10,
        "max_overflow": 20,
        "pool_recycle": 300,
        "pool_timeout": 10
    })

engine = create_engine(
    raw_db_url,
    connect_args=connect_args,
    **engine_kwargs
)

if not raw_db_url.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _configure_pg_timeouts(dbapi_connection, connection_record):
        try:
            with dbapi_connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = 15000")
        except Exception:
            pass

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

# Single-flight startup initialization & readiness state coordinator
_init_lock = threading.Lock()
_init_event = threading.Event()
_init_state = {
    "status": "PENDING",   # PENDING | INITIALIZING | READY | FAILED
    "error": None,
    "duration_ms": None,
}
_init_fn_ref = None
_init_thread = None
_shutting_down = False
_last_failure_monotonic = 0.0
_RETRY_COOLDOWN_SECONDS = 15.0


def get_database_init_state() -> dict:
    with _init_lock:
        return dict(_init_state)


def reset_database_init_state() -> None:
    """Test helper / clean reset without mutating schema or data."""
    global _init_fn_ref, _init_thread, _shutting_down, _last_failure_monotonic
    wait_for_init_shutdown(timeout=10.0)
    with _init_lock:
        _init_state["status"] = "PENDING"
        _init_state["error"] = None
        _init_state["duration_ms"] = None
        _init_fn_ref = None
        _init_thread = None
        _shutting_down = False
        _last_failure_monotonic = 0.0
        _init_event.clear()


def _execute_init_locked_runner(init_fn) -> None:
    global _last_failure_monotonic
    started = time.perf_counter()
    try:
        init_fn()
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        with _init_lock:
            _init_state["status"] = "READY"
            _init_state["error"] = None
            _init_state["duration_ms"] = elapsed
            _init_event.set()
        logger.info(f"Database initialization completed in {elapsed}ms.")
    except Exception as exc:
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        safe_err = f"{type(exc).__name__}: {str(exc)[:180]}"
        logger.error(f"Database initialization failed after {elapsed}ms: {type(exc).__name__}")
        with _init_lock:
            _init_state["status"] = "FAILED"
            _init_state["error"] = safe_err
            _init_state["duration_ms"] = elapsed
            _last_failure_monotonic = time.monotonic()
            _init_event.set()


def begin_database_initialization(init_fn, background: bool = True) -> None:
    """
    Starts single-flight database initialization. Guarantees concurrent callers
    do not run schema creation or seeding simultaneously.
    """
    global _init_fn_ref, _init_thread, _shutting_down
    with _init_lock:
        if _init_state["status"] in ("READY", "INITIALIZING"):
            return
        _shutting_down = False
        _init_fn_ref = init_fn
        _init_state["status"] = "INITIALIZING"
        _init_state["error"] = None
        _init_event.clear()

        if background:
            t = threading.Thread(
                target=_execute_init_locked_runner,
                args=(init_fn,),
                name="routex-db-init",
                daemon=True,
            )
            _init_thread = t
            t.start()
            return

    _execute_init_locked_runner(init_fn)


def wait_for_database_ready(timeout: float = 20.0) -> None:
    """
    Ensures DB-dependent requests do not execute before background initialization completes.
    No-op when initialization has not been started via lifespan (e.g. isolated unit tests).
    """
    with _init_lock:
        state_status = _init_state["status"]
        init_fn = _init_fn_ref
        should_retry = (
            not _shutting_down
            and state_status == "FAILED"
            and init_fn is not None
            and (time.monotonic() - _last_failure_monotonic) >= _RETRY_COOLDOWN_SECONDS
        )

    if state_status == "PENDING":
        return

    if should_retry:
        begin_database_initialization(init_fn, background=True)

    _init_event.wait(timeout=timeout)
    with _init_lock:
        final_status = _init_state["status"]
        final_err = _init_state["error"]

    if final_status != "READY":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database initialization incomplete ({final_status}): {final_err or 'Starting up'}",
        )


def wait_for_init_shutdown(timeout: float = 20.0) -> bool:
    """Prevent new retries and join any active initialization thread before engine.dispose()."""
    global _shutting_down
    with _init_lock:
        _shutting_down = True
        thread = _init_thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=timeout)
    return thread is None or not thread.is_alive()


def get_db():
    wait_for_database_ready(timeout=20.0)
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_schema_compatibility(raise_on_error: bool = False):
    """
    Safely inspects tables across SQLite and PostgreSQL and adds missing columns without dropping data.
    Batches metadata lookups on PostgreSQL to minimize remote startup latency.
    """
    try:
        from sqlalchemy import inspect, text

        is_postgres = not raw_db_url.startswith("sqlite")
        if is_postgres:
            with engine.connect() as conn:
                # 1. Check DeviceType PostgreSQL enum values in a single query
                try:
                    existing_enum_vals = {
                        row[0]
                        for row in conn.execute(
                            text(
                                "SELECT e.enumlabel FROM pg_enum e "
                                "JOIN pg_type t ON e.enumtypid = t.oid "
                                "WHERE t.typname = 'devicetype'"
                            )
                        ).fetchall()
                    }
                except Exception:
                    existing_enum_vals = set()

                for val in ['HOSPITAL', 'OPERATOR', 'ADMIN', 'AMBULANCE', 'TRAFFIC_JUNCTION']:
                    if existing_enum_vals and val in existing_enum_vals:
                        continue
                    try:
                        conn.execute(text(f"ALTER TYPE devicetype ADD VALUE IF NOT EXISTS '{val}'"))
                        conn.commit()
                    except Exception:
                        pass

                # 2. Fetch existing columns across the target tables in one query
                col_rows = conn.execute(
                    text(
                        "SELECT table_name, column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' "
                        "AND table_name IN ('alert_deliveries', 'registered_devices', 'emergency_requests')"
                    )
                ).fetchall()
                cols_by_table: dict[str, set[str]] = {}
                for tbl_name, col_name in col_rows:
                    cols_by_table.setdefault(tbl_name, set()).add(col_name)

                altered = False
                if "alert_deliveries" in cols_by_table:
                    cols = cols_by_table["alert_deliveries"]
                    for col_name, ddl in (
                        ("retry_count", "INTEGER DEFAULT 0"),
                        ("failure_reason", "VARCHAR"),
                        ("acknowledged_at", "TIMESTAMP"),
                    ):
                        if col_name not in cols:
                            conn.execute(text(f"ALTER TABLE alert_deliveries ADD COLUMN {col_name} {ddl}"))
                            altered = True

                if "registered_devices" in cols_by_table:
                    cols = cols_by_table["registered_devices"]
                    for col_name, ddl in (
                        ("name", "VARCHAR"),
                        ("role", "VARCHAR DEFAULT 'AMBULANCE'"),
                        ("connection_status", "VARCHAR DEFAULT 'OFFLINE'"),
                        ("health_status", "VARCHAR DEFAULT 'HEALTHY'"),
                        ("last_seen_at", "TIMESTAMP"),
                        ("ip_address", "VARCHAR"),
                        ("firmware_version", "VARCHAR DEFAULT '1.0.0'"),
                    ):
                        if col_name not in cols:
                            conn.execute(text(f"ALTER TABLE registered_devices ADD COLUMN {col_name} {ddl}"))
                            altered = True

                if "emergency_requests" in cols_by_table:
                    cols = cols_by_table["emergency_requests"]
                    for col_name, ddl in (
                        ("triage_priority", "VARCHAR DEFAULT 'STANDARD'"),
                        ("estimated_arrival_seconds", "INTEGER DEFAULT 0"),
                        ("scheduling_reason", "VARCHAR"),
                        ("clearance_seconds", "INTEGER DEFAULT 3"),
                    ):
                        if col_name not in cols:
                            conn.execute(text(f"ALTER TABLE emergency_requests ADD COLUMN {col_name} {ddl}"))
                            altered = True

                if altered:
                    conn.commit()
            return

        inspector = inspect(engine)
        table_names = inspector.get_table_names()
        with engine.connect() as conn:
            if "alert_deliveries" in table_names:
                cols = [c["name"] for c in inspector.get_columns("alert_deliveries")]
                if "retry_count" not in cols:
                    conn.execute(text("ALTER TABLE alert_deliveries ADD COLUMN retry_count INTEGER DEFAULT 0"))
                if "failure_reason" not in cols:
                    conn.execute(text("ALTER TABLE alert_deliveries ADD COLUMN failure_reason VARCHAR"))
                if "acknowledged_at" not in cols:
                    conn.execute(text("ALTER TABLE alert_deliveries ADD COLUMN acknowledged_at TIMESTAMP"))
                conn.commit()

            if "registered_devices" in table_names:
                cols = [c["name"] for c in inspector.get_columns("registered_devices")]
                if "name" not in cols:
                    conn.execute(text("ALTER TABLE registered_devices ADD COLUMN name VARCHAR"))
                if "role" not in cols:
                    conn.execute(text("ALTER TABLE registered_devices ADD COLUMN role VARCHAR DEFAULT 'AMBULANCE'"))
                if "connection_status" not in cols:
                    conn.execute(text("ALTER TABLE registered_devices ADD COLUMN connection_status VARCHAR DEFAULT 'OFFLINE'"))
                if "health_status" not in cols:
                    conn.execute(text("ALTER TABLE registered_devices ADD COLUMN health_status VARCHAR DEFAULT 'HEALTHY'"))
                if "last_seen_at" not in cols:
                    conn.execute(text("ALTER TABLE registered_devices ADD COLUMN last_seen_at TIMESTAMP"))
                if "ip_address" not in cols:
                    conn.execute(text("ALTER TABLE registered_devices ADD COLUMN ip_address VARCHAR"))
                if "firmware_version" not in cols:
                    conn.execute(text("ALTER TABLE registered_devices ADD COLUMN firmware_version VARCHAR DEFAULT '1.0.0'"))
                conn.commit()

            if "emergency_requests" in table_names:
                cols = [c["name"] for c in inspector.get_columns("emergency_requests")]
                if "triage_priority" not in cols:
                    conn.execute(text("ALTER TABLE emergency_requests ADD COLUMN triage_priority VARCHAR DEFAULT 'STANDARD'"))
                if "estimated_arrival_seconds" not in cols:
                    conn.execute(text("ALTER TABLE emergency_requests ADD COLUMN estimated_arrival_seconds INTEGER DEFAULT 0"))
                if "scheduling_reason" not in cols:
                    conn.execute(text("ALTER TABLE emergency_requests ADD COLUMN scheduling_reason VARCHAR"))
                if "clearance_seconds" not in cols:
                    conn.execute(text("ALTER TABLE emergency_requests ADD COLUMN clearance_seconds INTEGER DEFAULT 3"))
                conn.commit()
    except Exception:
        if raise_on_error:
            raise

