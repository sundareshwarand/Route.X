import time
import uuid
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Depends, Request, status
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from sqlalchemy import text
from .config import settings
from .database import (
    engine,
    Base,
    SessionLocal,
    get_db,
    ensure_schema_compatibility,
    begin_database_initialization,
    get_database_init_state,
    wait_for_init_shutdown,
)
from .models import User, UserRole, Ambulance, Junction, SignalState, RegisteredDevice, DeviceType, Hospital, HospitalReadiness, utc_now
from .auth import hash_password, verify_password, verify_jwt_user
from .services.ws_manager import ws_manager

from .routers import auth, ambulances, junctions, emergency, hardware, alerts, analytics, reliability, simulation, hospitals, ai


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("routex")


def seed_initial_data():
    """
    Seeds initial default users, ambulances, junctions, registered devices, and hospitals.
    Batches lookups for fast remote Neon startup and preserves existing accounts and passwords.
    """
    db = SessionLocal()
    try:
        import os
        from sqlalchemy import func

        # 1. Seed Users (single batched lookup; preserve existing accounts and passwords)
        operator_pwd = os.getenv("ROUTEX_OPERATOR_PASSWORD", "operator123")
        admin_pwd = os.getenv("ROUTEX_ADMIN_PASSWORD", "admin123")
        driver_pwd = os.getenv("ROUTEX_DRIVER_PASSWORD", "driver123")
        citizen_pwd = os.getenv("ROUTEX_CITIZEN_PASSWORD", "citizen123")

        seed_users = [
            ("operator@routex.org", operator_pwd, "Traffic Operations Commander", UserRole.OPERATOR),
            ("admin@routex.org", admin_pwd, "System Administrator", UserRole.ADMIN),
            ("driver1@routex.org", driver_pwd, "Ambulance Driver Mark", UserRole.DRIVER),
            ("citizen@routex.org", citizen_pwd, "Citizen Road User", UserRole.CITIZEN),
        ]
        target_emails = [u[0] for u in seed_users]
        existing_emails = {
            row[0]
            for row in db.query(func.lower(User.email)).filter(func.lower(User.email).in_(target_emails)).all()
        }
        users_added = 0
        for email, pwd, name, role in seed_users:
            if email not in existing_emails:
                db.add(User(
                    email=email,
                    hashed_password=hash_password(pwd),
                    full_name=name,
                    role=role,
                    is_active=True,
                    created_at=utc_now()
                ))
                users_added += 1
        if users_added > 0:
            db.commit()
            logger.info(f"Seeded {users_added} initial default user(s).")

        # 2. Seed Ambulances (single batched lookup)
        default_ambulances = [
            Ambulance(id="AMB-01", call_sign="MEDIC-101", plate_number="DL-01-EM-4021", vehicle_type="Advanced Life Support", base_station="Metro City Hospital"),
            Ambulance(id="AMB-02", call_sign="RESCUE-202", plate_number="DL-01-EM-7890", vehicle_type="Trauma Critical Care", base_station="North Substation"),
            Ambulance(id="AMB-03", call_sign="PARAMEDIC-303", plate_number="DL-02-EM-1122", vehicle_type="Basic Life Support", base_station="East Health Depot"),
        ]
        existing_amb_ids = {
            row[0] for row in db.query(Ambulance.id).filter(Ambulance.id.in_([a.id for a in default_ambulances])).all()
        }
        missing_ambs = [a for a in default_ambulances if a.id not in existing_amb_ids]
        if missing_ambs:
            db.add_all(missing_ambs)
            db.commit()
            logger.info(f"Seeded {len(missing_ambs)} default ambulance(s).")

        # 3. Seed Junctions (single batched lookup)
        default_junctions = [
            Junction(id="JNC-01", name="Central Avenue - 5th Cross", code="CA-5C", latitude=28.6139, longitude=77.2090, zone="ZONE-CENTRAL", current_signal_state=SignalState.NORMAL_CYCLE, is_online=True, last_heartbeat=utc_now()),
            Junction(id="JNC-02", name="Metro Hospital Intersection", code="MH-INT", latitude=28.6180, longitude=77.2140, zone="ZONE-HOSPITAL", current_signal_state=SignalState.NORMAL_CYCLE, is_online=True, last_heartbeat=utc_now()),
            Junction(id="JNC-03", name="Ring Road Flyover Junction", code="RR-FJ", latitude=28.6220, longitude=77.2190, zone="ZONE-NORTH", current_signal_state=SignalState.NORMAL_CYCLE, is_online=True, last_heartbeat=utc_now()),
            Junction(id="JNC-04", name="Tech Boulevard Crossing", code="TB-CR", latitude=28.6250, longitude=77.2250, zone="ZONE-TECH", current_signal_state=SignalState.NORMAL_CYCLE, is_online=True, last_heartbeat=utc_now()),
            Junction(id="JNC-05", name="Emergency Trauma Corridor Exit", code="ETC-EX", latitude=28.6300, longitude=77.2300, zone="ZONE-HOSPITAL", current_signal_state=SignalState.NORMAL_CYCLE, is_online=True, last_heartbeat=utc_now()),
        ]
        existing_jnc_ids = {
            row[0] for row in db.query(Junction.id).filter(Junction.id.in_([j.id for j in default_junctions])).all()
        }
        missing_jncs = [j for j in default_junctions if j.id not in existing_jnc_ids]
        if missing_jncs:
            db.add_all(missing_jncs)
            db.commit()
            logger.info(f"Seeded {len(missing_jncs)} default junction(s).")

        # 4. Seed Registered Hardware Devices (single batched lookup)
        default_devices = [
            ("ESP32-AMB-01", "Ambulance 01 Cloud/LoRa Unit", DeviceType.ESP32_AMBULANCE, "AMBULANCE", "dev-key-amb-secret-101", None, "AMB-01"),
            ("ESP8266-JNC-01", "Central Avenue Junction Gateway", DeviceType.ESP8266_JUNCTION, "TRAFFIC_JUNCTION", "dev-key-jnc-secret-001", "JNC-01", None),
            ("HOSP-TERM-01", "City Trauma Reception Terminal", DeviceType.HOSPITAL, "HOSPITAL", "dev-key-hosp-secret-201", "JNC-05", None),
            ("OPS-CONSOLE-01", "Operations Command Console", DeviceType.OPERATOR, "OPERATOR", "dev-key-ops-secret-301", None, None),
        ]
        existing_devices = {
            d.hardware_id: d
            for d in db.query(RegisteredDevice).filter(
                RegisteredDevice.hardware_id.in_([row[0] for row in default_devices])
            ).all()
        }
        devices_dirty = False
        for hw_id, name, dev_type, role, dev_key, jnc_id, amb_id in default_devices:
            dev = existing_devices.get(hw_id)
            if not dev:
                db.add(RegisteredDevice(
                    hardware_id=hw_id,
                    name=name,
                    device_type=dev_type,
                    role=role,
                    device_key=dev_key,
                    junction_id=jnc_id,
                    ambulance_id=amb_id,
                    connection_status="ONLINE",
                    health_status="HEALTHY",
                    last_seen_at=utc_now(),
                    is_active=True
                ))
                devices_dirty = True
            else:
                if not dev.name:
                    dev.name = name
                    devices_dirty = True
                if not dev.role or (dev.role == "AMBULANCE" and role != "AMBULANCE"):
                    dev.role = role
                    devices_dirty = True
                if not dev.connection_status:
                    dev.connection_status = "ONLINE"
                    devices_dirty = True
                if not dev.health_status:
                    dev.health_status = "HEALTHY"
                    devices_dirty = True
                if not dev.last_seen_at:
                    dev.last_seen_at = utc_now()
                    devices_dirty = True
        if devices_dirty:
            db.commit()
            logger.info("Default registered multi-device fleet synchronized.")

        # 5. Seed Municipal Receiving Hospitals (single batched lookup)
        default_hospitals = [
            Hospital(
                id="HOSP-01",
                name="City Emergency Trauma Center",
                junction_id="JNC-05",
                latitude=28.6300,
                longitude=77.2300,
                readiness_status=HospitalReadiness.TRAUMA_READY,
                available_icu_beds=12,
                total_icu_beds=16,
                specialties="Trauma Level 1, Neuro Surgery, Severe Resuscitation",
                is_accepting_emergencies=True
            ),
            Hospital(
                id="HOSP-02",
                name="Metro General Hospital",
                junction_id="JNC-02",
                latitude=28.6180,
                longitude=77.2140,
                readiness_status=HospitalReadiness.CAPACITY_NOMINAL,
                available_icu_beds=6,
                total_icu_beds=10,
                specialties="Cardiology, Stroke Unit, Urgent Care",
                is_accepting_emergencies=True
            ),
            Hospital(
                id="HOSP-03",
                name="North Substation Staging Depot",
                junction_id="JNC-03",
                latitude=28.6220,
                longitude=77.2190,
                readiness_status=HospitalReadiness.AMBULATORY_ONLY,
                available_icu_beds=2,
                total_icu_beds=4,
                specialties="Ambulatory Services, First Responder Staging",
                is_accepting_emergencies=True
            ),
        ]
        existing_hosp_ids = {
            row[0] for row in db.query(Hospital.id).filter(Hospital.id.in_([h.id for h in default_hospitals])).all()
        }
        missing_hosps = [h for h in default_hospitals if h.id not in existing_hosp_ids]
        if missing_hosps:
            db.add_all(missing_hosps)
            db.commit()
            logger.info(f"Seeded {len(missing_hosps)} default hospital(s).")
    finally:
        db.close()


