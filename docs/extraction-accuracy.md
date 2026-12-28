# Checking extraction accuracy

The bills are read by Gemini, so a change to the prompt, the schema or the model can make the reading better or
worse without any test noticing. `poetry run score-extraction` measures it: it reads a folder of sample bills with
the real extraction, compares every field with the correct answers you give, and reports how many bills would
need no correction by the operator.

It makes real Gemini calls (one per page), so it needs `GEMINI_API_KEY` in Settings or the `.env` file and it
costs a little each run.

## Prepare the samples

Use 30 to 50 real bills that cover your usual mix: printed and handwritten, one page and several pages,
sales and purchases. Real bills hold your clients' details, so keep the folder **outside the repository**.

1. Put the bills in a folder.
2. Create the answer sheet listing them:

    ```powershell
    poetry run score-extraction D:\samples --template
    ```

    This writes `expected.csv` with one row per file and never overwrites an existing one.
3. Open it in Excel and fill in the correct values from the bill itself. Save it as CSV.

| Column | Meaning |
| --- | --- |
| `file` | The bill's file name, relative to the folder |
| `invoice_no`, `invoice_date` | As printed. A date may be written `2026-11-07` or `07-11-2026` |
| `seller_gstin`, `buyer_gstin` | The GSTINs printed on the bill |
| `taxable_value`, `cgst`, `sgst`, `igst`, `grand_total` | The amounts, in rupees |

A blank cell is not scored, so you can start with the fields you care about most. When a file holds several
bills, give it one row per bill.

## Run it

```powershell
poetry run score-extraction D:\samples
```

The summary shows how many bills were found, how many had every field right, the accuracy of each field and the
first wrong values. `score_report.csv` in the folder lists every wrong field and every bill that was not found,
for going through in Excel. Use `--expected` and `--report` to put those files elsewhere.

Run it before and after a change and compare the two summaries.

## How it counts

- The extraction is scored as read from the bill. GSTINs are not repaired and no check is applied, so the figures
  show what the model got right on its own.
- Bills in a file are matched with the answers by invoice number. What is left is matched in order, so a
  misread invoice number shows up as a wrong field instead of a missing bill.
- Amounts may be out by up to 0.50 rupee (rounding). Invoice numbers ignore case, spaces and punctuation;
  GSTINs ignore case.
- A file the extraction could not read counts as not found, with the reason shown, and the run continues.
