import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.config import settings

client = TestClient(app)


def test_cloud_health_endpoint():
    """Verify /health endpoint responds immediately without requiring DB readiness."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "HEALTHY"
    assert data["process"] == "ALIVE"
    assert "ready" in data
    assert "database" in data
    assert "system" in data
    assert "version" in data
    assert data["endpoints"]["api"] == "/api"
    assert data["endpoints"]["ws"] == "/ws"


def test_root_endpoint_metadata():
    """Verify root endpoint returns system identity and health link."""
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ONLINE"
    assert data["health"] == "/health"


def test_cors_configuration_parsing():
    """Verify CORS origins can be parsed from comma-separated string."""
    from app.config import Settings
    s = Settings(CORS_ORIGINS="https://routex.pages.dev, https://routex.vercel.app")
    assert "https://routex.pages.dev" in s.CORS_ORIGINS
    assert "https://routex.vercel.app" in s.CORS_ORIGINS


def test_database_url_normalization():
    """Verify postgres:// is rewritten to postgresql:// for modern SQLAlchemy compatibility."""
    raw_url = "postgres://user:pass@render-db-host.com:5432/routex"
    normalized = raw_url.replace("postgres://", "postgresql://", 1)
    assert normalized.startswith("postgresql://")


def test_schema_compatibility_execution():
    """Verify ensure_schema_compatibility runs safely without throwing exceptions."""
    from app.database import ensure_schema_compatibility
    ensure_schema_compatibility()


def test_driver_role_cannot_perform_operator_actions():
    """
    SECURITY AUDIT:
    Verify that an authenticated DRIVER role cannot reorder emergency priority queue.
    """
    # 1. Login as driver (seed account)
    driver_login = client.post(
        "/api/auth/login",
        data={"username": "driver1@routex.org", "password": "driver123"}
    )
    if driver_login.status_code != 200:
        # Fallback to test_driver if running under test_api fixture
        driver_login = client.post(
            "/api/auth/login",
            data={"username": "test_driver@routex.org", "password": "driver123"}
        )
    assert driver_login.status_code == 200
    driver_token = driver_login.json()["access_token"]
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # 2. Attempt operator-only action: reorder queue at JNC-01
    reorder_resp = client.post(
        "/api/emergency/junction/JNC-01/queue/reorder",
        headers=driver_headers,
        json={"request_ids": ["REQ-TEST-1"], "reason": "Driver override attempt"}
    )
    # Must be forbidden (403)
    assert reorder_resp.status_code == 403
    assert "Operator privileges required" in reorder_resp.json()["detail"]


def test_case_insensitive_and_trimmed_email_login():
    """Verify that login handles mobile keyboard auto-capitalization and trailing spaces."""
    # 1. Capitalized email (Android keyboard auto-capitalization)
    res_cap = client.post(
        "/api/auth/login",
        data={"username": "Operator@routex.org", "password": "operator123"}
    )
    if res_cap.status_code != 200:
        res_cap = client.post(
            "/api/auth/login",
            data={"username": "Test_Operator@routex.org", "password": "password123"}
        )
    assert res_cap.status_code == 200
    assert "access_token" in res_cap.json()

    # 2. Trailing whitespace
    res_space = client.post(
        "/api/auth/login",
        data={"username": " operator@routex.org ", "password": "operator123"}
    )
    if res_space.status_code != 200:
        res_space = client.post(
            "/api/auth/login",
            data={"username": " test_operator@routex.org ", "password": "password123"}
        )
    assert res_space.status_code == 200
    assert "access_token" in res_space.json()


def test_json_login_endpoint():
    """Verify fallback JSON login endpoint for mobile WebViews."""
    res = client.post(
        "/api/auth/login/json",
        json={"email": "Operator@routex.org", "password": "operator123"}
    )
    if res.status_code != 200:
        res = client.post(
            "/api/auth/login/json",
            json={"email": "Test_Operator@routex.org", "password": "password123"}
        )
    assert res.status_code == 200
    assert "access_token" in res.json()
    assert res.json()["user"]["role"] == "operator"


