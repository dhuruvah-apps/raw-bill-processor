import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from gst_auto.pipeline import gstr2b_reconciler as rec
from tests.sample_clients import Workspace

PERIOD = "11-2026"
FP = "112026"
GSTIN = "33AABCT1234D1Z1"
V1, V2, V3, V4, V5 = "33AAAAA1111A1Z1", "33BBBBB2222B1Z2", "29CCCCC3333C1Z3", "27DDDDD4444D1Z4", "07EEEEE5555E1Z5"


def inv_2b(
    num: str, taxable: float = 1000.0, igst: float = 180.0, cgst: float = 0.0, sgst: float = 0.0, cess: float = 0.0,
    **extra: object,
) -> dict[str, Any]:
    item = {"txval": taxable, "igst": igst, "cgst": cgst, "sgst": sgst, "cess": cess}
    return {"inum": num, "dt": "05-11-2026", "val": taxable + igst + cgst + sgst + cess, "items": [item], **extra}


def supplier(ctin: str, *invoices: dict[str, Any], name: str = "Vendor") -> dict[str, Any]:
    return {"ctin": ctin, "trdnm": name, "inv": list(invoices)}


def write_2b(
    folder: Path,
    suppliers: Sequence[dict[str, Any]] = (),
    credit_notes: Sequence[dict[str, Any]] = (),
    name: str = "gstr2b.json",
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"data": {"docdata": {"b2b": list(suppliers), "cdnr": list(credit_notes)}}}
    path = folder / name
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def book(
    inv_no: str, gstin: str = V1, taxable: float = 1000.0, igst: float = 180.0, cgst: float = 0.0, sgst: float = 0.0,
    cess: float = 0.0, vtype: str = "INV",
) -> dict[str, str | float]:
    return {
        "voucher_type": vtype, "counterparty_gstin": gstin, "invoice_no": inv_no, "invoice_date": "2026-11-05",
        "taxable_value": taxable, "igst": igst, "cgst": cgst, "sgst": sgst, "cess": cess,
    }


def books_frame(*rows: dict[str, str | float]) -> pd.DataFrame:
    return pd.DataFrame(list(rows))


def status_of(recon_df: pd.DataFrame, inv_no: str) -> str:
    return str(recon_df.set_index("invoice_no").loc[inv_no, "recon_status"])


# ---------- normalize_inv_key ----------
@pytest.mark.parametrize("raw, expected", [
    ("INV/0001", "INV1"),
    ("inv-001", "INV1"),
    (" Inv 0012 ", "INV12"),
    ("INV1", "INV1"),
    ("A100", "A100"),
    ("INV000", "INV000"),
    ("2026/27/0045", "2026270045"),
])
def test_normalize_inv_key(raw: str, expected: str) -> None:
    assert rec.normalize_inv_key(raw) == expected


# ---------- parsing ----------
def test_parse_json_reads_b2b_invoices_summing_items(tmp_path: Path) -> None:
    two_items = inv_2b("INV-1", itcavl="N", rsn="Blocked credit")
    two_items["items"].append({"txval": 500.0, "igst": 0.0, "cgst": 45.0, "sgst": 45.0, "cess": 2.0})
    path = write_2b(tmp_path, [supplier(V1.lower(), two_items, name="Alpha Traders")])

    df = rec.parse_gstr2b_json(path)

    [row] = df.to_dict("records")
    assert row["voucher_type"] == "INV" and row["supplier_gstin"] == V1 and row["supplier_name"] == "Alpha Traders"
    assert (row["taxable_2b"], row["igst_2b"], row["cgst_2b"], row["sgst_2b"], row["cess_2b"]) == (1500.0, 180.0, 45.0, 45.0, 2.0)
    assert row["total_tax_2b"] == 272.0
    assert (row["itc_avail_2b"], row["ineligible_reason"]) == ("N", "Blocked credit")


def test_parse_json_accepts_top_level_docdata_and_flat_amounts(tmp_path: Path) -> None:
    path = tmp_path / "flat.json"
    flat = {"inum": "F-1", "dt": "01-11-2026", "val": 1180.0, "txval": 1000.0, "igst": 180.0}
    path.write_text(json.dumps({"docdata": {"b2b": [{"ctin": V1, "inv": [flat]}]}}), encoding="utf-8")

    [row] = rec.parse_gstr2b_json(path).to_dict("records")

    assert (row["taxable_2b"], row["igst_2b"], row["itc_avail_2b"]) == (1000.0, 180.0, "Y")


