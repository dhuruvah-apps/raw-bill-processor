# GST Compliance Automation Suite — Master SOP & Monthly Calendar (20+ Clients)

An end-to-end, local-first GST compliance pipeline built for an accounting practice managing **20+ clients** (Tamil Nadu / Pan-India). It automates client data collection, multi-format OCR/Excel extraction, Sales vs. Purchase classification, GST hygiene validations, SHA-256 frozen GSTR-1 JSON generation, GSTR-2B/IMS reconciliation, vendor follow-ups, Section 49A/49B GSTR-3B set-offs, client challan approval tracking, ARN logging, notice SLA escalations, and annual GSTR-9/9C variance audits.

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
│   │   ├── setup_clients.py               # gst setup-clients    — provisions 12-month folder trees
│   │   ├── intake.py                      # gst intake           — live watcher + Gemini OCR + Excel/CSV/PDF router
│   │   ├── intake_status.py               # gst intake-status    — upload status & pending_reminders CSV
│   │   ├── hygiene.py                     # gst hygiene          — Mod-36 GSTIN checksum, state tax split, HSN & slab checks
│   │   ├── gstr1_builder.py               # gst gstr1            — GSTR-1 JSON (incl. Nil) & SHA-256 snapshots
│   │   ├── gstr2b_reconciler.py           # gst gstr2b           — purchases vs. GSTR-2B JSON/Excel + IMS actions
│   │   ├── gstr3b_and_challan_alerts.py   # gst gstr3b           — Sec 49A/49B set-offs, PMT-06 challans & approval emails
│   │   ├── filing_tracker_and_audit.py    # gst filing           — ARNs, notice SLAs, partner alerts & GSTR-9/9C audit
│   │   └── practice_overview.py           # gst overview         — executive 20-client dashboard workbook
│   ├── notify/
│   │   ├── fetch_gmail_attachments.py     # gst fetch-gmail      — client attachments + GSTR-3B "APPROVED" replies
│   │   ├── send_reminders.py              # gst send-reminders   — data-collection reminders to pending clients
│   │   └── send_vendor_reminders.py       # gst send-vendor-reminders — vendors missing from GSTR-2B (optional client CC)
│   └── devtools/                          # gst sample-data (demo client C999, --cleanup-test), gst spec-pdf
├── tests/                                 # pytest suite (poetry run pytest)
│
├── scripts/
│   ├── setup_and_run_phase1.ps1           # 9:00 AM Task Scheduler + Wake-to-Run + Desktop Toast orchestrator
│   └── gst_menu.ps1                       # One-click interactive console (Options 0–10) for daily staff use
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
poetry run gst hygiene 11-2026
poetry run pytest           # run tests
poetry run mypy             # strict type check (src + tests)
poetry run ruff check src tests   # lint (annotations, import order, modern syntax)
```

The **workspace** (where `data/`, `GST_Clients/`, `reports/`, `logs/` and `.env` live) is the folder in the
`GST_AUTO_HOME` environment variable, or the current directory if it is not set — run commands from the
project folder, or set `GST_AUTO_HOME` to use a different data location.
