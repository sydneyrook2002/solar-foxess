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
   Open `http://localhost:5173/`. You can add, edit, or remove plants and configure your `₹/kWh` tariff directly inside the **Plants & Settings** tab (stored in `data/solar.db`).

## Deploy on Render Free

1. Push the source and [render.yaml](render.yaml) to a GitHub repository. Keep `.env`, `data/` and configuration backups private and outside Git.
2. In Render, select **New → Blueprint**, connect the repository, confirm one **Free** web service and deploy. FastAPI serves the frontend build and API at the same HTTPS address.
3. In the service’s **Environment** tab, use `FOXESS_API_KEY` for one plant. For several plants, set `FOXESS_ACCOUNT_1_NAME`, `FOXESS_ACCOUNT_1_KEY` and optional `FOXESS_ACCOUNT_1_DC_KWP`, then repeat for each plant. Save and redeploy. Render keeps these values and the app seeds them on an empty instance.
4. Open the `onrender.com` address. Sign in with username `solar` and the generated `SOLAR_WEB_PASSWORD` from **Environment**. Verify the configured plants and open Compare. The Render health check at `/api/health` is public.

Render Free sleeps after 15 minutes without traffic and may take about a minute to wake. Its local disk is temporary. Changes made only in Settings are lost on sleep or redeploy. Use Render Environment to restore your plants automatically. Keep configuration backups private because they contain FoxESS keys. Free Render Postgres expires after 30 days, so this Blueprint uses no database service or disk. Review Render’s included limits before adding a payment method. [Render Free limits](https://render.com/docs/free)