def test_parse_json_credit_notes_are_negative_and_debit_notes_positive(tmp_path: Path) -> None:
    items = [{"txval": 100.0, "igst": 18.0}]
    notes = [{"ctin": V1, "nt": [
        {"ntnum": "CN-1", "dt": "10-11-2026", "typ": "C", "val": 118.0, "items": items},
        {"ntnum": "DN-1", "dt": "11-11-2026", "typ": "D", "val": 118.0, "items": items},
    ]}]
    path = write_2b(tmp_path, credit_notes=notes)

    df = rec.parse_gstr2b_json(path).set_index("invoice_no")

    assert df.loc["CN-1", "voucher_type"] == "CRN" and df.loc["CN-1", "igst_2b"] == -18.0
    assert df.loc["CN-1", "taxable_2b"] == -100.0 and df.loc["CN-1", "grand_total_2b"] == -118.0
    assert df.loc["DN-1", "voucher_type"] == "DBN" and df.loc["DN-1", "igst_2b"] == 18.0


def test_load_folder_combines_json_files_and_ignores_other_files(tmp_path: Path) -> None:
    write_2b(tmp_path, [supplier(V1, inv_2b("A-1"))], name="one.json")
    write_2b(tmp_path, [supplier(V2, inv_2b("B-1"))], name="two.json")
    (tmp_path / "notes.txt").write_text("not a return", encoding="utf-8")
    (tmp_path / ".hidden.json").write_text("{}", encoding="utf-8")

    df = rec.load_gstr2b_folder(tmp_path)

    assert sorted(df["invoice_no"]) == ["A-1", "B-1"]


def test_load_folder_without_returns_is_empty(tmp_path: Path) -> None:
    assert rec.load_gstr2b_folder(tmp_path).empty
    write_2b(tmp_path, [], name="empty.json")
    assert rec.load_gstr2b_folder(tmp_path).empty


# ---------- reconcile_client ----------
def test_reconcile_assigns_every_status(tmp_path: Path) -> None:
    g2b = rec.parse_gstr2b_json(write_2b(tmp_path, [
        supplier(V1, inv_2b("INV-0001"), inv_2b("INV-2", igst=177.0)),
        supplier(V2, inv_2b("INV-3", taxable=555.0, igst=100.0), inv_2b("INV-6", itcavl="N")),
        supplier(V5, inv_2b("INV-5", igst=90.0), name="Unbooked Vendor"),
    ]))
    books = books_frame(
        book("INV/1", V1),
        book("INV-2", V1),
        book("INV-3", V2),
        book("INV-4", V3),
        book("INV-6", V2),
    )

    recon = rec.reconcile_client(books, g2b)

    assert dict(zip(recon["invoice_no"], recon["recon_status"], strict=True)) == {
        "INV/1": "EXACT_MATCH",
        "INV-2": "FUZZY_TOLERANCE_MATCH",
        "INV-3": "VALUE_OR_TAX_MISMATCH",
        "INV-4": "IN_BOOKS_NOT_IN_2B",
        "INV-5": "IN_2B_NOT_IN_BOOKS",
        "INV-6": "INELIGIBLE_IN_2B",
    }
    by_inv = recon.set_index("invoice_no")
    assert by_inv.loc["INV-5", "supplier_name"] == "Unbooked Vendor"
    assert by_inv.loc["INV/1", "ims_action"] == "ACCEPT_IN_IMS"
    assert by_inv.loc["INV-3", "ims_action"] == "KEEP_PENDING_QUERY_VENDOR"
    assert by_inv.loc["INV-4", "ims_action"] == "HOLD_ITC_CHASE_VENDOR"
    assert by_inv.loc["INV-5", "ims_action"] == "VERIFY_OR_REJECT_IN_IMS"
    assert by_inv.loc["INV-6", "ims_action"] == "REJECT_OR_MARK_INELIGIBLE"


