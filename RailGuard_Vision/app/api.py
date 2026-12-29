"""FastAPI Cloud Backend for RailGuard Vision on Render.

Utilizes:
- Firebase Realtime Database for distributed alert persistence (No persistent disk required)
- Firebase Authentication for verified operator role verification (Firebase ID Token)
- Dedicated secret token (RAILGUARD_AGENT_TOKEN) for laptop edge camera ingestion
- Path-traversal safe evidence delivery and WebSocket live push notifications
"""

from __future__ import annotations

import contextlib
import datetime
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Set

import hmac
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Security,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from src.config import SystemConfig, load_config
from src.firebase_service import (
    download_evidence_blob,
    get_firebase_app,
    get_realtime_db,
    upload_evidence_blob,
    verify_firebase_id_token,
)
from src.realtime_database_repository import RealtimeDatabaseAlertRepository
from src.telemetry_repository import RealtimeDatabaseTelemetryRepository

# Configure sanitized logging
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [RAILGUARD_API] %(message)s",
)
logger = logging.getLogger("railguard_api")

# Load configuration
config: SystemConfig = load_config()

# Standard container evidence storage (in /tmp or safe container directory, NOT /var/data)
CONTAINER_EVIDENCE_DIR = Path(tempfile.gettempdir()) / "railguard_evidence"
CONTAINER_SNAPSHOTS_DIR = CONTAINER_EVIDENCE_DIR / "alerts"
CONTAINER_CLIPS_DIR = CONTAINER_EVIDENCE_DIR / "clips"
CONTAINER_SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
CONTAINER_CLIPS_DIR.mkdir(parents=True, exist_ok=True)

# Security bearer scheme
security_scheme = HTTPBearer(auto_error=False)


# ============================================================================
# WebSocket Connection Manager
# ============================================================================
class WebSocketManager:
    """Manages active WebSocket connections for push alert broadcasting."""

    def __init__(self) -> None:
        self.active_connections: Set[WebSocket] = set()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_connections.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self.active_connections.discard(websocket)

    async def broadcast(self, message: Dict[str, Any]) -> None:
        dead_connections = set()
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception:
                dead_connections.add(connection)
        for dead in dead_connections:
            self.active_connections.discard(dead)


ws_manager = WebSocketManager()


# ============================================================================
# Lazy Repository Access
# ============================================================================
_repository_instance: Optional[RealtimeDatabaseAlertRepository] = None
_telemetry_repo_instance: Optional[RealtimeDatabaseTelemetryRepository] = None


def get_repository() -> RealtimeDatabaseAlertRepository:
    """Lazily initialize and return the Realtime Database alert repository instance."""
    global _repository_instance
    if _repository_instance is None:
        try:
            get_firebase_app(config.firebase)
            _repository_instance = RealtimeDatabaseAlertRepository(
                base_path=config.firebase.rtdb_alerts_path
            )
        except Exception as e:
            logger.error("Failed to connect to Firebase Realtime Database: %s", e)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Firebase Realtime Database persistence layer is unavailable. Check server configuration.",
            )
    return _repository_instance


def get_telemetry_repository() -> RealtimeDatabaseTelemetryRepository:
    """Lazily initialize and return the Realtime Database telemetry repository instance."""
    global _telemetry_repo_instance
    if _telemetry_repo_instance is None:
        try:
            get_firebase_app(config.firebase)
            _telemetry_repo_instance = RealtimeDatabaseTelemetryRepository(
                base_path="railguard"
            )
        except Exception as e:
            logger.error("Failed to connect to Firebase Realtime Database for telemetry: %s", e)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Firebase Realtime Database telemetry layer is unavailable. Check server configuration.",
            )
    return _telemetry_repo_instance


# ============================================================================
# Application Lifespan
# ============================================================================
@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    logger.info("RailGuard Vision Cloud API initialized (Render Free / Realtime Database Mode).")
    logger.info("Project ID: %s", config.firebase.project_id)
    logger.info("Database URL: %s", config.firebase.database_url)
    logger.info("Alerts Path: %s", config.firebase.rtdb_alerts_path)
    # Attempt non-blocking background initialization of Firebase
    try:
        get_firebase_app(config.firebase)
    except Exception as e:
        logger.warning("Firebase Admin initialization deferred: %s", e)
    yield
    logger.info("RailGuard Vision Cloud API shutting down.")


