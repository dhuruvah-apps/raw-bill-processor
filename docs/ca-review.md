# Questions for your CA

This tool prepares GST work; it does not give tax advice. The rules below were built from the published rules as we
understand them, and each one is a judgement a chartered accountant should confirm before you rely on it for clients.
Send this page to your CA. For each question, the tool's current behaviour is stated, so the answer can be "correct" or
"change it to ...". Amounts and dates that can change by notification are Settings (Statutory), so most answers need no
code change.

Please mark each row **Agreed**, **Change to ...**, or **Not sure**.

## 1. GSTR-1

| # | What the tool does | Question |
| --- | --- | --- |
| 1.1 | For a client **up to Rs 5 crore** (bands "Up to 1.5 crore" and "1.5 to 5 crore"), sales to unregistered buyers (B2CL, B2CS and notes to them) may have no HSN/SAC. They stay in their tables and totals but are left out of Table 12. Sales to registered buyers, and every sale of a client above Rs 5 crore, need a code. | Is this right? Is it right to use the previous year's turnover of the whole PAN, entered by hand, to choose the band? |
| 1.2 | Minimum HSN digits in Table 12: **4** up to Rs 5 crore, **6** above. A bill with fewer digits blocks the client. Prefixes in the 8-digit list (master data) need 8. | Are 4 and 6 still the required digits? Which prefixes belong on the 8-digit list for our clients? |
| 1.3 | Where a goods line has no quantity or no known unit, Table 12 gets quantity 1 and unit OTH. Services (HSN 99...) get unit NA and quantity 0. | Is filling in OTH and 1 acceptable, or should the line be corrected at source? |
| 1.4 | Unit names on bills are mapped to portal unit codes, for example "carton" and "cartons" to **CTN**, "packet" to **PAC**, "pair" to **PRS**. | Please check the mapping, in particular carton to CTN. |
| 1.5 | A credit or debit note to an unregistered buyer in **another state** goes to CDNUR only if the invoice it corrects was above Rs 1,00,000 (B2CL). Otherwise it adjusts B2CS. A credit note above Rs 1,00,000 is taken to correct such an invoice. | Is that the right test? Is the credit-note shortcut safe? |
| 1.6 | A bill dated in an earlier month of the same financial year is reported in the current period. From the **November** period on, a bill dated in an earlier financial year blocks the client. | Is the November cut-off right, and should earlier-year bills go through an amendment instead? |
| 1.7 | Missing numbers in a series (INV-004 and INV-007 absent between INV-001 and INV-010) are reported as cancelled in Table 13 only after the operator says so. | Is operator confirmation enough, or should they be reported differently? |
| 1.8 | Quarterly (QRMP) clients: one GSTR-1 for the quarter's last month. Invoices already furnished through the IFF in months 1 and 2 are left out of Tables 4 and 9B, while Tables 12 and 13 cover the whole quarter. | Is that how the portal treats it? |
| 1.9 | A nil return is created only by the operator, after two confirmations, and only for a client with no approved sales. | Any other conditions for a nil return? |
| 1.10 | **Not built**: exports, SEZ, nil-rated and exempt supplies (Table 8), reverse charge, advances (Table 11), amendments, e-commerce supplies (Tables 14 and 15), vouchers and delivery challans. The operator must confirm none apply before freezing. | Which of these matter for our clients, in order? |

## 2. Filing tracker: due dates, late fee, interest

Defaults (Settings, Statutory) are: GSTR-1 on the 11th; quarterly GSTR-1 on the 13th; IFF on the 13th; GSTR-3B on the
20th; quarterly GSTR-3B on the 22nd or 24th by state; PMT-06 on the 25th.