def test_reconcile_claimable_itc_per_status(tmp_path: Path) -> None:
    g2b = rec.parse_gstr2b_json(write_2b(tmp_path, [
        supplier(V1, inv_2b("E-1"), inv_2b("F-1", igst=177.0), inv_2b("M-1", igst=100.0), inv_2b("X-1", igst=50.0, itcavl="N")),
    ]))
    books = books_frame(book("E-1"), book("F-1"), book("M-1"), book("X-1", igst=50.0), book("B-1"))

    by_inv = rec.reconcile_client(books, g2b).set_index("invoice_no")

    assert by_inv.loc["E-1", "claimable_itc_3b"] == 180.0 and by_inv.loc["E-1", "igst_claimable"] == 180.0
    assert by_inv.loc["F-1", "claimable_itc_3b"] == 177.0
    assert by_inv.loc["M-1", "claimable_itc_3b"] == 100.0
    assert by_inv.loc["M-1", "tax_diff_books_minus_2b"] == 80.0
    for inv_no in ("X-1", "B-1"):
        assert by_inv.loc[inv_no, "claimable_itc_3b"] == 0.0 and by_inv.loc[inv_no, "igst_claimable"] == 0.0


def test_reconcile_credit_note_in_books_matches_credit_note_in_2b(tmp_path: Path) -> None:
    notes = [{"ctin": V1, "nt": [{"ntnum": "CN-1", "dt": "10-11-2026", "typ": "C", "val": 118.0, "items": [{"txval": 100.0, "igst": 18.0}]}]}]
    g2b = rec.parse_gstr2b_json(write_2b(tmp_path, credit_notes=notes))
    books = books_frame(book("CN-1", taxable=100.0, igst=18.0, vtype="CRN"))

    recon = rec.reconcile_client(books, g2b)

    assert recon.loc[0, "recon_status"] == "EXACT_MATCH" and recon.loc[0, "tax_books"] == -18.0


def test_reconcile_with_empty_sides(tmp_path: Path) -> None:
    g2b = rec.parse_gstr2b_json(write_2b(tmp_path, [supplier(V1, inv_2b("A-1"))]))

    only_2b = rec.reconcile_client(pd.DataFrame(), g2b)
    only_books = rec.reconcile_client(books_frame(book("A-1")), pd.DataFrame())

    assert list(only_2b["recon_status"]) == ["IN_2B_NOT_IN_BOOKS"]
    assert list(only_books["recon_status"]) == ["IN_BOOKS_NOT_IN_2B"]


def test_reconcile_component_claims_never_exceed_claimable_total(tmp_path: Path) -> None:
    g2b = rec.parse_gstr2b_json(write_2b(tmp_path, [supplier(V1, inv_2b("F-1", igst=183.0))]))

    recon = rec.reconcile_client(books_frame(book("F-1", igst=180.0)), g2b).iloc[0]

    components = recon["igst_claimable"] + recon["cgst_claimable"] + recon["sgst_claimable"] + recon["cess_claimable"]
    assert recon["recon_status"] == "FUZZY_TOLERANCE_MATCH" and recon["claimable_itc_3b"] == 180.0
    assert components == pytest.approx(recon["claimable_itc_3b"], abs=0.02)


# ---------- run_step6_reconciliation end-to-end ----------
@dataclass
class Env:
    dir: Path
    purchases: Path
    g2b_dir: Path
    issue: Path
    recon_csv: Path
    recon_xlsx: Path
    summary: Path
    followup: Path


@pytest.fixture
def env(workspace: Workspace) -> Env:
    workspace.bind(rec)
    workspace.write_master()
    period = workspace.period_dir()
    reports = workspace.reports / PERIOD / "06_GSTR2B"
    return Env(
        dir=period,
        purchases=period / "02_Processed" / "purchase_hygiene_passed.csv",
        g2b_dir=period / "05_GSTR2B_Input",
        issue=period / "03_Exceptions" / "gstr2b_recon_issue.json",
        recon_csv=period / "06_2B_Reconciliation" / f"2B_Recon_{GSTIN}_{FP}.csv",
        recon_xlsx=period / "06_2B_Reconciliation" / f"2B_Recon_Report_{GSTIN}_{FP}.xlsx",
        summary=reports / f"gstr2b_consolidated_summary_{PERIOD}.csv",
        followup=reports / f"vendor_itc_followup_{PERIOD}.csv",
    )


def write_purchases(env: Env, *rows: dict[str, str | float]) -> None:
    env.purchases.parent.mkdir(parents=True, exist_ok=True)
    books_frame(*rows).to_csv(env.purchases, index=False)


def summary_row(env: Env) -> pd.Series:
    return pd.read_csv(env.summary).iloc[0]


def issue(env: Env) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(env.issue.read_text(encoding="utf-8"))
    return result


