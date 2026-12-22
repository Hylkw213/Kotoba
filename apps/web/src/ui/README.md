# `ui/`: the web app's shared building blocks

The catalogue of parts. The rules (and why) are in
[docs/ui-atomic-design.md](../../../../docs/ui-atomic-design.md); read them
before any UI change. `atomic.guard.test.ts` here enforces them.

The app is built from parts, smallest first (atomic design):

| Level | Where | What | Examples |
| --- | --- | --- | --- |
| atoms | `ui/atoms/` | one element, one look | `Button`, `IconButton`, `CloseButton` |
| molecules | `ui/molecules/` | a few atoms that always go together | `Modal`, `ModalHeader` |
| organisms | `components/` | a feature: a dialog, a panel, a list | `ExportDialog`, `QueueTab`, `PlayerBar` |
| pages | `App.tsx` | where the organisms sit | |

**The rule: a look or a behaviour that shows up in more than one place lives
here, once.** Change it here and it changes everywhere. A feature never
copies the markup or CSS of a shared part.

- Import from `../ui` (the barrel `index.ts`), not from the files.
- A shared part's look is in its own CSS file, in the `ui` cascade layer
  (`ui/layers.css`). A feature's CSS is unlayered, so it always wins: use
  it for **layout only** (margin, width, placement). If you need another
  colour, size or border, add a variant to the part instead.
- A feature class on a shared part (`<Button className="settings-save">`)
  is for layout and for tests to find it, never for its look.
- Before writing a new control, look here first. If two features need the
  same thing and it isn't here yet, add it here and use it in both.

## What there is

- **`<Button variant size>`**: every text button. `primary` (the one main
  action), `secondary` (default; filled on a settings card), `danger`.
  `size="sm"` in list rows.
- **`<IconButton label>`**: a round icon-only button. **`<CloseButton>`**
  is the ✕.
- **`<Modal>`**: every dialog. Overlay, panel, header with title and ✕,
  Escape (or `onEscape`), click beside it to close, focus moved in, kept
  in, and handed back. No `onClose` = a dialog that can't be dismissed.
  `onSubmit` makes it a form. Don't use `useEscapeToClose` or
  `useModalFocus` for a dialog yourself.
- **`<ModalHeader>`**: the header bar alone, for a panel laid out like a
  dialog (the docked voice picker).

## Still to bring in

Copies that still live in features, to move here one at a time: menus and
popovers (library card menu, player bar menus, queue menus), form fields
and the settings rows, the icon sets (`components/icons.tsx`,
`modalIcons.tsx`, `playerIcons.tsx`, `BookmarkIcons.tsx`), the keyboard
shortcuts overlay (its own dialog look), the selection bar's pill buttons
and the remaining one-off button classes in `styles.css`.
