# Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by
[SignPath Foundation](https://signpath.org).

The Windows installer (`RawBillProcessor-<version>.msi`) and the program inside it (`RawBillProcessor.exe`) are
signed with a certificate issued to SignPath Foundation. Windows then shows the publisher instead of warning
about an unrecognized app.

## What is signed

Only builds made by this project's own release workflow from the source code in this repository:

- the installer, built on a GitHub-hosted runner by the **release** workflow when a version tag is pushed;
- the program `RawBillProcessor.exe` inside that installer.

The libraries bundled with the program (Python, Qt, PyMuPDF and the rest) are other projects' software. They are
included as they were released and are **not** signed by this project.

Every release needs a person to approve the signing request in SignPath, and SignPath only accepts an
installer whose product name, version and publisher match this project.

## Team roles

| Role | Who | What they do |
| --- | --- | --- |
| Committers and reviewers | Members of the [dhuruvah-apps](https://github.com/dhuruvah-apps) GitHub organization with write access | Change the source code. A change from anyone else is reviewed by one of them before it is merged. |
| Approvers | The organization's [owners](https://github.com/orgs/dhuruvah-apps/people?query=role%3Aowner) | Approve each signing request, which decides whether a release is signed. |

Everyone in these roles uses multi-factor authentication on GitHub and SignPath.

## Privacy policy

See the [privacy policy](privacy.md). In short: this program will not transfer any information to other networked
systems unless specifically requested by the user or the person installing or operating it.
