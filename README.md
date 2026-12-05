# AnnaDaatha

A Flask, MongoDB and Jinja food-sharing app. Donors list surplus meals, approved recipients reserve servings, and admins confirm each handover. The interface uses locally compiled Tailwind CSS. Pickup times are entered and displayed in India Standard Time.

## Run locally on Windows

Install Python 3.10+ and start MongoDB Community Server 6+ locally, or provision an Atlas database. In PowerShell from this folder:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Put the generated value in SECRET_KEY inside .env. Set MONGO_URI to the MongoDB connection string, MONGO_DB to annadaatha_demo and DEMO_PASSWORD to your own password of 10 or more characters. Then run:

```powershell
.\.venv\Scripts\python -m flask --app app seed-demo
.\.venv\Scripts\python -m flask --app app run
```

Open http://127.0.0.1:5000. Linux and macOS use .venv/bin/python. The app creates its collections and indexes on startup. The demo seed creates a 20-serving vegetable biryani listing with a six-hour pickup window. Rerunning the seed preserves history. To start another demo, choose a fresh database name ending in _demo.

| Role | Demo sign-in |
| --- | --- |
| Donor | donor@annadaatha.test |
| Recipient | recipient@annadaatha.test |
| Second recipient | recipient2@annadaatha.test |
| Admin | admin@annadaatha.test |

All four accounts use the DEMO_PASSWORD chosen before the first seed. For production, use a separate database and run `python -m flask --app app create-admin you@example.org` from an authorized environment connected to that database. Enter the admin password at the prompt.

## Verify the workflow

```powershell
$env:TEST_MONGO_URI = "mongodb://127.0.0.1:27017"
python -m unittest discover -s tests -v
```

Tests create and remove their own randomly named databases. The test user needs permission to do so. The integration suite submits a 20-serving donation through Flask, approves it, reserves 8 and 12, retries the first request, rejects an excess request, and delivers only the 8-serving handover. It also checks simultaneous claims on the last serving, cancellation, withdrawal, registration review, private documents, pickup instructions and expired direct links.

## Inventory and privacy

Each donation stores counters and its reservation records together. MongoDB evaluates the deadline, remaining servings, idempotency key and active-recipient condition inside the same conditional write that decrements availability. Handover changes only the matched reservation. Cancellation restores the reserved amount once. Deadline checks use MongoDB server time during writes. Page requests persist expired reservations, and a scheduler can run `flask --app app expire` for expiry bookkeeping during idle periods.

Verification files are stored inside the account record and downloaded through an admin-only endpoint. Images are decoded and re-encoded, with metadata removed. Store only general locations in public descriptions and photos. The private instructions field is revealed to the donor, admins and active reservation holders.

## Deploy Flask and Netlify

1. Push this tree to GitHub. Create a Render Blueprint from this branch using render.yaml, or run the Gunicorn command from that file on a Python host.
2. Set MONGO_URI on the Flask service using a dedicated database user scoped to the AnnaDaatha database. Allow the service's outbound addresses in Atlas. The Blueprint generates SECRET_KEY and enables secure cookies.
3. Open the Flask service and verify that browsing and sign-in load. Create the production admin using the command above.
4. Import the same branch into Netlify. Set FLASK_ORIGIN to the HTTPS origin of the working Flask service, such as https://your-service.onrender.com. netlify.toml builds the static assets directory and a same-origin proxy for all application routes. The proxy preserves Flask forms and session cookies; the database credentials belong only on the Flask host.
5. Open the Netlify domain and check login, reservation and dashboard navigation. Use distinct private demo credentials if deploying a separate demonstration instance.

The generated icon is included in static/icon.png and static/favicon.ico. The homepage food photograph comes from the earlier AnnaDaatha project's dosa.jpg asset. To rebuild styles after editing templates, run `npm install` and `npm run css`.

## Automatic food illustrations

Set `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` on the Flask service to enable
Cloudflare Workers AI with FLUX.1 Schnell. Use a Workers Free account and an account-scoped
token with permission to run Workers AI. Render keeps these values server-side.

Approving a photo-free listing sends only the food name to Cloudflare. The app stores a
successful illustration in MongoDB, labels it in browse and detail views, and preserves
donor photos. If generation is unavailable or the quota is exhausted, the listing remains
approved with the usual placeholder. Admins can generate or retry an illustration for
an active listing from the dashboard.

