- **Updates hold up on a bad connection**: a download that breaks off or stalls
  goes on where it was, instead of failing and starting over. When GitHub gets
  too many requests from your connection, as happens on a VPN, Kotoba says when
  to try again.
- **The automatic update check is tried again after a few minutes** when there was
  no connection yet, instead of six hours later, and the daily one no longer
  skips a day when you open Kotoba at the same time every day.
- A newer version can be installed after **Show all versions** also when GitHub or
  your library didn't answer one of its questions. It asked to confirm "this older
  version", without a place to do so.
- An update no longer fails with "The backup before installing failed" because
  Kotoba was busy for a few seconds.
- Kotoba installed from a package and opened from another AppImage, such as a
  terminal or an editor, no longer takes that app's file for its own and
  overwrites it with an update.
- An AppImage you moved or renamed while Kotoba is open isn't updated in its old
  place any more; Kotoba tells you to open it from its new one.
- Quitting while an update downloads stops the download.
- **Kotoba opens when you start it again right after closing it.** While it was still
  stopping, which can take seconds, opening it did nothing; after choosing
  **Later** for an update that looked like a broken update.
- **Cancel** also works while your library is backed up before an update.
- Skipping a test build no longer hides a release that came out as well, and a
  version that waits for the next start is no longer announced as new.
- One failed answer from GitHub is asked for again before Kotoba reports it.
- "Restart to update" also works from launchers that kept the closed Kotoba in the
  process list. On Windows, Kotoba opens again when the installer can't start.
- **An update that needs other packages only downloads the ones that changed**, a few
  MB, instead of all of them again (several GB with a graphics card). It also no
  longer needs the space for all of them twice.
- Setup, and the first start after an update, no longer stop at "No internet
  connection" on computers where the download servers can be reached but the
  network isn't recognised, such as in some virtual machines.
- When setup fails while downloading the text-processing models, Kotoba no longer
  blames the folder's permissions because of an unrelated graphics-card warning.
- A power cut right after an update no longer risks leaving an empty Kotoba file that
  can't be opened.
- The automatic update check no longer falls days behind on a laptop that sleeps a lot
  with Kotoba open.
- A book you open while Kotoba restarts is no longer forgotten. On Windows, **Restart**
  for another speech engine no longer starts the old Kotoba next to the installer of
  an update that waits.
- Cancelling the install of another version no longer makes Settings forget the one
  that is already downloaded and starts next time.
- **Phone:** the weekly update check is also tried again after a few minutes when there was
  no connection, and says when GitHub gets too many requests from your mobile network.
