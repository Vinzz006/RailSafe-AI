# RailSafe-AI — Implementation Roadmap

This roadmap tracks phased remediation and completion of the existing RailSafe-AI repository.

---

## Phase 1 — Repository Audit & Baseline Documentation ✅
- Inspect Flutter app (`lib/`), `RailGuard_Vision/`, `railsafe_backend/`, `railway_luggage_detection/`, `firmware/`, `docs/`, and Firebase rules.
- Verify mobile migration status (confirmed: no `mobile-expo/` directory; Flutter is active).
- Create `PROJECT_AUDIT.md`, `IMPLEMENTATION_ROADMAP.md`, `INTEGRATION_STATUS.md`, and `TEST_REPORT.md`.

## Phase 2 — Repair Critical Bugs & Security Hardening ✅
- [x] Fix missing `import datetime` in `RailGuard_Vision/app/api.py`.
- [x] Fix falsy-zero sensor parsing & add `0..100000` validation and explicit `is not None` extraction in `RailGuard_Vision/app/api.py` `/predict`.
- [x] Harden WebSocket token comparison (`hmac.compare_digest`) and disallow placeholder tokens in production in `RailGuard_Vision/app/api.py`.
- [x] Catch model initialization failures gracefully in `RailGuard_Vision/src/pipeline.py` and surface safe error message in `RailGuard_Vision/app/dashboard.py`.
- [x] Sanitize `camera_id` in snapshot/clip filenames inside `RailGuard_Vision/src/alerts.py`.

## Phase 3 — Individual Module Completion ✅
- [x] Add bounded RTSP reconnection logic to `RailGuard_Vision/src/capture.py`.
- [x] Update `firmware/railsafe_esp32_firmware.ino` to handle `CMD:PING` heartbeat BLE notification and `CMD:CALIBRATE` baseline offset acknowledgment, plus basic ADC range validation.
- [x] Update `docs/ESP32_PROTOCOL.md` to match the actual 3-channel `mq2_raw`, `mq4_raw`, `mq7_raw` firmware payload while documenting legacy compatibility.
- [x] Verify ML feature ordering (`mq2_raw`, `mq4_raw`, `mq7_raw`) and ethical disclaimer messaging across both `RailGuard_Vision/app/api.py` and `railsafe_backend/`.

## Phase 4 — System Integration Verification ✅
- [x] Trace and verify end-to-end JSON payload contracts across ESP32, Flutter, FastAPI, and Firebase.
- [x] Verify offline-first behavior and disconnected service states.

## Phase 5 — Automated Testing & Runtime Verification ✅
- [x] Create isolated `.venv/` (Python 3.14.10) and `railsafe_backend/.venv_ml/` (Python 3.10.11 + `scikit-learn==1.6.1`).
- [x] Pin `scikit-learn==1.6.1` in `railsafe_backend/requirements.txt` and `RailGuard_Vision/requirements.txt`.
- [x] Run `railsafe_backend/tests/test_backend.py` — **7/7 passed (29.20s)** with original unmodified `railsafe_rf_model.pkl`.
- [x] Run `RailGuard_Vision/tests/` — **84/84 passed (20.71s)**.
- [x] Run End-to-End integration test (`TrackManager` → `RulesEngine` → `AlertManager` → `FastAPI` → Snapshot → Officer Review) — **6/6 passed**.
- [x] Install CPU PyTorch (`2.14.1+cpu`), `torchvision`, `ultralytics` (`8.4.265`), `streamlit` (`1.65.0`), and `opencv-python` (`5.1.0.95`) in `RailGuard_Vision/.venv_cv/`.
- [x] Download & verify `yolov8n.pt` load, `detect()`/`track()` calls, and live `WEBCAM[0]` `(480, 640, 3)` capture.
- [ ] Stage real luggage/person in front of webcam for manual multi-class detection verification.
- [ ] Run `flutter doctor -v`, `flutter pub get`, `flutter analyze`, and `flutter test` (blocked: Flutter SDK not installed on this Windows host).

## Phase 6 — UI/UX & Documentation Polish ✅
- [x] Update `INTEGRATION_STATUS.md` and `TEST_REPORT.md` with real verification results.
- [x] Provide clear final completion report separating verified, awaiting external config, awaiting hardware, and unimplemented items.
