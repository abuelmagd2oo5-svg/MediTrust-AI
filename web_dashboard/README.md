# MediTrust Clinical & Admin Portal

React dashboard for physician and admin workflows, built with Vite and Tailwind CSS.

## Run locally

```powershell
Set-Location D:\MediTrust-AI\web_dashboard
npm install
npm run dev
```

Open `http://localhost:5173`.

The dashboard calls the FastAPI backend directly. Configure its origin with
`VITE_API_BASE_URL` in `.env`:

```text
VITE_API_BASE_URL=http://localhost:8000
```

## Backend contract notes

- Login uses `/api/auth/login` and validates the returned session with
  `/api/auth/me`. Only physician and admin sessions are routed into portals.
- Physician review and patient resources use the consent-protected
  `/api/clinical` endpoints. Appointments use `/api/scheduling` and
  `/api/appointments`.
- The current API does not provide document-file previews, physician
  correction/rejection or manual conflict override, a standalone conflicts
  endpoint, or browser-compatible authenticated chat. The UI identifies these
  limitations and does not send unsupported requests.
- Admin lost-band blocking is unavailable: `/api/band/{band_id}/lost` accepts
  patient-role requests, not admin requests. Audit entry details are not
  rendered in the dashboard.

## Start the backend

```powershell
Set-Location D:\MediTrust-AI\backend
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

The UI supports Arabic and English with automatic RTL/LTR direction switching.
Build the production dashboard with:

```powershell
Set-Location D:\MediTrust-AI\web_dashboard
npm run build
```

