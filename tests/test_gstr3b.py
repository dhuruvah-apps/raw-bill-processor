import csv
import json
import smtplib
from pathlib import Path
from typing import Any, NoReturn, cast

import pandas as pd
import pytest

from gst_auto.pipeline import gstr3b_and_challan_alerts as g3b
from tests.sample_clients import DEMO_CLIENT, Workspace

PERIOD = "11-2026"
FP = "112026"
SECOND_CLIENT = {**DEMO_CLIENT, "client_code": "C998", "legal_name": "Second Traders", "gstin": "27AABCS9999K1Z5", "client_email": ""}

Quad = tuple[float, float, float, float]


def setoff(liab: Quad = (0, 0, 0, 0), itc: Quad = (0, 0, 0, 0), cash: Quad = (0, 0, 0, 0), rcm: float = 0.0) -> g3b.ItcSetoff:
    keys = ("igst", "cgst", "sgst", "cess")
    kwargs = {f"liab_{k}": v for k, v in zip(keys, liab, strict=True)}
    kwargs.update({f"avail_{k}": v for k, v in zip(keys, itc, strict=True)})
    kwargs.update({f"cash_{k}": v for k, v in zip(keys, cash, strict=True)})
    return g3b.compute_gst_itc_setoff(**kwargs, rcm_cash=rcm)


# ---------- compute_gst_itc_setoff ----------
def test_igst_credit_is_used_on_igst_then_cgst_then_sgst() -> None:
    r = setoff(liab=(100, 100, 100, 0), itc=(250, 0, 0, 0))

    assert r["itc_utilized_igst"] == 250.0 and r["closing_itc_igst"] == 0.0
    assert (r["challan_igst"], r["challan_cgst"], r["challan_sgst"]) == (0.0, 0.0, 50.0)
    assert r["net_cash_challan_payable"] == 50.0


def test_igst_credit_is_exhausted_before_cgst_credit_is_applied() -> None:
    r = setoff(liab=(80, 40, 40, 0), itc=(100, 50, 0, 0))

    assert (r["itc_utilized_igst"], r["itc_utilized_cgst"]) == (100.0, 20.0)
    assert r["closing_itc_cgst"] == 30.0
    assert (r["challan_igst"], r["challan_cgst"], r["challan_sgst"]) == (0.0, 0.0, 40.0)


def test_cgst_credit_covers_cgst_then_igst_but_never_sgst() -> None:
    r = setoff(liab=(50, 30, 30, 0), itc=(0, 100, 0, 0))

    assert r["itc_utilized_cgst"] == 80.0 and r["closing_itc_cgst"] == 20.0
    assert (r["challan_igst"], r["challan_cgst"], r["challan_sgst"]) == (0.0, 0.0, 30.0)


def test_sgst_credit_covers_sgst_then_igst_but_never_cgst() -> None:
    r = setoff(liab=(50, 30, 30, 0), itc=(0, 0, 100, 0))

    assert r["itc_utilized_sgst"] == 80.0 and r["closing_itc_sgst"] == 20.0
    assert (r["challan_igst"], r["challan_cgst"], r["challan_sgst"]) == (0.0, 30.0, 0.0)


def test_cgst_and_sgst_credit_cannot_cross_utilise_each_other() -> None:
    r = setoff(liab=(0, 0, 40, 0), itc=(0, 40, 0, 0))

    assert r["itc_utilized_cgst"] == 0.0 and r["closing_itc_cgst"] == 40.0
    assert r["challan_sgst"] == 40.0


def test_cess_credit_only_offsets_cess() -> None:
    r = setoff(liab=(100, 0, 0, 30), itc=(0, 0, 0, 50))
    assert (r["itc_utilized_cess"], r["closing_itc_cess"], r["challan_cess"], r["challan_igst"]) == (30.0, 20.0, 0.0, 100.0)

    r = setoff(liab=(0, 0, 0, 30), itc=(500, 500, 500, 0))
    assert r["challan_cess"] == 30.0 and r["itc_utilized_igst"] == 0.0


def test_cash_ledger_reduces_challan_never_below_zero() -> None:
    r = setoff(liab=(100, 50, 0, 10), cash=(40, 80, 0, 0))

    assert (r["challan_igst"], r["challan_cgst"], r["challan_cess"]) == (60.0, 0.0, 10.0)
    assert r["net_cash_challan_payable"] == 70.0


def test_rcm_cash_is_payable_even_when_itc_covers_all_liability() -> None:
    r = setoff(liab=(0, 100, 100, 0), itc=(0, 100, 100, 0), rcm=25.5)

    assert r["rcm_cash_payable"] == 25.5 and r["net_cash_challan_payable"] == 25.5
    assert r["closing_itc_cgst"] == 0.0


