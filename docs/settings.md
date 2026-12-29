# Settings

Open **Settings > Application Settings...** to enter or change these values. They are saved to the `.env`
file in the workspace and take effect immediately.

| Setting | Required | Used for |
| --- | --- | --- |
| Gemini API Key | Yes | Reading bills (OCR and extraction) |
| Gmail App Password | Yes | Sending reminders and alerts |
| Gmail Sender | Only for email features | The Gmail address used to send reminders and to read client emails |
| Partner Alert Emails | No | Extra recipients for alerts |
| Practice Name | No | The firm name signed on reminder emails (a placeholder is used until it is set) |
| Language | No | English (`en`) or Tamil (`ta`) |
| Theme | No | **Follow system** (the default), **Light** or **Dark** (`GST_AUTO_THEME` = `system`, `light` or `dark`). It changes every open window as soon as you save |

Until both required values are present the app shows a banner and keeps **Process**, **Retry**, **Refresh**,
**Export**, **Approve** and **Reject** disabled. Master data and settings stay available. The email features in
the Compliance menu need the Gmail sender address as well as the App Password, and ask for them when missing.

## Where values come from

1. The local `.env` file and the environment are read first.
2. Only when a required secret is missing there, and a `PHASE_TOKEN` is set, the app asks
   [Phase](https://console.phase.dev) for it (`PHASE_APP_NAME=RawBillProcessor`, `PHASE_ENV_NAME=Development`).

Saving from the dialog keeps every other line in `.env` (for example `PHASE_TOKEN`).

!!! warning
    `.env` holds secrets in plain text. Keep it out of version control and backups you share.
