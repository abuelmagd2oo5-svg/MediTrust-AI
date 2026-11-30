# MediTrust AI

MediTrust AI is a privacy-focused healthcare platform for clinical verification,
appointments, dependents, emergency records, and a hardware Smart Band.
Clinical facts use an explicit `S_VER`, `S_PEND`, or `S_CONF` state; AI output
is never presented as a final diagnosis.

The platform has one backend and four role-specific surfaces:

| Component | Location | Responsibility |
| --- | --- | --- |
| FastAPI backend | `backend/` | Authentication, authorization, clinical APIs, OCR/VLM intake, appointments, consent, audit, and Smart Band cryptography |
| PostgreSQL 16 | Docker Compose | Durable data in the `identity`, `clinical`, `scheduling`, `audit`, `device`, and `social` schemas |
| Redis 7 | Docker Compose | OTP state, replay protection, and short-lived cache/session dependencies |
| Gemini VLM/OCR | Google Gemini API | Optional National ID and medical-document extraction and specialty-assistant responses |
| React web dashboard | `web_dashboard/` | Physician and administrator portal |
| Flutter mobile app | `mobile_app/` | Patient and approved-physician workflows, Arabic/English UI, NFC/BLE, and offline responder mode |
| ESP32-C3 Smart Band firmware | `iot_firmware/` | HR/SpO2/on-wrist telemetry, exercise mode, SOS state, BLE GATT, and opaque `S_EMERG` payload storage |

## System Architecture

```text
React Dashboard ──┐
                  ├── HTTP/WebSocket ──> FastAPI ──> PostgreSQL 16
Flutter Mobile ───┘                         │       Redis 7
                                            ├── Optional Gemini API
                                            └── Smart Band services

ESP32-C3 Band <── BLE ──> Flutter
       NFC mirror  <── unpowered NTAG215

Approved responder phone
  ├── Verifies ECDSA P-256 signature
  ├── Checks expiry and local blocklist
  ├── Verifies AES-256-GCM
  └── Decrypts and displays allowed emergency facts only
```

### Core invariants

- Human roles are only `patient`, `physician`, and `admin`.
- Public registration creates a patient or physician only.
- Physicians require an approved `PhysicianProfile` for physician workflows
  and offline responder privileges.
- Egyptian National ID OCR and document VLM fields use the fixed `0.99`
  confidence threshold.
- `blood_group`, `allergy`, and `medication_dose` are always `S_PEND` for
  specialist review, regardless of extractor confidence.
- Contradictory facts remain `S_CONF` until human resolution.
- Appointment booking and temporary-consent creation occur in one transaction.
- Cancelling, rejecting, completing, or rescheduling appointments follows
  the backend consent lifecycle.
- Only `S_VER` facts may be included in `S_EMERG`.
- The audit ledger is SHA-256 hash chained and protected by append-only database
  enforcement.
- The obsolete QR Vault, Gamification, paramedic role, triage engine,
  `emergency_bay`, and `EV1` concepts are not part of the system.

### Smart Band protocol

The backend produces a canonical-CBOR emergency envelope containing:

```text
[H, N, C, S]
H = canonical CBOR header
N = 12-byte nonce
C = AES-256-GCM ciphertext plus 16-byte tag
S = raw 64-byte ECDSA P-256 signature over H || N || C
```

The per-band AES key uses HKDF-SHA256 from the active epoch key with
`key_id || tag_uid` as info. A complete encoded envelope is limited to 504 bytes.
The ESP32-C3 stores the opaque envelope and does not contain clinical plaintext
or decryption keys.

## Prerequisites

### Required

- Windows PowerShell
- Docker Desktop with Compose
- Python 3.10 or later
- PostgreSQL 16 and Redis 7 are provided by Docker Compose
- Node.js 20 or later
- Flutter stable SDK
- Android SDK/emulator or a Windows/Chrome target
- PlatformIO Core for firmware flashing
- ESP32-C3 board and required band sensors for hardware deployment

### Recommended firmware tools

Install PlatformIO:

```powershell
python -m pip install platformio
```

