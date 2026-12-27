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
3. **Edit Bill** corrects anything that was misread (see below).
4. **Approve**, or **Reject** with a reason (a reason is required).
5. **Retry Failed** re-runs files that were quarantined; **Queue / Refresh** reloads the pending list.

### Editing a bill

**Edit Bill** opens the selected pending bill in three tabs:

| Tab | What you can change |
| --- | --- |
| **Details** | Party GSTIN, party name, invoice number, invoice date |
| **Amounts** | Taxable value, CGST, SGST, IGST, cess, total, HSN/SAC and the place of supply (2-digit state code) |
| **Line items** | Description, HSN/SAC, quantity, unit, rate, taxable value and GST % of each line. Add or delete lines |

**Recalculate Amounts from Items** (on the Line items tab) fills the taxable value, taxes and total from the
lines and their GST rates, splitting the tax as CGST + SGST or IGST to suit the place of supply. If you edit
the lines but not the taxable value, the taxable value is taken from the lines when you save.

**Rules.** The Tally export and GSTR-1 depend on a consistent bill, so a save is refused, with the reasons
listed, when:

- the total is not the taxable value plus CGST, SGST, IGST and cess (within Rs 1.50 for rounding);
- the tax split does not suit the place of supply: within the supplier's state (the client's state for
  sales) the tax must be CGST + SGST, equal to each other, and never IGST; for another state it must be IGST
  only;
- the taxable value or total is zero, a figure is negative or not a number, the state code is not a real
  one, or an HSN/SAC is not 4, 6 or 8 digits.

**Wrong total, one automatic try.** If you press **Save** and the total does not match, the app recalculates
the total for you, puts it in the form and asks you to check the figures and save again. If it still does not
add up on that later save (for example because you typed a different total), the save is refused. If the
bill itself is inconsistent, for example the supplier charged IGST on a local sale, reject it instead.

These rules apply only when amounts, the place of supply or the lines are changed. Fixing a GSTIN or date
on a bill whose amounts were already odd is never blocked.

After an edit the review notes about the details you changed are redone, so a corrected bill loses its
warning. Notes about totals and GST rates are redone when you changed amounts or lines. Correcting the GSTIN
or invoice number changes the bill's internal ID, and a correction that would duplicate another bill for the
period is refused.

Every change is recorded in `bill_edits.csv` next to the bill file (time, operator, field, old and new value;
a line-item change is logged as the old and new item list) for audit. Only bills that are still pending can
be edited.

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
