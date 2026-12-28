"""Measure how well the bill extraction reads your bills: `poetry run score-extraction <folder>`.

Put sample bills in a folder together with an ``expected.csv`` holding the correct values, one row per bill.
The tool reads every file with the real extraction (Gemini, so it needs the API key and makes one call per
page), compares each field with the answer and prints how many bills would need no correction at all. Run it
again after a change to the prompt or the model to see whether the reading got better or worse.

``poetry run score-extraction <folder> --template`` lists the files in a new ``expected.csv`` for you to fill in.

The answers file has the columns ``file`` (relative to the folder) and ``invoice_no``, then any of the other
scored columns below. Leave a cell blank to skip that field. Dates may be written as YYYY-MM-DD or DD-MM-YYYY.
Several rows may use the same file when it holds several bills. Real bills hold your clients' details, so keep
the folder outside the repository.

The extraction is scored as read from the bill: GSTINs are not repaired and nothing is checked, so the figures
show what the model got right on its own.
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from gst_auto.core.secrets import load_secrets_if_available
from gst_auto.models import BillScore, ExpectedBill, FieldResult, ScoreReport, as_number, as_text
from gst_auto.pipeline import intake

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

DATE_FIELD = "invoice_date"
AMOUNT_FIELDS = ("taxable_value", "cgst", "sgst", "igst", "grand_total")
SCORED_FIELDS = ("invoice_no", DATE_FIELD, "seller_gstin", "buyer_gstin", *AMOUNT_FIELDS)
ANSWER_COLUMNS = ("file", *SCORED_FIELDS)
AMOUNT_TOLERANCE = 0.5  # rupees: a rounded paisa is not a misreading
ANSWERS_NAME = "expected.csv"
REPORT_NAME = "score_report.csv"
MAX_SHOWN = 15
API_KEY = "GEMINI_API_KEY"


def _key(invoice_no: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", invoice_no.upper())


def normalise_date(value: str) -> str:
    """YYYY-MM-DD for a date written either way round, or empty when it is not a date."""
    if not value.strip():
        return ""
    return intake.parse_mixed_dates(pd.Series([value])).fillna("").iloc[0]


def _read_text(path: Path) -> str:
    # Excel on Windows saves "CSV" as cp1252, not UTF-8.
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return path.read_text(encoding="cp1252")


def load_expected(path: Path) -> list[ExpectedBill]:
    """The answers file. Raises ValueError, naming the row, for anything that cannot be scored."""
    reader = csv.DictReader(_read_text(path).splitlines())
    header = [name.strip().lower() for name in reader.fieldnames or []]
    unknown = [name for name in header if name not in ANSWER_COLUMNS]
    if "file" not in header or unknown:
        raise ValueError(
            f"{path.name} must have a 'file' column and only these columns: {', '.join(ANSWER_COLUMNS)}"
            + (f" (unknown: {', '.join(unknown)})" if unknown else "")
        )
    bills: list[ExpectedBill] = []
    for number, raw in enumerate(reader, start=2):
        row = {str(key).strip().lower(): as_text(value) for key, value in raw.items() if key}
        if not row.get("file"):
            continue
        values = {name: row[name] for name in SCORED_FIELDS if row.get(name)}
        for name in AMOUNT_FIELDS:
            if name in values:
                try:
                    float(values[name].replace(",", ""))
                except ValueError:
                    raise ValueError(f"{path.name} row {number}: {name} '{values[name]}' is not a number") from None
        if DATE_FIELD in values:
            values[DATE_FIELD] = normalise_date(values[DATE_FIELD])
            if not values[DATE_FIELD]:
                raise ValueError(f"{path.name} row {number}: {DATE_FIELD} is not a date")
        bills.append(ExpectedBill(row["file"], row.get("invoice_no", ""), values))
    return bills


def extracted_bills(frame: pd.DataFrame) -> list[dict[str, str]]:
    """The scored fields of every bill in an extraction, in the form the intake would store them."""
    frame = frame.copy()
    frame.columns = pd.Index([intake.HEADER_MAP.get(str(c).strip().lower(), str(c).strip().lower()) for c in frame.columns])
    bills: list[dict[str, str]] = []
    for position in range(len(frame)):
        row = frame.iloc[position]
        bill = {name: as_text(row.get(name)) for name in ("invoice_no", "seller_gstin", "buyer_gstin", DATE_FIELD)}
        bill[DATE_FIELD] = normalise_date(bill[DATE_FIELD])
        bill["seller_gstin"] = bill["seller_gstin"].upper()
        bill["buyer_gstin"] = bill["buyer_gstin"].upper()
        for name in AMOUNT_FIELDS:
            bill[name] = f"{as_number(row.get(name)):.2f}"
        bills.append(bill)
    return bills


def pair_bills(expected: Sequence[ExpectedBill], read: Sequence[dict[str, str]]) -> list[tuple[ExpectedBill, dict[str, str] | None]]:
    """Match each expected bill with a bill read from the same file.

    By invoice number first; what is left is paired in order, so a misread invoice number counts as a wrong
    field rather than as a missing bill. The bills read but never matched are the ones after the pairs.
    """
    free = list(range(len(read)))
    chosen: dict[int, int] = {}
    for position, bill in enumerate(expected):
        key = _key(bill.invoice_no)
        match = next((i for i in free if key and _key(read[i].get("invoice_no", "")) == key), None)
        if match is not None:
            free.remove(match)
            chosen[position] = match
    for position in range(len(expected)):
        if position not in chosen and free:
            chosen[position] = free.pop(0)
    return [(bill, read[chosen[position]] if position in chosen else None) for position, bill in enumerate(expected)]


def _matches(name: str, expected: str, got: str) -> bool:
    if name == "invoice_no":
        return _key(expected) == _key(got)
    if name in AMOUNT_FIELDS:
        return abs(float(expected.replace(",", "")) - float(got)) <= AMOUNT_TOLERANCE
    return expected.strip().upper() == got.strip().upper()


def score_bill(expected: ExpectedBill, read: dict[str, str] | None, error: str = "") -> BillScore:
    if read is None:
        return BillScore(expected.file, expected.invoice_no, found=False, error=error)
    results = [
        FieldResult(name, value, read.get(name, ""), _matches(name, value, read.get(name, "") or "0"))
        for name, value in expected.values.items()
    ]
    return BillScore(expected.file, expected.invoice_no, found=True, fields=results)


def score_folder(
    folder: Path, expected: Sequence[ExpectedBill], extract: Callable[[Path], pd.DataFrame],
    progress: Callable[[str], None] | None = None,
) -> ScoreReport:
    """Read every file listed in the answers and score it. A file that cannot be read scores as not found."""
    by_file: dict[str, list[ExpectedBill]] = {}
    for bill in expected:
        by_file.setdefault(bill.file, []).append(bill)
    missing = [name for name in by_file if not (folder / name).is_file()]
    if missing:
        raise ValueError(f"These files in the answers are not in {folder}: {', '.join(missing)}")

    scores: list[BillScore] = []
    unexpected: list[tuple[str, str]] = []
    for number, (name, wanted) in enumerate(by_file.items(), start=1):
        if progress:
            progress(f"[{number}/{len(by_file)}] {name}")
        try:
            read = extracted_bills(extract(folder / name))
            error = ""
        except Exception as exc:  # one unreadable file must not stop the run
            read, error = [], str(exc) or type(exc).__name__
        pairs = pair_bills(wanted, read)
        scores.extend(score_bill(bill, bill_read, error) for bill, bill_read in pairs)
        used = {id(bill_read) for _, bill_read in pairs if bill_read is not None}
        unexpected.extend((name, bill.get("invoice_no", "")) for bill in read if id(bill) not in used)
    return ScoreReport(len(by_file), scores, unexpected)


def _percent(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "-"


def format_summary(report: ScoreReport) -> str:
    bills = report.bills
    found = [bill for bill in bills if bill.found]
    perfect = [bill for bill in bills if bill.all_correct]
    lines = [
        f"Scored {len(bills)} bill(s) in {report.files} file(s).",
        f"Bills found:                {len(found)}/{len(bills)}  ({_percent(len(found), len(bills))})",
        f"Bills with no correction:   {len(perfect)}/{len(bills)}  ({_percent(len(perfect), len(bills))})",
        "",
        f"{'Field':<16}{'Correct':>8}{'Scored':>8}{'Accuracy':>10}",
    ]
    for name in SCORED_FIELDS:
        results = [result for bill in found for result in bill.fields if result.name == name]
        correct = sum(result.correct for result in results)
        if results:
            lines.append(f"{name:<16}{correct:>8}{len(results):>8}{_percent(correct, len(results)):>10}")
    problems = [(bill, result) for bill in found for result in bill.fields if not result.correct]
    if problems:
        lines += ["", f"Wrong fields ({len(problems)}), first {min(len(problems), MAX_SHOWN)}:"]
        lines += [
            f"  {bill.file} #{bill.invoice_no or '?'}  {result.name}: expected '{result.expected}', read '{result.got}'"
            for bill, result in problems[:MAX_SHOWN]
        ]
    lost = [bill for bill in bills if not bill.found]
    if lost:
        lines += ["", f"Not found ({len(lost)}):"]
        lines += [f"  {bill.file} #{bill.invoice_no or '?'}  {bill.error or 'no bill was read'}" for bill in lost[:MAX_SHOWN]]
    if report.unexpected:
        lines += ["", f"Read but not in the answers ({len(report.unexpected)}):"]
        lines += [f"  {name} #{number or '?'}" for name, number in report.unexpected[:MAX_SHOWN]]
    return "\n".join(lines)


def write_report(report: ScoreReport, path: Path) -> None:
    """Every field that was wrong and every bill that was not found, for going through in Excel."""
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["file", "invoice_no", "field", "expected", "read", "problem"])
        for bill in report.bills:
            if not bill.found:
                writer.writerow([bill.file, bill.invoice_no, "", "", "", bill.error or "not found"])
            writer.writerows(
                [bill.file, bill.invoice_no, result.name, result.expected, result.got, "wrong"]
                for result in bill.fields if not result.correct
            )
        writer.writerows([name, number, "", "", "", "not in the answers"] for name, number in report.unexpected)


def write_template(folder: Path, path: Path) -> int:
    """A new answers file listing the bills in the folder. Returns how many files it lists."""
    if path.exists():
        raise ValueError(f"{path} already exists; it was not overwritten.")
    skip = {path.resolve(), (folder / REPORT_NAME).resolve()}
    files = sorted(
        item.relative_to(folder).as_posix() for item in folder.rglob("*")
        if item.is_file() and item.suffix.lower() in intake.SUPPORTED_EXTS
        and not item.name.startswith(".") and item.resolve() not in skip
    )
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(ANSWER_COLUMNS)
        writer.writerows([name] for name in files)
    return len(files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="score-extraction", description="Score the bill extraction against the correct answers."
    )
    parser.add_argument("folder", type=_folder, help="folder with the sample bills and the answers file")
    parser.add_argument("--expected", type=Path, help=f"answers file (default: {ANSWERS_NAME} in the folder)")
    parser.add_argument("--report", type=Path, help=f"where to write the mismatches (default: {REPORT_NAME} in the folder)")
    parser.add_argument("--template", action="store_true", help="write a new answers file listing the bills, and stop")
    args = parser.parse_args(argv)
    folder: Path = args.folder
    answers: Path = args.expected or folder / ANSWERS_NAME

    try:
        if args.template:
            count = write_template(folder, answers)
            print(f"Wrote {answers} with {count} file(s). Fill in the correct values, then run this again.")
            return 0
        if not answers.is_file():
            print(f"No answers file at {answers}. Run with --template to create one.", file=sys.stderr)
            return 2
        expected = load_expected(answers)
        if not expected:
            print(f"{answers} lists no bills.", file=sys.stderr)
            return 2
        load_secrets_if_available()
        if not os.environ.get(API_KEY, "").strip():
            print(f"{API_KEY} is not set. Add it in Settings (or the .env file) first.", file=sys.stderr)
            return 2
        report = score_folder(folder, expected, intake.extract_from_file, progress=print)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    target: Path = args.report or folder / REPORT_NAME
    write_report(report, target)
    print("\n" + format_summary(report))
    print(f"\nDetails: {target}")
    return 0


def _folder(value: str) -> Path:
    path = Path(value)
    if not path.is_dir():
        raise argparse.ArgumentTypeError(f"{value} is not a folder")
    return path


if __name__ == "__main__":
    sys.exit(main())