Connect the ESP32-C3 by USB and allow Windows to install its serial driver.

## Environment Setup

From the repository root:

```powershell
Copy-Item backend\.env.example backend\.env
```

If `web_dashboard\.env.example` is absent, create `web_dashboard\.env`:

```text
VITE_API_BASE_URL=http://localhost:8000
```

Configure `backend/.env`:

```text
DATABASE_URL=postgresql+psycopg://YOUR_DB_USER:YOUR_DB_PASSWORD@localhost:5432/YOUR_DB_NAME
REDIS_URL=redis://localhost:6379/0
JWT_SECRET_KEY=replace-with-at-least-32-random-bytes
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
CONFIDENCE_THRESHOLD=0.99
GEMINI_API_KEY=
BAND_SIGNING_PRIVATE_KEY_PEM=
BAND_SIGNING_PUBLIC_KEY_PEM=
BAND_MASTER_KEY_HEX=
PAYLOAD_VALIDITY_HOURS=168
MEDTRUST_ADMIN_EMAIL=
MEDTRUST_ADMIN_PASSWORD=
MEDTRUST_ADMIN_NAME=MediTrust Administrator
```

Use an approved healthcare data-processing arrangement before configuring
`GEMINI_API_KEY`. Uploaded identity/document content and assistant messages
are sent to Gemini when that key is present.

### Generate a strong JWT secret

PowerShell:

```powershell
$bytes = New-Object byte[] 32
[Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
[Convert]::ToHexString($bytes).ToLower()
```

Place the output in `JWT_SECRET_KEY`.

### Generate Smart Band signing keys

Generate an ECDSA P-256 private/public key pair:

```powershell
openssl ecparam -name prime256v1 -genkey -noout -out band-signing-private.pem
openssl ec -in band-signing-private.pem -pubout -out band-signing-public.pem
openssl rand -hex 32
```

Set:

- `BAND_SIGNING_PRIVATE_KEY_PEM` to the private PEM contents
- `BAND_SIGNING_PUBLIC_KEY_PEM` to the public PEM contents
- `BAND_MASTER_KEY_HEX` to the 64-character hexadecimal master key

Keep private signing material and the master key outside source control, logs,
client configuration, and database records. The private signing key and
32-byte epoch master key are server-side secrets.

### Docker database defaults

```text
PostgreSQL: localhost:5432
Database: meditrust
User: meditrust
Password: meditrust-local-only

Redis: localhost:6379
```

## Exact Run Commands

Run all commands from `D:\MediTrust-AI` unless a component directory is stated.

### 1. Start PostgreSQL 16 and Redis 7

```powershell
docker compose up -d
docker compose ps
docker compose logs -f postgres redis
```

Stop the containers when finished:

```powershell
docker compose down
```

Use `docker compose down -v` only when intentionally deleting all local database
and Redis volumes.

### 2. Create the backend environment

```powershell
cd D:\MediTrust-AI\backend
Copy-Item .env.example .env
```

Edit `.env`, including the required admin and Smart Band values.

### 3. Create the Python environment and seed the database

```powershell
cd D:\MediTrust-AI\backend
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe seed.py
```

`seed.py` initializes the six schemas, provisions the configured admin,
approves the seed physician, creates the verified patient and dependent, adds
the child dependent link, creates a hospital/rooms/slots, seeds verified
clinical facts, and creates an active key epoch.

### 4. Start FastAPI on port 8000

```powershell
cd D:\MediTrust-AI\backend
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

Endpoints:

```text
API: http://localhost:8000
OpenAPI: http://localhost:8000/docs
Health: http://localhost:8000/health
WebSocket: ws://localhost:8000/ws/threads/{thread_id}
```

### 5. Run backend tests

```powershell
cd D:\MediTrust-AI\backend
.\.venv\Scripts\python.exe -m pytest -q
```

Run a focused suite, for example:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_extended_api.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_auth_and_audit.py tests/test_scheduling_and_emergency.py -q
```

Every new router or cryptographic/security-sensitive engine must be covered by
focused tests that include invalid roles, JWT failures, IDOR, replay, SQL/XSS
payload boundaries, cryptographic failures, 504-byte payload limits, and
structured errors.