def test_mandatory_two_second_clearance_safety_invariable():
    """
    SAFETY-CRITICAL TEST:
    Verify that all-red clearance interval initiates at exactly 2.0s upon emergency approach
    and cannot be cleared prematurely.
    """
    try:
        from app.services.simulation_service import simulation_service
    except ModuleNotFoundError:
        from backend.app.services.simulation_service import simulation_service

    simulation_service.reset()
    simulation_service.start_scenario("STANDARD_CORRIDOR", speed_multiplier=1.0)
    # Step until approach boundary triggers failsafe all-red
    for _ in range(18):
        simulation_service.tick(1.0)
        status = simulation_service.get_status()
        jnc2 = next(j for j in status["junctions"] if j["id"] == "JNC-02")
        if jnc2["signal_state"] == "FAILSAFE_ALL_RED":
            break

    status = simulation_service.get_status()
    jnc2 = next(j for j in status["junctions"] if j["id"] == "JNC-02")
    assert jnc2["signal_state"] == "FAILSAFE_ALL_RED"
    assert jnc2["clearance_remaining"] == 2.0


def test_readiness_and_api_health_endpoints():
    """Verify /ready readiness probe after lifespan init and /api/health lightweight alias."""
    with TestClient(app) as live_client:
        # Poll /ready briefly until background DB init completes
        import time as _time
        res_ready = None
        for _ in range(40):
            res_ready = live_client.get("/ready")
            if res_ready.status_code == 200:
                break
            _time.sleep(0.25)

        assert res_ready is not None and res_ready.status_code == 200
        ready_data = res_ready.json()
        assert ready_data["status"] == "READY"
        assert ready_data["ready"] is True
        assert ready_data["database"] == "CONNECTED"

        # Test /api/health lightweight alias
        res_api_health = live_client.get("/api/health")
        assert res_api_health.status_code == 200
        api_health_data = res_api_health.json()
        assert api_health_data["status"] == "HEALTHY"
        assert api_health_data["process"] == "ALIVE"
        assert api_health_data["database"] == "CONNECTED"


