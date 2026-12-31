# Changelog

All notable changes to Raw Bill Processor are documented here. This file is generated from commit messages
by [git-cliff](https://git-cliff.org); do not edit it by hand.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [5.6.0] - 2026-12-31

### Added

- Follow a background job live over server-sent events

### Documentation

- Serve several practices with one API server each
- The desktop app stays on the pipeline; the web app is the interface that grows

## [5.5.0] - 2026-12-31

### Added

- Gst-api openapi writes the API description for front ends

### Documentation

- Add CA review questions and real-data rehearsal checklist

## [5.4.0] - 2026-12-30

### Added

- REST API for GSTR-2B reconciliation and vendor reminders

## [5.3.0] - 2026-12-30

### Added

- Sign in to the REST API through an OpenID Connect identity provider

## [5.2.0] - 2026-12-30

### Added

- Require two-factor sign-in from admins in the REST API
- Two-factor sign-in for the REST API with an authenticator app

## [5.1.0] - 2026-12-30

### Added

- REST API for Tally exports
- REST API for notifications
- REST API for the filing tracker and notices

## [5.0.0] - 2026-12-30

### Added

- REST API for GSTR-1 and compliance
- REST API for bills and exceptions, with background jobs
- REST API foundation with sign-in, roles, settings and master data

## [4.0.0] - 2026-12-29

### Added

- Add quantity check for B2B invoices above Rs 50,000 and update related UI and tests

## [3.8.0] - 2026-12-29

### Added

- Implement IFF file import functionality for quarterly clients

## [3.7.0] - 2026-12-29

### Added

- Enhance late fee calculation and HSN rules based on turnover bands
- Add turnover band handling and HSN rules enforcement

## [3.6.0] - 2026-12-29

### Added

- Add support for optional IFF and PMT-06 returns, update filing logic and UI texts

## [3.5.0] - 2026-12-29

### Added

- Implement confirmation for guessed GST rates and HSN/SAC codes before bill approval

## [3.4.0] - 2026-12-29

### Added

- Implement handling of credit and debit notes for unregistered buyers

## [3.3.0] - 2026-12-29

### Added

- Add theme selection and apply theme functionality

## [3.2.0] - 2026-12-29

### Changed

- GSTR-1 payload generation and validation

## [3.1.0] - 2026-12-28

### Added

- Add GSTR-1 preparation and filing tracker functionality

## [3.0.0] - 2026-12-28

### Added

- Add Practice Overview functionality and translations

## [2.1.1] - 2026-12-28

### Added

- Implement force IPv4 resolution for improved network reliability on mobile hotspots

## [2.1.0] - 2026-12-28

### Added

- Add score extraction tool for bill accuracy measurement
- Integrate hand-written release notes into changelog generation

### Documentation

- Update releasing documentation and add extraction accuracy section

### Fixed

- Ensure proper handling of dataclass defaults in models

## [2.0.0] - 2026-12-28

### Added

- **Compliance menu** in the main window, with four tools for the selected period:
  - **GST error check**: checks the approved bills of every client against the GST rules and lists what is wrong, with a report file for the details.
  - **Upload status**: shows which clients have not uploaded their bills, and emails them a reminder after you have seen who will receive it.
  - **Fetch bills from Gmail**: saves the bill attachments from your inbox into each client's folder, can start processing them right away, and lists mail from senders that match no client.
  - **Filing tracker**: shows every client's GSTR-1 and GSTR-3B with due date and status, records the ARN once a return is filed, keeps GST notices with their reply deadline and reply, and emails the partners about urgent notices after you confirm.
- `PRACTICE_NAME` setting: the practice name used in the reminder and alert emails.

### Changed

- **The Tally export now stops while a period still has held bills or failed files**, and offers to open the Exceptions screen, so a period is never exported with bills missing.
- **Releases ship the installer (`.msi`) and `SHA256SUMS.txt` only.** The portable ZIP, which duplicated the installer, is no longer published.
- The filing tracker works for any financial year; it no longer assumes 2026-27.
- Bills, amounts, line items and the compliance reports are now typed records kept in one `models` package, which makes the review and edit code safer to change.

### Fixed

- **Gmail could not connect.** The fetch and reminder tools used the wrong server name (`gmail.com`); they now use `smtp.gmail.com` and `imap.gmail.com`, with plain-language messages when the sign-in fails.
- Fetching bills no longer marks your other unread mail as read.
- The partner notice alert email points to the menu instead of naming a removed command-line option.

### Developer

- `poetry run selftest` runs the program's self-check.
- `poetry run bump-version` merges hand-written notes from `packaging/release-notes/<version>.md` into the changelog, warns when a release has no entries, and `bump-version changelog` rebuilds the changelog without bumping the version.

## [1.3.2] - 2026-12-28

### Added

- Bump version to 1.3.2 and update changelog
- Refactor ZIP creation process to use .NET compression libraries

## [1.3.1] - 2026-12-28

### Added

- Bump version to 1.3.1 and update changelog
- Implement code signing process and update documentation

## [1.3.0] - 2026-12-28

### Added

- Bump version to 1.3.0 and update changelog
- Add GitHub Actions workflow for automated release process
- Bump version to 1.2.0 and update changelog
- Implement Gmail fetching and upload status dialogs
- Bump version to 1.1.0 and update changelog
- Implement compliance checks and reporting for GST errors

## [1.0.0] - 2026-12-27

### Added

- Bump version to 1.0.0 and update changelog
- Bump version to 0.5.6 and update changelog
- Enhance build process with self-check and optimize bundle size

## [0.5.5] - 2026-12-27

### Added

- Bump version to 0.5.5 and update changelog
- Implement exceptions handling in the main window
- Bump version to 0.5.4 and update changelog
- Enhance Bill Edit Dialog with detailed item management and validation
- Bump version to 0.5.3 and update changelog
- Add bill editing functionality for correcting GSTIN, party name, invoice number, and date
- Bump version to 0.5.2 and update changelog
- **invoice-processing:** Enhance invoice handling for multi-page and multi-bill documents
- Bump version to 0.5.1 and update changelog with image preparation feature
- **image-prep:** Implement image preparation for bill photos with orientation correction and contrast enhancement

## [0.5.0] - 2026-12-22

### Added

- Implement client and vendor management functionality

## [0.4.0] - 2026-12-22

### Added

- **versioning:** Bump version to 0.4.0 and update changelog
- Add master data import functionality and documentation commands
- Add changelog generation and update versioning scripts

## [0.3.2] - 2026-12-21

### Added

- Update version to 0.3.2 and enhance versioning scripts
- **versioning:** Bump version to 0.3.1 in pyproject.toml and __init__.py
- **versioning:** Update versioning mechanism and scripts for semantic versioning
- Add GUI components for raw bill processing and tally export

## [0.1.0] - 2026-12-21

### Added

- Add language support and translation for Tamil in GUI
- Add desktop GUI for raw bill processing and operator review
- **secrets:** Implement Phase secrets loading and configuration
- **tally-export:** Implement Tally Prime XML export functionality
- **tally-xml:** Build Tally XML structure for vouchers

[5.6.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v5.5.0...v5.6.0
[5.5.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v5.4.0...v5.5.0
[5.4.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v5.3.0...v5.4.0
[5.3.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v5.2.0...v5.3.0
[5.2.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v5.1.0...v5.2.0
[5.1.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v5.0.0...v5.1.0
[5.0.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v4.0.0...v5.0.0
[4.0.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v3.8.0...v4.0.0
[3.8.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v3.7.0...v3.8.0
[3.7.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v3.6.0...v3.7.0
[3.6.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v3.5.0...v3.6.0
[3.5.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v3.4.0...v3.5.0
[3.4.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v3.3.0...v3.4.0
[3.3.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v3.2.0...v3.3.0
[3.2.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v3.1.0...v3.2.0
[3.1.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v3.0.0...v3.1.0
[3.0.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v2.1.1...v3.0.0
[2.1.1]: https://github.com/jaganathanb/raw-bill-processor/compare/v2.1.0...v2.1.1
[2.1.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v1.3.2...v2.0.0
[1.3.2]: https://github.com/jaganathanb/raw-bill-processor/compare/v1.3.1...v1.3.2
[1.3.1]: https://github.com/jaganathanb/raw-bill-processor/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v1.0.0...v1.3.0
[1.0.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v0.5.5...v1.0.0
[0.5.5]: https://github.com/jaganathanb/raw-bill-processor/compare/v0.5.0...v0.5.5
[0.5.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/jaganathanb/raw-bill-processor/compare/v0.3.2...v0.4.0
[0.3.2]: https://github.com/jaganathanb/raw-bill-processor/compare/v0.1.0...v0.3.2
[0.1.0]: https://github.com/jaganathanb/raw-bill-processor/releases/tag/v0.1.0
