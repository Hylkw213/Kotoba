# 48. The UI is built from shared parts (atomic design)

Date: 2026-12-23

## Status

Accepted.

## Context

Both apps grew one feature at a time, and every feature built its own
controls. By December 2026 the web app had 13 dialogs that each repeated the
overlay, header, ✕ and Escape handling (only 3 kept the keyboard inside),
seven copies of one button style at heights from 28 to 36px, and several
menus and popovers that each looked a little different. A change to "the
buttons" or "the dialogs" had to find every copy, and copies were missed, so
the app drifted apart. Agents working on one feature had no way to tell that
the thing they were writing already existed elsewhere.

## Decision

- **Atomic design** in both apps: tokens (CSS variables, the Flutter
  theme), atoms (one element: `Button`, `IconButton`), molecules (fixed
  groups: `Modal`, menus, settings rows), organisms (features, in
  `components/` and the phone's screens), pages.
- Atoms and molecules live in `apps/web/src/ui/` and `apps/mobile/lib/ui/`,
  take no app data, carry their own look **and** behaviour (a `Modal` does
  Escape, focus trap and focus return), and each has a test and a line in
  the catalogue README.
- A look or behaviour used in more than one place is one part. A feature
  never copies a part's markup or CSS; its CSS on a part is layout only; a
  different look is a variant on the part.
- Web CSS layers: `@layer base, ui;` with feature CSS unlayered, so a
  feature can place a part without a specificity fight.
- Enforced, not just written down: `apps/web/src/ui/atomic.guard.test.ts`
  fails the web tests on dialog markup outside `ui/`, hand-wired dialog
  hooks, retired button classes on raw buttons, and any file whose count of
  raw `<button>`, `<input>`, `<select>`, `<svg>`, `role="menu"` or
  `role="dialog"` rises above `ui/atomic-baseline.json`. The baseline is a
  ratchet that only goes down as features move onto parts.
- The rules are in `docs/ui-atomic-design.md`, with short versions in
  `CLAUDE.md`, `apps/web/CLAUDE.md` and `apps/mobile/CLAUDE.md` so every
  agent session reads them before touching UI.

## Consequences

- Changing how dialogs or buttons look or behave is one edit in `ui/`.
- Moving the app onto parts happens one kind of part at a time (dialogs and
  buttons first; then menus and popovers, fields and settings rows, icons,
  the phone app), each change converting every copy at once.
- A feature that needs something new adds a part (with a test) instead of
  styling it locally, which is a little more work the first time.
- The baseline file changes with most UI work; it must only ever go down.
