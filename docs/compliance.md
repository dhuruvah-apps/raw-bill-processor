# Compliance

The **Compliance** menu holds the tasks around the bills: collecting them from clients, seeing who is still
missing, and checking the approved bills before returns are built. They use the period typed at the top of the
window (for example `11-2026`), and each one runs in the background so the window stays usable.

A natural order for a month is: **Fetch Bills from Gmail**, **Client Upload Status**, **Process Raw Bills**,
review and approve, then **Check Bills for GST Errors**.

## Fetch Bills from Gmail

Compliance > **Fetch Bills from Gmail...** looks in the Gmail inbox for bills your clients emailed and saves the
attachments (PDF, images, Excel, CSV) into each client's `01_Raw_Uploads` folder for the period. A client is
recognised by the GSTIN in the email subject, or else by the sender's email address in the client master data.
A period in the subject (such as `11-2026`) files the bill under that period; otherwise it goes under the period
shown at the top of the window.

- Emails are only read, never marked as read, so your own mail is left as it was. An email that was already
  filed is not saved twice.
- By default only unread emails are looked at. Tick **Also look at emails that are already read** to include
  the rest.
- Senders that are not a client are listed in the result, with their subject, and left alone. Add the sender's
  address to the client (Master Data > Manage Clients) and fetch again.
- After saving, **Process Raw Bills Now** reads the new files straight away.

It needs the Gmail sender address and App Password in Settings, and IMAP turned on in the Gmail account.

## Client Upload Status

Compliance > **Client Upload Status...** shows, for every client, how many files arrived, how many bills were
read, how many are held or failed, and where the client stands: **Nothing uploaded**, **Waiting to be
processed**, **Needs review**, **Ready** or **Folder missing**. Clients with nothing uploaded are highlighted.

**Send Reminders...** emails those clients. Before anything is sent it shows how many clients will be emailed,
who they are, and who is skipped (no valid email address, or already reminded for this period). Nothing is
sent until you confirm. A client is reminded once per period, and an email that fails is reported and tried
again next time without stopping the others. Set **Practice Name** in Settings so the emails are signed with
your firm's name.

## Check Bills for GST Errors

Compliance > **Check Bills for GST Errors...** looks over the bills you have **approved** for the period and
flags the ones that would be rejected or wrongly taxed if they went into a return:

- the party GSTIN fails its check character, or a purchase with tax has no supplier GSTIN;
- the place of supply is not a valid state, or the tax split does not match it (IGST within a state, or
  CGST/SGST across states, or CGST and SGST that differ);
- the HSN/SAC is not 4, 6 or 8 digits, or the effective tax rate is not a standard GST rate;
- the invoice date is missing or falls after the end of the period.

The result window lists every client with the number of sales and purchases that passed, the number flagged,
and the number **waiting for approval**. Bills that are not approved yet are never checked or counted, so
a return is never built from bills nobody has reviewed. If anything is flagged, **Open Errors Report** opens one
spreadsheet of all flagged bills with the reason for each. Fix them (Edit, on the review screen), then run the
check again. The files for the GST returns are only written from bills that pass.

!!! note
    Approve bills first. A client with no approved bills shows **None approved**.

## Open Reports Folder

Compliance > **Open Reports Folder** opens `reports\<period>`, where every report for that period is kept.
