"""Command line entry point: `gst <command> [args...]` (or `python -m gst_auto <command> ...`)."""
import importlib
import sys

from gst_auto import __version__
from gst_auto.core.bootstrap import ensure_workspace_files
from gst_auto.core.network import force_ipv4
from gst_auto.core.secrets import load_phase_secrets

# command -> (module with a main() function, one-line description)
COMMANDS: dict[str, tuple[str, str]] = {
    "intake": ("gst_auto.pipeline.intake", "Watch GST_Clients uploads and extract invoices (Gemini OCR)"),
    "bill-review": ("gst_auto.pipeline.bill_review", "Queue and review processed bills for operator approval"),
    "tally-export": ("gst_auto.pipeline.tally_export", "Export canonical bills as Tally Prime voucher XML"),
    "intake-status": ("gst_auto.pipeline.intake_status", "Show which clients have uploaded files for a period"),
    "gui": ("gst_auto.gui", "Open the raw bill processing desktop GUI"),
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

    ensure_workspace_files()
    if command == "intake":
        force_ipv4()
        load_phase_secrets()
    module = importlib.import_module(COMMANDS[command][0])
    sys.argv = [command, *rest]  # modules read sys.argv; argv[0] also names the log folder
    result = module.main()
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    sys.exit(main())