def test_missing_2b_file_records_issue_and_holds_all_itc(env: Env) -> None:
    write_purchases(env, book("INV-1"), book("INV-2", igst=20.0, taxable=111.0))

    rec.run_step6_reconciliation(PERIOD)

    assert issue(env)["status"] == "MISSING_2B_FILE"
    assert issue(env)["details"]["books_invoices_without_2b"] == 2
    row = summary_row(env)
    assert row["status"] == "MISSING_2B_FILE"
    assert (row["books_itc"], row["held_itc_at_risk"], row["eligible_3b_itc"], row["in_books_not_in_2b"]) == (200.0, 200.0, 0.0, 2)
    assert not env.recon_csv.exists()
    assert not env.followup.exists()


def test_mismatch_records_review_issue_and_writes_vendor_followup(env: Env) -> None:
    write_purchases(env, book("INV-1"), book("INV-2", V2), book("INV-3", V3))
    write_2b(env.g2b_dir, [supplier(V1, inv_2b("INV-1")), supplier(V2, inv_2b("INV-2", igst=100.0, taxable=555.0))])

    rec.run_step6_reconciliation(PERIOD)

    assert issue(env)["status"] == "REVIEW(2_items)"
    assert issue(env)["details"]["value_or_tax_mismatch"] == 1
    assert issue(env)["details"]["in_books_not_in_2b"] == 1
    row = summary_row(env)
    assert row["status"] == "REVIEW(2_items)"
    assert (row["books_itc"], row["gstr2b_itc"], row["eligible_3b_itc"], row["held_itc_at_risk"]) == (540.0, 280.0, 280.0, 260.0)
    assert (row["matched_invoices"], row["value_tax_mismatches"], row["in_books_not_in_2b"]) == (1, 1, 1)
    assert row["igst_claimable"] == 280.0

    assert env.recon_csv.exists() and env.recon_xlsx.exists()
    followup = pd.read_csv(env.followup)
    assert set(followup["invoice_no"]) == {"INV-2", "INV-3"}
    assert set(followup["recon_status"]) == {"VALUE_OR_TAX_MISMATCH", "IN_BOOKS_NOT_IN_2B"}
    assert list(followup.columns[:3]) == ["client_code", "client_name", "client_gstin"]
    assert set(followup["client_gstin"]) == {GSTIN}


def test_full_match_clears_issue_and_resets_followup_to_header_only(env: Env) -> None:
    write_purchases(env, book("INV-1"), book("INV-2", V2))
    write_2b(env.g2b_dir, [supplier(V1, inv_2b("INV-1")), supplier(V2, inv_2b("INV-2", igst=100.0, taxable=555.0))])
    rec.run_step6_reconciliation(PERIOD)
    assert env.issue.exists() and len(pd.read_csv(env.followup)) == 1

    write_2b(env.g2b_dir, [supplier(V1, inv_2b("INV-1")), supplier(V2, inv_2b("INV-2"))])
    rec.run_step6_reconciliation(PERIOD)

    assert summary_row(env)["status"] == "RECONCILED_100%"
    assert not env.issue.exists()
    followup = pd.read_csv(env.followup)
    assert followup.empty and "client_code" in followup.columns
    assert pd.read_csv(env.recon_csv)["recon_status"].eq("EXACT_MATCH").all()


def test_missing_2b_issue_is_cleared_once_2b_arrives(env: Env) -> None:
    write_purchases(env, book("INV-1"))
    rec.run_step6_reconciliation(PERIOD)
    assert env.issue.exists()

    write_2b(env.g2b_dir, [supplier(V1, inv_2b("INV-1"))])
    rec.run_step6_reconciliation(PERIOD)

    assert summary_row(env)["status"] == "RECONCILED_100%"
    assert not env.issue.exists()


def test_only_unbooked_2b_invoices_need_review_but_no_vendor_followup(env: Env) -> None:
    write_purchases(env, book("INV-1"))
    write_2b(env.g2b_dir, [supplier(V1, inv_2b("INV-1"), inv_2b("INV-9"))])

    rec.run_step6_reconciliation(PERIOD)

    assert issue(env)["status"] == "REVIEW(1_items)"
    assert issue(env)["details"]["in_2b_not_in_books"] == 1
    assert summary_row(env)["in_2b_not_in_books"] == 1
    assert not env.followup.exists()


def test_no_books_and_no_2b_is_reported_without_issue(env: Env) -> None:
    env.issue.parent.mkdir(parents=True, exist_ok=True)
    env.issue.write_text("{}", encoding="utf-8")

    rec.run_step6_reconciliation(PERIOD)

    assert summary_row(env)["status"] == "NO_BOOKS_OR_2B"
    assert not env.issue.exists()


