# Building UI in Kotoba: atomic design

**Read this before you add or change anything on screen**, in the web app
(`apps/web`, which is also the desktop app) or the phone app
(`apps/mobile`). It is the one rule set for both.

## Why

The same kind of thing used to be built again in every place it showed up:
13 dialogs each with their own overlay, header and ✕, seven copies of the
same button style at five different heights, several menus that each looked
a little different. Changing "the buttons" meant finding every copy, and
some were always missed. Now each kind of thing is built **once**, as a
shared part, and every screen uses that part. Change the part and the whole
app changes with it.

## The levels

Parts are built from smaller parts, never copied:

| Level | What it is | Web | Phone |
| --- | --- | --- | --- |
| **tokens** | colours, spacing, radii, fonts | `apps/web/src/ui/tokens.css` ([design-system.md](design-system.md)) | `apps/mobile/lib/theme/tokens.dart` (generated from it), `kotoba_theme.dart` |
| **atoms** | one element with one look: a button, an icon, a field, a switch | `apps/web/src/ui/atoms/` | `apps/mobile/lib/ui/atoms/` |
| **molecules** | a few atoms that always go together: a dialog, a menu, a labelled field, a settings row | `apps/web/src/ui/molecules/` | `apps/mobile/lib/ui/molecules/` |
| **organisms** | a feature: the export dialog, the queue, the player bar | `apps/web/src/components/` | `apps/mobile/lib/screens/`, `player/`, `widgets/` |
| **pages** | where the organisms sit | `apps/web/src/App.tsx` | the screens and `home_shell.dart` |

Atoms and molecules know nothing about books, voices or the api: they take
props (or Flutter parameters) and render. Everything that knows about
Kotoba's data is an organism.

## The rules

1. **Look in `ui/` first.** Before you write a button, field, dialog, menu,
   popover, sheet, list row, chip, toggle or icon, check the catalogue
   (`apps/web/src/ui/README.md`, `apps/mobile/lib/ui/README.md`). If the
   part exists, use it.
2. **Never copy a part's markup or styles into a feature.** No
   `<div className="modal-overlay">`, no feature CSS that sets a button's
   colour, border, height or font. On the phone: no `showDialog` +
   `AlertDialog`, bare `showModalBottomSheet` or `SnackBar` in a screen
   (`showConfirmDialog`, `showTextInputDialog`, `showSheet`, `showMessage`);
   no `ButtonStyle` or colour hex values in a widget.
3. **A feature's styling on a shared part is for layout only**: margin,
   width, placement in its parent. A feature class on a part
   (`<Button className="export-start">`) is there for layout and so tests
   can find it, never for how it looks.
4. **Need a different look? Add a variant to the part**, in `ui/`, and use
   it. Don't override the part from the feature. A variant is a named,
   reusable choice (`variant="danger"`, `size="sm"`), not a one-off.
5. **Two of the same = a part.** If you find yourself writing something
   that already exists in another feature (even slightly different), stop:
   move it into `ui/` (as a part, or a variant of one), and make both
   features use it, in the same change.
6. **Behaviour belongs to the part too**, not just looks: a dialog's
   Escape, focus trap and focus return; a menu's arrow keys, Escape and
   click outside. Don't wire `useEscapeToClose`/`useModalFocus` by hand
   for a dialog (`<Modal>` does it), and don't add a document
   `mousedown`/`keydown` listener to close a popover (`<Popover>`,
   `<Menu>`, `useDropdown`, `useOutsidePress` do it).
7. **Atoms and molecules take no app data.** No store, no api client, no
   `Document` type inside `ui/`. Pass strings, numbers, callbacks and
   children.
8. **Every part has a test** next to it (`Foo.test.tsx`, `foo_test.dart`)
   covering its behaviour (keys, focus, disabled, variants), and an entry
   in the catalogue README with one line on when to use it.

## Adding or changing a part

1. Pick the level: one element is an atom; a fixed group of atoms is a
   molecule. If it needs app data, it's an organism and stays in the feature
   folder, built from parts.