def initialize_database_sync():
    """Runs idempotent schema creation, compatibility migration, and initial seeding."""
    logger.info(f"Running RouteX database initialization [env={settings.ENVIRONMENT}]...")
    Base.metadata.create_all(bind=engine)
    ensure_schema_compatibility(raise_on_error=True)
    seed_initial_data()
    logger.info("RouteX startup: Database schema and seed data initialized successfully.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Kick off single-flight DB initialization in the background so Uvicorn binds $PORT immediately
    logger.info(f"Starting RouteX backend service [env={settings.ENVIRONMENT}]...")
    begin_database_initialization(initialize_database_sync, background=True)
    yield
    # Graceful shutdown cleanup
    logger.info("Initiating graceful shutdown of RouteX backend service...")
    try:
        finished = wait_for_init_shutdown(timeout=20.0)
        if finished:
            engine.dispose()
            logger.info("Database engine connection pool disposed cleanly.")
        else:
            logger.warning("Timed out waiting for initialization thread before pool disposal; skipping unsafe dispose.")
    except Exception as e:
        logger.warning(f"Error during database pool cleanup on shutdown: {e}")
    logger.info("RouteX backend service shutdown complete.")


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Backend API and WebSocket Coordination Service for RouteX IoT Emergency Traffic Management",
    lifespan=lifespan
)

class DiagnosticLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())[:8]
        start_time = time.perf_counter()
        try:
            response = await call_next(request)
            duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
            response.headers["X-Request-ID"] = req_id
            # Safe diagnostic logging: never log authorization tokens or passwords
            logger.info(
                f"HTTP [{req_id}] {request.method} {request.url.path} "
                f"status={response.status_code} duration={duration_ms}ms"
            )
            return response
        except Exception as exc:
            duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.error(
                f"HTTP [{req_id}] {request.method} {request.url.path} "
                f"ERROR category={type(exc).__name__} duration={duration_ms}ms"
            )
            raise exc


# Middleware setup
app.add_middleware(DiagnosticLoggingMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount Routers
app.include_router(auth.router, prefix=settings.API_V1_STR)
app.include_router(ambulances.router, prefix=settings.API_V1_STR)
app.include_router(junctions.router, prefix=settings.API_V1_STR)
app.include_router(emergency.router, prefix=settings.API_V1_STR)
app.include_router(hardware.router, prefix=settings.API_V1_STR)
app.include_router(alerts.router, prefix=settings.API_V1_STR)
app.include_router(analytics.router, prefix=settings.API_V1_STR)
app.include_router(reliability.router, prefix=settings.API_V1_STR)
app.include_router(simulation.router, prefix=settings.API_V1_STR)
app.include_router(hospitals.router, prefix=settings.API_V1_STR)
app.include_router(ai.router, prefix=settings.API_V1_STR)




@app.get("/")
def root():
    return {
        "status": "ONLINE",
        "system": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "docs": "/docs",
        "health": "/health"
    }


@app.get("/health")
def health_check():
    """Lightweight HTTP liveness probe; never blocks on DB initialization or queries."""
    init_state = get_database_init_state()
    init_status = init_state["status"]
    is_ready = init_status == "READY"
    db_status = (
        "CONNECTED"
        if is_ready
        else ("INITIALIZING" if init_status in ("PENDING", "INITIALIZING") else "UNREADY")
    )
    payload = {
        "status": "HEALTHY",
        "process": "ALIVE",
        "ready": is_ready,
        "database": db_status,
        "init_status": init_status,
        "system": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "environment": settings.ENVIRONMENT,
        "endpoints": {
            "api": settings.API_V1_STR,
            "ws": "/ws",
            "docs": "/docs",
            "ready": "/ready"
        }
    }
    return JSONResponse(status_code=200, content=payload)


@app.get(f"{settings.API_V1_STR}/health")
def api_health_check():
    return health_check()


@app.get("/ready")
def readiness_check():
    """Reports true readiness only after schema/seed init completes and DB responds."""
    init_state = get_database_init_state()
    init_status = init_state["status"]

    if init_status in ("PENDING", "INITIALIZING"):
        return JSONResponse(
            status_code=503,
            content={
                "status": "INITIALIZING",
                "ready": False,
                "process": "ALIVE",
                "database": "INITIALIZING",
                "environment": settings.ENVIRONMENT,
            }
        )

    if init_status == "FAILED":
        return JSONResponse(
            status_code=503,
            content={
                "status": "UNREADY",
                "ready": False,
                "process": "ALIVE",
                "database": "ERROR",
                "detail": init_state.get("error") or "Database initialization failed",
                "environment": settings.ENVIRONMENT,
            }
        )

    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        return {
            "status": "READY",
            "ready": True,
            "process": "ALIVE",
            "database": "CONNECTED",
            "init_duration_ms": init_state.get("duration_ms"),
            "environment": settings.ENVIRONMENT,
        }
    except Exception as e:
        logger.error(f"Readiness check failed: {type(e).__name__}")
        return JSONResponse(
            status_code=503,
            content={
                "status": "UNREADY",
                "ready": False,
                "process": "ALIVE",
                "database": f"ERROR: {type(e).__name__}",
                "detail": str(e),
                "environment": settings.ENVIRONMENT,
            }
        )


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    # Extract JWT from ?token=... query param or Authorization Bearer header
    token = websocket.query_params.get("token")
    if not token:
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()

    # Validate token with a short-lived DB session (honors test get_db overrides)
    db_dep = websocket.app.dependency_overrides.get(get_db, get_db)
    db_gen = db_dep()
    user = None
    try:
        db = next(db_gen)
        user = verify_jwt_user(token, db)
    except Exception:
        await websocket.close(code=status.WS_1013_TRY_AGAIN_LATER, reason="Service initializing or unavailable")
        return
    finally:
        db_gen.close()

    if not user:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Authentication required")
        return

    await ws_manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            # Echo ping/pong or client keepalive
            if data == "ping":
                await websocket.send_text('{"event": "pong"}')
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception:
        ws_manager.disconnect(websocket)