def test_missing_master_csv_raises(workspace: Workspace) -> None:
    workspace.bind(rec)

    with pytest.raises(FileNotFoundError):
        rec.run_step6_reconciliation(PERIOD)


# ---------- the result, read back ----------
def test_the_run_returns_where_each_client_stands_and_the_same_can_be_read_back_later(env: Env) -> None:
    write_purchases(env, book("INV-1"), book("INV-2", V2), book("INV-3", V3))
    write_2b(env.g2b_dir, [supplier(V1, inv_2b("INV-1")), supplier(V2, inv_2b("INV-2", igst=100.0, taxable=555.0))])
    assert rec.load_report(PERIOD) is None  # not run yet

    report = rec.run_step6_reconciliation(PERIOD)

    [client] = report.clients
    assert (client.client_code, client.gstin, client.status) == ("C999", GSTIN, "REVIEW(2_items)")
    assert (client.books_itc, client.gstr2b_itc, client.eligible_itc, client.held_itc) == (540.0, 280.0, 280.0, 260.0)
    assert (client.matched, client.value_tax_mismatches, client.in_books_not_in_2b, client.in_2b_not_in_books) == (1, 1, 1, 0)
    assert report.vendor_followups == 2
    assert rec.load_report(PERIOD) == report


def test_a_client_is_read_invoice_by_invoice_and_its_workbook_is_found(env: Env) -> None:
    assert rec.load_client_recon(PERIOD, "C999") is None and rec.recon_report_path(PERIOD, "C999") is None
    write_purchases(env, book("INV-1"), book("INV-3", V3))
    write_2b(env.g2b_dir, [supplier(V1, inv_2b("INV-1"))])
    rec.run_step6_reconciliation(PERIOD)

    rows = rec.load_client_recon(PERIOD, "c999")

    assert rows is not None
    by_invoice = {row["invoice_no"]: row for row in rows}
    assert by_invoice["INV-1"]["recon_status"] == "EXACT_MATCH" and by_invoice["INV-1"]["claimable_itc_3b"] == 180.0
    assert by_invoice["INV-3"]["recon_status"] == "IN_BOOKS_NOT_IN_2B" and by_invoice["INV-3"]["tax_books"] == 180.0
    assert rec.recon_report_path(PERIOD, "C999") == env.recon_xlsx


def test_an_unknown_client_is_reported_as_such(env: Env) -> None:
    for call in (rec.list_gstr2b_files, rec.load_client_recon, rec.recon_report_path):
        with pytest.raises(ValueError, match="no client 'C000'"):
            call(PERIOD, "C000")


# ---------- putting a GSTR-2B in ----------
def portal_json(*suppliers: dict[str, Any], gstin: str = GSTIN, period: str = FP, **extra: object) -> bytes:
    """A GSTR-2B as the portal gives it: the GSTIN and period are in the file."""
    return json.dumps({"data": {"gstin": gstin, "rtnprd": period, "docdata": {"b2b": list(suppliers), "cdnr": []}, **extra}}).encode()


def test_a_portal_file_is_stored_under_a_fixed_name_and_the_reconciliation_reads_it(env: Env) -> None:
    write_purchases(env, book("INV-1"))

    saved = rec.save_gstr2b_file(PERIOD, "c999", "Downloads/GSTR2B 112026 (3).JSON", portal_json(supplier(V1, inv_2b("INV-1"))))

    assert saved == env.g2b_dir / f"GSTR2B_{GSTIN}_{FP}.json"
    assert rec.list_gstr2b_files(PERIOD, "C999") == [saved]
    assert [path.name for path in env.g2b_dir.iterdir()] == [saved.name]  # nothing is left behind
    assert rec.run_step6_reconciliation(PERIOD).clients[0].status == "RECONCILED_100%"


