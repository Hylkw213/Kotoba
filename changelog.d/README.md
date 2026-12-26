# Changelog entries waiting for the next release

Each pull request with a user-visible change adds its `CHANGELOG.md` entry
here as a file of its own, instead of editing `CHANGELOG.md`. Two PRs then
never touch the same lines, so they don't conflict with each other.

- **Name:** `<issue number>-<a few words>.md`, for example
  `219-drop-many-books.md`. Without an issue, use the branch name.
- **Content:** the entry exactly as it will appear in `CHANGELOG.md`, usually
  one bullet:

  ```markdown
  - **Drop or choose many books at once**: every file dropped on Uploads is
    read in, one after another. Only the first was read before. (#219)
  ```

  More than one bullet is fine when a PR makes several separate changes.

`scripts/release.sh` puts every fragment into the new version's section of
`CHANGELOG.md` (the last merged first, above any entries written under
`## Unreleased` by hand) and deletes them in the release commit.
`scripts/release.sh --notes Unreleased` shows what the next release's notes
would be.
