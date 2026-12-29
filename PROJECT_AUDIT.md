# RailSafe-AI — Repository Audit Report

**Audit Date:** 2026-12-29
**Workspace:** `c:\Users\omesh\Downloads\RailSafe-AI`
**Active Mobile Framework:** Flutter (`lib/`, `pubspec.yaml`, `android/`) — *No `mobile-expo/` directory exists in this workspace.*

---

## 1. Executive Summary

RailSafe-AI is an existing multi-module railway safety, screening-assistance, surveillance, and IoT prototype with substantial code already implemented across Flutter, Python (FastAPI, OpenCV, YOLOv8, ByteTrack, Streamlit, scikit-learn), Firebase, and ESP32 Arduino firmware.

### Mobile Migration Status (Important)
- **Checked for `mobile-expo/` or React Native Expo implementation:** **NOT FOUND** in the opened workspace.
- **Actual mobile implementation:** Flutter (`pubspec.yaml`, `lib/` with 41+ Dart files, `android/`, `ios/`, `test/` with 4 test files).
- **Decision:** In accordance with repository rules, no competing React Native app is created and the Flutter migration is **not** claimed as complete. Development and verification continue on the existing Flutter codebase.

---

## 2. Module Inventory

| Module | Path | Role | Status |
|---|---|---|---|
| Flutter Mobile App | `lib/`, `android/`, `pubspec.yaml` | Officer mobile app (Auth, Dashboard, BLE, Live Monitoring, RailGuard Alerts, Settings) | Substantially implemented |
| RailGuard Vision | `RailGuard_Vision/` | Primary CV pipeline (YOLOv8 + ByteTrack + 3-state rules + evidence + Streamlit + FastAPI Cloud API + RTDB) | Substantially implemented (bugs found) |
| Standalone ML Backend | `railsafe_backend/` | FastAPI Random Forest `/predict` & `/health` microservice | Implemented (duplicates `/predict` in `RailGuard_Vision/app/api.py`) |
| Legacy Vision Prototype | `railway_luggage_detection/` | Earlier USB webcam OpenCV HUD + Streamlit prototype | Working standalone prototype (duplicates `RailGuard_Vision/`) |
| ESP32 Firmware | `firmware/railsafe_esp32_firmware.ino` | BLE GATT server reading MQ-2, MQ-4, MQ-7 on ADC1 | Implemented (protocol doc drift + missing `CMD:CALIBRATE`) |
| Documentation | `docs/ESP32_PROTOCOL.md` | BLE protocol specification | Outdated (still shows 2-channel `sensor_1`/`sensor_2`) |
| Firebase Rules | `firestore.rules`, `database.rules.json` | Cloud access control rules | Properly locked down |
| Root ML Model | `railsafe_rf_model.pkl` | 100-tree RandomForestClassifier (~1.4 MB) | Present (also copied in `railsafe_backend/models/` and `RailGuard_Vision/models/`) |

---

## 3. Completed Features

- **Flutter Mobile App (`lib/`):**
  - Full screen suite: Splash, Login, Register, Dashboard, Device Connection, Live Monitoring, Test Result, Test History & Detail, Alerts, RailGuard Alert Detail, Settings.
  - BLE service (`ble_service.dart`) with GATT UUID configuration, MTU negotiation, packet framing, and demo simulation separation (`simulation_service.dart`).
  - `SensorReading` model correctly parses 3-channel hardware telemetry (`mq2_raw`, `mq4_raw`, `mq7_raw`) without fabricating missing hardware channels.
  - Offline-first local storage (`local_storage_service.dart`) + Firestore sync (`firestore_service.dart`).
  - Cloud API clients: `prediction_api_service.dart`, `railguard_api_service.dart`, `telemetry_service.dart` (with `TelemetrySyncQueue`).
- **RailGuard Vision (`RailGuard_Vision/`):**
  - `src/detector.py`: Ultralytics YOLOv8 + ByteTrack for `person`, `backpack`, `handbag`, `suitcase`.
  - `src/tracker.py`: Persistent track state, centroid history, owner association, dropout grace period, overlay drawing.
  - `src/rules.py`: Deterministic 3-state machine (`NORMAL` → `WARNING` → `ALERT`), restricted zone support, owner return / bag moved clearing, loitering context flag.
  - `src/alerts.py`: Snapshot + MP4 rolling-buffer clip generation and duplicate-alert suppression.
  - `src/db.py`, `src/realtime_database_repository.py`, `src/telemetry_repository.py`: Persistence layers.
  - `app/api.py`: Full FastAPI Cloud API (health, readiness, idempotent alert ingest, alert list/detail/review, evidence snapshot/clip streaming with path-traversal guard, WebSocket alerts, telemetry ingest/history, `/predict`).
  - `app/dashboard.py`: Streamlit Operator Console with mandatory human-review disclaimer banner.
  - `render.yaml`: Render Free Tier deployment configuration.
- **Firebase Security Rules:**
  - `database.rules.json`: Completely locked down (`.read: false`, `.write: false`) for Admin-SDK-only access.
  - `firestore.rules`: Owner-scoped `users/{userId}` subcollections; authenticated read-only `railguard_alerts`.

