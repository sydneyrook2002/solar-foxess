# FoxESS Solar Monitor & Fleet Comparison

Full-stack FastAPI + React/Vite solar monitoring & multi-plant fleet workbench for the **FoxESS Cloud Open API**. Works seamlessly for a **single homeowner** or **N accounts** side-by-side, and installs as a mobile PWA ready to deploy free on **Render**.

## FoxESS Open API Coverage

- `/op/v0/plant/list` & `/op/v0/plant/detail` — Auto-discovers plant DC capacity (`kWp`), city, timezone, and install date
- `/op/v0/device/list` & `/op/v1/device/detail` — Inverter serial, AC capacity, firmware versions, and hardware flags
- `/op/v0/device/real/query` & `/op/v0/device/history/query` — Live & historical PV, grid, load, battery, and thermal telemetry
- `/op/v0/device/generation` & `/op/v0/device/report/query` — Today, month, lifetime, and daily/monthly/yearly yield bars
- `/op/v0/module/list` & `/op/v0/user/getAccessCount` — Wi-Fi data logger version/status and daily API quota tracking
- `/op/v0/device/variable/get` — Full variable dictionary

## Connect a plant

1. Sign in to [FoxCloud OpenPlatform](https://developer-eu.foxesscloud.com/login). Use an Open API key for the account that can see the inverter. The dashboard uses signed FoxESS Open API key endpoints.
2. In **Settings → Connect a FoxESS plant**, enter the name and paste the key. Choose **Global / EU** for the installations in this workspace.
3. Select **Test Connection**. Confirm that FoxESS returns the expected inverter count. Check the DC rating in kWp, then select **Add plant**. Choose the plant in **Single Plant**, or include it in **Compare → Plants and export**.

The dashboard polls every five minutes while visible. The inverter timestamp indicates the age of the source reading. Account metadata is cached separately, and API requests pause for that key when FoxESS returns HTTP 429.

## Code layout

The backend is split by job: `routes/` (thin HTTP handlers), `*_service.py` (payloads), `solar_model/` and `diagnostics/` (pure analysis), `foxess_gateway.py` (the one door to FoxESS, with a logged reason for every call), `cache.py`, `storage.py` and `local_first.py` (SQLite primary, background sync to Neon). See [ARCHITECTURE.md](ARCHITECTURE.md) for the module map, the layering rule, and how to read FoxESS and database usage.

## Local Development (with Auto-Reload)

1. Copy `.env.example` to `.env` and add `FOXESS_API_KEY` (or `FOXESS_ACCOUNT_1_KEY`..`N`):
   ```powershell
   Copy-Item .env.example .env
   ```
2. **Backend (Terminal 1, auto-reloading via WatchFiles):**
   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn server:app --reload --reload-exclude frontend --host 127.0.0.1 --port 8000
   ```
3. **Frontend (Terminal 2):**
   ```powershell
   cd frontend
   npm run dev
   ```
   Open `http://localhost:5173/`. You can add, edit, or remove plants and configure your `₹/kWh` tariff directly inside the **Plants & Settings** tab.

## Neon Postgres

Run `neon deploy` from the project root after signing in with `neon login`. FastAPI uses `DATABASE_URL` from the process environment, `.env.local`, or `.env`, in that order. Use the pooled Neon connection string and keep it in backend configuration. Without `DATABASE_URL`, local development uses `data/solar.db`. A new Postgres database initializes its tables and seeds accounts from the existing FoxESS environment settings.

## Deploy on Render Free

1. Push the source and [render.yaml](render.yaml) to a GitHub repository. Keep `.env`, `data/` and configuration backups private and outside Git.
2. In Render, select **New → Blueprint**, connect the repository, confirm one **Free** web service and deploy. FastAPI serves the frontend build and API at the same HTTPS address.
3. Supply the pooled Neon connection string as `DATABASE_URL` in Render. For a new database, use `FOXESS_API_KEY` to seed one plant. For several plants, set `FOXESS_ACCOUNT_1_NAME`, `FOXESS_ACCOUNT_1_KEY` and optional `FOXESS_ACCOUNT_1_DC_KWP`, then repeat for each plant. Save and redeploy.
4. Open the `onrender.com` address and sign in with the FoxCloud account that owns the inverter. Open **Plants** to link a read-only comparison plant. The Render health check at `/api/health` is public.

Render Free sleeps after 15 minutes without traffic and may take about a minute to wake. Neon keeps plant configuration, dashboard sign-in, and settings across Render restarts. Keep configuration backups private because they contain FoxESS keys. [Render Free limits](https://render.com/docs/free)

### Sign-in and plants

Sign-in is FoxCloud only. Users sign in with the FoxCloud username and password that own the inverter; Solar Monitor reuses the account's existing Open API key (it never rotates or replaces one) and only creates a key if the account has none and the user explicitly agrees. The password is not stored in plain text. The plants on the signed-in account are the user's own plants. Users without an account can register at [FoxCloud](https://www.foxesscloud.com/v2/signUp).

To compare against another plant, open **Plants → Add a comparison plant** and use either that plant's FoxCloud login (its existing API key is reused) or an Open API key it shared. Comparison plants are read-only.

