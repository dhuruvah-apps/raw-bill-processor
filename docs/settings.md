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

## Tuning tabs

Besides **General** (the table above), the dialog has tabs for values that used to be fixed in the program. They are
saved to `data\app_settings.json`, and only values that differ from the default are written, so deleting the file
(or **Reset this tab to defaults** and Save) restores the shipped behaviour. Each field shows its default under it.
A value that cannot be saved (a letter where a number is needed, a number outside its range, an HSN that is not 4, 6
or 8 digits) is refused with a message naming the setting, and nothing is saved. A damaged or out-of-range file is
ignored, and the defaults apply.

| Tab | What it holds |
| --- | --- |
| **Reading and email** | The AI model that reads bills, the wait between AI requests, and the wait between emails |
| **Checks** | How far amounts may differ before a bill is flagged: bill totals and the CGST/SGST split, line items, the tax rate worked out from a bill, the GSTR-1 checks, the amount above which a B2B invoice should show a quantity and unit, and the GSTR-2B match tolerances |
| **Timing and defaults** | When a notice is urgent or critical, the days allowed to reply by notice form (and for any other form), how long log files are kept and how much they record (see [Logs](logging.md)), and the period the screens start with (blank means last month) |
| **Statutory** | The GST rates in force, the B2C-large limit, the late fee per day and its caps by turnover band, the interest rate, the due days of GSTR-1, IFF, GSTR-3B and PMT-06, the states in the quarterly first group, and the HSN digits needed by turnover |
| **Item hints** | The words that suggest a GST rate and HSN when a bill line has none (for example "cake" is 1905 at 5%). A bill that used a hint is marked, and the operator must confirm it before approving |

!!! warning "Statutory values"
    The **Statutory** tab holds figures that come from the GST law. Change one only when the law changes, and on
    your CA's advice. **Reset to law defaults** puts them all back to the values shipped with this version, which
    are listed under each field. The late-fee caps by turnover band, the GSTR-1 late-fee note and the HSN rules for
    B2C sales are described in [Compliance](compliance.md), with the points your CA should confirm.

Changes apply at once to the next check, report or screen that is opened. The period the screens start with is
read when the main window starts; type a period in the Period box to work on another one.
