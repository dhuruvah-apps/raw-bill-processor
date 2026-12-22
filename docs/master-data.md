# Master data

Clients and vendors are managed from the **Master Data** menu instead of by editing CSV files by hand.

| Menu item | What it does |
| --- | --- |
| Manage Clients... / Manage Vendors... | Browse, search, add, edit and delete records one at a time |
| Import Clients... / Import Vendors... | Merge an Excel or CSV file into the master data |
| Generate Clients Template... / Generate Vendors Template... | Save an empty, ready-to-fill `.xlsx` or `.csv` |
| Open Data Folder | Open the `data` folder in Explorer |

None of these need the Gemini or Gmail settings.

## Managing records

**Manage Clients...** and **Manage Vendors...** open a table of every record with a search box that
filters across all columns.

- **Add** opens a form. Required fields are marked `*`; hover or read the placeholder for the expected
  format. The record is validated exactly like an imported row, and the form stays open with the reason if
  something is wrong.
- **Edit** (or double-click a row) changes the other fields. The **GSTIN** and, for clients, the **client
  code** are greyed out because they name the client's folders and reports. To change either, delete the
  record and add a new one.
- **Delete** asks for confirmation and removes the record from the master data. For a client, its folders
  and bills **stay on disk**; nothing is erased from your files.

Every change saves straight away, and the previous file is copied to `data\backups` first. Adding a client
also creates its folders.

## Fill-in templates

A generated Excel template has the correct columns. Hover over a column header to see the expected format.
GSTIN and phone columns are set to text so Excel does not turn them into numbers.

### Clients

| Column | Required | Format |
| --- | --- | --- |
| `client_code` | Yes | Short unique code, letters and digits. Example `C001` |
| `legal_name` | Yes | Legal name of the business |
| `gstin` | Yes | 15-character GSTIN. Example `33AABCT1234D1Z1` |
| `filing_frequency` | No | `Monthly` or `Quarterly` (blank means Monthly) |
| `client_email` | No | Used for reminders |
| `client_whatsapp` | No | Digits with country code. Example `919840099999` |

### Vendors

| Column | Required | Format |
| --- | --- | --- |
| `supplier_gstin` | Yes | 15-character GSTIN |
| `supplier_name` | No | Supplier name |
| `supplier_email` | No | Used for vendor reminders |

## Importing

Pick an `.xlsx`, `.xls` or `.csv` file. Common header names are recognised, so `GST No`, `Client Name`,
`Mobile` or `Email` map to the right columns, and Excel's numeric phone numbers are kept intact.

Every row is validated: GSTIN format, email format, filing frequency, duplicate rows in the file, and a
client code already used by a different GSTIN. Rows that fail are listed with the row number and reason in
the result dialog, and the valid rows are still imported.

### How records are merged

- New GSTINs are **added**.
- A GSTIN that already exists is **updated** with the non-blank values from the file. A blank cell never
  erases existing data.
- Nothing else is removed, so importing a partial list is safe.
- The previous file is copied to `data\backups` before it changes. Re-importing the same file changes
  nothing and makes no backup.

After a client import the folders for new clients are created automatically, because intake looks for
uploads inside them.

!!! note
    Client folders are created for the 2026-27 financial year and its 12 periods.
