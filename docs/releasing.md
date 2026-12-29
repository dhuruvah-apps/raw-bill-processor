# Releasing

Versions follow [Semantic Versioning](https://semver.org/). The version lives in `pyproject.toml`; the
installer, EXE properties and file names follow it.

## Steps

1. Commit your work with [Conventional Commits](https://www.conventionalcommits.org/): `feat:` for a
   feature, `fix:` for a bug fix, `refactor:` and `docs:` as needed, and `feat!:` or a `BREAKING CHANGE:`
   note for breaking changes. `chore:`, `ci:`, `build:`, `style:` and `test:` commits are left out of the
   changelog. One commit message may hold several prefixed lines (`feat: ...`, `fix: ...`): each becomes its
   own changelog entry, while lines without a prefix, such as the `- ...` bullets of a message body, are left
   out.
2. Bump the version:

    ```powershell
    poetry run bump-version patch   # fixes
    poetry run bump-version minor   # new features
    poetry run bump-version major   # breaking changes
    ```

    This updates `pyproject.toml`, `src\gst_auto\__init__.py` and `packaging\version_info.txt` (including
    the copyright year) and adds the new release to `CHANGELOG.md`. Only the new section is written, from the
    commits since the previous release (its tag, or its `bump version to X.Y.Z` commit when it was never
    tagged); earlier sections, with their dates, are never rewritten, and the `bump version` commits themselves
    are left out. If you run `bump-version` again before committing, the new release replaces the one you did not
    commit. Commits without a prefix are not in the
    changelog; if the new release ends up with no entries, the command warns. Write them in
    `packaging\release-notes\X.Y.Z.md` and run `poetry run bump-version changelog` to merge them in without
    bumping again.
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
    folder) and `dist\RawBillProcessor-<version>.msi`, which installs the whole folder and is the only thing to
    ship. `dist\SHA256SUMS.txt` lists the MSI's hash.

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

`.github/workflows/release.yml` runs when a tag like `v1.3.0` is pushed. It has three jobs:

1. **Build** (Windows): checks the tag against `pyproject.toml` and `CHANGELOG.md`, installs the dependencies,
   runs ruff, mypy, pyright and the tests, and builds with `poetry run build-app` (including the packaged exe's
   self-check, which runs headless on the runner). It keeps the installer (the MSI) as a build artifact.
2. **Sign** (only once SignPath is set up, see below): sends the installer to SignPath and waits for the
   signed one. Until then this job is skipped.
3. **Publish**: takes the signed installer (or the unsigned one while signing is not set up), makes the
   SHA-256 checksum from that final file, and creates the GitHub release for the tag with the MSI and
   `SHA256SUMS.txt`. The release notes are the tag's section of `CHANGELOG.md`, followed by short
   install instructions and, for a signed release, the code signing policy line. Re-running a failed publish
   updates the existing release instead of failing.

The build job cannot write to the repository; only the publish job can, and only to create the release. The
SignPath token is only available to the sign job.

**Trying the pipeline without releasing:** open Actions > release > *Run workflow*. It runs the whole build and
keeps the installer as a downloadable artifact for 14 days, but does not sign or publish anything.

### Code signing with SignPath Foundation

Without signing the installer is **unsigned** and Windows SmartScreen warns on first run. The project is open
source (Apache-2.0, public repository), so it can use [SignPath Foundation](https://signpath.org)'s free code
signing. The workflow is ready for it; what is left is the SignPath side, which only you can do:

1. **Check the conditions** at [signpath.org/terms](https://signpath.org/terms) and apply at
   [signpath.org/apply](https://signpath.org/apply). Among them: every team member signing or approving uses
   multi-factor authentication; the README and download pages carry a "Code signing policy" (already added,
   see [Code signing policy](code-signing-policy.md): check that the roles listed there are true); the project
   must already have a release in the form to be signed; and it must be actively maintained. Components that
   the project does not own must be open source as well: check your dependencies' licenses (PyMuPDF, for
   example, is dual-licensed AGPL and commercial) before you apply.
2. **Set up the SignPath project** once approved: add the *GitHub.com* trusted build system to your
   organization and link it to the project, and install the [SignPath GitHub App](https://github.com/apps/signpath)
   on the repository.
3. **Artifact configuration:** paste `packaging/signpath/artifact-configuration.xml` into the project and make
   it the default. It signs `RawBillProcessor.exe` inside the MSI and then the MSI itself, and enforces the
   product name, version and publisher. If SignPath's editor flags an attribute or the exe's path inside the
   MSI, fix it there and copy the result back into the file.
4. **Signing policy:** create one for releases (for example `release-signing`) that requires a manual approval
   by an approver, and restricts it to builds from GitHub-hosted runners of this repository.
5. **Repository settings** (Settings > Secrets and variables > Actions):

    | Name | Kind | Value |
    | --- | --- | --- |
    | `SIGNPATH_API_TOKEN` | Secret | The API token of a SignPath user allowed to submit to the signing policy |
    | `SIGNPATH_ORGANIZATION_ID` | Variable | Your SignPath organization ID |
    | `SIGNPATH_PROJECT_SLUG` | Variable | The SignPath project's slug |
    | `SIGNPATH_SIGNING_POLICY_SLUG` | Variable | The signing policy's slug |

Once `SIGNPATH_ORGANIZATION_ID` is set, every release tag runs the sign job. SignPath emails an approver for each
request; the job waits up to about six hours for the approval and the release is published when it comes. If
the request is declined or times out, the workflow fails and nothing is published: fix the cause and run the
failed jobs again.

!!! note
    Another signing service can replace the sign job: give it the installer from the build job's artifact and
    return a signed file under the same name. Newly issued certificates from a certificate authority normally
    cannot be exported as a `.pfx` (their key must live on hardware or in a cloud service), so they also need
    the provider's own signing step rather than a certificate file in the repository.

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
