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

!!! warning
    Installed copies only upgrade to a **higher** version, so always bump before building a release.

## Code signing

Set `CODE_SIGN_CERT_THUMBPRINT` (and optionally `CODE_SIGN_TIMESTAMP_URL`) to sign the EXE and MSI, or run
`poetry run build-app --self-signed` to create and use a self-signed certificate for testing.
