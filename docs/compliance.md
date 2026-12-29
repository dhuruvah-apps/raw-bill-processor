# Compliance

The **Compliance** menu holds the tasks around the bills: collecting them from clients, seeing who is still
missing, and checking the approved bills before returns are built. They use the period typed at the top of the
window (for example `11-2026`), and each one runs in the background so the window stays usable.

A natural order for a month is: **Fetch Bills from Gmail**, **Client Upload Status**, **Process Raw Bills**,
review and approve, then **Check Bills for GST Errors** and **Prepare GSTR-1**. **Practice Overview** shows where
every client stands at any point in that order.

## Practice Overview

Compliance > **Practice Overview...** is one table for the period with a row per client, so you can see at a
glance who needs you. The most urgent clients are listed first.

| Column | What it shows |
| --- | --- |
| **Priority** | **▲ Urgent**, **● Attention**, **○ On track** or **✔ Done** (only this cell is shaded; the word says the same) |
| **Client** | Client code and name |
| **Bills** | Where the uploads stand: nothing uploaded, waiting to be processed, needs review, ready |
| **To review** / **Approved** | Bills waiting for your approval, and bills already approved |
| **Held** | Held bills and unreadable files waiting in Exceptions |
| **GSTR-1** / **GSTR-3B** | The filing status from the filing register; `-` when no return of that kind falls due in the period |
| **Open notices** | GST notices that have no reply recorded yet |
| **Next step** | The first thing to do for this client |

The next step is the first of these that applies, and its priority goes with it:

1. **Urgent**: reply to a notice that is overdue or due within a week.
2. **Urgent**: file a return that is past its due date.
3. **Attention**: ask the client for the bills (nothing uploaded and a return still to file).
4. **Attention**: fix the bills held in Exceptions.
5. **Attention**: review the bills waiting for approval.
6. **On track**: file the returns on the GST portal.
7. **On track**: keep an eye on a notice that is open but not urgent yet.
8. **Done**: nothing left to do.

**Double-click a client** (or choose **Open Held Bills**) to open the Exceptions screen on that client's bills.
**Open Client Folder** opens the client's folder for the period. **Export to Excel...** saves the table, with the
words as shown, to `reports\<period>\10_Dashboard\practice_overview_<period>.xlsx`. **Refresh** reads everything
again, for example after you have fixed some bills.

The overview only reads, with one exception: like the Filing Tracker, it brings the filing register up to date so
that the filing statuses are current. Returns that depend on tools not in the app yet (GSTR-1 preparation, 2B
reconciliation, 3B challans) are not part of it.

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

## Prepare GSTR-1

Compliance > **Prepare GSTR-1...** builds each client's GSTR-1 for the period from the **approved** bills and saves it as
a JSON file to upload on the GST portal, plus an Excel copy for review. Opening the screen first runs the GST error
check on the approved bills, so it always works from current data.

Each client is in one of these states:

| Status | Meaning |
| --- | --- |
| **Ready to freeze** | Approved sales are in and nothing is in the way |
| **Frozen** | The file is saved (with its version), and the bills have not changed since |
| **Changed since frozen** | Bills were approved, edited or withdrawn after freezing; freeze a new version |
| **Blocked** | Held bills in Exceptions, approved bills with GST errors, or a sales file that cannot be read. The **What to do** column says which |
| **No approved sales** | Nothing approved for the period: ask the client, or create a nil return |
| **Quarterly filer** | A quarterly (QRMP) client, in the first two months of a quarter. Its return is prepared in the quarter's last month, from all three months (see below) |

**Freezing** (**Freeze Selected...** or **Freeze All Ready...**) saves the files and a fingerprint of the bills they were
built from, so a later change is noticed. Earlier versions are kept. **Freeze All Ready** leaves out clients that
changed since freezing; freeze those one at a time on purpose.

**Confirmation.** This tool cannot include **exports, SEZ supplies, nil-rated or exempt supplies, reverse charge,
advances received, amendments of earlier returns, supplies through an e-commerce operator (Table 14), supplies on
which the e-commerce operator pays the tax (Table 15), or receipt, payment and refund vouchers and delivery challans**.
Before anything is frozen you tick a box confirming that none
of them apply to the clients being frozen, and the confirmation is stored with the snapshot. If any apply, prepare that
client's GSTR-1 another way. The screen also lists, per client, the bills that are not approved yet: they are left out.

**Documents in Table 13.** Table 13 lists the numbers of the documents issued. This tool builds three of the portal's
document types: **1** invoices for outward supply, **4** debit notes and **5** credit notes. The others are not built
yet (**2** inward supply from an unregistered person, **3** revised invoice, **6** receipt voucher, **7** payment
voucher, **8** refund voucher, **9** to **12** delivery challans), which is why you confirm above that none were
issued. Receipt and refund vouchers belong with advances (Table 11), which are not built either.

**Bills dated before the period.** A bill dated in an earlier month of the same financial year is reported in the
current period, and the confirmation says how many there are. From the **November** period on, a bill dated in an
earlier financial year can no longer be reported: the client is Blocked and the bill is named.

