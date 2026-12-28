# Compliance

The **Compliance** menu holds the checks and tasks that come after bills are processed and approved. They use the
period typed at the top of the window (for example `11-2026`), and each one runs in the background so the window
stays usable.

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
