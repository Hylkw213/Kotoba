// Turns a failed api start into something a person can act on, when the
// log says why (#317). Today: a library written by a newer Kotoba, which the
// api refuses to open (app.db.NewerLibraryError in apps/api/app/db.py; keep
// the pattern below in step with its message).
"use strict";

const NEWER_LIBRARY = /library was written by a newer Kotoba \(library format (\d+); this version knows up to (\d+)\)/;

// { title, advice } for `fail()` (the log goes in its folded details), or null when the log doesn't say.
function explainStartFailure(logs) {
  const m = NEWER_LIBRARY.exec(String(logs || ""));
  if (!m) return null;
  return {
    title: "This library is from a newer Kotoba",
    advice:
      "Your library was last opened by a newer version of Kotoba, which changed how it is stored " +
      `(library format ${m[1]}; this version knows up to ${m[2]}). ` +
      "This older version won't open it, so nothing in it gets lost or damaged.\n\n" +
      "Install the newer version of Kotoba again to keep using it.",
  };
}

// The api's environment for a forced downgrade: KOTOBA_ALLOW_NEWER_SCHEMA=1
// only when settings.json says the user forced one (`allowNewerLibrary`,
// set and cleared by the version picker, #320).
function forcedDowngradeEnv(settings) {
  return settings && settings.allowNewerLibrary === true ? { KOTOBA_ALLOW_NEWER_SCHEMA: "1" } : {};
}

module.exports = { explainStartFailure, forcedDowngradeEnv };
