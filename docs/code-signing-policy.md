# Code signing policy

> **Not in use yet.** Kotoba's releases so far are unsigned. This is the
> policy for signing the Windows installer through SignPath Foundation, once
> the project is accepted there (#64).

Free code signing provided by [SignPath.io](https://signpath.io), certificate
by [SignPath Foundation](https://signpath.org).

## What is signed

The Windows installer of each version release,
`Kotoba-<version>-windows-x64-setup.exe`. Windows then shows **SignPath
Foundation** as its publisher. It is built from this repository by GitHub
Actions (`.github/workflows/package.yml`), on GitHub's own runners, and signed
only after a person approves that release.

Not signed: the `latest-build` pre-release, and the files inside the
installer, including the programs from other projects that it carries (see
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)).

## Roles

- Committers and reviewers: [Hylkw213](https://github.com/Hylkw213)
- Approvers: [Hylkw213](https://github.com/Hylkw213)

Changes from anyone else go through a pull request that a committer reviews.
Everyone with one of these roles uses multi-factor authentication on GitHub
and SignPath.

## Privacy

This program will not transfer any information to other networked systems
unless specifically requested by the user or the person installing or
operating it.

Your books, the audio and your listening history stay on your computer. These
are the times Kotoba uses the network:

- **Setup** downloads the Python runtime and the Kokoro voice model, from
  GitHub, the Python package index, PyTorch and Hugging Face.
- **Other voice models** are downloaded from Hugging Face when you choose to
  install one.
- **The update check** asks GitHub for the latest release when you press the
  button, or once a week if you turn that on. It is off by default.
- **The phone companion** exchanges books, audio and listening positions with
  the phones you pair, over your local network.

The sites a download comes from see your IP address, as with any download.
Their privacy policies apply:
[GitHub](https://docs.github.com/site-policy/privacy-policies/github-general-privacy-statement),
[Python package index](https://policies.python.org/pypi.org/Privacy-Notice/),
[PyTorch](https://www.linuxfoundation.org/legal/privacy-policy),
[Hugging Face](https://huggingface.co/privacy).

## Reporting a problem

If a signed file looks wrong, see [SECURITY.md](../SECURITY.md), or write to
SignPath at support@signpath.io.
