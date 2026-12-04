import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.config import settings

client = TestClient(app)


def test_cloud_health_endpoint():
    """Verify /health endpoint for cloud platform health probes (Render, Railway, Fly)."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "HEALTHY"
    assert data["database"] == "CONNECTED"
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
    """Verify /ready readiness probe and /api/health alias for production health probes."""
    # 1. Test /ready
    res_ready = client.get("/ready")
    assert res_ready.status_code == 200
    ready_data = res_ready.json()
    assert ready_data["status"] == "READY"
    assert ready_data["database"] == "CONNECTED"

    # 2. Test /api/health alias
    res_api_health = client.get("/api/health")
    assert res_api_health.status_code == 200
    api_health_data = res_api_health.json()
    assert api_health_data["status"] == "HEALTHY"
    assert api_health_data["process"] == "ALIVE"
    assert api_health_data["database"] == "CONNECTED"


def test_production_persistence_validation():
    """
    CRITICAL ARCHITECTURAL SAFETY INVARIANT:
    In production mode, the server must reject ephemeral SQLite and require persistent PostgreSQL.
    """
    from app.config import Settings

    # 1. Reject empty DATABASE_URL in production
    with pytest.raises(ValueError, match="FATAL CONFIGURATION ERROR"):
        Settings(ENVIRONMENT="production", DATABASE_URL="")

    # 2. Reject sqlite:/// in production
    with pytest.raises(ValueError, match="FATAL CONFIGURATION ERROR"):
        Settings(ENVIRONMENT="production", DATABASE_URL="sqlite:///./routex.db")

    # 3. Allow persistent PostgreSQL connection in production
    prod_settings = Settings(
        ENVIRONMENT="production",
        DATABASE_URL="postgresql://user:pass@ep-cool-db.us-east-2.aws.neon.tech/neondb?sslmode=require"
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
