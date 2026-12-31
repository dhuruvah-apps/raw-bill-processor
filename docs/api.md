# REST API

The bill processor can be driven over HTTP, so a web or mobile front end, or a script, can do what the desktop app
does. It is a FastAPI application under `/api/v1`. The desktop app is unchanged and calls the same functions.

!!! note "Status"
    Built: **system, auth, users, settings, master data, bills, exceptions, GSTR-1, GSTR-2B, compliance, filing tracker,
    notifications, exports and jobs**. The GSTR-3B and challan modules are parked, as in the desktop app.

## Running it

```powershell
poetry run gst-api create-admin asha        # asks for the password; run once to make the first admin
poetry run gst-api serve                    # http://127.0.0.1:8000, this machine only
poetry run gst-api serve --host 0.0.0.0 --port 8000 --behind-proxy   # behind a reverse proxy
```

Open `/docs` for the interactive reference by setting `GST_AUTO_API_DOCS=1` (it is off by default on a public server).
The server writes to `logs\api\`.

To give a front end the API's description without running a server, `poetry run gst-api openapi --out openapi.json` writes
it (the web app generates its TypeScript types from that file).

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
8. **Keep two-factor required** (`GST_AUTO_API_REQUIRE_TOTP`, admins by default; `operator` or `viewer` to extend it)
   and keep each user's recovery codes somewhere safe. See [Signing in](#two-factor-sign-in-authenticator-app).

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

### Two-factor sign-in (authenticator app)

Any user can turn on a time-based one-time code (TOTP), the kind Google Authenticator, Microsoft Authenticator and
similar apps make. **Admins must use it by default.** `GST_AUTO_API_REQUIRE_TOTP` names the weakest role that must:
`admin` (the default), `operator` (operators and admins), `viewer` (everyone) or `off`. Anything else stops the server
at start, so a typo cannot switch the rule off.

A user who must use it but has not set it up can still sign in (with the password alone, or they could not set it
up), but every endpoint except `GET /auth/me`, `POST /auth/totp/setup`, `POST /auth/totp/enable` and
`POST /auth/change-password` answers **403** `mfa_setup_required`. `mfa_setup_required` in the sign-in reply and in
`GET /auth/me` says so. The rule is about the account, not the token: the same token works as soon as two-factor is
on, and a user whose two-factor is reset goes back to setting it up. Run `gst-api create-admin`, sign in, set it up.

1. `POST /auth/totp/setup` with `{"current_password"}` returns a `secret` and an `otpauth_uri` to show as a QR code. It
   asks for the password so that a stolen access token cannot enrol someone else's phone. Nothing about signing in
   changes yet.
2. `POST /auth/totp/enable` with `{"code"}` (six digits from the app) turns it on and returns 10 **recovery codes**, shown
   only once. They are one-time codes for a lost phone and are stored only as digests.
3. From then on `POST /auth/login` with the right password answers `{"mfa_required": true, "mfa_token", "expires_in": 300}`
   and **no tokens**. `POST /auth/login/totp` with `{"mfa_token", "code", "use_cookie"}` finishes the sign-in. `code` is
   the app's six digits or an unused recovery code. Users who do not have it on, and are not required to, are not affected.
4. `POST /auth/totp/disable` with `{"current_password", "code"}` turns it off and ends the user's sessions.

A code works once (the previous and next 30-second step are accepted, for clocks that differ a little). Wrong codes
count toward the same lock-out as wrong passwords (5 in a row lock the account for 15 minutes), and signing in again
with the password does not clear that count. `GET /auth/me` shows `totp_enabled`.

**Lost phone:** an admin can turn it off with `DELETE /users/{username}/totp`. If the only admin is locked out, run
`poetry run gst-api reset-totp <username>` on the server.

The secret is stored encrypted with a key made from the signing key. **If you change `GST_AUTO_API_SECRET`, stored
secrets can no longer be read**: those users sign in with a recovery code, or an admin resets their two-factor.

### Signing in through an identity provider (OpenID Connect)

Any standard OIDC provider works (Microsoft Entra ID, Google, Keycloak, Okta, ...): the API needs only its issuer
address and a client registered with it. **Password sign-in stays for everyone**; this is an extra way in. The provider
checks the person, with its own two-factor, and the API then issues the same access and refresh tokens, so every
endpoint and role works as before.

Set these in the server's environment (not through the API, so nobody who can change settings can point sign-in at
another provider). Setting nothing leaves it off; a wrong or unsafe value stops the server at start.

| Variable | Meaning |
| --- | --- |
| `GST_AUTO_API_OIDC_ISSUER` | The provider's issuer address (`https`; `http` only for localhost). Its discovery document is read from `…/.well-known/openid-configuration` and must name this same issuer |
| `GST_AUTO_API_OIDC_CLIENT_ID` | The client id the provider gave this application |
| `GST_AUTO_API_OIDC_CLIENT_SECRET` | The client secret (leave empty for a public client; PKCE is always used) |
| `GST_AUTO_API_OIDC_REDIRECT_URI` | The full address of `GET /api/v1/auth/oidc/callback` as the browser reaches it, registered with the provider. It is never worked out from the request |
| `GST_AUTO_API_OIDC_FRONTEND_URL` | Optional. The web app the browser is sent to after signing in. Without it, the callback answers with the tokens as JSON |
| `GST_AUTO_API_OIDC_SCOPES` | Optional. Default `openid email profile` |
| `GST_AUTO_API_OIDC_AUTO_CREATE_DOMAINS` | Optional. See below. Empty (the default) means nobody is created automatically |

**The flow.** A page links to `GET /auth/oidc/login` (a navigation, not a fetch; `GET /auth/oidc/status` says whether to
show the button). The browser goes to the provider, the person signs in, and the provider sends the browser to
`/auth/oidc/callback`. The API checks the state and PKCE verifier (kept in a signed, ten-minute cookie only that browser
has), trades the code for an ID token, and verifies the token's signature against the provider's published keys, its
issuer, audience, expiry and the nonce of this sign-in; only RSA, PSS and ECDSA signatures are accepted. It then sets the
refresh token as the usual `HttpOnly` cookie and sends the browser to the web app, which calls `POST /auth/refresh`
(with the `X-GST-Client` header) to get an access token. No token ever appears in an address. A failed sign-in goes to
the web app with `?oidc_error=` and one of `denied`, `invalid`, `expired`, `failed`, `not_registered`, `inactive` or
`provider_unreachable`; without a web app configured it is a JSON error with the same `code`.

**Who may sign in.** The provider vouching for a person is not enough; they must also be a user here:

1. A provider account already tied to a user signs in as that user (the provider's stable id, so a changed e-mail address
   does not matter).
2. Otherwise the provider's **verified** e-mail address is matched to a user an admin registered with it
   (`POST /users` with `email`, and no `password` for a user who will only use the provider; or `PATCH /users/{name}` with
   `email`). The account is then tied to that user. An address the provider does not mark as verified is never used,
   because at some providers anyone can claim any address. A user already tied to one provider account is not tied to a
   second one; an admin clears it with `DELETE /users/{username}/oidc`.
3. Otherwise, only if the address's domain is in `GST_AUTO_API_OIDC_AUTO_CREATE_DOMAINS` (comma-separated, exact domains
   such as `example.com`), a **viewer** is created with no password. Think before you set it: a viewer can read every
   client's data, so list only a domain whose every account you trust. Anyone else is refused (`not_registered`).

A user who has no password (`password_login: false` in `GET /auth/me`) can only sign in through the provider, so the
provider's two-factor is the one that counts and `GST_AUTO_API_REQUIRE_TOTP` does not ask them for a local one. Require
two-factor at the provider. Setting a password for such a user (`PATCH` with `new_password`) lets them use it, and then
the local rule applies to them too.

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
| **auth** | `POST /auth/login`, `/auth/login/totp`, `/auth/refresh`, `/auth/logout`, `/auth/change-password`; `/auth/totp/setup`, `/enable`, `/disable`; `GET /auth/me`; `GET /auth/oidc/status`, `/login`, `/callback` |
| **users** (admin) | `GET /users`, `POST /users`, `PATCH /users/{username}` (role, active, email, new password), `DELETE /users/{username}/totp` (reset two-factor), `DELETE /users/{username}/oidc` (unlink the provider account) |
| **settings** | `GET /settings`, `PUT /settings`, `POST /settings/reset` (admin to change); `GET`/`PUT /settings/secrets` (admin) |
| **master-data** | `GET /master-data`; for `clients` and `vendors`: list, `GET`/`POST`/`PUT`/`DELETE`, `POST …/import` (file upload), `GET …/template?format=xlsx|csv` |
| **bills** | `GET /bills` (filters, paging), `GET /bills/summary`, `GET /bills/{hash}`, `GET /bills/{hash}/source` (the original file), `PATCH /bills/{hash}` (correct), `POST /bills/{hash}/decision` (approve or reject), `POST /bills/queue`; jobs: `POST /bills/process`, `POST /bills/retry` |
| **jobs** (operator) | `GET /jobs`, `GET /jobs/{id}`, `GET /jobs/{id}/events` |
| **exceptions** | `GET /exceptions/summary`, `/bills`, `/files`, `/targets`; originals at `GET /exceptions/bills/{client}/{hash}/source` and `GET /exceptions/files/{client}/source?source_file=`; operator actions: `POST /exceptions/bills/{client}/{hash}/release`, `/move`, `/discard` and `POST /exceptions/files/{client}/discard` |
| **gstr1** | `GET /gstr1` (overview), `POST /gstr1/refresh`, `POST /gstr1/freeze`, `POST /gstr1/nil`, `POST /gstr1/{client}/notes`, `POST /gstr1/{client}/iff` (file upload), `GET /gstr1/{client}/files/json|review` |
| **gstr2b** | `GET /gstr2b`, `POST /gstr2b/reconcile` (operator), `GET /gstr2b/{client}`, `GET /gstr2b/{client}/report`; files: `GET`/`POST /gstr2b/{client}/files`, `DELETE /gstr2b/{client}/files/{name}` |
| **compliance** | `POST /compliance/gst-errors/check`, `GET /compliance/gst-errors`, `GET /compliance/gst-errors/file`, `POST /compliance/uploads/scan`, `GET /compliance/overview`, `GET /compliance/overview/export` |
| **tracker** | `GET /tracker`, `POST /tracker/returns/arn`, `GET`/`POST /tracker/notices`, `POST /tracker/notices/reply`, `GET /tracker/notices/alerts`, `POST /tracker/notices/alerts/send` |
| **notifications** (operator) | `GET /notifications/reminders`, `GET /notifications/vendor-reminders`; jobs: `POST /notifications/reminders/send`, `POST /notifications/vendor-reminders/send`, `POST /notifications/gmail/fetch` |
| **exports** | `GET /exports/tally`, `POST /exports/tally` (operator), `GET /exports/tally/{client}` |

### Exports

- **Tally:** `POST /exports/tally?period=11-2026` (operator) writes each client's voucher-import XML from its
  **approved** bills and returns `{period, files: [{client_code, name, file_name, vouchers}], held_left_out}`. A new export
  replaces the earlier file, and a client with no approved bills gets none (its old file is removed). While bills are
  held in Exceptions, or files failed, the export is refused with **409** `exceptions_open`, because they would be missing
  from Tally unnoticed; release or discard them first, or send `leave_out_held=true` to export anyway. `GET /exports/tally`
  lists the files of the last export and `GET /exports/tally/{client_code}` downloads one, to import in Tally Prime
  (Import Data > Vouchers). Export is quick, so it is not a job.

### Notifications

- **Client reminders:** `POST /compliance/uploads/scan` makes the list of clients with nothing uploaded.
  `GET /notifications/reminders?period=11-2026` previews it: each client is `SEND`, `NO_EMAIL` (no valid address) or
  `ALREADY_SENT` (reminded for this period). Without the scan it answers **409** `scan_needed`.
  `POST /notifications/reminders/send` with `{"confirm": true}` emails the `SEND` clients. It pauses between emails
  (Settings), so it is a **job**: poll `GET /jobs/{id}`. The result is `{period, sent, skipped, failed: [{client, reason}]}`;
  a client whose email failed is not recorded as reminded, so the next run tries it again. It answers **409**
  `email_not_configured` when the Gmail sender is not set, and `nothing_to_send` when nobody needs a reminder, and
  starts no job in either case.
- **Gmail fetch:** `POST /notifications/gmail/fetch` with `{"include_read": false}` saves the bills clients emailed into
  their upload folders and records GSTR-3B approval replies. It only reads the mailbox (nothing is marked as read) and never
  saves the same email twice. It is a **job**; the result is `{period, saved_files, clients, approvals, unmatched: [{sender,
  subject, attachments}]}`, where `unmatched` are emails with bills from senders that match no client. Read the saved files
  with `POST /bills/process`.
- **Vendor reminders:** after a GSTR-2B reconciliation, `GET /notifications/vendor-reminders` previews the vendors who would
  be emailed about invoices a client booked that GSTR-2B does not show or shows differently (one per client and vendor, with
  the invoice count and the tax at risk). Each is `SEND`, `NO_EMAIL` (no address in the vendor master data; add the vendor with
  `POST /master-data/vendors`, or `PUT /master-data/vendors/{gstin}` if it is listed) or `ALREADY_SENT` (emailed for this period). `POST /notifications/vendor-reminders/send`
  with `{"confirm": true, "cc_client": false}` emails them as a **job**, and answers **409** `reconcile_needed`,
  `email_not_configured` or `nothing_to_send` as the client reminders do. These emails go to people outside the practice:
  check the preview first. The result is `{period, sent, skipped, failed: [{vendor, reason}]}`; a failed vendor is tried again
  next time.

### Filing tracker and notices

- **Returns:** `GET /tracker?period=11-2026` gives each client's returns for the period with the deadline, status
  (`PENDING`, `OVERDUE`, `FILED_ON_TIME`, `FILED_LATE`, and `OPTIONAL` or `PAY_IF_DUE` for a quarterly filer's off
  months), acknowledgement number and any late fee, plus the year's notices and the client list. Reading it brings the
  registers up to date, so while a background job has the files it answers **409** and can be tried again.
  `POST /tracker/returns/arn` (operator) records the ARN (letters and digits only) and the filing date, which cannot be in
  the future; it marks the return filed on time or late. A return that is not due for the client in that period is 404.
- **Notices:** a notice belongs to a financial year, given as `?fy=2026-27` (left out: the year of the starting
  period). `POST /tracker/notices` logs a notice received on the GST portal. The reply deadline is the `due_date` sent, or
  the standard time for the form (Settings > Timing). A notice with the same reference is replaced only when
  `replace_existing` is true, otherwise **409** `notice_exists`. `POST /tracker/notices/reply` records the reply ARN and
  date and closes the notice; a second reply is **409** `notice_closed`. The notice reference goes in the request body, not
  the path, because references can contain `/`.
- **Deadline alerts:** `GET /tracker/notices/alerts` (operator) previews the open notices within a week of the deadline,
  within 48 hours or overdue that the partners have not been emailed about at that level, and who would be told.
  `POST /tracker/notices/alerts/send` (operator) emails them and needs `{"confirm": true}`. It answers `sent: 0` when
  there is nothing new, **409** `no_recipients` or `email_not_configured` when the Gmail sender is not set up, and
  **502** when the mail server could not be reached (the details are in the log, not the reply).

### Compliance

- **GST error check:** `POST /compliance/gst-errors/check` (operator) checks every client's approved bills and rewrites
  the sales and purchase files the returns are built from, so it is a write and takes its turn on the lock. Bills not
  approved yet are left out and counted. `GET /compliance/gst-errors` then lists the flagged bills with what is wrong
  with each (`errors`), and `/gst-errors/file` downloads them as a CSV.
- **Uploads:** `POST /compliance/uploads/scan` (operator) looks in each client's folder and reports who has uploaded;
  `needs_reminder` marks clients with nothing uploaded. It rewrites the follow-up list the reminder emails use.
- **Practice overview:** `GET /compliance/overview` gives every client's upload status, review counts, held bills,
  GSTR-1 and GSTR-3B status and open notices, with a `priority` (`URGENT`, `ATTENTION`, `ON_TRACK`, `DONE`) and the
  next step as a code (`REPLY_NOTICE`, `FILE_OVERDUE`, `CHASE_CLIENT`, `FIX_EXCEPTIONS`, `REVIEW_BILLS`,
  `FILE_RETURNS`, `WATCH_NOTICE`, `NOTHING`) with a count, most urgent first. Building it refreshes the filing register,
  so while a background job has the files it answers **409** and can be retried. `/overview/export` is the same table
  as an Excel sheet.

The GSTR-3B and challan summaries are still parked, as in the desktop app: they depend on tax judgement (credit set-off,
reversals, opening ledgers) that a chartered accountant should confirm first, so they are not in the API yet.

### GSTR-2B

The reconciliation matches each client's purchase books to the GSTR-2B the portal gives, invoice by invoice. The books are
the purchase bills that passed the GST error check, so run `POST /compliance/gst-errors/check` first.

1. **Put the file in.** `POST /gstr2b/{client}/files?period=` (operator, multipart `file`) takes the portal's GSTR-2B as
   `.json`, or `.xlsx`/`.xls`, up to 20 MB. A JSON file is checked to be for this client's GSTIN and this period (the file
   carries both), and is stored as `GSTR2B_<gstin>_<period>.<ext>`. Every file in the folder is read, so a second upload would
   count invoices twice: it is refused with **409** `gstr2b_exists` (listing the files) unless `replace=true`, which removes the
   earlier ones. `GET …/files` lists them and `DELETE …/files/{name}` removes one. The JSON layout is the portal's; the Excel
      reader expects the columns of the portal's B2B sheet and **has not been tried on a real portal download**, so prefer the JSON.
2. **Reconcile.** `POST /gstr2b/reconcile?period=` (operator) writes the reports and returns, for every client, a `status`
   (`RECONCILED_100%`, `REVIEW(n_items)`, `MISSING_2B_FILE` when it has bills but no file, or `NO_BOOKS_OR_2B`), the tax in the
   books and in GSTR-2B, the counts of matched, missing and mismatched invoices, and totals. `GET /gstr2b` reads the last
   result without running anything (`reconciled: false` before the first run).
3. **Look at the differences.** `GET /gstr2b/{client}?status=&limit=&offset=` lists the client's invoices with a `status`
   (`EXACT_MATCH`, `FUZZY_TOLERANCE_MATCH`, `VALUE_OR_TAX_MISMATCH`, `INELIGIBLE_IN_2B`, `IN_BOOKS_NOT_IN_2B`,
   `IN_2B_NOT_IN_BOOKS`), both sides' amounts and a suggested action code. `GET /gstr2b/{client}/report` downloads the Excel
   workbook. The match tolerances are in Settings, under Checks.
4. **Chase vendors.** See *Vendor reminders* under Notifications.

!!! warning "A working aid, not advice"
    The amounts the reconciliation calls `eligible` or `claimable`, and the suggested portal action (IMS), are the tool's
    reading of the match. They are for a person to check; they are not advice on what to claim in GSTR-3B or what to accept or
    reject in the portal.

### GSTR-1

`GET /gstr1?period=11-2026` lists every client with its status (`BLOCKED`, `CHANGED`, `NO_SALES`, `READY`,
`QUARTERLY` or `FROZEN`, most urgent first), totals, `can_freeze`, and for a blocked client a list of `blockers`
(`held_bills`, `gst_errors`, `notes_need_answer`, `sales_file`, `turnover_band_missing`, `iff_file_missing`). It only
reads what the last check left; `POST /gstr1/refresh` checks the approved bills again first (this rewrites each client's
sales file) and returns the same overview.

- **Freeze** with `POST /gstr1/freeze` and `{"client_codes": [...], "confirm_no_unsupported_supplies": true}`. The
  confirmation is a **required** field, and only `true` is accepted: it is the operator's declaration that the period
  has no exports, SEZ supplies, nil-rated or exempt supplies, reverse charge, advances, amendments, receipt, payment
  or refund vouchers, or delivery challans. Send it only when a person has actually confirmed it; it is recorded in the
  snapshot with their name. The response lists `frozen` clients and `skipped` ones with the reason (nothing is forced
  through).
- **Missing document numbers:** a client with gaps in its numbering is frozen only when you also list it in
  `cancelled_numbers_confirmed_for`, after the operator has confirmed the missing numbers were cancelled. The gaps are in
  the client's `gaps`.
- **Nil return:** `POST /gstr1/nil` needs both `confirm_no_unsupported_supplies` and `confirm_no_sales`, and works only
  for a client with no approved sales.
- **Notes:** `unplaced_notes` lists credit and debit notes to unregistered buyers that need an answer. Answer them with
  `POST /gstr1/{client}/notes` (`against_b2cl`: the invoice was above Rs 1,00,000 and to another state).
- **IFF file** (quarterly clients): upload the `.json` filed on the portal in month 1 or 2, while preparing the last
  month of the quarter, so those invoices and notes are not reported twice.
- **Downloads:** `GET /gstr1/{client}/files/json` is the file for the GST portal, and `/review` its Excel copy.

!!! warning
    The GSTR-1 JSON is built from the approved bills and is untested against the GST portal. Have your CA review it
    before filing, as with the desktop app.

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

**Following a job live.** `GET /jobs/{id}/events` is a server-sent event stream (`text/event-stream`) of the same job.
Each `job` event holds the whole job as JSON, exactly as `GET /jobs/{id}` returns it: one at once when you connect,
then one after each new progress line or change of status. The stream ends after the event whose status is `succeeded`
or `failed`, so there is nothing to resume: after a dropped connection, connect again and the first event is the
current state. A `: keep-alive` comment goes out about every 15 seconds while the job waits or runs. The token is sent
in the `Authorization` header and checked when the stream opens (never in the address, so it stays out of access logs);
a browser's `EventSource` cannot send it, so read the stream with `fetch`. Behind nginx the reply carries
`X-Accel-Buffering: no`; other proxies must not buffer it either. The stream never waits for the write lock.

How errors look:

- **A value the API understood but cannot accept** is a **422** that names the problem. For settings it is
  `{"detail": {"setting": "due_day_gstr3b", "reason": "must be between 1 and 28"}}`, and nothing is saved.
- **A record that is not there** is **404**, and **a clash** (a GSTIN or client code already used) is **409**.
- **An upload** must be `.csv`, `.txt` or Excel and at most 5 MB.

The API key and the Gmail password can be set with `PUT /settings/secrets` but are **never returned**: the read side
says only which are filled in. Only the names of changed secrets are logged.

Creating a client, or importing new ones, also creates its folders, as the desktop app does.

## What is recorded

Every sign-in (and refusal), user change, two-factor change, settings change, master-data change and log read is an audit line in
`logs\api\`, with who did it. See [Logs](logging.md).

## Several practices

One server serves **one practice**: its workspace folder, its `.env`, its users and its job queue. To serve several
practices, run one server per practice, each with its own workspace, port and signing key, and let the reverse proxy
pick by host name:

```powershell
$env:GST_AUTO_HOME = "D:\practices\asha"; $env:GST_AUTO_API_SECRET = "<key for asha>"; poetry run gst-api serve --port 8001 --behind-proxy
$env:GST_AUTO_HOME = "D:\practices\ravi"; $env:GST_AUTO_API_SECRET = "<key for ravi>"; poetry run gst-api serve --port 8002 --behind-proxy
```

Send `asha.example.com` to port 8001 and `ravi.example.com` to port 8002, and give each its own
`GST_AUTO_API_ALLOWED_HOSTS`, `GST_AUTO_API_CORS_ORIGINS` and OIDC settings. This keeps client records, users, secrets
(Gemini key, Gmail password) and background jobs apart by construction, so one practice can never see another's data,
and one slow job never holds up another practice. It is also why the rule above of one worker per server still holds.

The data folders are fixed when the program starts, so a single server cannot switch between workspaces per request. A
shared server would first need every module that reads the workspace changed, and one mistake there would show one
practice's clients to another. If you ever need one sign-in across practices, put it in front (an identity provider)
rather than inside this server.

## Still to come

Later steps: the parked GSTR-3B and challan modules, after a chartered accountant has confirmed the set-off rules.

The desktop app is not being moved onto the API. Its dialogs hold no data logic: they call the same pipeline functions
as the routers, and a test keeps the two from importing each other. The web app is the interface that grows from here.