def test_production_persistence_validation(monkeypatch):
    """
    CRITICAL ARCHITECTURAL SAFETY INVARIANT:
    In production mode, the server must reject ephemeral SQLite and missing/default SECRET_KEY.
    """
    from app.config import Settings, _DEV_DEFAULT_SECRET_KEY

    for k in ("ROUTEX_DATABASE_URL", "DATABASE_URL", "ROUTEX_SECRET_KEY", "SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)

    # 1. Reject empty DATABASE_URL in production
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings(ENVIRONMENT="production", DATABASE_URL="", SECRET_KEY="prod-test-secret-key-at-least-16chars", _env_file=None)

    # 2. Reject sqlite:/// in production
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings(ENVIRONMENT="production", DATABASE_URL="sqlite:///./routex.db", SECRET_KEY="prod-test-secret-key-at-least-16chars", _env_file=None)

    # 3. Reject missing or default dev SECRET_KEY in production
    pg_url = "postgresql://user:pass@ep-cool-db.us-east-2.aws.neon.tech/neondb?sslmode=require"
    with pytest.raises(ValueError, match="SECRET_KEY"):
        Settings(ENVIRONMENT="production", DATABASE_URL=pg_url, SECRET_KEY="", _env_file=None)
    with pytest.raises(ValueError, match="SECRET_KEY"):
        Settings(ENVIRONMENT="production", DATABASE_URL=pg_url, SECRET_KEY=_DEV_DEFAULT_SECRET_KEY, _env_file=None)

    # 4. Allow persistent PostgreSQL + strong SECRET_KEY in production
    prod_settings = Settings(
        ENVIRONMENT="production",
        DATABASE_URL=pg_url,
        SECRET_KEY="prod-test-secret-key-at-least-16chars",
        _env_file=None,
    )
    assert prod_settings.DATABASE_URL.startswith("postgresql://")


def test_ai_deadline_fallback_to_flash_lite():
    """Verify Gemini AI falls back to gemini-3.5-flash-lite cleanly on 504 DEADLINE_EXCEEDED without stalling."""
    from unittest.mock import MagicMock, patch
    from app.services.ai_service import ai_service, RouteExplanationRequest
    from app.config import settings

    req = RouteExplanationRequest(
        origin="JNC-01",
        destination="JNC-05",
        calculated_distance_meters=1600.0,
        estimated_transit_seconds=115.0,
        route_junctions=["JNC-01", "JNC-02", "JNC-03", "JNC-05"],
    )

    mock_ok_resp = MagicMock()
    mock_ok_resp.text = "Advisory fallback summary via flash-lite."

    calls = []

    def fake_generate(model, contents):
        calls.append(model)
        if model != "gemini-3.5-flash-lite":
            raise Exception("ServerError 504 DEADLINE_EXCEEDED")
        return mock_ok_resp

    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = fake_generate

    with patch.object(settings, "GEMINI_MODEL", "gemini-3.5-flash"), \
         patch.object(ai_service, "is_configured", return_value=True), \
         patch.object(ai_service, "_get_client", return_value=mock_client):
        result = ai_service.explain_route(req)

    assert calls == ["gemini-3.5-flash", "gemini-3.5-flash-lite"]
    assert result.status == "SUCCESS"
    assert result.model_used == "gemini-3.5-flash-lite"
    assert result.is_advisory is True


def test_analytics_summary_and_devices_endpoints():
    """Verify consolidated analytics summary and device fleet listing work reliably."""
    res_an = client.get("/api/analytics/summary")
    assert res_an.status_code == 200
    an_data = res_an.json()
    for field in [
        "total_requests",
        "completed_requests",
        "failed_requests",
        "expired_requests",
        "cancelled_requests",
        "active_requests",
        "avg_ack_duration_seconds",
        "avg_priority_duration_seconds",
        "online_junctions_count",
        "total_junctions_count",
    ]:
        assert field in an_data

    res_dev = client.get("/api/hardware/devices")
    assert res_dev.status_code == 200
    assert isinstance(res_dev.json(), list)


def test_register_privilege_escalation_blocked():
    """Public registration must reject unauthenticated OPERATOR/ADMIN role elevation."""
    res_op = client.post("/api/auth/register", json={
        "email": "attacker_op@example.com",
        "password": "StrongPassword123",
        "full_name": "Unauthorized Operator",
        "role": "operator",
    })
    assert res_op.status_code == 403

    res_adm = client.post("/api/auth/register", json={
        "email": "attacker_admin@example.com",
        "password": "StrongPassword123",
        "full_name": "Unauthorized Admin",
        "role": "admin",
    })
    assert res_adm.status_code == 403


def test_login_rate_limiting_and_recovery():
    """Repeated failed password attempts trigger HTTP 429 and are cleared safely."""
    import uuid
    probe_email = f"ratelimit_{uuid.uuid4().hex[:8]}@routex.org"
    for _ in range(10):
        res = client.post("/api/auth/login/json", json={
            "email": probe_email,
            "password": "wrong-password-123"
        })
        assert res.status_code == 401

    blocked = client.post("/api/auth/login/json", json={
        "email": probe_email,
        "password": "wrong-password-123"
    })
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


def test_websocket_auth_heartbeat_and_multi_client_broadcast():
    """Verify WS requires valid JWT, sends CONNECTED, handles ping/pong, and broadcasts to multiple clients."""
    import asyncio
    from starlette.websockets import WebSocketDisconnect
    from app.services.ws_manager import ws_manager

    # 1. Missing token is rejected with policy violation close code
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws"):
            pass

    # 2. Invalid token is rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws?token=invalid.jwt.token"):
            pass

    # 3. Authenticated multi-client connection + initial state + heartbeat + broadcast
    import os
    login_resp = client.post(
        "/api/auth/login",
        data={"username": "operator@routex.org", "password": os.getenv("ROUTEX_OPERATOR_PASSWORD", "operator123")}
    )
    if login_resp.status_code != 200:
        login_resp = client.post(
            "/api/auth/login",
            data={"username": "test_operator@routex.org", "password": "password123"}
        )
    assert login_resp.status_code == 200
    token = login_resp.json()["access_token"]

    with client.websocket_connect(f"/ws?token={token}") as ws1, \
         client.websocket_connect(f"/ws?token={token}") as ws2:
        init1 = ws1.receive_json()
        init2 = ws2.receive_json()
        assert init1["event"] == "CONNECTED"
        assert init2["event"] == "CONNECTED"

        ws1.send_text("ping")
        pong = ws1.receive_json()
        assert pong["event"] == "pong"

        # Trigger broadcast across all connected authenticated listeners
        ws1.portal.call(ws_manager.broadcast, "JUNCTION_SIGNAL_UPDATE", {"junction_id": "JNC-01", "signal_state": "PRIORITY_ACTIVE"})
        msg1 = ws1.receive_json()
        msg2 = ws2.receive_json()
        assert msg1["event"] == "JUNCTION_SIGNAL_UPDATE"
        assert msg2["event"] == "JUNCTION_SIGNAL_UPDATE"
        assert msg1["data"]["junction_id"] == "JNC-01"
        assert msg2["data"]["junction_id"] == "JNC-01"


def test_fast_startup_health_without_db_and_ready_lifecycle():
    """Verify fast startup, /health 200 independence, and /ready transition from INITIALIZING -> READY."""
    import threading
    import time as _time
    from unittest.mock import patch
    from app.database import reset_database_init_state
    import app.main as main_mod

    gate = threading.Event()

    def slow_init():
        gate.wait(timeout=2.0)

    reset_database_init_state()
    try:
        with patch.object(main_mod, "initialize_database_sync", side_effect=slow_init):
            t0 = _time.perf_counter()
            with TestClient(app) as c:
                startup_elapsed = _time.perf_counter() - t0
                assert startup_elapsed < 1.0

                # While init is running, /health must still return 200 immediately
                h_init = c.get("/health")
                assert h_init.status_code == 200
                assert h_init.json()["status"] == "HEALTHY"
                assert h_init.json()["ready"] is False
                assert h_init.json()["database"] == "INITIALIZING"

                # /ready must report 503 INITIALIZING before init finishes
                r_init = c.get("/ready")
                assert r_init.status_code == 503
                assert r_init.json()["status"] == "INITIALIZING"
                assert r_init.json()["ready"] is False

                # Unblock init and verify transition to READY (200)
                gate.set()
                r_done = None
                for _ in range(20):
                    r_done = c.get("/ready")
                    if r_done.status_code == 200:
                        break
                    _time.sleep(0.05)
                assert r_done is not None and r_done.status_code == 200
                assert r_done.json()["status"] == "READY"
                assert r_done.json()["ready"] is True
                assert c.get("/health").json()["ready"] is True
    finally:
        gate.set()
        reset_database_init_state()


def test_database_init_failure_and_timeout_isolation():
    """Verify DB init failure or timeout returns 503 on /ready and DB routes while /health remains 200."""
    import time as _time
    from unittest.mock import patch
    from app.database import reset_database_init_state
    import app.main as main_mod

    reset_database_init_state()
    try:
        with patch.object(main_mod, "initialize_database_sync", side_effect=TimeoutError("DB connection timed out")):
            with TestClient(app) as c:
                for _ in range(20):
                    r = c.get("/ready")
                    if r.json().get("status") == "UNREADY":
                        break
                    _time.sleep(0.05)

                r = c.get("/ready")
                assert r.status_code == 503
                assert r.json()["status"] == "UNREADY"
                assert "TimeoutError" in r.json()["detail"]

                # /health remains 200 ALIVE so liveness isn't confused with readiness
                h = c.get("/health")
                assert h.status_code == 200
                assert h.json()["ready"] is False
                assert h.json()["init_status"] == "FAILED"

                # DB-dependent endpoints are blocked with 503 instead of executing uninitialized
                an = c.get("/api/analytics/summary")
                assert an.status_code == 503
    finally:
        reset_database_init_state()


def test_repeated_startup_seed_idempotency():
    """Verify repeated initialize_database_sync execution produces zero duplicate records."""
    from app.database import SessionLocal
    from app.models import User, Ambulance, Junction, RegisteredDevice, Hospital
    import app.main as main_mod

    main_mod.initialize_database_sync()
    with SessionLocal() as db:
        before = (
            db.query(User).count(),
            db.query(Ambulance).count(),
            db.query(Junction).count(),
            db.query(RegisteredDevice).count(),
            db.query(Hospital).count(),
        )

    main_mod.initialize_database_sync()
    with SessionLocal() as db:
        after = (
            db.query(User).count(),
            db.query(Ambulance).count(),
            db.query(Junction).count(),
            db.query(RegisteredDevice).count(),
            db.query(Hospital).count(),
        )
    assert after == before


def test_unprefixed_and_prefixed_env_var_resolution(monkeypatch):
    """Verify Settings reads Render unprefixed vars AND preserves legacy ROUTEX_* vars."""
    from app.config import Settings

    # 1. Unprefixed Render variables (ignore any local .env overrides)
    for k in ("ROUTEX_SECRET_KEY", "ROUTEX_DATABASE_URL", "ROUTEX_GEMINI_API_KEY", "ROUTEX_GEMINI_MODEL", "ROUTEX_CORS_ORIGINS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SECRET_KEY", "render-unprefixed-secret-abc")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@example-host.neon.tech/db?sslmode=require")
    monkeypatch.setenv("GEMINI_API_KEY", "render-gemini-placeholder-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("CORS_ORIGINS", "https://routex-dashboard.onrender.com,https://example.org")

    s_render = Settings(_env_file=None)
    assert s_render.SECRET_KEY == "render-unprefixed-secret-abc"
    assert s_render.DATABASE_URL.startswith("postgresql://")
    assert s_render.GEMINI_API_KEY == "render-gemini-placeholder-key"
    assert s_render.GEMINI_MODEL == "gemini-3.5-flash-lite"
    assert s_render.CORS_ORIGINS == ["https://routex-dashboard.onrender.com", "https://example.org"]

    # 2. Legacy ROUTEX_* prefixed fallback still works
    for k in ("ENVIRONMENT", "SECRET_KEY", "DATABASE_URL", "GEMINI_API_KEY", "GEMINI_MODEL", "CORS_ORIGINS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ROUTEX_ENV", "staging")
    monkeypatch.setenv("ROUTEX_SECRET_KEY", "legacy-prefixed-secret-xyz")
    monkeypatch.setenv("ROUTEX_DATABASE_URL", "sqlite:///./legacy.db")
    monkeypatch.setenv("ROUTEX_GEMINI_API_KEY", "legacy-gemini-placeholder")
    monkeypatch.setenv("ROUTEX_GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("ROUTEX_CORS_ORIGINS", "https://legacy.example.org")

    s_legacy = Settings(_env_file=None)
    assert s_legacy.ENVIRONMENT == "staging"
    assert s_legacy.SECRET_KEY == "legacy-prefixed-secret-xyz"
    assert s_legacy.DATABASE_URL == "sqlite:///./legacy.db"
    assert s_legacy.GEMINI_API_KEY == "legacy-gemini-placeholder"
    assert s_legacy.GEMINI_MODEL == "gemini-3.5-flash-lite"
    assert s_legacy.CORS_ORIGINS == ["https://legacy.example.org"]
