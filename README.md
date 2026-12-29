# GST Compliance Automation Suite — Master SOP & Monthly Calendar (20+ Clients)

An end-to-end, local-first GST compliance pipeline built for an accounting practice managing **20+ clients** (Tamil Nadu / Pan-India). It automates client data collection, multi-format OCR/Excel extraction, Sales vs. Purchase classification, GST hygiene validations, SHA-256 frozen GSTR-1 JSON generation, GSTR-2B/IMS reconciliation, vendor follow-ups, Section 49A/49B GSTR-3B set-offs, client challan approval tracking, ARN logging, notice SLA escalations, and annual GSTR-9/9C variance audits.

---

**Documentation:** <https://billprocessor.dhuruvah.in> (user guide, release process, API reference and
changelog). Preview it locally with `poetry install --with docs` then `poetry run docs-serve`. When you add
or change a feature, update its page under `docs\` in the same commit.

---

## 1. Directory & Script Inventory

Place all files inside one root folder (`C:\GST_Automation\`):

```text
GST_Automation/
├── README.md                              # This Master SOP & Monthly Calendar
├── .env                                   # API keys, Gmail credentials & partner alert emails
├── pyproject.toml / poetry.lock           # Python dependencies (Poetry) — Python version pinned in .python-version
├── data/                                  # Hand-maintained master data
│   ├── client_master.csv                  # Master list of 20+ clients (Code, Name, GSTIN, Freq, Email, WhatsApp)
│   ├── vendor_master.csv                  # Auto-populated supplier GSTIN -> email directory
│   └── opening_ledgers_<MM-YYYY>.csv      # Opening ITC/Cash ledger balances, RCM & Rule 42/43 reversals
│
├── reports/                               # ALL generated reports (never written to the project root)
│   ├── <MM-YYYY>/
│   │   ├── 01_Intake/                     # pending_reminders_<MM-YYYY>.csv
│   │   ├── 03_Hygiene/                    # all_hygiene_exceptions_<MM-YYYY>.csv
│   │   ├── 04_GSTR1/                      # gstr1_consolidated_summary_<MM-YYYY>.csv
│   │   ├── 06_GSTR2B/                     # gstr2b_consolidated_summary_*.csv, vendor_itc_followup_*.csv
│   │   ├── 09_GSTR3B/                     # gstr3b_challan_summary_*.csv, gstr3b_approvals_log_*.csv
│   │   ├── 10_Dashboard/                  # practice_health_dashboard_<MM-YYYY>.xlsx
│   │   └── notifications/                 # sent_*_log_<MM-YYYY>.csv (emails already sent)
│   ├── annual/<FY>/                       # filing_register, gst_notices_register, GSTR9 audit, notice SLA alert log
│   └── system/                            # fetched_emails_log.csv
├── logs/<command>/                        # <command>_YYYY-MM-DD.log (console output of every run, 30-day retention)
├── docs/                                  # TECHNO_FUNCTIONAL_SPEC.pdf (gst spec-pdf), techno_spec.md
│
├── src/gst_auto/                          # The tool (Python package, `gst` command)
│   ├── cli.py / __main__.py               # `gst <command>` / `python -m gst_auto <command>` dispatcher
│   ├── core/                              # workspace paths, run logging, exception lifecycle helpers
│   ├── pipeline/
│   │   ├── intake.py                      # gst intake           — live watcher + Gemini OCR + Excel/CSV/PDF router
│   │   ├── bill_review.py                 # gst bill-review      — queue and approve/reject processed bills
│   │   ├── gui.py                         # gst gui / gst-gui    — desktop operator application
│   │   ├── tally_export.py / tally_xml.py # gst tally-export     — Tally Prime voucher XML from canonical bills
│   │   ├── intake_status.py               # gst intake-status    — upload status & pending_reminders CSV
├── tests/                                 # pytest suite (poetry run pytest)
│
├── scripts/
│   └── gst_menu.ps1                       # Raw bill processing and Tally export menu (Options 0–5)
│
└── GST_Clients/
    └── {ClientCode}_{15DigitGSTIN}/
        └── 2026-27/
            ├── 09_Notices_And_Replies/    # Store notice & reply PDFs (auto-sealed with SHA-256)
            └── {MM-YYYY}/
                ├── 01_Raw_Uploads/        # Incoming .jpg, .png, .pdf, .csv, .xls, .xlsx
                ├── 02_Processed/          # canonical_ready.csv, sales_hygiene_passed.csv, purchase_hygiene_passed.csv
                ├── 03_Exceptions/         # intake_exceptions.csv, intake_failures.csv, hygiene_exceptions.csv, FAILED_*, gstr1/gstr2b_recon/gstr3b_issue.json (auto-removed once resolved)
                ├── 04_GSTR1_Snapshot/     # GSTR1_{GSTIN}_{MMYYYY}_v1.json, Review.xlsx, snapshot_manifest.json
                ├── 05_GSTR2B_Input/       # Drop portal-downloaded GSTR-2B JSON/Excel here
                ├── 06_2B_Reconciliation/  # 2B_Recon_{GSTIN}_{MMYYYY}.csv & multi-sheet Excel report
                ├── 07_GSTR3B_Draft/       # GSTR3B_Draft_{GSTIN}_{MMYYYY}.json (stores client approval metadata)
                └── 08_Filed_Acknowledgments/ # Drop filed GSTR-1 / GSTR-3B acknowledgment PDFs here
