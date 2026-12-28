from pathlib import Path

import pymupdf  # PyMuPDF (uses built-in Story HTML/CSS renderer)

from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import DOCS_DIR

HTML_CONTENT = """
<!DOCTYPE html>
<html>
<head>
<style>
  @page {
    size: A4;
    margin: 16mm 14mm 16mm 14mm;
  }
  body {
    font-family: Helvetica, Arial, sans-serif;
    font-size: 9pt;
    color: #1e293b;
    line-height: 1.45;
    margin: 0;
    padding: 0;
  }
  .banner {
    background-color: #1e3a8a;
    color: #ffffff;
    padding: 14px 18px;
    margin-bottom: 12px;
  }
  .banner h1 {
    font-size: 15.5pt;
    margin: 0 0 4px 0;
    color: #ffffff;
  }
  .banner p {
    font-size: 9pt;
    margin: 0;
    color: #dbeafe;
  }
  .meta-bar {
    background-color: #f8fafc;
    border: 1px solid #cbd5e1;
    padding: 6px 10px;
    font-size: 8.2pt;
    color: #334155;
    margin-bottom: 12px;
  }
  h2 {
    font-size: 11.5pt;
    color: #1e3a8a;
    border-bottom: 1.5px solid #cbd5e1;
    padding-bottom: 3px;
    margin: 14px 0 6px 0;
  }
  h3 {
    font-size: 9.8pt;
    color: #0f172a;
    margin: 10px 0 4px 0;
  }
  p {
    margin: 0 0 6px 0;
  }
  ul, ol {
    margin: 0 0 8px 0;
    padding-left: 16px;
  }
  li {
    margin-bottom: 3.5px;
  }
  code {
    font-family: Courier, monospace;
    font-size: 8.2pt;
    background-color: #f1f5f9;
    padding: 1px 3px;
    color: #0f172a;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    margin: 6px 0 12px 0;
    font-size: 8pt;
  }
  th {
    background-color: #1e3a8a;
    color: #ffffff;
    text-align: left;
    padding: 5px 6px;
    border: 1px solid #1e3a8a;
    font-weight: bold;
  }
  td {
    padding: 4.5px 6px;
    border: 1px solid #cbd5e1;
    vertical-align: top;
  }
  tr:nth-child(even) td {
    background-color: #f8fafc;
  }
  .arch-box {
    background-color: #f8fafc;
    border: 1px solid #94a3b8;
    padding: 8px 10px;
    font-family: Courier, monospace;
    font-size: 7.8pt;
    line-height: 1.35;
    margin: 6px 0 12px 0;
    color: #0f172a;
  }
  .callout {
    background-color: #eff6ff;
    border-left: 3px solid #1e3a8a;
    padding: 6px 10px;
    margin: 6px 0 10px 0;
    font-size: 8.5pt;
  }
</style>
</head>
<body>

<div class="banner">
  <h1>Techno-Functional Specification: GST Compliance Automation Suite</h1>
  <p>End-to-End Multi-Client Tax Automation (Step 1 Intake to Step N GSTR-9/9C Audit)</p>
</div>

<div class="meta-bar">
  <b>Document Version:</b> 1.0 &nbsp;|&nbsp;
  <b>Target Jurisdiction:</b> Indian GST (Tamil Nadu / Pan-India) &nbsp;|&nbsp;
  <b>Architecture:</b> Local-First, Event-Driven ETL &amp; Rule Engine with Maker-Checker Governance
</div>

<h2>1. Executive Summary &amp; System Scope</h2>

<h3>1.1 Business Objective</h3>
<p>Accounting practices managing 20+ GSTINs face recurring monthly bottlenecks across document collection, manual bookkeeping entry, supplier reconciliation, and statutory deadline tracking:</p>
<ul>
  <li><b>Fragmented Document Intake:</b> Clients submit mixed formats (camera photos of thermal/paper bills, scanned PDFs, digital invoices, Excel registers, and CSV exports) across email and local folders.</li>
  <li><b>Pre-Filing Data &amp; Tax Head Errors:</b> Manual entry risks invalid counterparty GSTIN check digits, incorrect Intra-State (CGST+SGST) vs. Inter-State (IGST) tax splits, invalid HSN lengths, and duplicate voucher postings.</li>
  <li><b>Input Tax Credit (ITC) Leakage:</b> Supplier non-filings in GSTR-1/IFF block ITC in GSTR-2B unless caught and chased before GSTR-3B filing.</li>
  <li><b>Complex Set-Off &amp; Deadline Governance:</b> Section 49A/49B credit utilization waterfalls, client payment approvals, ARN archival, Section 47/50 late-fee/interest tracking, and portal notice SLAs (ASMT-10, DRC-01) require strict audit controls.</li>
</ul>
<p>This suite automates the entire compliance pipeline from <b>Step 1 (Client Intake)</b> through <b>Step N (Annual GSTR-9/9C Audit)</b> while keeping all financial data on the practitioner's local machine.</p>

<h3>1.2 Core Engineering &amp; Governance Principles</h3>
<ul>
  <li><b>Local-First Data Privacy:</b> All raw invoices, normalized registers, snapshots, and audit logs reside locally inside a deterministic directory tree: <code>GST_Clients/{ClientCode}_{GSTIN}/{FY}/{MM-YYYY}/</code>.</li>
  <li><b>Idempotency &amp; Deduplication:</b> Every ingested voucher is hashed (<code>SHA-256</code> truncated to 16 chars) on <code>(client_gstin | supply_direction | counterparty_gstin | normalized_invoice_no | period)</code> so re-uploads safely update existing rows without double counting.</li>
  <li><b>Maker-Checker Control Gate:</b> Automated scripts extract, validate, reconcile, and alert; human practitioners resolve quarantined exceptions, capture client approval (<code>CLIENT_APPROVED</code>), and execute DSC/EVC portal filings.</li>
  <li><b>Immutable Filing Snapshots:</b> GSTR-1 JSON payloads are cryptographically sealed (<code>SHA-256</code>) at freeze time to prevent silent data drift between partner sign-off and portal upload.</li>
</ul>

<h2>2. System Architecture &amp; Component Topology</h2>

<h3>2.1 End-to-End Pipeline Data Flow</h3>
<div class="arch-box">
[Client Channels]                 [Ingestion &amp; Extraction]              [Validation &amp; Routing]<br/>
 Gmail IMAP / Drop Folder  ---&gt;  main.py (Watchdog + Router)   ---&gt;  hygiene.py (Rule Engine)<br/>
 (.jpg, .png, .pdf, .xlsx)       Gemini Vision OCR / Pandas          Mod-36 GSTIN / State / HSN<br/>
                                           |                                   |<br/>
                                           v                                   +---&gt; 03_Exceptions/<br/>
                                 02_Processed/canonical_ready.csv              |<br/>
                                                                               +---&gt; sales_hygiene_passed.csv<br/>
                                                                               +---&gt; purchase_hygiene_passed.csv<br/>
                                                                                           |<br/>
        +----------------------------------------------------------------------------------+<br/>
        |                                                                                  |<br/>
        v                                                                                  v<br/>
[Outward Return Engine]                                                           [Inward ITC Engine]<br/>
 gstr1_builder.py                                                                  2b_reconciler.py<br/>
 B2B / B2CL / B2CS / CDNR / HSN / Nil                                              Books vs. GSTR-2B JSON/XLS<br/>
 SHA-256 Snapshot Freeze                                                           IMS Actions + Vendor Emails<br/>
        |                                                                                  |<br/>
        +----------------------------------------+-----------------------------------------+<br/>
                                                 |<br/>
                                                 v<br/>
                                  [Liability &amp; Set-Off Engine]<br/>
                                   gstr3b_and_challan_alerts.py<br/>
                                   Sec 49A/49B Cross-Utilization Waterfall<br/>
                                   Client Email + "APPROVED" Reply Listener<br/>
                                                 |<br/>
                                                 v<br/>
                                  [Post-Filing &amp; Audit Governance]<br/>
                                   filing_tracker_and_audit.py<br/>
                                   ARN Seal / Late Fee &amp; 18% Interest<br/>
                                   Notice SLA Escalation / GSTR-9/9C Rollup
</div>

<h3>2.2 Module Responsibility Matrix</h3>
<table>
  <tr>
    <th style="width:15%">Layer</th>
    <th style="width:27%">Module / Script</th>
    <th style="width:31%">Technical Mechanism</th>
    <th style="width:27%">Primary Inputs &amp; Outputs</th>
  </tr>
  <tr>
    <td><b>Provisioning</b></td>
    <td><code>setup_clients.py</code></td>
    <td><code>pathlib</code> tree generator + 15-char GSTIN regex validation</td>
    <td>In: <code>client_master.csv</code><br/>Out: 12-month folders (<code>01</code>-<code>09</code>)</td>
  </tr>
  <tr>
    <td><b>Email Gateway</b></td>
    <td><code>fetch_gmail_attachments.py</code></td>
    <td>IMAP SSL (<code>AF_INET</code> IPv4 forced) + MIME parser + reply scanner</td>
    <td>In: Gmail Inbox (<code>UNSEEN</code>)<br/>Out: <code>01_Raw_Uploads/</code>, Approvals</td>
  </tr>
  <tr>
    <td><b>OCR &amp; Router</b></td>
    <td><code>main.py</code></td>
    <td><code>watchdog</code> observer + PyMuPDF + Gemini 2.5 Flash-Lite JSON schema</td>
    <td>In: <code>01_Raw_Uploads/*</code><br/>Out: <code>canonical_ready.csv</code>, Exceptions</td>
  </tr>
  <tr>
    <td><b>Intake Chaser</b></td>
    <td><code>intake_status.py</code><br/><code>send_reminders.py</code></td>
    <td>Directory state scanner + <code>smtplib</code> SSL (runs 1st, 4th, 7th)</td>
    <td>In: Client folder state<br/>Out: <code>pending_reminders.csv</code></td>
  </tr>
  <tr>
    <td><b>Rule Engine</b></td>
    <td><code>hygiene.py</code></td>
    <td>Vectorized Pandas + Mod-36 check-digit &amp; state tax-split validator</td>
    <td>In: <code>canonical_ready.csv</code><br/>Out: <code>sales</code> &amp; <code>purchase</code> passed CSVs</td>
  </tr>
  <tr>
    <td><b>GSTR-1 Engine</b></td>
    <td><code>gstr1_builder.py</code></td>
    <td>GSTN table aggregator + <code>hashlib</code> SHA-256 manifest lock + Nil builder</td>
    <td>In: <code>sales_hygiene_passed.csv</code> (approved bills only)<br/>Out: <code>GSTR1_*_v1.json</code>, review workbook, <code>snapshot_manifest.json</code></td>
  </tr>
  <tr>
    <td><b>ITC Reconciler</b></td>
    <td><code>2b_reconciler.py</code><br/><code>send_vendor_reminders.py</code></td>
    <td>Normalized outer-join matcher + IMS action classifier + Vendor SMTP</td>
    <td>In: Purchases + GSTR-2B JSON/XLS<br/>Out: <code>2B_Recon_*.csv</code>, Vendor emails</td>
  </tr>
  <tr>
    <td><b>GSTR-3B Engine</b></td>
    <td><code>gstr3b_and_challan_alerts.py</code></td>
    <td>Section 49A/49B waterfall solver + Opening Ledger + Client SMTP</td>
    <td>In: GSTR-1 + 2B Recon + Ledgers<br/>Out: <code>GSTR3B_Draft.json</code>, Challans</td>
  </tr>
  <tr>
    <td><b>Audit &amp; Notices</b></td>
    <td><code>filing_tracker_and_audit.py</code><br/><code>practice_overview.py</code></td>
    <td>Statutory calendar, Sec 47/50 math, Notice SLA timer, OpenPyXL</td>
    <td>In: Snapshots, ARNs, Notices<br/>Out: Registers, <code>GSTR9_Audit.xlsx</code></td>
  </tr>
  <tr>
    <td><b>Orchestration</b></td>
    <td><code>setup_and_run_phase1.ps1</code><br/><code>gst_menu.ps1</code></td>
    <td>Windows Task Scheduler (<code>WakeToRun</code>) + WinRT Toast + CLI Console</td>
    <td>In: <code>.env</code> + Cron / User input<br/>Out: Logs + Executive Dashboard</td>
  </tr>
</table>

<h2>3. Functional Specifications &amp; Business Rules</h2>

<h3>3.1 Multi-Modal Extraction &amp; Supply Direction Classification (<code>main.py</code>)</h3>
<ol>
  <li><b>Multi-Format Ingestion Router:</b>
    <ul>
      <li><code>.csv</code>, <code>.xls</code>, <code>.xlsx</code>: Parsed locally via <code>pandas</code> (<code>openpyxl</code> / <code>xlrd</code>) with case-insensitive header mapping.</li>
      <li><code>.pdf</code>: Inspected via PyMuPDF (<code>fitz</code>). Digital PDFs with <code>&gt; 50</code> selectable characters pass text to Gemini; scanned/image PDFs render at <code>250 DPI</code> PNG for Vision OCR.</li>
      <li><code>.jpg</code>, <code>.jpeg</code>, <code>.png</code>: Processed directly via Gemini Vision (<code>gemini-2.5-flash-lite</code>, <code>temperature=0.0</code>) with strict JSON schema output.</li>
    </ul>
  </li>
  <li><b>3-Tier Supply Direction Classifier (<code>SALES</code> vs. <code>PURCHASE</code>):</b>
    <ul>
      <li><b>Tier 1 (Explicit Hint):</b> Checks <code>supply_direction</code> column or <code>sales_</code> / <code>purchase_</code> filename prefix.</li>
      <li><b>Tier 2 (GSTIN Position Match):</b> If <code>seller_gstin == client_gstin</code>, classifies as <code>SALES</code> (counterparty = <code>buyer_gstin</code>). If <code>buyer_gstin == client_gstin</code>, classifies as <code>PURCHASE</code> (counterparty = <code>seller_gstin</code>).</li>
      <li><b>Tier 3 (Exception Quarantine):</b> Ambiguous documents lacking a matching client GSTIN quarantine to <code>03_Exceptions/intake_exceptions.csv</code> with <code>AMBIGUOUS_SUPPLY_DIRECTION</code>.</li>
    </ul>
  </li>
  <li><b>Intake Math Verification Gate:</b> Validates <code>abs((taxable_value + cgst + sgst + igst + cess) - grand_total) &lt;= Rs. 1.50</code>.</li>
</ol>

<h3>3.2 Pre-Filing GST Hygiene Gateway (<code>hygiene.py</code>)</h3>
<ul>
  <li><b>Mod-36 GSTIN Check-Digit Algorithm:</b> Computes the weighted base-36 check character over the first 14 characters of <code>counterparty_gstin</code> to catch OCR substitutions (<code>0</code>/<code>O</code>, <code>8</code>/<code>B</code>, <code>5</code>/<code>S</code>).</li>
  <li><b>Place of Supply &amp; Tax Head Logic:</b>
    <ul>
      <li>For <code>SALES</code>, compares <code>client_gstin[:2]</code> (supplier origin) against <code>pos_state_code</code>.</li>
      <li>For <code>PURCHASE</code>, compares <code>counterparty_gstin[:2]</code> (vendor origin) against <code>pos_state_code</code>.</li>
      <li><b>Intra-State (<code>origin == pos</code>):</b> Enforces <code>CGST &gt; 0</code>, <code>SGST &gt; 0</code>, <code>abs(CGST - SGST) &lt;= Rs. 0.50</code>, and <code>IGST == 0</code>.</li>
      <li><b>Inter-State (<code>origin != pos</code>):</b> Enforces <code>IGST &gt; 0</code>, <code>CGST == 0</code>, and <code>SGST == 0</code>.</li>
    </ul>
  </li>
  <li><b>HSN/SAC &amp; Tax Slab Sanity:</b> Enforces <code>4</code>, <code>6</code>, or <code>8</code> numeric digits for HSN/SAC and verifies effective tax rates align within <code>&plusmn;0.5%</code> of standard Indian GST slabs (<code>0%</code>, <code>0.25%</code>, <code>3%</code>, <code>5%</code>, <code>12%</code>, <code>18%</code>, <code>28%</code>, <code>40%</code>).</li>
  <li><b>Period Cutoff Date Check:</b> Rejects future-dated invoices exceeding the last calendar day of <code>return_period</code>.</li>
</ul>

<h3>3.3 GSTR-1 Table Mapping &amp; Snapshot Freeze (<code>gstr1_builder.py</code>)</h3>
<ul>
  <li><b>Official GSTN JSON Table Routing:</b>
    <ul>
      <li><code>b2b</code>: Registered invoices (<code>voucher_type == INV</code> with valid <code>counterparty_gstin</code>), one item per GST rate.</li>
      <li><code>b2cl</code>: Unregistered Inter-State invoices (<code>pos != client_state</code>) with <code>grand_total &gt; Rs. 1,00,000</code> (IGST and cess only).</li>
      <li><code>b2cs</code>: All remaining unregistered invoices net of small B2C credit/debit notes, aggregated by <code>(sply_ty, pos, rt)</code>.</li>
      <li><code>cdnr</code> / <code>cdnur</code>: Registered vs. large unregistered Credit/Debit notes (<code>ntty = C</code> or <code>D</code>).</li>
      <li><code>hsn</code> &amp; <code>doc_issue</code>: Table 12 HSN summary in two parts, <code>hsn_b2b</code> and <code>hsn_b2c</code>, one row per (HSN, unit, rate) net of Credit Notes; Table 13 serial first/last counts per series, with missing numbers reported as cancelled only after the operator confirms.</li>
    </ul>
  </li>
  <li><b>Nil Return Automation:</b> Generates a valid empty-array GSTR-1 JSON (<code>GSTR1_{GSTIN}_{MMYYYY}_NIL_v1.json</code>) only when the operator asks for it for a client with no approved sales, after a confirmation (Compliance &gt; Prepare GSTR-1).</li>
  <li><b>Cryptographic Snapshot Freeze &amp; Drift Guard:</b> Stores SHA-256 hashes of both <code>sales_hygiene_passed.csv</code> and output JSON in <code>snapshot_manifest.json</code>, with the operator and the confirmation that no unsupported supplies apply. Post-freeze source edits show the client as <i>Changed since frozen</i>, and freezing again mints <code>v2</code> cleanly.</li>
  <li><b>Not covered:</b> exports, SEZ supplies, nil-rated or exempt supplies (Table 8), reverse charge, advances and amendments; quarterly filers (one return for three months, including the invoices already furnished through the IFF).</li>
</ul>

<h3>3.4 GSTR-2B Reconciliation &amp; IMS Action Matrix (<code>2b_reconciler.py</code>)</h3>
<p>Purchase vouchers and portal GSTR-2B records are normalized (<code>re.sub(r"[^A-Z0-9]", "")</code> plus trailing leading-zero stripping) and outer-joined on <code>(supplier_gstin | normalized_invoice_no)</code>:</p>
<table>
  <tr>
    <th style="width:24%">Reconciliation Status</th>
    <th style="width:32%">Matching Rule</th>
    <th style="width:26%">IMS Portal Action</th>
    <th style="width:18%">3B ITC Claimed</th>
  </tr>
  <tr>
    <td><code>EXACT_MATCH</code></td>
    <td>In Books &amp; 2B; taxable &amp; tax diff <code>&lt;= Rs. 1.00</code></td>
    <td><code>ACCEPT_IN_IMS</code></td>
    <td>100% of 2B Tax</td>
  </tr>
  <tr>
    <td><code>FUZZY_TOLERANCE_MATCH</code></td>
    <td>In Books &amp; 2B; tax diff <code>&lt;= Rs. 5.00</code></td>
    <td><code>ACCEPT_IN_IMS</code></td>
    <td><code>min(Books, 2B)</code></td>
  </tr>
  <tr>
    <td><code>VALUE_OR_TAX_MISMATCH</code></td>
    <td>In Books &amp; 2B; tax diff <code>&gt; Rs. 5.00</code></td>
    <td><code>KEEP_PENDING_QUERY_VENDOR</code></td>
    <td><code>min(Books, 2B)</code></td>
  </tr>
  <tr>
    <td><code>IN_BOOKS_NOT_IN_2B</code></td>
    <td>Present in Books; missing in GSTR-2B</td>
    <td><code>HOLD_ITC_CHASE_VENDOR</code></td>
    <td><code>Rs. 0.00</code> (Held)</td>
  </tr>
  <tr>
    <td><code>IN_2B_NOT_IN_BOOKS</code></td>
    <td>Present in GSTR-2B; missing in Books</td>
    <td><code>VERIFY_OR_REJECT_IN_IMS</code></td>
    <td><code>Rs. 0.00</code></td>
  </tr>
  <tr>
    <td><code>INELIGIBLE_IN_2B</code></td>
    <td>Marked <code>itcavl = N</code> in GSTR-2B</td>
    <td><code>REJECT_OR_MARK_INELIGIBLE</code></td>
    <td><code>Rs. 0.00</code></td>
  </tr>
</table>

<h3>3.5 GSTR-3B Section 49A/49B Credit Set-Off Waterfall (<code>gstr3b_and_challan_alerts.py</code>)</h3>
<ol>
  <li><b>IGST Credit Utilization:</b> Offsets <code>IGST Liability</code> &rarr; <code>CGST Liability</code> &rarr; <code>SGST Liability</code>.</li>
  <li><b>CGST Credit Utilization:</b> Offsets <code>CGST Liability</code> &rarr; <code>IGST Liability</code> <i>(strictly blocked from SGST)</i>.</li>
  <li><b>SGST Credit Utilization:</b> Offsets <code>SGST Liability</code> &rarr; <code>IGST Liability</code> <i>(strictly blocked from CGST)</i>.</li>
  <li><b>Cess Credit Utilization:</b> Offsets <code>Cess Liability</code> only.</li>
  <li><b>Net Cash Challan (PMT-06):</b> <code>max(0, Remaining Liability - Opening Cash Ledger) + RCM Cash Payable</code>.</li>
  <li><b>Client Approval Loop:</b> Emails itemized liability-vs-ITC summaries and monitors Gmail replies via <code>fetch_gmail_attachments.py</code> to flip status to <code>CLIENT_APPROVED</code>.</li>
</ol>

<h3>3.6 Statutory Due Dates, Late Fees, Interest &amp; Notice SLAs (<code>filing_tracker_and_audit.py</code>)</h3>
<ul>
  <li><b>Statutory Due Dates:</b> GSTR-1 due on <b>11th</b> of <code>M+1</code> (Monthly) or <b>13th</b> post-quarter (QRMP). GSTR-3B due on <b>20th</b> of <code>M+1</code> (Monthly) or <b>22nd</b> post-quarter for Group-1 states including Tamil Nadu (<code>33</code>) / <b>24th</b> for Group-2 states (QRMP).</li>
  <li><b>Section 47 Late Fee &amp; Section 50 Interest:</b> Computes <code>Rs. 50/day</code> (<code>Rs. 20/day</code> Nil, capped at <code>Rs. 5,000</code> / <code>Rs. 500</code>) plus <b>18% p.a.</b> simple interest <code>(Net Cash Payable &times; 0.18 &times; Delay Days) / 365</code>.</li>
  <li><b>Portal Notice SLA Escalations:</b> Auto-computes reply deadlines (<code>ASMT-10</code>: +30d, <code>DRC-01</code>: +30d, <code>DRC-01A</code>: +15d, <code>REG-17</code>: +7d) and dispatches deduplicated partner email escalations at <code>URGENT_7D</code> (&le;7d), <code>CRITICAL_48H</code> (&le;2d), and <code>OVERDUE</code>.</li>
  <li><b>Annual GSTR-9 / 9C Audit Workbook:</b> Aggregates all 12 months (<code>04-2026</code> to <code>03-2027</code>) comparing Books Sales vs. Filed GSTR-1 and Books Purchases vs. Claimed GSTR-3B ITC.</li>
</ul>

<h2>4. Canonical Data Schemas</h2>

<h3>4.1 Normalized Voucher Schema (<code>canonical_ready.csv</code> / <code>sales_hygiene_passed.csv</code> / <code>purchase_hygiene_passed.csv</code>)</h3>
<table>
  <tr>
    <th style="width:25%">Column Name</th>
    <th style="width:17%">Data Type</th>
    <th style="width:58%">Description &amp; Validation Constraints</th>
  </tr>
  <tr>
    <td><code>record_hash</code></td>
    <td><code>STRING(16)</code></td>
    <td>Truncated SHA-256 idempotency key (<code>GSTIN|DIR|CP_GSTIN|INV|PERIOD</code>)</td>
  </tr>
  <tr>
    <td><code>client_gstin</code></td>
    <td><code>STRING(15)</code></td>
    <td>15-character client GSTIN derived from parent directory name</td>
  </tr>
  <tr>
    <td><code>return_period</code></td>
    <td><code>STRING(7)</code></td>
    <td>Tax return period in <code>MM-YYYY</code> format (e.g., <code>11-2026</code>)</td>
  </tr>
  <tr>
    <td><code>supply_direction</code></td>
    <td><code>ENUM</code></td>
    <td><code>SALES</code> (outward GSTR-1) or <code>PURCHASE</code> (inward GSTR-2B)</td>
  </tr>
  <tr>
    <td><code>voucher_type</code></td>
    <td><code>ENUM</code></td>
    <td><code>INV</code> (Tax Invoice), <code>CRN</code> (Credit Note), or <code>DBN</code> (Debit Note)</td>
  </tr>
  <tr>
    <td><code>invoice_no</code></td>
    <td><code>STRING</code></td>
    <td>Original document serial number (non-empty)</td>
  </tr>
  <tr>
    <td><code>invoice_date</code></td>
    <td><code>DATE</code></td>
    <td>Normalized ISO-8601 date (<code>YYYY-MM-DD</code>), validated &le; period end date</td>
  </tr>
  <tr>
    <td><code>counterparty_gstin</code></td>
    <td><code>STRING(15)</code></td>
    <td>Mod-36 validated B2B GSTIN (empty string for B2C retail invoices)</td>
  </tr>
  <tr>
    <td><code>pos_state_code</code></td>
    <td><code>STRING(2)</code></td>
    <td>2-digit Indian state code (<code>01</code>-<code>38</code>, <code>97</code>, <code>99</code>; e.g., <code>33</code> Tamil Nadu)</td>
  </tr>
  <tr>
    <td><code>hsn_sac</code></td>
    <td><code>STRING</code></td>
    <td>4, 6, or 8-digit HSN/SAC classification code</td>
  </tr>
  <tr>
    <td><code>taxable_value</code></td>
    <td><code>FLOAT</code></td>
    <td>Taxable base value in INR (<code>&gt; 0</code>)</td>
  </tr>
  <tr>
    <td><code>cgst</code>, <code>sgst</code>, <code>igst</code>, <code>cess</code></td>
    <td><code>FLOAT</code></td>
    <td>Tax component amounts in INR matching Intra/Inter-State POS rules</td>
  </tr>
  <tr>
    <td><code>grand_total</code></td>
    <td><code>FLOAT</code></td>
    <td>Total invoice value in INR (reconciled within <code>&plusmn;Rs. 1.50</code> of sum)</td>
  </tr>
  <tr>
    <td><code>source_file</code></td>
    <td><code>STRING</code></td>
    <td>Originating file archived in <code>02_Processed/raw_archive/</code></td>
  </tr>
</table>

<h2>5. Non-Functional &amp; Operational Controls</h2>
<ul>
  <li><b>Network Resilience on Indian Mobile Hotspots:</b> At start-up the GUI and the <code>intake</code> command call <code>core.network.force_ipv4()</code>, which makes <code>socket.getaddrinfo</code> resolve to IPv4 only (<code>socket.AF_INET</code>) for every connection (Gmail, Gemini), and the Gmail connections use 20-second timeouts, so broken carrier IPv6 routes never hang morning runs.</li>
  <li><b>API Rate-Limit Pacing:</b> Gemini Vision API requests pace at <code>6.0s</code> intervals (<code>~10 RPM</code>) with exponential backoff retries on HTTP <code>429</code>, staying well within Google AI Studio free-tier quotas.</li>
  <li><b>Unattended Windows Task Scheduler &amp; Power Management:</b> Task <code>GST_Phase1_Daily_Intake</code> runs <code>setup_and_run_phase1.ps1 -Auto</code> daily at <code>09:00 AM</code> with <code>WakeToRun</code>, <code>StartWhenAvailable</code> (boot catch-up), and <code>RTCWAKE</code> enabled on AC/DC power plans.</li>
  <li><b>Crash-Safe Execution &amp; Desktop Telemetry:</b> PowerShell steps wrap Python invocations with exit-code traps logged to <code>phase1_schedule.log</code> and emit a native Windows Action Center toast summary upon completion.</li>
</ul>

<div class="callout">
  <b>End of Specification:</b> All scripts, folder templates, and verification harnesses (<code>generate_sample_test.py</code>) are maintained in the root workspace alongside <code>README.md</code> and <code>gst_menu.ps1</code>.
</div>

</body>
</html>
"""

def build_pdf_with_pymupdf(output_path: str = str(DOCS_DIR / "TECHNO_FUNCTIONAL_SPEC.pdf")) -> None:
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    mediabox = pymupdf.paper_rect("a4")
    where = pymupdf.Rect(mediabox.x0 + 36, mediabox.y0 + 36, mediabox.x1 - 36, mediabox.y1 - 36)
    story = pymupdf.Story(html=HTML_CONTENT)
    writer = pymupdf.DocumentWriter(output_path)

    more = 1
    while more:
        device = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(device, None)
        writer.end_page()

    writer.close()
    print(f"[SUCCESS] Generated complete multi-page PDF: {output_path}")

def main() -> None:
    setup_logging()
    build_pdf_with_pymupdf()


if __name__ == "__main__":
    main()