app = FastAPI(
    title="RailGuard Vision API",
    version=config.app.version,
    description="Early-warning unattended luggage screening assistance API with Firebase Realtime Database persistence.",
    lifespan=lifespan,
)

# Determine allowed CORS origins from security configuration
cors_origins: List[str] = config.security.cors_allowed_origins
logger.info("Configured CORS allowed origins: %s", cors_origins)

# Enable secure CORS middleware for Flutter web and mobile
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Accept",
        "Origin",
        "X-Requested-With",
        "Access-Control-Request-Method",
        "Access-Control-Request-Headers",
    ],
    expose_headers=["Content-Length", "Content-Disposition"],
    max_age=86400,
)


def _apply_cors_headers(headers: Dict[str, str], request: Request) -> None:
    """Ensure permitted origins receive CORS headers even on error responses."""
    origin = request.headers.get("origin")
    if origin and (origin in cors_origins or "*" in cors_origins):
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
        headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, PUT, DELETE, OPTIONS"
        headers["Access-Control-Allow-Headers"] = (
            "Authorization, Content-Type, Accept, Origin, X-Requested-With, "
            "Access-Control-Request-Method, Access-Control-Request-Headers"
        )


@app.exception_handler(HTTPException)
async def custom_http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    """Ensure HTTP exceptions (401, 403, 404, 500) include proper CORS headers."""
    headers = dict(exc.headers or {})
    _apply_cors_headers(headers, request)
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=headers,
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch unhandled server exceptions, log safely, and return 500 with CORS headers."""
    logger.exception("Unhandled server exception on %s %s: %s", request.method, request.url.path, exc)
    headers: Dict[str, str] = {}
    _apply_cors_headers(headers, request)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "An internal server error occurred. Check server logs for details."},
        headers=headers,
    )


# ============================================================================
# Authentication Dependencies
# ============================================================================
def verify_firebase_operator(
    credentials: Optional[HTTPAuthorizationCredentials] = Security(security_scheme),
) -> Dict[str, Any]:
    """Verify Firebase ID token for mobile operators and screening officers (Header Bearer only)."""
    if not credentials or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication token. Please provide a Bearer Firebase ID token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    raw_token = credentials.credentials.strip()

    # Allow development / demo token bypass if explicitly enabled (strictly forbidden in production)
    is_production = os.getenv("RENDER") is not None or os.getenv("ENVIRONMENT", "").lower() == "production"
    if config.firebase.allow_dev_auth_bypass and not is_production and raw_token in (
        "DEMO_OFFICER_TOKEN",
        "dev-test-token",
        "test-operator-token",
        config.security.api_token,
    ):
        return {
            "uid": "dev-operator-uid",
            "email": "operator@railsafe.local",
            "name": "Screening Operator",
            "role": "operator",
        }

    try:
        decoded_claims = verify_firebase_id_token(
            token=raw_token,
            allow_dev_bypass=config.firebase.allow_dev_auth_bypass,
        )
        return decoded_claims
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Authentication failed: {str(e)}",
            headers={"WWW-Authenticate": "Bearer"},
        )


def verify_firebase_operator_media(
    credentials: Optional[HTTPAuthorizationCredentials] = Security(security_scheme),
    token_query: Optional[str] = Query(None, alias="token"),
) -> Dict[str, Any]:
    """Verify Firebase ID token for media streaming endpoints supporting header or URL token."""
    raw_token = None
    if credentials and credentials.credentials:
        raw_token = credentials.credentials.strip()
    elif token_query and token_query.strip():
        raw_token = token_query.strip()

    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication token. Please provide a Bearer Firebase ID token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    is_production = os.getenv("RENDER") is not None or os.getenv("ENVIRONMENT", "").lower() == "production"
    if config.firebase.allow_dev_auth_bypass and not is_production and raw_token in (
        "DEMO_OFFICER_TOKEN",
        "dev-test-token",
        "test-operator-token",
        config.security.api_token,
    ):
        return {
            "uid": "dev-operator-uid",
            "email": "operator@railsafe.local",
            "name": "Screening Operator",
            "role": "operator",
        }

    try:
        decoded_claims = verify_firebase_id_token(
            token=raw_token,
            allow_dev_bypass=config.firebase.allow_dev_auth_bypass,
        )
        return decoded_claims
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Authentication failed: {str(e)}",
            headers={"WWW-Authenticate": "Bearer"},
        )


def verify_agent_token(
    credentials: Optional[HTTPAuthorizationCredentials] = Security(security_scheme),
) -> str:
    """Verify dedicated secret token for station laptop camera ingestion agent via Bearer header."""
    if not credentials or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Invalid camera ingestion agent token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    provided_token = credentials.credentials.strip()
    expected_agent = (config.security.agent_token or "").strip()

    if (
        not provided_token
        or not expected_agent
        or not hmac.compare_digest(provided_token, expected_agent)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Invalid camera ingestion agent token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return provided_token


# ============================================================================
# Pydantic Schemas
# ============================================================================
class ReviewUpdateRequest(BaseModel):
    review_status: str = Field(..., description="'verified' or 'false_alarm'")


class ClearAlertRequest(BaseModel):
    camera_id: str
    track_id: int
    cleared_timestamp: str
    event_uid: Optional[str] = None


class AlertResponse(BaseModel):
    id: Any
    event_uid: str
    timestamp: str
    camera_id: str
    track_id: int
    object_class: str
    event_duration: float
    reason: str
    snapshot_url: str
    clip_url: Optional[str] = None
    review_status: str
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[str] = None
    cleared_timestamp: Optional[str] = None
    created_at: Optional[str] = None
    disclaimer: str = (
        "FOR HUMAN REVIEW ONLY — Does not detect explosives or narcotics. Verify physical context."
    )


def serialize_rtdb_alert(doc_data: Dict[str, Any]) -> AlertResponse:
    """Serialize Realtime Database alert data into standardized AlertResponse model."""
    doc_id = doc_data.get("id") or doc_data.get("event_uid", "")
    snap_url = doc_data.get("snapshot_url") or f"/api/alerts/{doc_id}/snapshot"
    clip_url = doc_data.get("clip_url") or (f"/api/alerts/{doc_id}/clip" if doc_data.get("clip_key") else None)

    track_id_raw = doc_data.get("track_id")
    track_id = 0
    if track_id_raw is not None:
        try:
            track_id = int(track_id_raw)
        except (ValueError, TypeError):
            track_id = 0

    duration_raw = doc_data.get("event_duration")
    duration = 0.0
    if duration_raw is not None:
        try:
            duration = float(duration_raw)
        except (ValueError, TypeError):
            duration = 0.0

    return AlertResponse(
        id=doc_id,
        event_uid=str(doc_data.get("event_uid") or doc_id),
        timestamp=str(doc_data.get("timestamp") or ""),
        camera_id=str(doc_data.get("camera_id") or "CAM-01"),
        track_id=track_id,
        object_class=str(doc_data.get("object_class") or "luggage"),
        event_duration=duration,
        reason=str(doc_data.get("reason") or "Unattended luggage detected"),
        snapshot_url=snap_url,
        clip_url=clip_url,
        review_status=str(doc_data.get("review_status") or "unreviewed"),
        reviewed_by=doc_data.get("reviewed_by"),
        reviewed_at=doc_data.get("reviewed_at"),
        cleared_timestamp=doc_data.get("cleared_timestamp"),
        created_at=doc_data.get("created_at"),
    )


# Backward compatibility alias
serialize_firestore_alert = serialize_rtdb_alert


# ============================================================================
# Safe Evidence Path Validation
# ============================================================================
def validate_safe_evidence_path(filepath_str: str) -> Path:
    """Ensure evidence path exists and is confined to the safe container directory."""
    raw_path = Path(filepath_str)
    if not raw_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Evidence file not found on cloud storage.",
        )

    resolved = raw_path.resolve()
    try:
        resolved.relative_to(CONTAINER_EVIDENCE_DIR.resolve())
    except ValueError:
        logger.warning("Traversal attempt blocked on evidence: %s", filepath_str)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: Path outside permitted storage boundaries.",
        )
    return resolved


# ============================================================================
# Health & Status Endpoints
# ============================================================================
@app.get("/", tags=["System"])
def root_info() -> Dict[str, Any]:
    """Public service discovery and root endpoint."""
    return {
        "service": "RailGuard Vision Cloud Backend",
        "version": config.app.version,
        "status": "online",
        "persistence": "Firebase Realtime Database",
        "database_url": config.firebase.database_url,
        "endpoints": {
            "health": "/health",
            "readiness": "/ready",
            "alerts": "/api/alerts",
            "docs": "/docs",
        },
        "disclaimer": config.app.disclaimer,
    }


@app.get("/health", tags=["System"])
def health_check() -> Dict[str, Any]:
    """Lightweight health check for Render process monitoring (Independent of Realtime Database)."""
    return {
        "status": "healthy",
        "service": "RailGuard Vision Cloud Backend",
        "version": config.app.version,
        "persistence": "Firebase Realtime Database",
        "disclaimer": config.app.disclaimer,
    }


@app.get("/ready", tags=["System"])
def readiness_check(
    repo: RealtimeDatabaseAlertRepository = Depends(get_repository),
    telemetry_repo: RealtimeDatabaseTelemetryRepository = Depends(get_telemetry_repository),
) -> Dict[str, Any]:
    """Public readiness check confirming Realtime Database accessibility without disclosing secrets."""
    alert_ready = repo.check_readiness()
    telemetry_ready = telemetry_repo.check_readiness()
    if not alert_ready or not telemetry_ready:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Firebase Realtime Database unavailable.",
        )
    return {
        "status": "ready",
        "rtdb_connected": True,
        "telemetry_rtdb_connected": True,
        "project_id": config.firebase.project_id,
        "database_url": config.firebase.database_url,
        "alerts_path": config.firebase.rtdb_alerts_path,
        "telemetry_path": "railguard/telemetry",
    }


# ============================================================================
# Ingestion Endpoints (Station Laptop -> Cloud)
# ============================================================================
@app.post(
    "/api/ingest/alerts",
    tags=["Ingestion"],
    status_code=status.HTTP_201_CREATED,
)
async def ingest_alert(
    event_uid: str = Form(...),
    timestamp: str = Form(...),
    camera_id: str = Form(...),
    track_id: int = Form(...),
    object_class: str = Form(...),
    event_duration: float = Form(...),
    reason: str = Form(...),
    snapshot: UploadFile = File(...),
    clip: Optional[UploadFile] = File(None),
    _token: str = Depends(verify_agent_token),
    repo: RealtimeDatabaseAlertRepository = Depends(get_repository),
) -> Dict[str, Any]:
    """Ingest an alert and evidence from the station laptop into Firebase Realtime Database.
    
    Guaranteed idempotent using event_uid as document key.
    """
    if not event_uid or len(event_uid) < 4:
        raise HTTPException(status_code=400, detail="Invalid event_uid.")
    if track_id < 0 or event_duration < 0:
        raise HTTPException(status_code=400, detail="Invalid track_id or event_duration.")

    # 1. Check for duplicate upload (Idempotency)
    existing = repo.get_alert(event_uid)
    if existing:
        logger.info("Alert %s already exists in Realtime Database. Suppressing duplicate insert.", event_uid)
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "status": "already_exists",
                "alert_id": event_uid,
                "event_uid": event_uid,
                "message": "Event previously ingested. Duplicate suppressed.",
            },
        )

    # 2. Validate snapshot image
    if not snapshot.content_type or not snapshot.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="Snapshot must be a valid image file.")

    safe_cam = re.sub(r"[^a-zA-Z0-9_\-]", "_", camera_id)
    safe_uid = re.sub(r"[^a-zA-Z0-9_\-]", "_", event_uid)

    # Save snapshot in safe container storage
    snap_bytes = await snapshot.read()
    if len(snap_bytes) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Snapshot file exceeds 10MB limit.")

    snap_filename = f"snap_{safe_cam}_{safe_uid}.jpg"
    snap_dest = CONTAINER_SNAPSHOTS_DIR / snap_filename
    with open(snap_dest, "wb") as f:
        f.write(snap_bytes)

    # Persist snapshot to Cloud Storage when Firebase Storage is available
    upload_evidence_blob(
        f"alerts/{snap_filename}",
        snap_bytes,
        content_type="image/jpeg",
        config=config.firebase,
    )

    clip_filename: Optional[str] = None
    if clip is not None and clip.filename:
        clip_bytes = await clip.read()
        if len(clip_bytes) > 30 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Clip file exceeds 30MB limit.")
        ext = ".mp4" if "mp4" in (clip.content_type or "") or clip.filename.endswith(".mp4") else ".avi"
        clip_filename = f"clip_{safe_cam}_{safe_uid}{ext}"
        clip_dest = CONTAINER_CLIPS_DIR / clip_filename
        with open(clip_dest, "wb") as f:
            f.write(clip_bytes)

        # Persist clip to Cloud Storage when Firebase Storage is available
        clip_mime = "video/mp4" if ext == ".mp4" else "video/x-msvideo"
        upload_evidence_blob(
            f"clips/{clip_filename}",
            clip_bytes,
            content_type=clip_mime,
            config=config.firebase,
        )

    # 3. Create document in Firebase Realtime Database
    doc_data = {
        "event_uid": event_uid,
        "timestamp": timestamp,
        "camera_id": camera_id,
        "track_id": track_id,
        "object_class": object_class,
        "event_duration": event_duration,
        "reason": reason,
        "snapshot_key": snap_filename,
        "snapshot_url": f"/api/alerts/{event_uid}/snapshot",
        "clip_key": clip_filename,
        "clip_url": f"/api/alerts/{event_uid}/clip" if clip_filename else None,
        "review_status": "unreviewed",
        "cleared_timestamp": None,
    }

    doc_id, created = repo.create_or_update_alert(doc_data)

    # Broadcast new alert to connected mobile clients
    created_alert = repo.get_alert(doc_id)
    if created_alert:
        await ws_manager.broadcast({
            "event": "new_alert",
            "alert": serialize_rtdb_alert(created_alert).model_dump(),
        })

    logger.info("Alert %s successfully ingested into Realtime Database.", doc_id)
    return {
        "status": "created",
        "alert_id": doc_id,
        "event_uid": event_uid,
        "message": "Alert successfully recorded in Firebase Realtime Database.",
    }


@app.post("/api/ingest/alerts/clear", tags=["Ingestion"])
async def ingest_alert_cleared(
    req: ClearAlertRequest,
    _token: str = Depends(verify_agent_token),
    repo: RealtimeDatabaseAlertRepository = Depends(get_repository),
) -> Dict[str, Any]:
    """Update Realtime Database when luggage is retrieved or moved on the platform."""
    rows = repo.update_cleared_timestamp(
        camera_id=req.camera_id,
        track_id=req.track_id,
        cleared_timestamp=req.cleared_timestamp,
    )
    if rows > 0:
        await ws_manager.broadcast({
            "event": "alert_cleared",
            "camera_id": req.camera_id,
            "track_id": req.track_id,
            "cleared_timestamp": req.cleared_timestamp,
        })
    return {"status": "success", "rows_updated": rows}


# ============================================================================
# Mobile & Operator Alert Endpoints (Flutter Client)
# ============================================================================
@app.get("/api/alerts", tags=["Alerts"], response_model=List[AlertResponse])
def get_alerts(
    limit: int = Query(50, ge=1, le=500),
    unreviewed_only: bool = Query(False),
    status_filter: Optional[str] = Query(None, alias="status"),
    _user: Dict[str, Any] = Depends(verify_firebase_operator),
    repo: RealtimeDatabaseAlertRepository = Depends(get_repository),
) -> List[AlertResponse]:
    """Retrieve security alerts from Firebase Realtime Database."""
    if status_filter and status_filter.lower() in ("all", ""):
        status_filter = None
    elif status_filter and status_filter not in ("verified", "false_alarm", "unreviewed"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid status filter '{status_filter}'. Supported values: 'verified', 'false_alarm', 'unreviewed'.",
        )

    try:
        docs = repo.list_alerts(limit=limit, review_status=status_filter, unreviewed_only=unreviewed_only)
        alerts: List[AlertResponse] = []
        for d in docs:
            try:
                alerts.append(serialize_rtdb_alert(d))
            except Exception as item_err:
                logger.warning("Skipping malformed alert in list_alerts: %s", item_err)
        return alerts
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to query alerts from Realtime Database in /api/alerts: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve alerts from persistence layer.",
        )


@app.get("/api/alerts/{alert_id}", tags=["Alerts"], response_model=AlertResponse)
def get_alert_detail(
    alert_id: str,
    _user: Dict[str, Any] = Depends(verify_firebase_operator),
    repo: RealtimeDatabaseAlertRepository = Depends(get_repository),
) -> AlertResponse:
    """Retrieve single alert details from Firebase Realtime Database."""
    doc = repo.get_alert(alert_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Alert not found.")
    return serialize_rtdb_alert(doc)


@app.patch("/api/alerts/{alert_id}/review", tags=["Alerts"], response_model=AlertResponse)
@app.post("/api/alerts/{alert_id}/review", tags=["Alerts"], response_model=AlertResponse)
async def update_alert_review(
    alert_id: str,
    req: ReviewUpdateRequest,
    user: Dict[str, Any] = Depends(verify_firebase_operator),
    repo: RealtimeDatabaseAlertRepository = Depends(get_repository),
) -> AlertResponse:
    """Record operator verification or false-alarm review with reviewer UID audit."""
    if req.review_status not in ("verified", "false_alarm"):
        raise HTTPException(
            status_code=400,
            detail="review_status must be either 'verified' or 'false_alarm'.",
        )

    operator_uid = user.get("uid", "operator")
    success = repo.update_review_status(
        alert_id=alert_id,
        review_status=req.review_status,
        reviewed_by=operator_uid,
    )
    if not success:
        raise HTTPException(status_code=404, detail="Alert not found.")

    updated_doc = repo.get_alert(alert_id)
    assert updated_doc is not None

    await ws_manager.broadcast({
        "event": "alert_reviewed",
        "alert_id": alert_id,
        "review_status": req.review_status,
        "reviewed_by": operator_uid,
    })

    return serialize_rtdb_alert(updated_doc)


@app.get("/api/alerts/stats/false-alarm-rate", tags=["Alerts"])
def get_false_alarm_rate(
    _user: Dict[str, Any] = Depends(verify_firebase_operator),
    repo: RealtimeDatabaseAlertRepository = Depends(get_repository),
) -> Dict[str, Any]:
    """Retrieve false alarm rate computed from Realtime Database operator reviews."""
    rate, total, false_alarms = repo.get_false_alarm_rate()
    return {
        "false_alarm_rate": rate,
        "total_reviewed": total,
        "false_alarms": false_alarms,
        "note": "Rate is computed strictly from operator reviews.",
    }


# ============================================================================
# Evidence Streaming Endpoints
# ============================================================================
@app.get("/api/alerts/{alert_id}/snapshot", tags=["Evidence"])
def get_alert_snapshot(
    alert_id: str,
    _user: Dict[str, Any] = Depends(verify_firebase_operator_media),
    repo: RealtimeDatabaseAlertRepository = Depends(get_repository),
) -> Response:
    """Retrieve verified JPEG snapshot evidence for an alert."""
    doc = repo.get_alert(alert_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Alert not found.")

    snap_key = doc.get("snapshot_key")
    if not snap_key or ".." in snap_key or snap_key.startswith("/"):
        raise HTTPException(status_code=404, detail="No snapshot registered for this alert.")

    snap_file = CONTAINER_SNAPSHOTS_DIR / snap_key
    if snap_file.is_file():
        safe_file = validate_safe_evidence_path(str(snap_file))
        return FileResponse(
            path=safe_file,
            media_type="image/jpeg",
            filename=safe_file.name,
        )

    # Check Firebase Storage if ephemeral container cache is missing
    blob_bytes = download_evidence_blob(f"alerts/{snap_key}", config=config.firebase)
    if blob_bytes:
        try:
            snap_file.write_bytes(blob_bytes)
        except Exception:
            pass
        return Response(content=blob_bytes, media_type="image/jpeg")

    raise HTTPException(status_code=404, detail="Evidence file not found on storage.")


@app.get("/api/alerts/{alert_id}/clip", tags=["Evidence"])
def get_alert_clip(
    alert_id: str,
    _user: Dict[str, Any] = Depends(verify_firebase_operator_media),
    repo: RealtimeDatabaseAlertRepository = Depends(get_repository),
) -> Response:
    """Retrieve contextual MP4 video clip for an alert."""
    doc = repo.get_alert(alert_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Alert not found.")

    clip_key = doc.get("clip_key")
    if not clip_key or ".." in clip_key or clip_key.startswith("/"):
        raise HTTPException(status_code=404, detail="No video clip available for this alert.")

    clip_file = CONTAINER_CLIPS_DIR / clip_key
    if clip_file.is_file():
        safe_file = validate_safe_evidence_path(str(clip_file))
        media_type = "video/mp4" if safe_file.suffix.lower() == ".mp4" else "video/x-msvideo"
        return FileResponse(
            path=safe_file,
            media_type=media_type,
            filename=safe_file.name,
        )

    # Check Firebase Storage if ephemeral container cache is missing
    blob_bytes = download_evidence_blob(f"clips/{clip_key}", config=config.firebase)
    if blob_bytes:
        try:
            clip_file.write_bytes(blob_bytes)
        except Exception:
            pass
        media_type = "video/mp4" if clip_key.endswith(".mp4") else "video/x-msvideo"
        return Response(content=blob_bytes, media_type=media_type)

    raise HTTPException(status_code=404, detail="Video clip evidence not found on storage.")


# ============================================================================
# Real-Time WebSocket Endpoint
# ============================================================================
@app.websocket("/api/ws/alerts")
async def websocket_alerts_endpoint(
    websocket: WebSocket,
    token: Optional[str] = Query(None),
) -> None:
    """WebSocket endpoint for real-time alert pushes to mobile apps."""
    if not token:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    try:
        verify_firebase_id_token(token, allow_dev_bypass=config.firebase.allow_dev_auth_bypass)
    except Exception:
        # Check if matches agent token or static dev token (constant-time, dev token blocked in production)
        is_production = os.getenv("RENDER") is not None or os.getenv("ENVIRONMENT", "").lower() == "production"
        agent_tok = (config.security.agent_token or "").strip()
        api_tok = (config.security.api_token or "").strip()
        valid_agent = (
            bool(agent_tok)
            and (not is_production or agent_tok != "dev-agent-token-change-in-production")
            and hmac.compare_digest(token, agent_tok)
        )
        valid_api = (
            bool(api_tok)
            and not is_production
            and api_tok != "dev-railguard-token-change-in-production"
            and hmac.compare_digest(token, api_tok)
        )
        if not (valid_agent or valid_api):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

    await ws_manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception:
        ws_manager.disconnect(websocket)



# ============================================================================
# Sensor Telemetry Endpoints (ESP32 Physical Gas Telemetry -> Cloud RTDB)
# ============================================================================
@app.post("/api/telemetry", tags=["Telemetry"], status_code=status.HTTP_201_CREATED)
@app.post("/telemetry", tags=["Telemetry"], status_code=status.HTTP_201_CREATED)
async def ingest_telemetry(
    request: Request,
    user: Dict[str, Any] = Depends(verify_firebase_operator),
    repo: RealtimeDatabaseTelemetryRepository = Depends(get_telemetry_repository),
) -> Dict[str, Any]:
    """Ingest a single physical sensor telemetry frame or a batch of frames into RTDB.
    
    Protected by operator Firebase ID token (Authentication header).
    Machine-to-machine agent token is strictly rejected here.
    """
    try:
        body = await request.json()
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {e}")

    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Telemetry payload must be a JSON object.")

    try:
        # Check if batch ingestion
        if "readings" in body and isinstance(body["readings"], list):
            saved_list = repo.ingest_batch(body["readings"])
            return {
                "status": "ok",
                "count": len(saved_list),
                "readings": saved_list,
                "message": f"Successfully ingested {len(saved_list)} telemetry frames.",
            }
        else:
            saved = repo.ingest_reading(body)
            return {
                "status": "ok",
                "count": 1,
                "reading": saved,
                "message": "Telemetry frame successfully recorded in Realtime Database.",
            }
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to ingest telemetry into Realtime Database: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to record telemetry into persistence layer.",
        )


@app.get("/api/telemetry/latest", tags=["Telemetry"])
@app.get("/telemetry/latest", tags=["Telemetry"])
def get_latest_telemetry(
    device_id: str = Query(..., min_length=1, max_length=64),
    user: Dict[str, Any] = Depends(verify_firebase_operator),
    repo: RealtimeDatabaseTelemetryRepository = Depends(get_telemetry_repository),
) -> Dict[str, Any]:
    """Retrieve the latest known physical sensor reading for a specific device."""
    reading = repo.get_latest_reading(device_id)
    if not reading:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No telemetry readings found for device '{device_id}'.",
        )
    return {
        "status": "ok",
        "device_id": device_id,
        "reading": reading,
    }


@app.get("/api/telemetry", tags=["Telemetry"])
@app.get("/telemetry", tags=["Telemetry"])
def get_telemetry_history(
    device_id: str = Query(..., min_length=1, max_length=64),
    limit: int = Query(50, ge=1, le=500),
    user: Dict[str, Any] = Depends(verify_firebase_operator),
    repo: RealtimeDatabaseTelemetryRepository = Depends(get_telemetry_repository),
) -> Dict[str, Any]:
    """Retrieve bounded telemetry history for a device, ordered newest-first."""
    readings = repo.get_history(device_id, limit=limit)
    return {
        "status": "ok",
        "device_id": device_id,
        "count": len(readings),
        "readings": readings,
    }


# ============================================================================
# Telemetry ML Inference (/predict)
# ============================================================================
_rf_model = None
_rf_model_loaded = False


def _get_rf_model():
    global _rf_model, _rf_model_loaded
    if not _rf_model_loaded:
        candidates = [
            Path(__file__).parent.parent / "models" / "railsafe_rf_model.pkl",
            Path(__file__).parent.parent.parent / "railsafe_rf_model.pkl",
            Path("models/railsafe_rf_model.pkl"),
            Path("railsafe_rf_model.pkl"),
        ]
        for p in candidates:
            if p.is_file():
                try:
                    import pickle
                    with open(p, "rb") as f:
                        _rf_model = pickle.load(f)
                    _rf_model_loaded = True
                    logger.info("Loaded Random Forest model from %s", p)
                    break
                except Exception as e:
                    logger.warning("Failed to load model from %s: %s", p, e)
        if not _rf_model_loaded:
            _rf_model_loaded = True
    return _rf_model


@app.post("/predict", tags=["Inference"])
@app.post("/api/predict", tags=["Inference"])
async def predict_telemetry(
    request: Request,
    user: Dict[str, Any] = Depends(verify_firebase_operator),
) -> Dict[str, Any]:
    """Run ML Random Forest prediction on physical sensor telemetry peaks.
    
    Protected by operator Firebase ID token.
    """
    try:
        body = await request.json()
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {e}")

    device_id = str(body.get("deviceId") or body.get("device_id") or "UNKNOWN")
    sequence = int(body.get("sequence") or 0)
    sensors = body.get("sensors") or {}

    def _extract_sensor_value(sensor_map: Dict[str, Any], *keys: str) -> float:
        for k in keys:
            if k in sensor_map and sensor_map[k] is not None:
                raw = sensor_map[k]
                if isinstance(raw, dict) and "value" in raw:
                    val = float(raw["value"])
                else:
                    val = float(raw)
                if val < 0.0 or val > 100000.0:
                    raise ValueError(
                        f"Sensor '{k}' value {val} out of physically reasonable bounds (0 - 100000)."
                    )
                return val
        return 0.0

    try:
        mq2 = _extract_sensor_value(sensors, "mq2_raw", "mq2", "sensor_1")
        mq4 = _extract_sensor_value(sensors, "mq4_raw", "mq4", "sensor_2")
        mq7 = _extract_sensor_value(sensors, "mq7_raw", "mq7", "sensor_3")
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid numeric sensor values: {e}")

    model = _get_rf_model()
    if model is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Machine learning model is not ready or failed to initialize.",
        )

    import pandas as pd
    import numpy as np

    feature_df = pd.DataFrame(
        [[mq2, mq4, mq7]],
        columns=["mq2_raw", "mq4_raw", "mq7_raw"],
        dtype=np.float64,
    )
    probs = model.predict_proba(feature_df)[0]
    anomaly_prob = float(probs[0])
    normal_prob = float(probs[1])

    is_anomaly = anomaly_prob >= 0.5
    prediction = "anomaly" if is_anomaly else "nominal"
    raw_label = "anomaly_synthetic" if is_anomaly else "normal_synthetic"
    confidence = float(max(anomaly_prob, normal_prob) * 100.0)

    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return {
        "deviceId": device_id,
        "sequence": sequence,
        "prediction": prediction,
        "label": raw_label,
        "anomalyScore": round(anomaly_prob, 4),
        "normalScore": round(normal_prob, 4),
        "confidence": round(confidence, 1),
        "reviewRequired": is_anomaly,
        "modelVersion": "1.0.0",
        "inferenceTimestamp": now_iso,
        "inputFeatures": {"mq2_raw": mq2, "mq4_raw": mq4, "mq7_raw": mq7},
        "userId": user.get("uid", "operator"),
        "disclaimer": (
            "Research-oriented screening assistance only. Does not confirm explosives, "
            "narcotics, or prohibited substances."
        ),
    }


# ============================================================================
# Entry Point
# ============================================================================
if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", 8000))
    logger.info("Starting RailGuard Vision Cloud Backend on 0.0.0.0:%d", port)
    uvicorn.run("app.api:app", host="0.0.0.0", port=port, reload=False)