### 6. Start the React web dashboard on port 5173

```powershell
cd D:\MediTrust-AI\web_dashboard
npm install
npm run dev
```

Open `http://localhost:5173/admin`.

For a production build:

```powershell
npm run build
npm run preview
```

### 7. Run the Flutter mobile app

Resolve dependencies and validate Dart:

```powershell
cd D:\MediTrust-AI\mobile_app
C:\src\flutter\bin\flutter.bat pub get
C:\src\flutter\bin\flutter.bat analyze
C:\src\flutter\bin\flutter.bat test
```

The default API host is `http://10.0.2.2:8000`. Override it at build/run time:

```powershell
C:\src\flutter\bin\flutter.bat run -d chrome --dart-define=API_BASE_URL=http://localhost:8000
C:\src\flutter\bin\flutter.bat run -d windows --dart-define=API_BASE_URL=http://localhost:8000
C:\src\flutter\bin\flutter.bat run -d android --dart-define=API_BASE_URL=http://10.0.2.2:8000
```

For a physical Android device:

```powershell
adb reverse tcp:8000 tcp:8000
C:\src\flutter\bin\flutter.bat run -d <ANDROID_DEVICE_ID> --dart-define=API_BASE_URL=http://localhost:8000
```

Find devices with:

```powershell
flutter devices
adb devices
```

The app uses secure storage for the JWT and shared preferences for the user ID
and role. It supports automatic Arabic/English RTL/LTR layout.

### 8. Flash the ESP32-C3 Smart Band firmware

```powershell
cd D:\MediTrust-AI\iot_firmware
pio run
pio run --target upload
pio device monitor --baud 115200
```

Or clean and rebuild first:

```powershell
pio run --target clean
pio run
pio run --target upload
```

PlatformIO selects `esp32-c3-devkitm-1`. Verify the expected BLE services:

```text
Emergency service:
0000fe01-0000-1000-8000-00805f9b34fb
Telemetry characteristic:
0000fe11-0000-1000-8000-00805f9b34fb
SOS characteristic:
0000fe21-0000-1000-8000-00805f9b34fb
Exercise-mode characteristic:
0000fe31-0000-1000-8000-00805f9b34fb
```

The firmware caches only opaque backend-generated payload bytes. It does not
decrypt `S_EMERG`, create ECDSA signatures, or dispatch SOS directly to the
backend.

## Demo Credentials and Seeded Accounts

The seed behavior is important:

- The admin uses the exact environment variables `MEDTRUST_ADMIN_EMAIL` and
  `MEDTRUST_ADMIN_PASSWORD`.
- `seed.py` assigns a random 32-byte password to the physician, patient, and
  dependent accounts. It does not print or persist those passwords outside
  their random Scrypt hash, so they are not discoverable demo login passwords.
- Existing seed accounts are not made into known-password accounts on rerun.

| Account | Exact email from `seed.py` | Password behavior |
| --- | --- | --- |
| Admin | `MEDTRUST_ADMIN_EMAIL` | Exact password: `MEDTRUST_ADMIN_PASSWORD`; minimum 12 characters |
| Approved physician | `seed.physician@meditrust.example` | Randomly generated by seed; no fixed demo password exists |
| Verified patient | `seed.patient@meditrust.example` | Randomly generated by seed; no fixed demo password exists |
| Verified dependent | `seed.dependent@meditrust.example` | Randomly generated by seed; no fixed demo password exists |

The exact configured admin credentials are therefore:

```text
Email: the value of MEDTRUST_ADMIN_EMAIL
Password: the value of MEDTRUST_ADMIN_PASSWORD
```

Before a local demo, set both environment variables and run `seed.py`.
If a seeded physician/patient/dependent account must be loginable, create that
account through `/api/auth/register` with a known password or provision an
environment-controlled test user in a development-only test script. Do not
place real or patient passwords in source control.

Seeded demo entities:

