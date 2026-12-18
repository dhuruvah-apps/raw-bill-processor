"""Command line entry point: `gst <command> [args...]` (or `python -m gst_auto <command> ...`)."""
import importlib
import sys

from gst_auto import __version__

# command -> (module with a main() function, one-line description)
COMMANDS: dict[str, tuple[str, str]] = {
    "setup-clients": ("gst_auto.pipeline.setup_clients", "Provision client folder trees from data/client_master.csv"),
    "intake": ("gst_auto.pipeline.intake", "Watch GST_Clients uploads and extract invoices (Gemini OCR)"),
    "intake-status": ("gst_auto.pipeline.intake_status", "Show which clients have uploaded files for a period"),
    "hygiene": ("gst_auto.pipeline.hygiene", "Run GSTIN/state/HSN/tax-slab hygiene checks"),
    "gstr1": ("gst_auto.pipeline.gstr1_builder", "Build and freeze GSTR-1 snapshots"),
    "gstr2b": ("gst_auto.pipeline.gstr2b_reconciler", "Reconcile purchases against GSTR-2B"),
    "gstr3b": ("gst_auto.pipeline.gstr3b_and_challan_alerts", "Compute GSTR-3B liability, challans and approval emails"),
    "filing": ("gst_auto.pipeline.filing_tracker_and_audit", "Filing register, notice SLAs and GSTR-9 audit"),
    "overview": ("gst_auto.pipeline.practice_overview", "Build the practice-wide health dashboard workbook"),
    "fetch-gmail": ("gst_auto.notify.fetch_gmail_attachments", "Download client attachments and 3B approvals from Gmail"),
    "send-reminders": ("gst_auto.notify.send_reminders", "Email upload reminders to pending clients"),
    "send-vendor-reminders": ("gst_auto.notify.send_vendor_reminders", "Email vendors with missing/mismatched 2B invoices"),
    "sample-data": ("gst_auto.devtools.generate_sample_test", "Generate (or --cleanup-test) demo client C999 data"),
    "spec-pdf": ("gst_auto.devtools.tech_spec", "Build the techno-functional specification PDF"),
}


def print_help() -> None:
    width = max(len(name) for name in COMMANDS)
    print(f"gst-auto {__version__}\n\nUsage: gst <command> [period] [options]\n\nCommands:")
    for name, (_, description) in COMMANDS.items():
        print(f"  {name:<{width}}  {description}")
    print("\nPeriods look like 11-2026. Workspace = $GST_AUTO_HOME, or the current directory.")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help", "help"}:
        print_help()
        return 0
    if args[0] in {"-V", "--version"}:
        print(__version__)
        return 0

    command, rest = args[0], args[1:]
    if command not in COMMANDS:
        print(f"Unknown command '{command}'.\n", file=sys.stderr)
        print_help()
        return 2

    module = importlib.import_module(COMMANDS[command][0])
    sys.argv = [command, *rest]  # modules read sys.argv; argv[0] also names the log folder
    result = module.main()
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    sys.exit(main())
