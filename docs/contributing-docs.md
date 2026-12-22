# Documentation

This site is built with [MkDocs](https://www.mkdocs.org/) and the
[Material](https://squidfunk.github.io/mkdocs-material/) theme. The pages are Markdown files in `docs\`
and the navigation is defined in `mkdocs.yml`.

```powershell
poetry install --with docs     # one-time: install the documentation tools
poetry run docs-serve          # live preview at http://127.0.0.1:8000
poetry run docs-build          # strict build into site\ (fails on broken links)
```

## Keeping the docs current

Treat docs as part of the feature:

- A new or changed user-visible feature updates its page under **User guide** in the same commit.
- A new page is added to `nav` in `mkdocs.yml`.
- The **API reference** is generated from docstrings, so write a short docstring on public functions and
  classes. Add a module to [`reference.md`](reference.md) with a `::: gst_auto.<module>` line.
- The **Changelog** page is the generated `CHANGELOG.md`; never edit it by hand.

The logo files in `docs\assets` (`logo.svg`, `favicon.svg`) are derived from `packaging\dhuruvah_apps_logo.svg`
with the wordmark converted to outlines (Fira Code SemiBold, open licence), so they look the same without the
font installed. `favicon.svg` is the "DA" mark alone.

## Publishing

Every push to `main` that touches `docs\`, `mkdocs.yml`, `CHANGELOG.md` or `src\` runs the
`docs` GitHub Actions workflow, which builds the site with `--strict` and publishes it to GitHub Pages at
<https://billprocessor.dhuruvah.in>.

### One-time setup

1. In the GitHub repository, open **Settings > Pages** and set **Source** to **GitHub Actions**.
2. At your DNS provider for `dhuruvah.in`, add a `CNAME` record: name `billprocessor`, value
   `jaganathanb.github.io`.
3. In **Settings > Pages > Custom domain**, enter `billprocessor.dhuruvah.in` and save. When publishing
   with GitHub Actions the `docs\CNAME` file is ignored, so this setting is what applies the domain. Turn on
   **Enforce HTTPS** once the certificate is issued.
4. If a deployment failed with `Not Found` before Pages was enabled, open the failed run under **Actions**
   and choose **Re-run failed jobs**.
