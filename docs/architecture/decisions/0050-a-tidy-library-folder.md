# 50. Kotoba can keep the library folder tidy

Date: 2026-12-26

## Status

Accepted.

## Context

The library folder is the one part of Kotoba's storage the user sees. Its
database, text and audio have always been elsewhere
(`~/.local/share/kotoba`, `%LOCALAPPDATA%\Kotoba`). But the folder itself was
only read, so books kept the names downloads come with, up to 200 characters
of publisher, ISBN and checksum, in one long list.

Other apps do one of two things. Audiobookshelf and Jellyfin leave the folder
alone and keep their own data apart. Calibre owns its folder: it renames
everything to Author/Title, and puts its database at the top of it.

## Decision

- **Kotoba's own data stays out of the library folder**, hidden files
  included. A folder of books is often synced (Syncthing, a cloud drive), and
  a live SQLite database in a synced folder can be corrupted.
- **Books can be renamed to `Title.ext`**, in the folder they are in: a switch in Settings >
  Storage, off by default (`settings.organize_library`,
  `services/library_tidy.py`). These are the user's own files, so renaming them
  is their choice to make. Once on, it happens after an import, a sync and
  "Edit details".
- **No folders per author.** A first version made `Author/Title.ext`, as
  Calibre does. Most authors in a personal library have one book, so it turned
  a list of files into an equally long list of names that say less than the
  titles do, one click further away.
- **Never without a yes in a folder that has books to rename.** Turning it on
  shows every new name first; until the yes, the library page has a reminder.
  The yes is per folder (`settings.tidied_folder`) and ends when tidying is
  turned off. A folder with nothing to rename, such as a new one, needs none.
- **Everything can be undone.** `library_moves` has every rename; undoing
  gives all of them back and turns tidying off. No file is ever overwritten.
- **A book is all its files**: other formats of the same name and KOReader's
  `.sdr` folder are renamed with it. A lone `.mobi` left behind would be imported as a
  new book, and the reading position would be lost.
- **The user's own names win.** A book they rename after Kotoba did is left as
  it is (`documents.placed_path`).
- **Left alone:** books in a Calibre library (Calibre finds them by path);
  Word, text and Markdown files (often notes that link to each other); and PDFs
  until the user fills in the title, because what a PDF says about itself is
  too often wrong.

## Consequences

- With this on, Kotoba writes in the library folder. Otherwise, it only deletes there, when
  the trash is emptied.
- If the folder is synced to an e-reader, the books get their new names there
  too.
- Uploads are still stored in Kotoba's data folder only.