**Missing document numbers (Table 13).** Table 13 lists each series of invoice, credit note and debit note numbers
from the first to the last. If a series has numbers that are not in the approved bills (INV-001 to INV-010 with
INV-004 and INV-007 missing), freezing asks whether they were cancelled. Choosing **Yes** reports them as cancelled
(total issued 10, cancelled 2, net 8) and stores your answer; choosing **No** leaves that client unfrozen, so you can
add the missing bills first. Missing numbers are never treated as cancelled without your answer.

**What makes a client Blocked.** The sales bills are checked against the rules of the return. A client is blocked,
naming the bills, when:

- an invoice, credit note or debit note number is longer than 16 characters or has anything but letters, digits, `/`
  and `-` (this applies to every document, because Table 13 lists them all);
- the tax on a bill with no line items is not one GST rate (a bill with several rates needs its line items), judged by
  the rate being within 0.10 points of a GST rate on bills above Rs 500 and within Rs 1 of the tax that rate gives;
- line items do not add up to the bill's taxable value or tax within Rs 1, or a line has no GST rate;
- CGST and SGST on an intra-state bill differ by more than Rs 0.02;
- a bill has no tax at all (nil-rated and exempt supplies belong in Table 8, which this tool does not build);
- there is no valid date, or the HSN/SAC code is not 4, 6 or 8 digits, or has fewer digits than the client's
  turnover band needs (4 up to Rs 5 crore, 6 above) or than the 8-digit list asks for (see
  [Master data](master-data.md#clients)); the same check appears in the **GST error check** before you get here;
- the client has sales but no **turnover band** in master data: set it in Manage Clients;
- a credit or debit note to an unregistered buyer in another state cannot be placed (see below).

**Credit and debit notes to unregistered buyers.** Such a note goes to Table 9B under **CDNUR** only when the
invoice it corrects was a B2CL invoice (to another state, above Rs 1,00,000); otherwise it adjusts the B2CS figures.
A note within the client's own state always adjusts B2CS. For a note to another state the tool decides in this
order:

1. a **credit** note above Rs 1,00,000 must correct an invoice above that, so it goes to CDNUR (a debit note can
   exceed its invoice, so its value proves nothing);
2. the operator's answer in **Edit Bill** (*Original invoice above Rs 1,00,000 and to another state?* Yes or No);
3. the invoice named on the note (read from the bill, or typed in Edit Bill), looked up in the client's own bills of
   every period.

If none of these decides it, the note **cannot be approved**: the operator is told to edit the bill and answer first.
A note approved before the question existed blocks the client instead, and **Answer Note Questions...** on the Prepare
GSTR-1 screen asks the question for each such note (Yes, No, or Cancel to decide later; nothing is saved until all are
answered). The invoice number and date are not written into the JSON file.

**What goes in the file.** Each GST rate of a bill is its own item, numbered as the portal expects (rate x 100 + 1,
for example 1801 for 18%). Table 12 is reported in two parts, **hsn_b2b** for sales to registered buyers and
**hsn_b2c** for the rest, with a row for each HSN code, unit and rate; credit notes are subtracted in the same row and
debit notes added. Quantity and unit come from the bill's line items; services (HSN starting 99) are reported with
unit NA and quantity 0, and where a goods line shows no quantity or no known unit, quantity 1 and unit OTH are filled
in (the Executive Summary sheet of the review workbook counts how many lines were filled in). For a **B2B invoice above
Rs 50,000** that needed this, the freeze confirmation lists its number with a reminder to look at the bill first (a tax
invoice should show the quantity). It is a warning only; nothing is blocked.

**Quarterly (QRMP) clients.** A client whose filing frequency is *Quarterly* files one GSTR-1 for the quarter. Open
**Prepare GSTR-1** for the quarter's last month (March, June, September or December): the client's approved sales of
all three months are checked and combined into one return for that month (the file's return period is the last month,
for example `122026` for October to December), and the snapshot is saved in that month's folder. In the other two
months the client shows as *Quarterly filer*. Held bills, GST errors and unanswered questions in any of the three
months block the quarter.

If the client furnished invoices through the **IFF** in month 1 or 2, those invoices and credit or debit notes must not
be reported again. Select the client and choose **Import IFF File...**, then pick the JSON file that was filed on the
portal (the file says which month it is for; it must be the client's own and for one of the quarter's first two
months). A copy is kept in the client's `10_IFF_Furnished` folder for that month. Invoices and notes in the file are
left out of the B2B and credit/debit note tables (4 and 9B), while **Table 12 (HSN) and Table 13 (documents issued)
cover the whole quarter**, including them; the totals shown are for the whole quarter. The freeze confirmation says how
many were left out.

- If an acknowledgement is recorded for a month's IFF in the **Filing Tracker** but no IFF file is imported for that
  month, the client is **Blocked** until it is imported, so nothing is reported twice.
- Importing an IFF file after the return was frozen shows the client as *Changed since frozen*: freeze a new version.
- This tool does not prepare an IFF. Invoices that were not furnished through the IFF are all reported in the
  quarter's return.

**Nil return.** For a client with no approved sales, **Create Nil Return...** freezes an empty GSTR-1 after a
confirmation. A nil return tells the GST department that the client made no sales, so use it only when that is true; if
the client has simply not sent the bills, ask for them instead. A client whose sales were all nil-rated or exempt did
make sales, so a nil return would be wrong; those belong in Table 8, which this tool does not build. It is never
created automatically.

**After freezing**, check the JSON file, upload it on the GST portal, and record the ARN in the **Filing Tracker**. A
frozen snapshot makes the Filing Tracker show GSTR-1 as **Ready to file** and the Practice Overview as ready to file.
**Open Review Workbook** opens the Excel copy; **Open Snapshot Folder** opens the client's `04_GSTR1_Snapshot` folder.

!!! warning "Check the file in the GST offline tool first"
    The file follows the structure of the GST offline utility's JSON (version GST3.2.5). A sample built by this tool
    imported into the offline tool without errors, but it has not been tested against the portal, and a real client's
    data can differ from the sample. Import each file into the GST offline tool and check it there before filing.
    The quarterly return and the reading of the IFF file follow the same structure but have **not** been tested
    against the offline tool or the portal yet. The supplies listed under Confirmation are not covered.

## Filing Tracker & Notices

Compliance > **Filing Tracker & Notices...** keeps track of the returns that are due and of GST notices that need a
reply. It uses the period at the top of the window, and the financial year (April to March) it belongs to.

**Returns tab.** For every client, the returns of the period with the **due date**, the **status** and the late fee. A
monthly client has a GSTR-1 (due the 11th of the next month) and a GSTR-3B (the 20th). A quarterly (QRMP) client has,
in the quarter-end months (June, September, December and March), the quarter's GSTR-1 (the 13th) and GSTR-3B (the
22nd or the 24th, by state). In the other two months of each quarter it has no GSTR-1 and GSTR-3B; instead the tab
lists the **IFF** (the optional invoice furnishing facility, due the 13th) and the **PMT-06** (the payment of the
month's tax, due the 25th):

- **Pending**: not filed yet and not yet due. **Overdue** (highlighted): not filed and past the due date.
- **Filed on time** or **Filed late**: once an ARN is recorded.
- **Optional** (IFF) and **Pay if tax is due** (PMT-06): never overdue and never charged a late fee, and not counted
  as returns still to file, because the IFF is voluntary and PMT-06 is needed only when there is tax to pay. The tracker
  does not know the tax payable, so check it yourself; record the acknowledgement or challan number when you use them.

When a client files, select the row and choose **Record Filing...**, then enter the ARN from the portal
acknowledgement and the date it was filed (not a future date). The **late fee** is worked out from the due date and
the filing date: Rs 50 a day (Rs 20 for a nil return), up to a cap that depends on the client's **turnover band**
(Rs 500 for a nil return; Rs 2,000 up to Rs 1.5 crore; Rs 5,000 from Rs 1.5 to 5 crore; Rs 10,000 above Rs 5 crore;
Rs 5,000 while no band is set). Hover over the **Late fee** heading for a reminder that what the portal actually
collects can differ, and over a GSTR-1 fee for a note that the portal may not ask for it at filing, unlike GSTR-3B.
**Interest** (18% a year on the net cash tax payable) is worked out only for a GSTR-3B that is not nil; a GSTR-1 or a
nil return carries none. Please have your CA confirm the caps and the GSTR-1 note.

**Notices tab.** Notices received on the GST portal (ASMT-10, DRC-01, DRC-01A, REG-17, RFD-08, summons and others):

- **Add Notice...**: choose the client, the form, the reference ID and the issue date. The reply deadline is the
  standard one for the form (30 days for ASMT-10 and DRC-01, 15 for DRC-01A and RFD-08, 7 for REG-17 and
  summons) unless you untick it and pick a date. You can add the demand amount, section and remarks. A reference
  that is already recorded is only replaced if you confirm.
- The status shows the days left. A notice due within 7 days is highlighted amber, an overdue one red.
- **Record Reply...**: select a notice, enter the reply's ARN and date to close it.
- **Email Partner Alerts...**: shows how many urgent notices (due within 7 days, within 2 days, or overdue) the
  partners have not been told about at that level, and to whom, and emails them only after you confirm. The
  recipients are the **Partner Alert Emails** in Settings, or the Gmail sender when that is empty. A notice is
  reported once per level, so a second click sends nothing new.

To keep the notice itself with its record, put the PDF in the client's `09_Notices_And_Replies` folder for that
financial year with the reference ID in the file name; its SHA-256 fingerprint is then stored with the notice.

The records are two files per financial year in `reports\annual\<financial year>`: the filing register and the
notices register. **Open Registers Folder** opens that folder.

## Open Reports Folder

Compliance > **Open Reports Folder** opens `reports\<period>`, where every report for that period is kept.