def test_negative_rcm_is_ignored_and_fully_covered_liability_needs_no_cash() -> None:
    r = setoff(liab=(10, 10, 10, 0), itc=(30, 0, 0, 0), rcm=-5)

    assert r["rcm_cash_payable"] == 0.0 and r["net_cash_challan_payable"] == 0.0


# ---------- sync_and_load_opening_ledgers ----------
@pytest.fixture
def env(workspace: Workspace) -> Workspace:
    workspace.bind(g3b)
    workspace.write_master(DEMO_CLIENT, SECOND_CLIENT)
    return workspace


def ledger_path(ws: Workspace) -> Path:
    return ws.data / f"opening_ledgers_{PERIOD}.csv"


def read_ledger(ws: Workspace) -> dict[str, dict[str, str]]:
    with open(ledger_path(ws), newline="", encoding="utf-8") as f:
        return {r["gstin"]: r for r in csv.DictReader(f)}


def write_ledger(ws: Workspace, **by_gstin: dict[str, str]) -> None:
    columns = ["client_code", "gstin", "open_itc_igst", "open_itc_cgst", "open_itc_sgst", "open_itc_cess",
               "open_cash_igst", "open_cash_cgst", "open_cash_sgst", "open_cash_cess", "rcm_tax_payable", "itc_reversal_rule42_43"]
    with open(ledger_path(ws), "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for gstin, values in by_gstin.items():
            writer.writerow({c: "0" for c in columns} | {"gstin": gstin, "client_code": "X"} | values)


def test_new_clients_get_zero_opening_ledger_rows(env: Workspace) -> None:
    result = g3b.sync_and_load_opening_ledgers([DEMO_CLIENT, SECOND_CLIENT], PERIOD)

    rows = read_ledger(env)
    assert set(rows) == {DEMO_CLIENT["gstin"], SECOND_CLIENT["gstin"]} == set(result)
    row = rows[DEMO_CLIENT["gstin"]]
    assert row["client_code"] == "C999"
    assert all(v == "0" for k, v in row.items() if k not in ("client_code", "gstin"))
    assert list(rows) == sorted(rows)


def test_existing_ledger_values_are_preserved_when_new_client_is_added(env: Workspace) -> None:
    write_ledger(env, **{DEMO_CLIENT["gstin"]: {"open_itc_igst": "1250.50", "rcm_tax_payable": "75"}})

    result = g3b.sync_and_load_opening_ledgers([DEMO_CLIENT, SECOND_CLIENT], PERIOD)

    rows = read_ledger(env)
    assert rows[DEMO_CLIENT["gstin"]]["open_itc_igst"] == "1250.50"
    assert rows[DEMO_CLIENT["gstin"]]["rcm_tax_payable"] == "75"
    assert rows[SECOND_CLIENT["gstin"]]["open_itc_igst"] == "0"
    assert result[DEMO_CLIENT["gstin"]]["open_itc_igst"] == "1250.50"


def test_ledger_file_is_untouched_when_every_client_already_present(env: Workspace) -> None:
    write_ledger(env, **{DEMO_CLIENT["gstin"]: {"open_itc_igst": "5"}})
    before = ledger_path(env).read_bytes()

    g3b.sync_and_load_opening_ledgers([{**DEMO_CLIENT, "gstin": DEMO_CLIENT["gstin"].lower()}], PERIOD)

    assert ledger_path(env).read_bytes() == before


def test_clients_without_gstin_are_skipped(env: Workspace) -> None:
    g3b.sync_and_load_opening_ledgers([{"client_code": "C1", "gstin": ""}, DEMO_CLIENT], PERIOD)

    assert set(read_ledger(env)) == {DEMO_CLIENT["gstin"]}


# ---------- build_gstr3b_and_challans end-to-end ----------
def client_dir(env: Workspace, client: dict[str, str]) -> Path:
    return env.period_dir(client)


def write_manifest(env: Workspace, client: dict[str, str], **totals: float) -> None:
    snap_dir = client_dir(env, client) / "04_GSTR1_Snapshot"
    snap_dir.mkdir(exist_ok=True)
    full = {"nil_return": False, "net_taxable": 0.0, "net_igst": 0.0, "net_cgst": 0.0, "net_sgst": 0.0, "net_cess": 0.0} | totals
    manifest = {"client_gstin": client["gstin"], "period": PERIOD, "snapshots": [{"version": 1, "totals": full}]}
    (snap_dir / "snapshot_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def write_recon(
    env: Workspace, client: dict[str, str], igst: float = 0.0, cgst: float = 0.0, sgst: float = 0.0, cess: float = 0.0
) -> None:
    recon_dir = client_dir(env, client) / "06_2B_Reconciliation"
    recon_dir.mkdir(exist_ok=True)
    pd.DataFrame([{"igst_claimable": igst, "cgst_claimable": cgst, "sgst_claimable": sgst, "cess_claimable": cess}]).to_csv(
        recon_dir / f"2B_Recon_{client['gstin']}_{FP}.csv", index=False
    )


def issue_path(env: Workspace, client: dict[str, str]) -> Path:
    return client_dir(env, client) / "03_Exceptions" / "gstr3b_issue.json"


def summary_csv(env: Workspace) -> Path:
    return env.reports / PERIOD / "09_GSTR3B" / f"gstr3b_challan_summary_{PERIOD}.csv"


def by_code(df: pd.DataFrame) -> pd.DataFrame:
    return df.set_index("client_code")


def client_row(df: pd.DataFrame, code: str) -> dict[str, Any]:
    """One client's row of the summary as a plain dict (comparing Series cells is not typed as a plain bool)."""
    return cast("dict[str, Any]", by_code(df).loc[code].to_dict())


def test_missing_snapshot_records_issue_until_manifest_exists(env: Workspace) -> None:
    result = by_code(g3b.build_gstr3b_and_challans(PERIOD))

    assert result.loc["C999", "status"] == "MISSING_GSTR1_SNAPSHOT"
    assert result.loc["C999", "net_cash_challan_payable"] == 0.0
    issue = json.loads(issue_path(env, DEMO_CLIENT).read_text(encoding="utf-8"))
    assert issue["status"] == "MISSING_GSTR1_SNAPSHOT" and "snapshot_manifest.json" in issue["details"]["missing_file"]
    assert not list((client_dir(env, DEMO_CLIENT) / "07_GSTR3B_Draft").glob("*.json"))

    write_manifest(env, DEMO_CLIENT, net_taxable=1000.0, net_cgst=90.0, net_sgst=90.0)
    result = by_code(g3b.build_gstr3b_and_challans(PERIOD))

    assert result.loc["C999", "status"] == "CHALLAN_DUE"
    assert not issue_path(env, DEMO_CLIENT).exists()
    assert issue_path(env, SECOND_CLIENT).exists()


def test_challan_due_vs_zero_cash_itc_covered_with_draft_and_summary(env: Workspace) -> None:
    write_manifest(env, DEMO_CLIENT, net_taxable=3000.0, net_igst=360.0, net_cgst=90.0, net_sgst=90.0)
    write_recon(env, DEMO_CLIENT, igst=100.0, cgst=20.0, sgst=10.0)
    write_manifest(env, SECOND_CLIENT, net_taxable=1000.0, net_cgst=90.0, net_sgst=90.0)
    write_recon(env, SECOND_CLIENT, cgst=90.0, sgst=90.0)

    result = g3b.build_gstr3b_and_challans(PERIOD)

    due = client_row(result, "C999")
    assert due["status"] == "CHALLAN_DUE"
    assert (due["outward_taxable"], due["outward_tax_total"], due["eligible_itc_total"]) == (3000.0, 540.0, 130.0)
    assert (due["challan_igst"], due["challan_cgst"], due["challan_sgst"], due["challan_cess"]) == (260.0, 70.0, 80.0, 0.0)
    assert due["net_cash_challan_payable"] == 410.0 and due["closing_itc_total"] == 0.0
    covered = client_row(result, "C998")
    assert covered["status"] == "ZERO_CASH_ITC_COVERED" and covered["net_cash_challan_payable"] == 0.0

    draft = json.loads((client_dir(env, DEMO_CLIENT) / "07_GSTR3B_Draft" / f"GSTR3B_Draft_{DEMO_CLIENT['gstin']}_{FP}.json").read_text(encoding="utf-8"))
    assert draft["fp"] == FP and draft["table_3_1_outward"]["igst"] == 360.0
    assert draft["table_4_eligible_itc"]["current_2b_igst"] == 100.0
    assert draft["table_6_1_payment_setoff"]["net_cash_challan_payable"] == 410.0
    assert (client_dir(env, SECOND_CLIENT) / "07_GSTR3B_Draft" / f"GSTR3B_Draft_{SECOND_CLIENT['gstin']}_{FP}.json").exists()

    saved = pd.read_csv(summary_csv(env), dtype=str).set_index("client_code")
    assert saved.loc["C999", "status"] == "CHALLAN_DUE" and float(str(saved.loc["C999", "net_cash_challan_payable"])) == 410.0
    assert saved.loc["C998", "status"] == "ZERO_CASH_ITC_COVERED"


def test_without_2b_recon_full_liability_is_payable_in_cash(env: Workspace) -> None:
    write_manifest(env, DEMO_CLIENT, net_taxable=1000.0, net_igst=180.0)
    write_manifest(env, SECOND_CLIENT)

    result = by_code(g3b.build_gstr3b_and_challans(PERIOD))

    assert result.loc["C999", "eligible_itc_total"] == 0.0 and result.loc["C999", "net_cash_challan_payable"] == 180.0
    assert result.loc["C998", "status"] == "ZERO_CASH_ITC_COVERED"


def test_opening_ledger_balances_rcm_and_reversal_feed_the_setoff(env: Workspace) -> None:
    write_ledger(env, **{DEMO_CLIENT["gstin"]: {
        "open_itc_cgst": "30", "open_cash_igst": "20", "rcm_tax_payable": "15", "itc_reversal_rule42_43": "50",
    }})
    write_manifest(env, DEMO_CLIENT, net_taxable=1000.0, net_igst=100.0, net_cgst=60.0)
    write_manifest(env, SECOND_CLIENT)
    write_recon(env, DEMO_CLIENT, igst=100.0)

    row = client_row(g3b.build_gstr3b_and_challans(PERIOD), "C999")

    # Rule 42/43 reversal of 50 halves the 100 IGST ITC; opening CGST ITC 30 offsets CGST; cash IGST 20 offsets IGST
    assert row["eligible_itc_total"] == 50.0
    assert (row["challan_igst"], row["challan_cgst"], row["rcm_cash_payable"]) == (30.0, 30.0, 15.0)
    assert row["net_cash_challan_payable"] == 75.0 and row["status"] == "CHALLAN_DUE"
    draft = json.loads((client_dir(env, DEMO_CLIENT) / "07_GSTR3B_Draft" / f"GSTR3B_Draft_{DEMO_CLIENT['gstin']}_{FP}.json").read_text(encoding="utf-8"))
    assert draft["table_4_eligible_itc"]["rule_42_43_reversal"] == 50.0
    assert draft["table_4_eligible_itc"]["opening_itc_cgst"] == 30.0


def test_rcm_alone_makes_challan_due_even_when_itc_covers_tax(env: Workspace) -> None:
    write_ledger(env, **{DEMO_CLIENT["gstin"]: {"rcm_tax_payable": "40"}})
    write_manifest(env, DEMO_CLIENT, net_igst=50.0)
    write_manifest(env, SECOND_CLIENT)
    write_recon(env, DEMO_CLIENT, igst=50.0)

    row = client_row(g3b.build_gstr3b_and_challans(PERIOD), "C999")

    assert row["status"] == "CHALLAN_DUE" and row["net_cash_challan_payable"] == 40.0


def test_missing_master_csv_raises(workspace: Workspace) -> None:
    workspace.bind(g3b)

    with pytest.raises(FileNotFoundError):
        g3b.build_gstr3b_and_challans(PERIOD)


# ---------- send_challan_approval_emails (dry run only) ----------
@pytest.fixture
def no_smtp(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("SMTP must not be used in dry run")

    monkeypatch.setattr(smtplib, "SMTP_SSL", forbidden)


def alert_summary(env: Workspace) -> pd.DataFrame:
    write_manifest(env, DEMO_CLIENT, net_taxable=1000.0, net_igst=180.0)
    write_manifest(env, SECOND_CLIENT, net_cgst=0.0)
    return g3b.build_gstr3b_and_challans(PERIOD)


def test_dry_run_previews_only_clients_with_cash_due(env: Workspace, no_smtp: None, caplog: pytest.LogCaptureFixture) -> None:
    summary = alert_summary(env)
    caplog.clear()

    g3b.send_challan_approval_emails(summary, PERIOD, dry_run=True)

    out = caplog.text
    assert "[DRY RUN] To: demo@example.com | C999" in out and "Net Cash: Rs. 180.00" in out
    assert "C998" not in out and "[SENT]" not in out
    assert "Sent: 0 | Skipped: 0" in out
    log = env.reports / PERIOD / "notifications" / f"sent_challan_alerts_log_{PERIOD}.csv"
    assert "SENT" not in log.read_text(encoding="utf-8")


def test_dry_run_with_zero_cash_skips_clients_without_valid_email(
    env: Workspace, no_smtp: None, caplog: pytest.LogCaptureFixture
) -> None:
    summary = alert_summary(env)
    caplog.clear()

    g3b.send_challan_approval_emails(summary, PERIOD, dry_run=True, include_zero_cash=True)

    out = caplog.text
    assert "[DRY RUN] To: demo@example.com | C999" in out
    assert "[SKIP] C998 (Second Traders): Missing/invalid client email" in out
    assert "Skipped: 1" in out
