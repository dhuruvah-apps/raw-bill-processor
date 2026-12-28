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
3. Commit the result as `chore(release): vX.Y.Z`, tag it and push both:

    ```powershell
    git tag vX.Y.Z
    git push origin main vX.Y.Z
    ```

    Pushing the tag starts the **release** workflow, which publishes the release (see below). The tag must
    match the version in `pyproject.toml` and the commit must contain the changelog entry for it, or the
    workflow stops before building anything.
4. To build on your own machine instead (to try a change, or to sign with a certificate you hold locally):

    ```powershell
    poetry run build-app
    ```

    This produces the program folder `dist\RawBillProcessor\` (`RawBillProcessor.exe` plus an `_internal`
    folder), `dist\RawBillProcessor-<version>.msi` and a release ZIP. The MSI is the only thing to ship: it
    installs the whole folder, so the ZIP contains just the installer, its SHA-256 checksum and `.env.example`.
    `dist\SHA256SUMS.txt` lists the MSI's hash.

    The app is a folder rather than one self-extracting file, so it starts without unpacking about 280 MB on
    every launch. The build needs no Node.js: the logo PNG and ICO in `packaging\` are committed assets, so
    if the SVG ever changes, re-export them by hand and commit the new files.

    Right after PyInstaller, the script runs the packaged exe's own **self-check**
    (`RawBillProcessor.exe --selftest <report-file>`: opening a PDF, loading every image format, reading
    spreadsheets, the Gemini client set-up, the Tally XML and the main window; no network or API keys). If any
    check fails, the build stops and no installer is made, so a bundle that was trimmed too far can never be
    shipped. The check's result is printed, and the program folder's size and file count are shown. To run
    the same checks on the source tree, without a build, use `poetry run selftest [report-file]`.

!!! warning
    Installed copies only upgrade to a **higher** version, so always bump before tagging a release.

## Automatic release (GitHub Actions)

`.github/workflows/release.yml` runs when a tag like `v1.3.0` is pushed. It has two jobs:

1. **Build** (Windows): checks the tag against `pyproject.toml` and `CHANGELOG.md`, installs the dependencies,
   runs ruff, mypy and the tests, builds with `poetry run build-app` (including the packaged exe's self-check,
   which runs headless on the runner) and keeps the MSI, the ZIP and `SHA256SUMS.txt` as a build artifact.
2. **Publish**: creates the GitHub release for the tag with those three files. The release notes are the
   tag's section of `CHANGELOG.md`, followed by short install instructions. Re-running a failed publish
   updates the existing release instead of failing.

The build job cannot write to the repository; only the publish job can, and only to create the release.

**Trying the pipeline without releasing:** open Actions > release > *Run workflow*. It runs the whole build and
keeps the files as a downloadable artifact for 14 days, but publishes nothing.

### Code signing in the workflow

Without a certificate the installer is **unsigned** and Windows SmartScreen will warn on first run. To sign,
add these in the repository settings (Settings > Secrets and variables > Actions):

| Name | Kind | Value |
| --- | --- | --- |
| `CODE_SIGN_PFX_BASE64` | Secret | The code-signing certificate as a `.pfx`, base64-encoded: `[Convert]::ToBase64String([IO.File]::ReadAllBytes("cert.pfx"))` |
| `CODE_SIGN_PFX_PASSWORD` | Secret | The `.pfx` password |
| `CODE_SIGN_TIMESTAMP_URL` | Variable (optional) | A timestamp server; defaults to `http://timestamp.digicert.com` |

When the secret exists the workflow imports the certificate and the build signs both the exe and the MSI.
The workflow cannot use a certificate whose key lives on a hardware token or in a cloud HSM (most EV
certificates): that needs the signing service's own action added to the workflow.

## Keeping the bundle small

`packaging\RawBillProcessor.spec` leaves out what the app never uses: development tools reached through
optional imports (`pytest`, `mypy`, `setuptools`, ...), the Qt modules for QML, PDF viewing, OpenGL, SVG and
networking, Qt's own translations, and pymupdf's layout models and C++ development files. The build prints how
much it left out. Together with the folder layout, this took the installer from about 149 MB to about 69 MB
(the one-file exe went from about 150 MB to about 85 MB with trimming alone).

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
