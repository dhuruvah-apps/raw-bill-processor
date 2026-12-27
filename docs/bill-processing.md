# Bill processing

## Intake

Drop camera images, PDF scans or spreadsheets into a client's folder:

```text
GST_Clients\<code>_<GSTIN>\<financial year>\<period>\01_Raw_Uploads\
```

Gemini extracts invoice fields and line items from handwritten or printed bills. Before a photo or scan is
sent, it is cleaned up automatically: turned upright using its camera orientation, straightened if tilted,
contrast-boosted and shrunk to at most 2400 pixels on its longest side. Your original file is never altered
(it is archived as uploaded). Deterministic enrichment
then fills in:

- state codes, from the GSTIN;
- HSN/SAC, from item descriptions;
- GST splits, from bill totals or printed tax rates.

Values that cannot be determined stay blank instead of being invented. Files that fail are moved to
`03_Exceptions` and can be retried.

## Review and approve

In the desktop app, enter the **Period** (for example `11-2026`) and your **Operator** name, then:

1. **Process Raw Bills** reads everything in the upload folders and queues the results.
2. Select a bill to see its extracted values, item-level GST rates and the original image.
3. **Approve**, or **Reject** with a reason (a reason is required).
4. **Retry Failed** re-runs files that were quarantined; **Queue / Refresh** reloads the pending list.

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