```

### Install & run

```powershell
pyenv local 3.13.1          # version pinned in .python-version
poetry install              # installs the package + the `gst` command
poetry run gst --help       # list commands
poetry run gst intake --retry-failed  # retry files quarantined after bill-processing failures
poetry run gst tally-export 11-2026  # export canonical bills as Tally Prime voucher XML
poetry run gst bill-review 11-2026 --queue  # queue and review processed bills
poetry run gst gui                       # open the desktop GUI
.\scripts\build_gui.ps1                  # build dist\RawBillProcessor\ and the MSI
poetry run pytest           # run tests
poetry run mypy             # strict type check (src + tests)
poetry run pyright          # same engine as Pylance, so the editor and this command agree
poetry run ruff check src tests   # lint (annotations, import order, modern syntax, unused imports)
```

### Phase secret setup

Copy `.env.example` to `.env` and set `PHASE_TOKEN` to a Personal Access Token or Service Account Token
from [console.phase.dev](https://console.phase.dev). Keep `PHASE_APP_NAME=RawBillProcessor` and
`PHASE_ENV_NAME=Development`.

The app uses `GEMINI_API_KEY` and `GMAIL_APP_PASSWORD` from the local `.env` first. Phase is contacted only
when either required secret is missing from `.env`/the environment. The local `.env` can therefore contain
all application secrets without requiring Phase access.

### Raw bill processing and Tally export

The intake stage accepts camera/scanner images, PDF scans and spreadsheet uploads. Gemini extracts invoice
line items and fields from handwritten or printed bills, while deterministic enrichment fills state codes
from GSTINs, HSN/SAC from item descriptions, and GST tax splits from bill totals or printed tax rates.
Unavailable values remain blank instead of being invented.

The desktop GUI uses the same processing, review and Tally export backend as the CLI. It provides a
bill-image preview, extracted values, item-level GST rates, approve/reject controls and Tally export.
The GUI language selector supports English and Tamil. Set `GST_AUTO_LANGUAGE=ta` in `.env` to start in
Tamil, or switch languages from the GUI. The PowerShell menu remains available as a separate interface.

### Standalone Windows executable

Raw Bill Processor is created by **Dhuruvah Apps**.

#### Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by
[SignPath Foundation](https://signpath.org).

- **Committers and reviewers:** members of the [dhuruvah-apps](https://github.com/dhuruvah-apps) organization.
- **Approvers:** the organization's [owners](https://github.com/orgs/dhuruvah-apps/people?query=role%3Aowner).
- **Privacy policy:** this program will not transfer any information to other networked systems unless
  specifically requested by the user or the person installing or operating it. See the full
  [privacy policy](docs/privacy.md) and the [code signing policy](docs/code-signing-policy.md).

Until the SignPath certificate is in use, releases are not signed and Windows SmartScreen may warn on first run.

Run `poetry run build-app` (or `.\scripts\build_gui.ps1`) on a Windows machine with Poetry and .NET SDK 8 installed. The script
builds the program folder `dist\RawBillProcessor\` and the installer `dist\RawBillProcessor-<version>.msi`
(the installer contains the whole program folder), with its SHA-256 checksum in `dist\SHA256SUMS.txt`.

To release a new version:

1. Commit your work with [Conventional Commits](https://www.conventionalcommits.org/) messages
   (`feat:` new feature, `fix:` bug fix, `refactor:`, `docs:`; `feat!:` or `BREAKING CHANGE:` for breaking
   changes). `chore:`, `ci:`, `build:`, `style:` and `test:` commits are left out of the changelog. One
   commit message may hold several prefixed lines (`feat: ...`, `fix: ...`): each becomes its own changelog
   entry, while lines without a prefix, such as the `- ...` bullets of a message body, are left out.
2. Run `poetry run bump-version patch` (or `minor` / `major`). It follows semantic versioning, updates
   `pyproject.toml`, `src\gst_auto\__init__.py` and `packaging\version_info.txt` (the EXE file
   properties), and regenerates `CHANGELOG.md` with git-cliff from the commits since the last tag. The
   build script derives the installer and file-name versions from `pyproject.toml`.
3. Commit the result (`chore(release): vX.Y.Z`), tag it (`git tag vX.Y.Z`) and push the commit and the tag
   (`git push origin main vX.Y.Z`). The **release** workflow then tests, builds and publishes the installer as
   a GitHub release, with the changelog entry as its notes; see [Releasing](docs/releasing.md). Installed
   copies only upgrade to a higher version, so always bump before tagging.

`CHANGELOG.md` is generated; do not edit it by hand. Preview it any time with `poetry run git-cliff`. If a
release's commits had no `feat:`/`fix:` prefixes, `bump-version` warns that the release lists nothing: write the
entries in `packaging\release-notes\X.Y.Z.md` and run `poetry run bump-version changelog`, which merges them
into the changelog without bumping the version (and on every later bump).

For a customer machine, use the MSI installer. It installs per-user into LocalAppData and adds a Start
Menu shortcut. The installer does not require administrator privileges.

The app starts even when nothing is configured. A banner asks for the missing settings and the
processing actions stay disabled until they are entered. Open **Settings > Application Settings...** at any
time to enter or change:

1. Gemini API Key (required).
2. Gmail App Password (required).
3. Gmail sender address.
4. Optional partner alert emails.
5. English or Tamil.

Settings are saved to `.env` in the installation folder. On startup the app creates any missing workspace
folders and starter files (`data\client_master.csv`, `data\vendor_master.csv`, `.env`, `LICENSE.txt`);
existing files are never overwritten. Add your clients to `data\client_master.csv`.

### Master data (clients and vendors)

Use the **Master Data** menu instead of editing the CSV files by hand:

- **Manage Clients... / Manage Vendors...** shows a searchable table with **Add**, **Edit** and **Delete**.
  The GSTIN and client code are locked on existing records because they name the client's folders. Deleting
  a client removes it from the master data only; its folders and bills stay on disk.
- **Generate Clients Template... / Generate Vendors Template...** saves an empty Excel (`.xlsx`) or CSV file
  with the right columns. Hover over a column header in Excel for the expected format.
- **Import Clients... / Import Vendors...** reads an Excel (`.xlsx`, `.xls`) or CSV file. Common header names
  such as `GST No`, `Client Name` or `Mobile` are recognised. GSTINs, emails and filing frequency
  (`Monthly` or `Quarterly`) are validated, and rows that fail are listed with the reason instead of being
  imported.
- Imports **merge** into `data\client_master.csv` / `data\vendor_master.csv`: new records are added, matching
  GSTINs are updated with the non-blank values from the file, and nothing else is removed. The previous file
  is saved to `data\backups` first. After a client import the client folders are created automatically.
- **Open Data Folder** opens `data` in Explorer.

Master data does not require the Gemini or Gmail settings, so you can set it up before configuring them.

The EXE uses the folder containing the EXE as its workspace unless `GST_AUTO_HOME` is set.

For professional delivery, obtain a Windows Code Signing certificate, install it in the current user's
certificate store, and set `CODE_SIGN_CERT_THUMBPRINT` before running the build script. Set
`CODE_SIGN_TIMESTAMP_URL` to a trusted timestamp server such as a CA-provided URL. The build script
will sign the EXE and the installer and write the SHA-256 checksum of the installer to `dist\SHA256SUMS.txt`.

An unsigned EXE can still be blocked by SmartScreen or antivirus products. A valid EV certificate
usually provides the strongest reputation; standard OV certificates may require download/reputation
history. Submit the signed EXE to Microsoft Defender/SmartScreen reputation services when available.

For a free local test certificate, run:

```powershell
$env:CREATE_SELF_SIGNED_CERT = "1"
$env:CODE_SIGN_PFX_PASSWORD = "AStrongPassword"
.\scripts\build_gui.ps1
```

The build creates `dist\DhuruvahApps-CodeSigning.pfx`, signs the EXE and MSI, and exports the
certificate to the current user's certificate store. Other Windows machines will not trust this
certificate until the exported certificate is installed in their Trusted Root Certification Authorities
store. A self-signed certificate does not provide public SmartScreen reputation.

Run `poetry run gst tally-export 11-2026` after intake to create one Tally Prime voucher-import XML per
client in `02_Processed`. The XML uses the client legal name as the current Tally company and assumes the
party, Sales/Purchase, CGST, SGST, IGST and CESS ledgers already exist in that company.

The **workspace** (where `data/`, `GST_Clients/`, `reports/`, `logs/` and `.env` live) is the folder in the
`GST_AUTO_HOME` environment variable, or the current directory if it is not set — run commands from the
project folder, or set `GST_AUTO_HOME` to use a different data location.
