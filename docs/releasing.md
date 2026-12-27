# Releasing

Versions follow [Semantic Versioning](https://semver.org/). The version lives in `pyproject.toml`; the
installer, EXE properties and file names follow it.

## Steps

1. Commit your work with [Conventional Commits](https://www.conventionalcommits.org/): `feat:` for a
   feature, `fix:` for a bug fix, `refactor:` and `docs:` as needed, and `feat!:` or a `BREAKING CHANGE:`
   note for breaking changes. `chore:`, `ci:`, `build:`, `style:` and `test:` commits are left out of the
   changelog.
2. Bump the version:

    ```powershell
    poetry run bump-version patch   # fixes
    poetry run bump-version minor   # new features
    poetry run bump-version major   # breaking changes
    ```

    This updates `pyproject.toml`, `src\gst_auto\__init__.py` and `packaging\version_info.txt` (including
    the copyright year) and regenerates `CHANGELOG.md` with git-cliff.
3. Commit the result as `chore(release): vX.Y.Z` and tag it: `git tag vX.Y.Z`.
4. Build:

    ```powershell
    poetry run build-app
    ```

    This produces `dist\RawBillProcessor.exe`, `dist\RawBillProcessor-<version>.msi` and a release ZIP.

    Right after PyInstaller, the script runs the packaged exe's own **self-check**
    (`RawBillProcessor.exe --selftest <report-file>`: opening a PDF, loading every image format, reading
    spreadsheets, the Gemini client set-up, the Tally XML and the main window; no network or API keys). If any
    check fails, the build stops and no installer is made, so a bundle that was trimmed too far can never be
    shipped. The check's result is printed, and the exe's size is shown in MB.

!!! warning
    Installed copies only upgrade to a **higher** version, so always bump before building a release.

## Keeping the bundle small

`packaging\RawBillProcessor.spec` leaves out what the app never uses: development tools reached through
optional imports (`pytest`, `mypy`, `setuptools`, ...), the Qt modules for QML, PDF viewing, OpenGL, SVG and
networking, Qt's own translations, and pymupdf's layout models and C++ development files. The build prints how
much it left out. This took the exe from about 150 MB to about 85 MB and the window opens roughly a third faster.

When adding to the exclusion lists:

1. Exclude one group at a time and rebuild with `poetry run build-app`; the self-check must still pass.
2. Do not trust a successful build on its own: a missing plugin or an optional import only fails when the
   packaged exe runs. If you add a feature that uses something new (another image format, a new library), add
   it to `src\gst_auto\selftest.py` so the build covers it.
3. Some exclusions look safe and are not. `pandas._testing` must stay, because `import pandas` itself imports
   it; leaving it out stops the app from starting.

## Code signing

Set `CODE_SIGN_CERT_THUMBPRINT` (and optionally `CODE_SIGN_TIMESTAMP_URL`) to sign the EXE and MSI, or run
`poetry run build-app --self-signed` to create and use a self-signed certificate for testing.
