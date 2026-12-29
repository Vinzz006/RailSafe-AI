# RailSafe-AI — Integration Status

**Last Updated:** 2026-12-29

---

## 1. End-to-End Architecture

```text
ESP32 Sensors (MQ-2 / MQ-4 / MQ-7)
        |
        v
ESP32 Firmware (BLE GATT Server, 1 Hz JSON + '\n')
        |
        v
Flutter Mobile App (BleService -> SensorReading)
        |
        +---> LocalStorageService (Offline-first)
        +---> FirestoreService (users/{uid}/tests, users/{uid}/alerts)
        +---> TelemetryService (POST /api/telemetry -> RTDB)
        +---> PredictionApiService (POST /predict -> RandomForest)

Station Camera (Webcam / Video / RTSP)
        |
        v
RailGuard_Vision Pipeline (OpenCV -> YOLOv8 -> ByteTrack -> Rules Engine)
        |
        v
AlertManager (JPEG Snapshot + MP4 Rolling-Buffer Clip + SQLite)
        |
        v
Edge Cloud Agent (POST /api/ingest/alerts + agent token)
        |
        v
FastAPI Cloud API (RailGuard_Vision/app/api.py -> Firebase RTDB + Storage)
        |
        v
Flutter Mobile App (RailGuardApiService + WebSocket)
        |
        v
Security Officer Review (PATCH /api/alerts/{id}/review)
```

---

## 2. Module-to-Module Integration Matrix

| Integration Path | Contract Status | Notes |
|---|---|---|
| ESP32 Firmware → `docs/ESP32_PROTOCOL.md` | Aligned | Both reflect 3-channel `mq2_raw`, `mq4_raw`, `mq7_raw` JSON payload, `CMD:PING`, and `CMD:CALIBRATE`. |
| ESP32 Firmware → Flutter `BleService` & `SensorReading` | Verified (Code Audit) | Service/data/cmd UUIDs match identically; Android 12+ permissions present in `AndroidManifest.xml`; MTU 512 + newline framing implemented; `SensorReading` reads `mq2_raw`/`mq4_raw`/`mq7_raw` without fabricating missing channels. |
| Flutter → `PredictionApiService` → `POST /predict` | **PASS (7/7 pytest on `.venv_ml/`)** | Verified with Python 3.10.11 + `scikit-learn==1.6.1`. Original `railsafe_rf_model.pkl` loads cleanly (nominal `0.0103`, zero `1.0000`, anomaly `0.9900`). Auth `401` and validation `422`/`400` verified. |
| Flutter → `TelemetryService` → `POST /api/telemetry` | **PASS (pytest)** | Verified by `RailGuard_Vision/tests/test_telemetry.py` (13/13) and `test_api.py` (single, batch, actual-zero preservation, auth rejection). |
| Live Camera → YOLOv8 (`yolov8n.pt`) → ByteTrack | **Runtime Verified (Webcam[0])** | `RailGuard_Vision/.venv_cv/` loaded `yolov8n.pt` (6.2 MB), opened `WEBCAM[0]` `(480, 640, 3)`, and executed `detect()`/`track()` cleanly. Manual staging of `person`/`backpack`/`handbag`/`suitcase` still recommended. |
| RailGuard Pipeline → `AlertManager` → SQLite | **PASS (pytest + E2E)** | Verified `NORMAL`→`WARNING`→`ALERT`, deduplication, JPEG snapshot (5189B), and MP4 clip (4511B) generation. |
| Edge Agent → `POST /api/ingest/alerts` | **PASS (pytest + E2E)** | Verified idempotency via `event_uid` and constant-time agent token check. |
| FastAPI Cloud API → Flutter `RailGuardApiService` | **PASS (pytest + E2E)** | Verified `/api/alerts`, `/api/alerts/{id}`, `/api/alerts/{id}/snapshot`, `/api/alerts/{id}/review`, CORS headers, and path-traversal protection. |
| Firebase Auth & Rules | Configured (Rules Validated) | `database.rules.json` valid JSON & locked down; `firestore.rules` owner-scoped. Production server requires `FIREBASE_SERVICE_ACCOUNT_JSON`. |
| Physical ESP32 Hardware | Awaiting Hardware | Code ready; physical BLE transmission cannot be verified without connected ESP32 board. |
| Render Cloud Deployment | Awaiting External Config | `render.yaml` configured (`PYTHON_VERSION=3.10.13`); live deployment requires Render account + `FIREBASE_SERVICE_ACCOUNT_JSON` secret. |