def test_a_second_upload_is_refused_unless_it_replaces_what_is_there(env: Env) -> None:
    first = rec.save_gstr2b_file(PERIOD, "C999", "a.json", portal_json(supplier(V1, inv_2b("INV-1"))))
    (env.g2b_dir / "by-hand.xlsx").write_bytes(b"x")  # a file somebody put there

    with pytest.raises(rec.Gstr2bFileExists) as refused:
        rec.save_gstr2b_file(PERIOD, "C999", "b.json", portal_json(supplier(V1, inv_2b("INV-9"))))
    assert sorted(refused.value.names) == sorted([first.name, "by-hand.xlsx"])
    assert [row["invoice_no"] for row in rec.parse_gstr2b_json(first).to_dict("records")] == ["INV-1"]

    second = rec.save_gstr2b_file(PERIOD, "C999", "b.json", portal_json(supplier(V1, inv_2b("INV-9"))), replace=True)

    assert rec.list_gstr2b_files(PERIOD, "C999") == [second]  # the earlier files are gone, so no invoice counts twice


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("a.json", portal_json(gstin="29AABCB2222B1Z2"), "is for 29AABCB2222B1Z2, not 33AABCT1234D1Z1"),
        ("a.json", portal_json(period="102026"), "period 10-2026, not 11-2026"),
        ("a.json", b"not json at all", "not valid JSON"),
        ("a.json", b"\xff\xfe\x00bad bytes", "not valid JSON"),
        ("a.json", json.dumps({"data": {"gstin": GSTIN}}).encode(), "does not look like a GSTR-2B"),
        ("a.json", json.dumps([1, 2]).encode(), "does not look like a GSTR-2B"),
        ("a.json", json.dumps({"data": {"docdata": {"b2b": [{"ctin": V1, "inv": [{"items": "x"}]}]}}}).encode(), "not in the layout"),
        ("a.pdf", b"%PDF", "A GSTR-2B file is"),
        ("noextension", b"{}", "A GSTR-2B file is"),
        ("a.xlsx", b"this is not a workbook", "could not be read as an Excel"),
    ],
)
def test_a_file_that_is_not_this_clients_gstr2b_for_this_period_is_refused_and_leaves_nothing(env: Env, name: str, content: bytes, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        rec.save_gstr2b_file(PERIOD, "C999", name, content)

    assert rec.list_gstr2b_files(PERIOD, "C999") == []
    assert not env.g2b_dir.exists() or list(env.g2b_dir.iterdir()) == []


def test_a_refused_replacement_keeps_the_files_already_there(env: Env) -> None:
    first = rec.save_gstr2b_file(PERIOD, "C999", "a.json", portal_json(supplier(V1, inv_2b("INV-1"))))

    with pytest.raises(ValueError, match="not valid JSON"):
        rec.save_gstr2b_file(PERIOD, "C999", "b.json", b"nope", replace=True)

    assert rec.list_gstr2b_files(PERIOD, "C999") == [first]


def test_an_excel_without_the_suppliers_columns_is_refused_and_one_with_them_is_taken(env: Env, tmp_path: Path) -> None:
    wrong, right, partial = tmp_path / "wrong.xlsx", tmp_path / "right.xlsx", tmp_path / "partial.xlsx"
    pd.DataFrame({"a": [1]}).to_excel(wrong, index=False)
    pd.DataFrame({"GSTIN of supplier": [V1], "Invoice number": ["INV-1"]}).to_excel(partial, index=False)
    pd.DataFrame({
        "GSTIN of supplier": [V1], "Trade/Legal name": ["Vendor"], "Invoice number": ["INV-1"], "Invoice date": ["05-11-2026"],
        "Taxable value (₹)": [1000.0], "Integrated tax (₹)": [180.0], "Central tax (₹)": [0.0], "State/UT tax (₹)": [0.0], "Cess (₹)": [0.0],
        "Invoice value (₹)": [1180.0], "ITC Availability": ["Yes"],
    }).to_excel(right, index=False)

    with pytest.raises(ValueError, match="does not look like a GSTR-2B"):
        rec.save_gstr2b_file(PERIOD, "C999", "wrong.xlsx", wrong.read_bytes())
    with pytest.raises(ValueError, match="lacks a column"):
        rec.save_gstr2b_file(PERIOD, "C999", "partial.xlsx", partial.read_bytes())
    saved = rec.save_gstr2b_file(PERIOD, "C999", "right.xlsx", right.read_bytes())

    assert saved.name == f"GSTR2B_{GSTIN}_{FP}.xlsx"
    assert rec.load_gstr2b_folder(env.g2b_dir)["invoice_no"].tolist() == ["INV-1"]


def test_a_file_can_be_removed_by_name_and_only_a_file_that_is_there(env: Env) -> None:
    saved = rec.save_gstr2b_file(PERIOD, "C999", "a.json", portal_json())

    with pytest.raises(ValueError, match=r"no GSTR-2B file '\.\./x'"):
        rec.delete_gstr2b_file(PERIOD, "C999", "../x")
    rec.delete_gstr2b_file(PERIOD, "C999", saved.name)

    assert rec.list_gstr2b_files(PERIOD, "C999") == []
