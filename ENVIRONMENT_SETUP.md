# RailSafe-AI — Reproducible Environment Setup Guide

This guide documents how to set up isolated local development environments for every RailSafe-AI module.

---

## 1. Python Backend & Computer Vision Environment

### Recommended Python Version
- **Recommended:** Python **3.10 – 3.12** (matches `RailGuard_Vision/render.yaml` `PYTHON_VERSION=3.10.13` and ensures full prebuilt wheel support for `torch`, `ultralytics`, `opencv-python`, `scikit-learn`, and `pandas`).
- **Local Machine Setup (2026-12-29):**
  - `railsafe_backend/.venv_ml/` — **Python 3.10.11** (installed via `winget install Python.Python.3.10`) with `scikit-learn==1.6.1`. Verified **7/7** `railsafe_backend` tests passing with the original unmodified `railsafe_rf_model.pkl`.
  - `RailGuard_Vision/.venv_cv/` — **Python 3.10.11** with CPU PyTorch (`2.14.1+cpu`), `torchvision` (`0.29.2+cpu`), `ultralytics` (`8.4.265`), `streamlit` (`1.65.0`), `opencv-python` (`5.1.0.95`), `pandas`, `PyYAML`, and `httpx`. Verified `yolov8n.pt` loading and live `WEBCAM[0]` capture.
  - `.venv/` — **Python 3.14.10** (Thonny Python) with FastAPI, OpenCV, Firebase Admin, PyYAML, Pillow, and pytest. Verified **84/84** `RailGuard_Vision` tests passing.
  - Both `railsafe_backend/requirements.txt` and `RailGuard_Vision/requirements.txt` now pin `scikit-learn==1.6.1` for Docker (`python:3.11-slim`) and Render (`PYTHON_VERSION=3.10.13`) parity.

### Create & Activate Virtual Environment

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
```

### Install Dependencies

**1. Unified Cloud API (`RailGuard_Vision/app/api.py`):**
```powershell
pip install -r RailGuard_Vision\requirements.txt
```

**2. Standalone ML Prediction Service (`railsafe_backend/`):**
```powershell
pip install -r railsafe_backend\requirements.txt
```

> **Model Compatibility:** `railsafe_rf_model.pkl` is a scikit-learn `RandomForestClassifier` trained on features `["mq2_raw", "mq4_raw", "mq7_raw"]` in that exact order. Avoid blindly upgrading `scikit-learn` across major versions; verify predictions via `railsafe_backend/tests/test_backend.py` after any upgrade.

---

## 2. Launching Local Services

### A. RailGuard Vision Cloud API (Primary FastAPI Backend)
```powershell
cd RailGuard_Vision
set ALLOW_DEV_AUTH_BYPASS=true
set RAILGUARD_AGENT_TOKEN=local-dev-agent-token
uvicorn app.api:app --host 0.0.0.0 --port 8000 --reload
```
- Health check: `GET http://localhost:8000/health`
- API docs: `http://localhost:8000/docs`

### B. Standalone ML Screening Backend (Optional local microservice)
```powershell
cd railsafe_backend
set ALLOW_DEV_AUTH_BYPASS=true
uvicorn app.main:app --host 0.0.0.0 --port 8001 --reload
```
- Health check: `GET http://localhost:8001/health`

### C. RailGuard Vision Streamlit Operator Dashboard
```powershell
cd RailGuard_Vision
streamlit run app/dashboard.py
```
- Opens at `http://localhost:8501`

### D. Automated Tests
```powershell
# RailGuard Vision suite
cd RailGuard_Vision
python -m pytest -v

# Standalone ML backend suite
cd railsafe_backend
python -m pytest -v
```

---

## 3. Flutter Mobile Application Setup

The active mobile application is **Flutter** (`pubspec.yaml`, `lib/`, `android/`).

### Install Flutter SDK (if not installed)
1. Download Flutter SDK 3.47+ (Dart 3.13+) from https://docs.flutter.dev/get-started/install/windows/mobile
2. Extract to `C:\src\flutter` and add `C:\src\flutter\bin` to your User `PATH`.
3. Install Android Studio / Android SDK (API 34+) and Java 17+.
4. Verify installation:
   ```powershell
   flutter doctor
   ```

### Fetch Packages, Analyze & Test
```powershell
flutter pub get
flutter analyze
flutter test
```

### Build & Run on Android
```powershell
flutter run
# or build APK
flutter build apk --debug
```

---

## 4. ESP32 Firmware Setup
1. Open `firmware/railsafe_esp32_firmware.ino` in Arduino IDE 2.x.
2. Install the **esp32** board package (Espressif Systems, 3.x).
3. Select **ESP32 Dev Module** and connect MQ-2 → GPIO 32, MQ-4 → GPIO 34, MQ-7 → GPIO 35.
4. Flash and open Serial Monitor at `115200` baud to verify `RAILSAFE-ESP32-01` BLE advertising.