2. Web: `ui/atoms/Foo.tsx` + `ui/atoms/Foo.css` (the CSS inside
   `@layer ui { … }`, using only the tokens), export it from `ui/index.ts`.
   Phone: `lib/ui/atoms/foo.dart`, exported from `lib/ui/ui.dart`, colours
   only from `Theme.of(context).colorScheme` / text styles from the theme.
3. Write its test, its line in the catalogue README, and (web) show every
   variant in `src/gallery/Gallery.tsx`.
4. Switch **every** existing copy in the app over to it in the same
   change, and delete the old markup and CSS. A part that half the app
   uses is just one more copy.
5. Web: keep the old feature class names on the converted elements when
   tests or layout rules use them, but remove their look from the feature
   CSS.

## How the web CSS is layered

`apps/web/src/ui/layers.css` (imported first in `main.tsx`) declares
`@layer base, ui;`. Element resets live in `base`, every shared part's CSS
in `ui`, and feature CSS is **unlayered**, so it always wins over a part
whatever its specificity. That is what lets a feature place a part without
fighting it, and it is also why rule 3 matters: anything a feature sets
wins, so it must only be layout.

Global element defaults (`a`, `:focus-visible`, `button`, `select`,
`input`, `textarea` in `styles/base.css`) sit in `@layer base` for the same
reason: unlayered, they would beat every part. The same goes for rules on
bare elements inside a feature:
`.player-bar button { color: inherit }` also hits every `<Button>` and
`<IconButton>` in the bar and beats them. While such a rule is still
needed for the feature's raw elements, keep it off the parts with
`:where(:not(.ui-button, .ui-icon-button, .ui-menu-item))` (the `:where`
keeps its specificity), or better, convert those raw elements to parts
and delete the rule. The guard allows `.ui-` classes only inside such a
`:not()`.

## What enforces this

`apps/web/src/ui/atomic.guard.test.ts` runs with the web tests (and so in
`dev-check.sh` and CI). It fails when:

- dialog markup (`modal-overlay`, `className="modal…"`) appears outside
  `ui/`,
- a feature writes its own `role="alertdialog"` (use `<InlineConfirm>`);
- a feature's CSS changes a part's look: a colour, border, shadow or font on a
  class that sits on a part. Margins, width, padding and placement are fine;
- a file in `ui/` imports something from outside `ui/`;
- a part has no test in `ui/`;
- a feature imports `useEscapeToClose` or `useModalFocus` (except the
  files listed in the test, which aren't dialogs),
- a CSS file outside `ui/` styles a `.ui-` class,
- CSS outside `ui/tokens.css` writes a raw colour, text size, weight, space,
  corner or layer instead of a token, or a component writes a colour,
- a part from `ui/` is missing from the gallery (`src/gallery/Gallery.tsx`),
- the phone's `tokens.dart` is behind `tokens.css` (`npm run ui:tokens`),
- a retired class (an old copied button style) comes back,
- a file gets **more** raw `<button>`, `<input>`, `<select>`, `<svg>`,
  `role="menu"` or `role="dialog"` elements than the baseline in
  `ui/atomic-baseline.json`, or a new file has any.

The baseline is a ratchet: numbers only ever go **down**. When you move a
feature onto parts, lower its numbers with `npm run ui:baseline` (in
`apps/web`; it only ever lowers, never raises or adds). The test tells you
when they can go down. Never raise them to make your change pass: use or add a part
instead. A new file needs no entry because it should have no raw controls.

The phone has the same guard in `apps/mobile/test/atomic_guard_test.dart`:
a screen that writes `AlertDialog`/`showDialog`, `showModalBottomSheet`,
`SnackBar(`, `SnackBarAction`, a progress bar or spinner, a `Color(0x…)`, or a
corner or gap that isn't from `Radii` or `Space` fails it, and so does a part
without a test in `test/ui_parts_test.dart`. There is no baseline there: every
screen already uses the parts.

## Checklist for a UI change

- [ ] Every control is a part from `ui/` (or a new part I added there, with
      a test and a README line).
- [ ] No styles in feature CSS other than layout on a part.
- [ ] Anything I built that exists elsewhere is now one part used in both.
- [ ] The guard test passes; I lowered baseline numbers where I removed raw
      elements, and raised none.
