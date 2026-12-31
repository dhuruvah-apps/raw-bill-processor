# Real-data rehearsal

Everything below has been tested only with sample data and fake providers. Do this once with **one real client and one
past period** (a period already filed, so nothing here can change what the client owes), and write down what differs.
Use a copy of the workspace: set `GST_AUTO_HOME` to a new folder so the live data is not touched.

Mark each step **Pass**, or **Differs** with what you saw. Keep the notes; they decide what to fix.

## 1. Start

1. `poetry run gst-api create-admin <name>`, then `poetry run gst-api serve`.
2. Sign in, set up two-factor, keep the recovery codes.
3. Fill in the Gemini API key and the Gmail address and app password (`PUT /settings/secrets`, or Settings in the app).
4. Add the client (GSTIN, state, turnover band, filing frequency, email) and put its bills in the client's upload folder.

## 2. Reading bills (Gemini and Gmail)

| Step | Check |
| --- | --- |
| Process bills (`POST /bills/process`) | The job finishes. Note how many bills were read, held or failed |
| Open ten bills against the originals | GSTIN, number, date, amounts and items agree. Note each field that is wrong |
| Fetch email attachments (`POST /notifications/gmail/fetch`) | A bill emailed to the Gmail address arrives in the client's folder |
| Approve a bill with a guessed rate | It is refused until the rate is confirmed |

## 3. GSTR-1 and the GST offline tool

| Step | Check |
| --- | --- |
| Run the GST error check, then freeze GSTR-1 for the period | Note every blocker the tool reports, and whether you agree |
| Download the JSON (`GET /gstr1/{client}/files/json`) | |
| Import it in the **GST offline tool** | It imports without errors |
| Compare each table with the return that was actually filed | B2B, B2CL, B2CS, CDNR, CDNUR and Table 12 totals match. Note every difference |
| For a quarterly client, import the IFF file and freeze the quarter | Nothing is reported twice |

Do not upload anything to the portal during the rehearsal.

## 4. GSTR-2B

1. Download the period's GSTR-2B from the portal as **JSON** and again as **Excel**.
2. Upload the JSON (`POST /gstr2b/{client}/files?period=`), reconcile, and read the result against the portal.
3. Remove it (`replace=true` on the next upload), upload the **Excel** file, reconcile again. The two results should
   agree. The Excel reader has not been tried on a real download, so this is the main check.
4. Look at the invoices marked missing or mismatched. Note any the tool got wrong.

## 5. Tally

Export (`POST /exports/tally?period=`), download one client's file and import it into Tally Prime. Note any voucher
that is rejected, any ledger that must exist first, and whether the totals agree with the return.

## 6. Sign-in with your identity provider

Set the `GST_AUTO_API_OIDC_*` variables (see [REST API](api.md#signing-in-through-an-identity-provider-openid-connect)),
register the callback address with the provider, and sign in through it. With Microsoft Entra ID, which does not send
`email_verified`, an existing user is **not** matched by email: link the account first, or expect a new viewer only if
the domain is listed for auto-creation.

## 7. Put it behind your proxy

Work through the checklist under *Putting it on the internet* in the [REST API](api.md#putting-it-on-the-internet): HTTPS,
allowed hosts and origins, your own signing key, rate limits, backups.

## What to send back

The notes from steps 2 to 6. A wrong bill field goes to extraction accuracy, a wrong GSTR-1 figure or a rejected
import is a bug in a return and comes first, and anything that is only a rule question goes to your CA (see
[Questions for your CA](ca-review.md)).