| # | What the tool does | Question |
| --- | --- | --- |
| 2.1 | Late fee is Rs 50 a day (Rs 20 for a nil return), up to a cap by turnover band: **Rs 500** nil; **Rs 2,000** up to Rs 1.5 crore; **Rs 5,000** for 1.5 to 5 crore; **Rs 10,000** above Rs 5 crore. Rs 5,000 applies while no band is set. | Are these amounts and caps correct today? Do they differ for GSTR-1 and GSTR-3B, or for CGST plus SGST combined? |
| 2.2 | The same rule is applied to GSTR-1 as to GSTR-3B. The screen notes that the portal may not ask for the GSTR-1 fee at filing. | Is a GSTR-1 fee collected when GSTR-3B is filed? What should the tool show? |
| 2.3 | Interest is **18% a year** on net cash tax, simple, by days late, only for a GSTR-3B that is not nil. | Right rate? Which amount is the base (net of ITC, or including the portion paid from the ledger)? Any other interest cases (for example excess or wrongly claimed ITC)? |
| 2.4 | The quarterly GSTR-3B is due on the 22nd for states in a setting (`qrmp_first_group_states`) and the 24th for the rest, by the first two digits of the client's GSTIN. | Which states belong in the first group today? |
| 2.5 | Due dates are the same every period. They are not moved for holidays or for notified extensions. | How should extensions be handled? The tool has no per-period override yet. |

## 3. GSTR-2B reconciliation

| # | What the tool does | Question |
| --- | --- | --- |
| 3.1 | Matches books to GSTR-2B by supplier GSTIN and invoice number, with tolerances of Rs 1 (exact) and Rs 5 (fuzzy). | Are those tolerances acceptable? |
| 3.2 | An invoice in 2B marked ITC **not available** is shown as ineligible, with a suggested portal action to reject. A matched invoice is shown as claimable at the 2B tax. | Is "claimable" a fair label? What should be checked first (Section 16(4) time limit, Section 17(5) blocked credit, payment within 180 days)? |
| 3.3 | Invoices in books but not in 2B are listed for a vendor reminder. | Is a reminder the right first step, and how long should it wait? |

## 4. GSTR-3B and challans (not in the API yet)

The desktop app has a draft that is parked until these are answered. It is also not in the REST API.

| # | What the draft does | Question |
| --- | --- | --- |
| 4.1 | Outward tax comes from the frozen GSTR-1 net totals. | Is the GSTR-1 net the right base for Table 3.1, given exports, exempt and nil-rated supplies are not in it? |
| 4.2 | ITC comes from the "claimable" figures of the 2B reconciliation plus the opening ledger balance. | Should ITC for the month come from the reconciliation, or be entered or approved by a person? |
| 4.3 | Set-off order: IGST credit against IGST, then CGST, then SGST. CGST credit against CGST, then IGST. SGST credit against SGST, then IGST. Cess credit against cess only. | Is this the order to follow? Many practices apply IGST credit to IGST first and then to CGST and SGST in whatever order they like; which should the tool use? |
| 4.4 | The Rule 42 and 43 reversal is one amount from the opening ledger, taken off the ITC **in proportion** across IGST, CGST, SGST and cess. | How is the reversal worked out for a client, and is it split proportionally? |
| 4.5 | Opening ITC and cash ledger balances, the Rule 42/43 reversal and the reverse-charge tax are typed into a file for each period (`opening_ledgers_<period>.csv`, zero for a new client). The tool does not carry a closing balance into the next month. | Where do the opening balances come from, and who confirms them? Should the closing balance carry forward on its own? |
| 4.6 | Reverse-charge tax is added as cash payable. | Is reverse-charge tax always cash, and is it also claimable as ITC in the same return? |
| 4.7 | Challans are suggested for the net cash payable. | Is a challan or PMT-06 needed, and who signs this off before it goes to a client? |

## 5. How to use the answers

- Changed amounts and dates: edit them in **Settings > Statutory** (or `PUT /settings`). They are audited.
- Changed rules (anything in sections 1.1, 1.5, 1.6, 3.2, and all of 4): tell us which row, and we change the code and
  its tests.
- Record the answer and the date next to each row, and keep this page with the client file.
