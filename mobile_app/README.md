# MediTrust mobile app

The Flutter app provides authenticated patient and physician views with Arabic
and English layouts. The only human roles are `patient`, `physician`, and
`admin`; physician-specific features require backend approval.

The mobile app currently reads patient clinical resources and physician review
queues/appointments. It does not implement Smart Band NFC/BLE, offline
responder data, or ESP32 firmware. It no longer creates or scans the obsolete
EV1 emergency QR token.

## Run locally

```powershell
cd mobile_app
C:\src\flutter\bin\flutter.bat pub get
C:\src\flutter\bin\flutter.bat analyze
C:\src\flutter\bin\flutter.bat run -d chrome --dart-define=API_BASE_URL=http://localhost:8000
C:\src\flutter\bin\flutter.bat run -d windows --dart-define=API_BASE_URL=http://localhost:8000
C:\src\flutter\bin\flutter.bat run -d android --dart-define=API_BASE_URL=http://10.0.2.2:8000
```

For a physical Android device, use the computer's local IP address or run:

```powershell
adb reverse tcp:8000 tcp:8000
```

JWTs are stored with platform secure storage. Do not add a plaintext fallback
for authentication tokens or clinical data.
