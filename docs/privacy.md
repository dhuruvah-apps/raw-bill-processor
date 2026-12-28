# Privacy policy

Raw Bill Processor keeps your data on your own computer. It has no account, no analytics and no crash or usage
reporting. The program does not send any information to Dhuruvah Apps.

**This program will not transfer any information to other networked systems unless specifically requested by the
user or the person installing or operating it.** The only times it does are listed here, and each one is an
action the operator starts.

## What stays on your computer

Everything the app works with lives in its workspace folder (the install folder): your clients and vendors, the
bills and their extracted records, reports, logs and the `.env` settings file. Uninstalling the app removes the
program only; this data stays until you delete it.

## When information leaves the computer

| When | What is sent | To whom |
| --- | --- | --- |
| **Process Raw Bills** on a photo, scan or PDF | The image of each page (after it is straightened and cleaned up) and, for a PDF with a text layer, its text | Google, through the Gemini API, using the Gemini API key you entered. Spreadsheets (CSV and Excel files) are read on your computer and are not sent. |
| **Fetch Bills from Gmail**, **Client Upload Status > Send Reminders**, and **Filing Tracker > Email Partner Alerts** | Your Gmail sign-in; the emails fetched; the reminder or alert emails you confirm (alerts name the client, the notice and its deadline) | Google Gmail, using the sender address and App Password you entered; the alerts go to your partners' addresses |
| Start-up, only if `PHASE_TOKEN` is set and the Gemini key or Gmail App Password is missing from the `.env` file | The token, to ask for those two secrets | [Phase](https://phase.dev), the secrets service you chose to use |

Nothing is sent in the background, and nothing is sent until you start one of these actions.

## Third parties

What Google and Phase do with the information they receive is governed by their own terms and privacy policies,
and for Google it can depend on the plan of your API key. Read them before you process clients' bills:

- Google Gemini API: [terms](https://ai.google.dev/gemini-api/terms)
- Google: [privacy policy](https://policies.google.com/privacy)
- Phase: see [phase.dev](https://phase.dev) for its terms and privacy policy

Bills contain your clients' business and tax details. Make sure you are entitled to process them this way, and
tell clients if your agreement with them requires it.

## Where your credentials are kept

The Gemini key, Gmail App Password and other settings are saved in plain text in the `.env` file in the
workspace folder. Keep that folder private and out of shared backups.

## Questions

Open an issue at [github.com/dhuruvah-apps/raw-bill-processor](https://github.com/dhuruvah-apps/raw-bill-processor).
