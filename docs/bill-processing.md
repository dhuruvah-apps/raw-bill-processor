# Bill processing

## Intake

Drop camera images, PDF scans or spreadsheets into a client's folder:

```text
GST_Clients\<code>_<GSTIN>\<financial year>\<period>\01_Raw_Uploads\
```

Gemini extracts invoice fields and line items from handwritten or printed bills. Before a photo or scan is
sent, it is cleaned up automatically: turned upright using its camera orientation, straightened if tilted,
contrast-boosted and shrunk to at most 2400 pixels on its longest side. Your original file is never altered
(it is archived as uploaded).

Files do not have to be one bill per page:

- **One invoice over several pages** (PDF or multi-page TIFF): the pages are joined into a single record,
  with the line items combined and the totals taken from the page that shows them.
- **Several bills on one page or in one file**: each bill becomes its own record.
- **Pages with no bill** (terms and conditions, a cover sheet) are ignored. A file in which no bill is found
  at all is moved to `03_Exceptions` as `FAILED_<name>` so it is not silently lost; use **Retry Failed**
  after fixing it.

A bill photographed as two separate image files is not joined (each file is read on its own); scan it as one
PDF or TIFF instead.

Deterministic enrichment then fills in:

- state codes, from the GSTIN;
- HSN/SAC, from item descriptions;
- GST splits, from bill totals or printed tax rates.

Values that cannot be determined stay blank instead of being invented. Files that fail are moved to
`03_Exceptions` and can be retried.

## Automatic checks

Every extracted bill is checked before it reaches the operator. There are two outcomes, because a bill in
`03_Exceptions` is hidden from the review screen and blocks GSTR-1 for that period:

| Finding | Outcome |
| --- | --- |
| Seller and buyer GSTINs are both on the bill but neither is the client's | **Exception** `WRONG_CLIENT`. Usually a bill dropped into the wrong client's folder |
| Missing invoice number, unreadable date, GSTIN in an invalid format, totals that do not add up | **Exception** (as before) |
| GSTIN check character is wrong | **Review note** `[GSTIN]` |
| Invoice date is outside the return period | **Review note** `[DATE]` |
| Line items do not add up to the taxable value | **Review note** `[TOTALS]` |
| A line item's GST rate is not a standard rate (0, 0.25, 3, 5, 12, 18, 28, 40%) | **Review note** `[RATE]` |
| A GSTIN on the bill is almost, or has the same PAN as, the client's | **Review note** `[CLIENT]` |

**GSTIN auto-fix.** OCR often confuses look-alike characters (`O`/`0`, `I`/`1`, `B`/`8`, `S`/`5`, `Z`/`2`,
`G`/`6`). When a GSTIN fails its check character, the app tries swapping those characters and uses the result
**only if exactly one fix produces a valid GSTIN**. The bill then carries a `[FIXED]` note showing the original
and the corrected value, so you can confirm it against the bill. If several fixes are possible, or none, the
GSTIN is left as read and flagged.

The "wrong client" check only applies when both parties' GSTINs were read, and it tolerates a slightly
misread client GSTIN (a `[CLIENT]` note instead).

## Review and approve

In the desktop app, enter the **Period** (for example `11-2026`) and your **Operator** name, then:

1. **Process Raw Bills** reads everything in the upload folders and queues the results.
2. Select a bill to see its extracted values, item-level GST rates and the original image. Bills with review
   notes are highlighted in yellow, and the notes are listed at the top of the details.
3. **Edit Bill** corrects misread details (see below).
4. **Approve**, or **Reject** with a reason (a reason is required).
5. **Retry Failed** re-runs files that were quarantined; **Queue / Refresh** reloads the pending list.

### Editing a bill

**Edit Bill** opens the party GSTIN, party name, invoice number and invoice date of the selected pending
bill. Values are validated (GSTIN format, a real date, a non-empty invoice number) and the notes about the
GSTIN and date are refreshed straight away, so a corrected bill loses its warning. Correcting the GSTIN or
invoice number changes the bill's internal ID; a correction that would duplicate another bill for the period
is refused. Amounts and line items are not editable here.

Every change is recorded in `bill_edits.csv` next to the bill file (time, operator, field, old and new value)
for audit. Only bills that are still pending can be edited.

## Export to Tally

**Export Approved to Tally** writes the approved bills for the period as Tally Prime voucher XML and shows
how many files were created.

## Command line

The same backend is available from the command line:

```powershell
poetry run gst intake --retry-failed
poetry run gst bill-review 11-2026 --queue
poetry run gst tally-export 11-2026
poetry run gst intake-status 11-2026
```