---

## 4. Bugs, Defects & Incomplete Implementations Found

### Critical Bugs
1. **`RailGuard_Vision/app/api.py` line 1048 — Missing `import datetime`:**
   `predict_telemetry()` calls `datetime.datetime.now(datetime.timezone.utc).isoformat()`, raising `NameError: name 'datetime' is not defined` on every `POST /predict` or `POST /api/predict` call.
2. **`RailGuard_Vision/app/api.py` lines 1018–1020 — Falsy zero bug & missing bounds validation:**
   Uses `sensors.get("mq2_raw") or sensors.get("mq2") or ...` which treats valid reading `0.0` as missing/falsy and lacks physical bounds validation (`0.0` to `100000.0`).
3. **`RailGuard_Vision/src/pipeline.py` line 64 & `app/dashboard.py` line 106 — Unhandled model load failure:**
   `YOLODetector.load_model()` raises `RuntimeError` if `ultralytics` or weights fail to load; neither `pipeline.start()` nor `dashboard.py` catches it cleanly.

### Moderate Defects
4. **`RailGuard_Vision/src/capture.py` — RTSP reconnection missing:**
   On transient frame drop for RTSP streams, `read()` sets `is_eof = True` immediately without bounded automatic reconnection.
5. **`RailGuard_Vision/src/alerts.py` — Unsanitized `camera_id` in filenames:**
   `camera_id` is interpolated directly into snapshot/clip filenames without sanitizing path-unsafe characters.
6. **`RailGuard_Vision/app/api.py` line 857 — WebSocket token comparison & prod guard:**
   Compares `token` against `config.security.agent_token` / `api_token` using `!=` instead of `hmac.compare_digest()`, and does not reject default placeholder tokens in production.
7. **`docs/ESP32_PROTOCOL.md` — Protocol specification drift:**
   Documents legacy 2-channel `sensor_1`/`sensor_2` JSON payload, while `firmware/railsafe_esp32_firmware.ino` emits 3-channel `mq2_raw`/`mq4_raw`/`mq7_raw`.
8. **`firmware/railsafe_esp32_firmware.ino` — Incomplete command handling:**
   `CMD:CALIBRATE` is documented in `ESP32_PROTOCOL.md` but not handled. `CMD:PING` logs to Serial but does not emit a BLE heartbeat notification packet. No invalid/out-of-range ADC reading guard.

### Architectural Duplications (Preserved, Documented)
- **Two FastAPI backends:** `RailGuard_Vision/app/api.py` (primary unified cloud backend for Render) and `railsafe_backend/` (standalone local ML microservice). Do not delete; document clearly which to deploy.
- **Two Vision apps:** `RailGuard_Vision/` (primary) and `railway_luggage_detection/` (earlier standalone USB webcam prototype). Do not delete.
- **Three copies of `railsafe_rf_model.pkl`:** root, `railsafe_backend/models/`, `RailGuard_Vision/models/`.

---

## 5. Security & Privacy Review

- **Positive:**
  - No facial recognition, biometric identification, or demographic profiling found.
  - Mandatory human-review-only disclaimers present across Vision API, Streamlit dashboard, and Flutter app.
  - `database.rules.json` denies all direct client reads/writes.
  - `firestore.rules` enforces `isOwner(userId)` and blocks client writes to `railguard_alerts`.
  - Evidence endpoints apply path-traversal protection via `validate_safe_evidence_path()`.
  - `render.yaml` keeps `ALLOW_DEV_AUTH_BYPASS="false"` and does not commit `FIREBASE_SERVICE_ACCOUNT_JSON`.
- **Findings to Harden:**
  - Replace `!=` with `hmac.compare_digest()` in WebSocket token fallback (`RailGuard_Vision/app/api.py`) and reject dev placeholder tokens when `RENDER` or `ENVIRONMENT=production` is set.
  - Note: `lib/firebase_options.dart` contains standard Firebase client config (`apiKey`, `projectId`, `appId`). This is normal for Firebase client SDKs (security is enforced via rules/Auth), but should never be confused with a service-account private key.

---

## 6. Local Toolchain Audit

| Tool | Status | Notes |
|---|---|---|
| `python` (PATH) | WindowsApps stub | Not usable in sandbox |
| Thonny Python | `C:\Users\omesh\AppData\Local\Programs\Thonny\python.exe` (Python 3.14.10) | Stdlib + linting tools (`pylint`, `mypy`, `PyYAML`); missing `pytest`, `fastapi`, `opencv-python`, `ultralytics`, `torch`, `streamlit` |
| `flutter` / `dart` | Not installed in environment | Cannot execute `flutter analyze` or `flutter test` locally |
| `node` / `npm` | Installed (`C:\Program Files\nodejs\`) | Not required (no `mobile-expo/` directory) |

> **Honesty Commitment:** Tests requiring uninstalled runtimes (`pytest`, `flutter`, `ultralytics`, `cv2`) will be marked as *blocked by missing local runtime* rather than fabricated as passing.
