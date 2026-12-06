# Bolo Order

A real-time Hinglish voice agent for distributor salesmen. The salesman speaks an order; Bolo Order finds the shop and the products in TallyPrime, checks stock and credit, reads the order back, gets the owner's approval when a rule needs it, and posts a **Sales Order to TallyPrime**. A WhatsApp confirmation job is queued after posting.

> **Gemini decides what to say. Code decides what is allowed.** Prices, totals, the read-back text, order numbers, stock and credit checks, and approvals all come from code. There is no approve tool: only the owner approves, on the admin page.

**Live app: https://bolo-order-f3iyyi6wva-el.a.run.app/**

It is a **PWA (progressive web app)**: open the link in your browser and install it as an app on your phone or computer (see [Install it as an app](#install-it-as-an-app-pwa)).

Built for the *Build with Gemini* hackathon on test data. Please do not enter real customer data.

---

## Contents
1. [How it works](#1-how-it-works)
2. [Try the live app (distribution, then salesman, then a call)](#2-try-the-live-app)
3. [What the live app needs behind it](#3-what-the-live-app-needs-behind-it)
4. [Run it on your own machine](#4-run-it-on-your-own-machine)
5. [Set up TallyPrime](#5-set-up-tallyprime)
6. [Run the Bolo Connector](#6-run-the-bolo-connector)
7. [Deploy to Google Cloud Run](#7-deploy-to-google-cloud-run)
8. [Tests and lint](#8-tests-and-lint)
9. [Project layout](#9-project-layout)
10. [Troubleshooting](#10-troubleshooting)

---

## 1. How it works

```
Phone (web app) ──► Cloud Run: API + Gemini Live (ADK) ──► Bolo Connector (Tally PC) ──► TallyPrime
                              │
                              └─► PostgreSQL (accounts, orders, approvals, trace, outbox)
```

1. **Speak:** the salesman talks in Hinglish.
2. **Understand:** `find_shop`, `find_product`, `get_last_order` match what he says to Tally's exact names (RapidFuzz + pg_trgm + owner nicknames; "ek kilo" becomes 1 kg).
3. **Check:** `check_stock`, `check_credit` read live stock and credit from Tally.
4. **Read back:** `get_readback`: the server writes the order text, not the model.
5. **Approve:** `request_approval` holds the order until the owner approves on the admin page.
6. **Post:** `post_order` creates the Sales Order in TallyPrime (numbered `BO-1xxx`) and queues the WhatsApp confirmation.

"Cancel" by voice writes a reversal entry. Nothing is ever deleted.

There are two roles:

| Role | Who | Can do |
|---|---|---|
| **admin** | the owner. Registering a distribution makes you its admin. | add salesmen, approve orders, see the dashboard, duplicate check, cost panel, add nicknames |
| **salesman** | added by the admin | make voice calls, write order notes |

Shops and products are **not** entered in this app. They come from TallyPrime (party ledgers and stock items).

---

## 2. Try the live app

Open **https://bolo-order-f3iyyi6wva-el.a.run.app/** on a phone or a laptop with a microphone. Use Chrome or Edge.

The order matters: **first a distribution (this makes the admin), then a salesman, then the salesman's call.**

### Step 1: Create a distribution (you become the admin)
1. On the first screen choose **New here? Register your distribution**.
2. Enter a **distribution name**, your **email** and a **password** (at least 10 characters).
3. Press **Register**. You are signed in as the **admin** of that distribution.

> One email address can belong to only one login across all distributions. A distribution has exactly one admin.

### Step 2: Add a salesman (as the admin)
1. On the admin page find **Add a salesman**.
2. Type the salesman's **email** and press **Add salesman**.
3. The app generates a password and shows it **once**. **Copy it now.** Only a hash is stored, so it cannot be shown again.
4. The salesman appears under **Your salesmen**.

### Step 3: Log in as the salesman
1. Press **Log out** (top right of the admin page).
2. Log in with the salesman's email and the generated password.
3. You now see the salesman screen: a **Start call** button, a transcript, and **Order notes**.

### Step 4: Take an order by voice
1. Press **Start call** and **allow the microphone** when the browser asks.
2. Speak the order, for example (use names that exist in the Tally company, see [section 3](#3-what-the-live-app-needs-behind-it)):
   > "Sharma General Store ka order. Parle-G das carton, Surf Excel 1 kg paanch."
3. The agent finds the shop and products, checks stock and credit, and reads the order back. Correct anything ("nahi, paanch nahi, chhe").
4. Confirm. If a rule needs the owner (for example the credit limit), the agent says the order is **held for approval**.
5. Press **End call** when done.

Other things you can say: "pichla wala" (repeat the shop's last order), "last order cancel karo" (the agent asks first, then cancels with a reversal).

### Step 5: Approve (as the admin)
1. Log out, log in as the admin again (on another device is easier: both can be signed in at once).
2. **Orders waiting for your approval** is at the top of the admin page. Press **Approve** (or **Reject**).
3. The salesman's agent is told the result and posts the order. It appears in Tally as `BO-1xxx`.

### Step 6: Look at what happened (admin page)
- **Today:** orders posted, approvals, cancels, value.
- **How fast:** how quickly the agent starts to answer and how long tools take.
- **Live trace:** every tool call with time, result and duration.
- **Cost per order:** Gemini tokens and cost, with the working shown (an estimate).
- **Duplicate check:** press **Check now** to compare every order here with the orders TallyPrime really holds.
- **Nicknames:** teach the agent your own words for a shop or product. The order still carries Tally's exact name.

### Install it as an app (PWA)

Bolo Order is a progressive web app: it has a web app manifest and a service worker, and it is served over HTTPS. So you can install it from your browser and open it from your home screen like an app, full screen and without the address bar.

| Where | How |
|---|---|
| **Android, Chrome** | Open the live link, then the menu (⋮) and **Install app** (or **Add to Home screen**). |
| **iPhone, Safari** | Open the live link, press **Share**, then **Add to Home Screen**. |
| **Computer, Chrome or Edge** | Use the install option in the address bar or the browser menu. |

The exact wording differs between browsers and versions. After the app has been opened once online:
- it opens again with no network, from a saved copy;
- order notes written offline are kept on the phone and sent when the network is back.

The voice call itself always needs the network, and login, orders and the admin pages are never answered from a saved copy.

---

## 3. What the live app needs behind it

The web app, login and admin pages work on their own. **Voice orders need TallyPrime**, because shops, products, stock and credit are read live from Tally.

- TallyPrime runs on a separate **Windows PC** with a demo company loaded.
- The **Bolo Connector** on that PC dials out to the live app. Without it, a call cannot check stock or post: the agent says Tally is unreachable.
- Demo data in the Tally company: shop `Sharma General Store` (Sundry Debtors, with a credit limit), stock items such as `Parle-G Carton`, `Surf Excel Easy Wash 1 Kg` and `Surf Excel Easy Wash 500g`.

If the Tally PC or the connector is off, registration, login and the admin page still work, but a voice order will not go through. See [section 6](#6-run-the-bolo-connector) to start the connector.

---

## 4. Run it on your own machine

### Prerequisites
| Tool | Version |
|---|---|
| Python | 3.12 or newer (3.13 works) |
| Node.js | 22 |
| PostgreSQL | 14 or newer with the `pg_trgm` extension (a local install, a Neon project, or the Docker Compose file below) |
| Google Cloud | a project with Gemini access, and `gcloud` signed in |
| TallyPrime | on a Windows PC, see [section 5](#5-set-up-tallyprime) |

### 4.1 Get the code
```bash
git clone https://github.com/Satyajeet-code/bolo-order.git
cd bolo-order
```

### 4.2 Database
Either start the Docker Compose PostgreSQL (port **5433**, user/password/db all `bolo`):
```bash
docker compose up -d
```
or create an empty database in your own PostgreSQL. Use an **empty** database: migrations are applied in order and recorded.

### 4.3 Backend
```bash
cd backend
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then edit .env (never commit it)
```

Edit `backend/.env`. The settings you must set:

| Setting | Value |
|---|---|
| `DATABASE_URL` | `postgresql://bolo:bolo@localhost:5433/bolo` for the Compose database |
| `GOOGLE_CLOUD_PROJECT` | your Google Cloud project id |
| `GOOGLE_CLOUD_LOCATION` | `asia-south1` (default) |
| `GOOGLE_GENAI_USE_ENTERPRISE` | `TRUE` |
| `TALLY_COMPANY` | the **exact** company name in TallyPrime |
| `TALLY_URL` | `http://localhost:9000` if Tally runs on this machine |
| `TALLY_VIA_CONNECTOR` | `false` (Tally on the same machine) or `true` (Tally on another PC, then set `CONNECTOR_DEVICE_KEY`) |
| `TALLY_VOUCHER_DATE` | TallyPrime **educational** mode accepts only the 1st, 2nd or last day of a month: put one such date here (`YYYY-MM-DD`). Leave empty with a licensed Tally. |

Sign in for Gemini and apply the migrations:
```bash
gcloud auth application-default login
python -m scripts.migrate          # safe to run twice
```

Start the API:
```bash
uvicorn main:app --reload --port 8000
```
Check it: http://localhost:8000/health

### 4.4 Frontend
In a second terminal:
```bash
cd frontend
npm install
npm run dev                        # http://localhost:5173
```
Vite proxies `/api`, `/ws` and `/health` to the API on port 8000 (if that port is taken, run the API on another port and start with `API_PORT=8001 npm run dev`).

### 4.5 Use it
Open **http://localhost:5173** and follow [section 2](#2-try-the-live-app): register a distribution, add a salesman, then call as the salesman. The microphone works on `localhost` without HTTPS.

### 4.6 Optional settings
`backend/.env.example` documents the rest: WhatsApp gateway (`WAAUTO_*`, `WHATSAPP_*`), the outbox worker, Cloud Tasks, and the Gemini price settings used by the cost panel. `WHATSAPP_RECIPIENT_OVERRIDE` sends every confirmation to one number (prototype only).

---

## 5. Set up TallyPrime

On the Windows PC (about 45 minutes the first time):

1. Install **TallyPrime** (7.x) and create a company. Educational mode is free and enough.
2. **Sales Order voucher type:** *Gateway of Tally → Alter → Voucher Types → Sales Order*: set **Activate this Voucher Type** to **Yes**, **Method of Voucher Numbering** to **Automatic (Manual Override)**, and **Prevent creating duplicate Voucher Nos** to **Yes**.
3. **Master data** (the app reads it live):
   - a unit such as `pkt`
   - stock items with opening quantity and rate, for example `Parle-G Carton`
   - a `Sales Account` ledger under Sales Accounts
   - each shop as a ledger under **Sundry Debtors**, with a **credit limit** and an opening balance
4. **Switch on the API:** `F1 (Help) → Settings → Connectivity → Client/Server configuration`: **TallyPrime acts as Server**, **Port 9000**, ODBC off. Restart Tally and open the company. Check in a browser on that PC: `http://localhost:9000` answers "TallyPrime Server is Running".

> **Port 9000 has no password.** Never forward it on a router or open it in a firewall. That is why the connector exists.

TallyPrime must stay **open with the company loaded**, or the API does not answer.

---

## 6. Run the Bolo Connector

`connector/bolo_connector.py` runs on the Tally PC. It **dials out** to the app over a secure websocket (`wss://`) with a device key, forwards each request to `http://localhost:9000`, and sends Tally's answer back. It never listens on a port and never prints orders or shop names.

On the Windows PC (Python 3.9+):
```powershell
pip install "websockets>=14"
$env:BOLO_DEVICE_KEY = "<the CONNECTOR_DEVICE_KEY from the server>"
python bolo_connector.py --server wss://bolo-order-f3iyyi6wva-el.a.run.app/ws/connector
```

- The key is read from the environment, never from the command line.
- It reconnects by itself (Cloud Run closes a websocket after at most an hour).
- For a local backend with `TALLY_VIA_CONNECTOR=true`, use `--server ws://<backend-ip>:8000/ws/connector` (plain `ws://` is accepted only for this machine or a private network address).
- Make a key with: `python -c "import secrets; print(secrets.token_urlsafe(48))"` and put the same value in the server's `CONNECTOR_DEVICE_KEY`.

---

## 7. Deploy to Google Cloud Run

The repository has one `Dockerfile`: it builds the React app, then the Python API serves it on **one address** (`/`, `/api`, `/ws`).

```bash
gcloud run deploy bolo-order \
  --source . \
  --region asia-south1 \
  --project <YOUR-PROJECT> \
  --timeout 3600 --max-instances 1
```

Things the service needs (set once; a later deploy keeps them):

| What | How |
|---|---|
| Database | Cloud SQL (PostgreSQL) with `pg_trgm`; `DATABASE_URL` from **Secret Manager** |
| Connector key | `CONNECTOR_DEVICE_KEY` from Secret Manager; `TALLY_VIA_CONNECTOR=true` |
| Cookies and origins | `SESSION_COOKIE_SECURE=true`, `ALLOWED_ORIGINS=<the service's https address>` |
| Gemini | `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION=asia-south1`, `GOOGLE_GENAI_USE_ENTERPRISE=TRUE` |
| WhatsApp queue (optional) | Cloud Tasks queue plus `PUBLIC_BASE_URL`, `CLOUD_TASKS_QUEUE`, `CLOUD_TASKS_SERVICE_ACCOUNT` |

Apply the migrations to the Cloud SQL database (`python -m scripts.migrate` with `DATABASE_URL` pointing at it, through the Cloud SQL Auth Proxy, or by running the SQL files in `backend/migrations/` in order).

The `timeout 3600` matters: a voice call is one long websocket. `max-instances 1` keeps the in-app outbox worker simple. **Keep the database off the public internet** (no authorized networks): the service reaches it through the Cloud SQL connector.

---

## 8. Tests and lint

```bash
# backend (from backend/)
ruff check . && ruff format --check .
pytest                     # tests that need a real database read TEST_DATABASE_URL and skip themselves without it

# frontend (from frontend/)
npm test
npm run typecheck
npm run build
```

A throwaway database for tests: create an empty one, set `TEST_DATABASE_URL`, and run `DATABASE_URL="$TEST_DATABASE_URL" python -m scripts.migrate` first. The backend test folder is kept outside the public repository.

---

## 9. Project layout

```
backend/
  main.py            FastAPI app, routers, serves the built web app
  routes/ controllers/ services/ repository/    route -> controller -> service -> repository
  tools/             the agent's 12 tools (find_shop, check_stock, post_order, ...)
  integrations/      Gemini Live, Tally, WhatsApp clients (one class each)
  prompts.py         every model prompt, in one file
  migrations/        plain SQL, applied in order by scripts/migrate.py
frontend/            React + TypeScript + Vite (installable web app, offline notes)
connector/           bolo_connector.py: runs on the Tally PC
Dockerfile           one image for Cloud Run
compose.yaml         local PostgreSQL
```

---

## 10. Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| "Tally unreachable" during a call | The Tally PC is off, TallyPrime has no company open, or the connector is not running. Start Tally, open the company, start the connector. |
| The agent cannot find a shop or product | It must exist in the Tally company (shops under Sundry Debtors, products as stock items). Add a nickname on the admin page for a different spoken name. |
| The browser will not use the microphone | Allow the microphone for the site. Outside `localhost` the app must be on **HTTPS**. |
| Cannot log in after registering | Passwords are at least 10 characters. One email is one login across all distributions. |
| Lost the salesman's password | It is shown once and cannot be recovered. Add the salesman again with a new email. |
| Orders are dated oddly or refused in Tally | TallyPrime educational mode only accepts the 1st, 2nd or last day of a month: set `TALLY_VOUCHER_DATE`. |
| A call stops after about an hour | Cloud Run ends a websocket after its timeout. Start a new call. |
| Duplicate check lists orders "unknown here" or "not in Tally" | Orders were entered in Tally by hand, or removed from Tally after posting. It compares by order number, so it shows these on purpose. |

---

Questions or problems: open an issue on the repository.
