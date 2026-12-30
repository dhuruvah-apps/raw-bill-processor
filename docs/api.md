# REST API

The bill processor can be driven over HTTP, so a web or mobile front end, or a script, can do what the desktop app
does. It is a FastAPI application under `/api/v1`. The desktop app is unchanged and calls the same functions.

!!! note "Status"
    Built so far: **system, auth, users, settings, master data, bills, exceptions and jobs**. GSTR-1, compliance, the
    filing tracker, notifications and exports are added group by group (see the end of this page).

## Running it

```powershell
poetry run gst-api create-admin asha        # asks for the password; run once to make the first admin
poetry run gst-api serve                    # http://127.0.0.1:8000, this machine only
poetry run gst-api serve --host 0.0.0.0 --port 8000 --behind-proxy   # behind a reverse proxy
```

Open `/docs` for the interactive reference by setting `GST_AUTO_API_DOCS=1` (it is off by default on a public server).
The server writes to `logs\api\`.

## Putting it on the internet

!!! warning "Before you expose it"
    The data is client financial records, and this API can approve bills, freeze returns and send emails.
    Follow all of these.

1. **HTTPS through a reverse proxy** (Caddy, nginx or a cloud load balancer). The app speaks plain HTTP behind it.
   Start the app with `--behind-proxy` only when the proxy is on the same machine; the proxy must set
   `X-Forwarded-For` and `X-Forwarded-Proto` itself.
2. **Run one worker.** The data is in CSV and JSON files, so the app serialises writers with a lock inside the
   process. Two server processes would not share that lock.
3. **Set the allowed hosts and origins**: `GST_AUTO_API_ALLOWED_HOSTS=api.example.com` and, for a browser front end,
   `GST_AUTO_API_CORS_ORIGINS=https://app.example.com`. Neither is open by default.
4. **Set your own signing key**: `GST_AUTO_API_SECRET` (32 or more random characters). Without it a key is
   generated into `data\api_secret.key`. Anyone who has the key can make valid tokens.
5. **Rate-limit `/api/v1/auth` at the proxy** as well. The app limits sign-in to 10 tries a minute per address and
   locks an account for 15 minutes after 5 wrong passwords, but the proxy is the place to stop floods.
