# Logs

Every run writes a log, so a problem can be traced after the window is closed. Open the folder from
**Help > Open Logs Folder**.

## Where

`logs\<program>\<program>_YYYY-MM-DD.log` in the workspace, one file a day, for example `logs\gui\gui_2026-12-29.log`
for the desktop app. Files older than **Keep log files for (days)** (Settings > Timing and defaults, 30 by default) are
deleted when the program starts.

## What a line looks like

```text
2026-12-29 20:47:03 | INFO | gst_auto.pipeline.gstr1_builder | ...
```

Time, level, where it came from, and the message. A traceback follows the line that caused it. The levels are:

| Level | Meaning |
| --- | --- |
| `DEBUG` | Fine detail, for finding a fault. Off by default |
| `INFO` | Normal steps: a task started or finished, a setting changed |
| `WARNING` | Something went wrong but the work continued, for example the AI service was busy and the request was retried |
| `ERROR` | A task or a file failed. The traceback is included |
| `CRITICAL` | An error nothing caught. A window also tells the operator, and the traceback is in the log |

Text the program prints is copied into the log too, as `INFO` (or `ERROR` for error output) from `console`. Set the
amount of detail with **Log detail** in Settings > Timing and defaults; it applies at once.

In a terminal (the `gst ...` commands) the steps a run reports, such as `[SENT]` or `[Tally XML]`, appear as plain
lines, and warnings and errors as `[WARNING] ...` and `[ERROR] ...` on the error stream. Tables and reports that a
command prints for you to read (dashboards, the filing register, the bill review prompts) are output, not log
entries; they are copied into the file as `console` lines. The audit lines below go to the file only.

## What is recorded about operator actions

Lines from `gst_auto.audit` say who did what, in one line each, with identifiers and counts only:

- a bill approved or rejected, or edited (which fields, not the values)
- GSTR-1 frozen, notes answered, an IFF file imported
- a Tally export, and client reminder emails sent (how many)
- a setting changed (the old and new value). For the API key and the Gmail password only the **name** of the setting
  is recorded, never the value

## Secrets are masked

The Gemini API key, the Gmail App Password and the Phase token are replaced with `***` before anything is written,
even inside an error message or a web address. Anything shaped like a Google API key, or `key=`, `token=` and
`password=` followed by a value, is masked too.

!!! note
    Logs still hold business details such as client names, invoice numbers and the email addresses of the people
    reminded. Treat them like the rest of the workspace and remove them before sharing a log for support.

## When something goes wrong

1. Note the time and open **Help > Open Logs Folder**.
2. Open the day's file and search for `ERROR` or `CRITICAL`; the traceback is under that line.
3. Send that part (not the whole file) when asking for help.