- Approved physician: Cardiology, license `SEED-CARD-001`
- Hospital: `MediTrust Central Hospital`
- Rooms: `CARD-01 / Cardiology Clinic`, `GEN-01 / General Clinic`
- Patient facts: `O+` blood group and `Penicillin` severe allergy
- Dependent relationship: patient to dependent as `child`
- Slot schedule: four 30-minute slots on the next available seeded schedule

## Project Directory Map

```text
MediTrust-AI/
├── backend/
│   ├── app/
│   │   ├── auth_and_audit.py
│   │   ├── clinical_ocr.py
│   │   ├── scheduling_api.py
│   │   ├── extended_api.py
│   │   ├── core/
│   │   ├── models/
│   │   ├── services/
│   │   └── realtime/
│   ├── tests/
│   ├── main.py
│   ├── seed.py
│   ├── requirements.txt
│   └── .env.example
├── web_dashboard/
│   ├── src/
│   ├── package.json
│   └── README.md
├── mobile_app/
│   ├── lib/
│   │   ├── core/
│   │   └── screens/
│   ├── test/
│   └── pubspec.yaml
├── iot_firmware/
│   ├── src/
│   ├── platformio.ini
│   └── README.md
├── docker-compose.yml
└── README.md
```

## Success Criteria Summary

| Criterion | Success condition |
| --- | --- |
| `SC-1` | FastAPI, PostgreSQL 16, Redis 7, React, Flutter, Gemini integration, and ESP32-C3 firmware are present with isolated clean boundaries |
| `SC-2` | JWT login/registration, secure session storage, role separation, approval checks, and server-side authorization are enforced |
| `SC-3` | National ID OCR has the fixed `0.99` confidence gate and only explicit verification creates an approved identity state |
| `SC-4` | Medical PDF/image upload validates MIME/signature, extracts VLM fields, records provenance, and routes low-confidence/critical fields to review |
| `SC-5` | `S_VER`, `S_PEND`, and `S_CONF` are displayed with actor, source, timestamp, and confidence provenance |
| `SC-6` | Clinical contradictions remain `S_CONF`; human resolution supports keep verified, replace with incoming, or manual override |
| `SC-7` | Physician review queue supports approve/reject/edit decisions and corrected clinical records use physician-corrected provenance |
| `SC-8` | Appointment booking is atomic with `Appointment_Temp` consent; cancel/reject/complete/reschedule follow consent and slot constraints |
| `SC-9` | Patient records, dependents, temporary consents, emergency contacts, FHIR export, chat, and non-diagnostic assistant are available and consent-scoped |
| `SC-10` | Smart Band pairing, BLE telemetry, exercise mode, SOS, NTAG215 sync, lost-band reporting, and blocklisting work without plaintext key storage |
| `SC-11` | `S_EMERG` uses canonical CBOR, AES-256-GCM, ECDSA P-256, HKDF-SHA256, expiry, and a strict 504-byte envelope limit |
| `SC-12` | Approved responder phones cache public keys/blocklists and can read and validate NTAG215 or BLE data offline before showing clinical data |
| `SC-13` | Tampered, expired, replayed, malformed, or blocklisted payloads are rejected and never expose clinical data or accept duplicate events |
| `SC-14` | Platform and six Smart Band audit event types are canonicalized and hash chained; ledger update/delete operations are rejected |
| `SC-15` | Arabic/English mobile and dashboard experiences support RTL/LTR, accessibility, loading/error/empty states, and non-color-only urgency/conflict indicators |
| `SC-16` | Focused pytest and application checks cover role restrictions, JWT/IDOR, SQL/XSS boundaries, replay/race/OTP, encryption/signatures, expiry, confidence, and 504-byte limits |

## Security and Demo Notes

- Do not use seeded or local-only secrets outside development.
- Do not upload real patient documents or national IDs to the development
  Gemini configuration without legal/clinical approval.
- The Flutter responder mode must show zero clinical fields until signature,
  expiry, blocklist, and decryption checks all succeed.
- Offline audit reads are queued locally and synchronized through
  `/api/band/sync` when connectivity returns.
- A hardware display or BLE notification must not substitute for human clinical
  judgement. The firmware and prototype measurements are not certified medical
  devices.