6. **Back up and protect `data\`** (it holds `api_users.sqlite3`, `api_secret.key` and the master files) and `.env`.
7. **Keep the machine updated** and restrict who can reach it (a firewall or VPN allow-list is stronger than any
   login).

## Signing in

`POST /api/v1/auth/login` with `{"username", "password"}` returns an **access token** (15 minutes) and a
**refresh token** (14 days, single use). Send `Authorization: Bearer <access token>` on every other request.
`POST /auth/refresh` swaps a refresh token for a new pair. Using a refresh token a second time signs the user out
everywhere, because it means the token leaked. `POST /auth/logout` ends a session.

**For a browser**, log in with `"use_cookie": true`. The refresh token is then set as an `HttpOnly`, `SameSite=Strict`
cookie (path `/api/v1/auth`, `Secure` over HTTPS) and is left out of the response body, so page scripts never see it.
Keep the access token in memory only. `POST /auth/refresh` and `/auth/logout` then take the cookie and need the
header `X-GST-Client: web` (any value), which a page on another site cannot add. Set `GST_AUTO_API_CORS_ORIGINS` to
the web app's address; `*` is refused because the API uses credentials.

| Rule | Detail |
| --- | --- |
| Passwords | At least 12 characters, not containing the username, hashed with argon2 |
| Lock-out | 5 wrong passwords lock the account for 15 minutes (423) |
| Account changes | Disabling a user or changing their role works on their current token at once |
| Errors | The same 401 for a wrong password and an unknown user |

## Roles

| Role | May |
| --- | --- |
| `viewer` | Read: settings, master data, version |
| `operator` | Everything a viewer can, and change master data |
| `admin` | Everything, and change settings and secrets, manage users, read the logs |

A role may do everything the ones before it may. The last active admin cannot be demoted or disabled.

## Endpoints

| Group | Endpoints |
| --- | --- |
| **system** | `GET /system/health` (public), `GET /system/version`, `GET /system/logs`, `GET /system/logs/{id}?lines=` (admin) |
| **auth** | `POST /auth/login`, `/auth/refresh`, `/auth/logout`, `/auth/change-password`; `GET /auth/me` |
| **users** (admin) | `GET /users`, `POST /users`, `PATCH /users/{username}` (role, active, new password) |
| **settings** | `GET /settings`, `PUT /settings`, `POST /settings/reset` (admin to change); `GET`/`PUT /settings/secrets` (admin) |
| **master-data** | `GET /master-data`; for `clients` and `vendors`: list, `GET`/`POST`/`PUT`/`DELETE`, `POST …/import` (file upload), `GET …/template?format=xlsx|csv` |
| **bills** | `GET /bills` (filters, paging), `GET /bills/summary`, `GET /bills/{hash}`, `GET /bills/{hash}/source` (the original file), `PATCH /bills/{hash}` (correct), `POST /bills/{hash}/decision` (approve or reject), `POST /bills/queue`; jobs: `POST /bills/process`, `POST /bills/retry` |
| **jobs** (operator) | `GET /jobs`, `GET /jobs/{id}` |
| **exceptions** | `GET /exceptions/summary`, `/bills`, `/files`, `/targets`; originals at `GET /exceptions/bills/{client}/{hash}/source` and `GET /exceptions/files/{client}/source?source_file=`; operator actions: `POST /exceptions/bills/{client}/{hash}/release`, `/move`, `/discard` and `POST /exceptions/files/{client}/discard` |

### Exceptions

Bills that fail a hard check at intake are held, not queued, and files that cannot be read are listed as failed. Each
held bill carries `reason_codes`, a plain-language `reason_text`, and `suggested_target` (the client whose GSTIN is
printed on it, when that is another client).

- **Release** corrects a held bill and sends it to review. The request body is like a bill correction, and can also
  set `supply_direction`. The bill must then pass every check a freshly read bill passes; if it does not, nothing
  changes and the **422** carries `{"message": ..., "reasons": [...]}`. A released bill is queued at once, so it
  appears in `GET /bills`.
- **Move** sends a bill dropped into the wrong client's folder to the client whose GSTIN is printed on it. The bill is
  classified again for that client (sale or purchase, other party) and checked; `released` says whether it reached the
  review queue or is held there for another reason, listed in `reasons`.
- **Discard** needs a reason, which is logged. The archived original stays. A failed file is moved to a `discarded`
  folder, not deleted.

### Bills

Bills are addressed by `record_hash` within a period (`?period=11-2026`; left out, the starting period in Settings).
`GET /bills` shows the ones waiting for a decision; `approval_status=APPROVED|REJECTED|ALL` changes that. A bill's
`review_notes` lists what the checks found, and `needs_confirmation` is true when a GST rate or HSN/SAC was guessed
from the item names.

- **Correct** with `PATCH`: send only the `changes` you want (unknown fields are refused), optionally the complete new
  `items`, and `confirm_guess: true` once the operator has checked a guessed rate or code. Correcting the GSTIN or
  invoice number gives the bill a **new `record_hash`**, which is in the response. Only pending bills can be corrected.
- **Decide** with `POST …/decision` and `{"status": "APPROVED"|"REJECTED", "reason": "..."}`. A bill with a guessed
  rate or code, or a credit or debit note to an unregistered buyer that cannot be placed in the GSTR-1, is refused with
  **409** and `{"code": "guess_unconfirmed" | "note_unplaced", "message": ...}`.
- **The original** (`/source`) comes from the archive. PDFs and images open inline; other types download.

### Background jobs

Reading bills takes minutes, so `POST /bills/process` and `/bills/retry` return **202** with a job and a `Location`
header at once. Poll `GET /jobs/{id}`:

```json
{"id": "9f3a1c0b72de", "kind": "process-bills", "status": "running", "messages": ["[Processing] 33AABCT1234D1Z1 | 11-2026 | sales.csv"],
 "result": {}, "error": ""}
```

`status` goes `queued`, `running`, then `succeeded` (with a `result`) or `failed` (with an `error`). `messages` are the
progress lines the run logged. Rules:

- Jobs run **one at a time** and hold the workspace write lock. While one runs, any request that writes answers **409**
  with a `Retry-After` header instead of waiting; reads are never blocked.
- Starting a kind of job that is already waiting or running answers **409** with that job's id.
- Processing needs the Gemini key and Gmail app password; without them the request is refused with **409** before a job
  starts.
- Jobs are kept in memory (the last 100). A restart forgets them, but the work they did is in the files.

How errors look:

- **A value the API understood but cannot accept** is a **422** that names the problem. For settings it is
  `{"detail": {"setting": "due_day_gstr3b", "reason": "must be between 1 and 28"}}`, and nothing is saved.
- **A record that is not there** is **404**, and **a clash** (a GSTIN or client code already used) is **409**.
- **An upload** must be `.csv`, `.txt` or Excel and at most 5 MB.

The API key and the Gmail password can be set with `PUT /settings/secrets` but are **never returned**: the read side
says only which are filled in. Only the names of changed secrets are logged.

Creating a client, or importing new ones, also creates its folders, as the desktop app does.

## What is recorded

Every sign-in (and refusal), user change, settings change, master-data change and log read is an audit line in
`logs\api\`, with who did it. See [Logs](logging.md).

## Still to come

In this order: **GSTR-1**, **compliance**
(hygiene, upload status, practice overview, GSTR-2B, GSTR-3B), the **filing tracker** and notices,
**notifications** (reminders, Gmail fetch) and **exports** (Tally). The Gmail fetch will use the same job mechanism. Moving the desktop app onto the API, sign-in through an
identity provider (OpenID Connect) with two-factor, and several practices in one deployment are later steps; the
user store sits behind a small interface and every user already carries a `practice`, so they can be added without
rewriting the routers.
