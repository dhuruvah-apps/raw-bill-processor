# Getting started

## Install

Run `RawBillProcessor-<version>.msi`. It installs for the current user only, into
`%LocalAppData%\Raw Bill Processor`, adds a Start Menu shortcut and does not need administrator rights.

## First launch

The app starts even though nothing is configured. On first launch it creates what it needs beside the
program, and never overwrites anything that already exists:

| Item | Purpose |
| --- | --- |
| `data\client_master.csv` | Your clients (header row only at first) |
| `data\vendor_master.csv` | Your suppliers (header row only at first) |
| `GST_Clients\`, `reports\`, `logs\` | Client uploads, generated reports and run logs |
| `.env` | Your settings, with commented placeholders |
| `LICENSE.txt` | The software license |

A yellow banner reminds you that setup is incomplete. The processing buttons stay disabled until the
required settings are entered; the menus keep working, so you can add clients straight away.

!!! tip "Suggested order"
    1. Open **Settings > Application Settings...** and enter your [settings](settings.md).
    2. Use the **Master Data** menu to [import your clients](master-data.md).
    3. Drop bills into a client's `01_Raw_Uploads` folder and follow [Bill processing](bill-processing.md).

## Running from source

```powershell
pyenv local 3.13.1
poetry install
poetry run gst gui          # desktop app
poetry run gst --help       # command line
```

The **workspace** (the folder holding `data`, `GST_Clients`, `reports`, `logs` and `.env`) is the
`GST_AUTO_HOME` environment variable if set. Otherwise it is the program's folder for the installed app and
the current directory when run from source.
