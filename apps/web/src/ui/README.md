# `ui/`: the web app's shared building blocks

The catalogue of parts. The rules (and why) are in
[docs/ui-atomic-design.md](../../../../docs/ui-atomic-design.md); read them
before any UI change. `atomic.guard.test.ts` here enforces them.

The app is built from parts, smallest first (atomic design):

| Level | Where | What | Examples |
| --- | --- | --- | --- |
| atoms | `ui/atoms/` | one element, one look | `Button`, `IconButton`, `CloseButton`, `TextButton`, `RowButton`, `NavItem`, `CoverCheck`, `FilePicker`, `Chip`, `MenuItem`, `ProgressRing`, `ProgressBar`, `SectionTitle`, `StatusDot`, `LevelTag`, `Hint`, `ErrorText`, `TextInput`, `Select`, `TextArea`, `Switch`, `Checkbox`, `Radio`, `Slider`, `Cover`, `Surface` |
| molecules | `ui/molecules/` | a few atoms that always go together | `Modal`, `ModalHeader`, `Popover`, `Menu`, `SegmentedControl`, `SelectMenu`, `NumberField`, `SearchField`, `PageHeader`, `SectionHeader`, `Card`, `Notice`, `DropArea`, `EmptyState`, `TaskProgress`, `ItemRow`, `ItemText`, `ButtonRow`, `ModalFooter`, `InlineConfirm`, `ActionBar` |
| hooks | `ui/hooks/` | shared behaviour without a look | `useDropdown`, `useOutsidePress`, `useWindowDrop`; for parts only: `useEscapeToClose`, `useModalFocus` |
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

See them all at `/gallery.html` on the dev server. Their colours and sizes are
the tokens in `tokens.css` ([docs/design-system.md](../../../../docs/design-system.md)).

- **`<Button variant size pill>`**: every text button. `primary` (the one
  main action), `secondary` (default; filled on a settings card), `danger`
  (red text: Delete in a row), `destructive` (filled red: the main action
  deletes), `ghost` (no outline: Hide), `link` (underlined text in a
  sentence or status line: Retry). `size` `sm` 28px (list rows), `md` 32px,
  `lg` 36px (a dialog's or bar's main actions). `pill` for rounded ends.
  **`<ButtonLink>`** is the same look on an `<a>` (a ready download).
- **`<IconButton label variant size round active>`**: every icon-only
  button. `default` (muted, grey square on hover: toolbars), `quiet` (text
  colour, no background: the player bar), `overlay` (on a disc, over a
  cover). `size` `xs` 20px (a notice's ✕), `sm` 28px, `md` 32px. `active`
  shows it on (its menu is open; use `aria-pressed` too for a toggle).
  `variant="play"` is the filled round play/pause button (`size="lg"` 36px
  in the player bar).
  **`<IconLink>`** is the same on an `<a>`. **`<CloseButton>`** is the ✕.
- **`<RowButton highlight active>`**: a whole row or card that is one
  button (a search hit, a voice in a list, a queued book). No box of its
  own; `highlight` gives the list hover, `active` the selected background.
- **`<CoverCheck as="checkbox"|"button"|"mark">`**: the round tick on a
  book cover while selecting books.
- **`<FilePicker variant size>`**: a Button (or `variant="link"` text) that
  opens the file dialog; input props go to the hidden file input.
- **`<Hint as size>`**: the small muted help line under a setting or a
  field (`size="md"` when it stands alone). **`<ErrorText as>`**: why something
  failed: plain text behind a red dot, `role="alert"`.
- **`<TextButton truncate muted size>`**: clickable text that reads as text (a
  book title that opens the book). Underlined on hover; its size and weight
  come from where it sits, unless it stands alone: `size` `sm` or `md`.
- **`<NavItem icon selected badge>`**: a row in a side list of places (the
  sidebar, the settings categories). `aria-current="page"`, or
  `aria-selected` with `role="tab"`.
- **`<Chip selected count dashed multiple empty opens>`**: a rounded filter or choice (the
  library's shelves, a voice picker's languages and engines). `aria-pressed`,
  or `aria-selected` with `role="tab"`. `dashed` for the chip that adds or
  manages. `multiple` when several can be on together (a ✓ and a firmer fill),
  `empty` for one with nothing in it, `opens` for one that opens a menu.
- **`<SegmentedControl options value onChange kind size fill>`**: choices in
  one track (M4B | MP3, a period, Listen | Read & Listen, speed presets).
  `kind="radio"` (default, real radios) for a setting, `kind="tabs"` for
  switching what is shown. `size="sm"` in a popover row, `fill` for equal
  segments across the width. Options are `[value, label]` pairs.
- **`<TextInput size>`, `<Select size>`, `<TextArea>`**: every text box and
  dropdown. `size` `sm` 30px (a settings row), `md` 32px. `aria-invalid`
  marks one wrong. On a settings card a `<Select>` is filled.
- **`<SelectMenu label options value onChange prefix size>`**: a `<Select>` that opens
  the app's own `<Menu>`, with a ✓ at the chosen one, instead of the browser's
  list (the library's sort). For a few choices on a page. Options are
  `[value, label]` pairs in groups; a line goes between two groups. Same keys
  as a native select. `prefix` ("Sort: ") shows on the button only.
- **`<Switch checked onChange>`**: every on/off toggle (a real checkbox with
  `role="switch"`).
- **`<Checkbox checked onChange indeterminate>`**: every checkbox (square,
  filled when checked). **`<Radio>`**: a round choice in a list; for a short
  row of choices use `<SegmentedControl>`.
- **`<Slider label value min max onChange knob>`**: every range (seek,
  volume, speed, engines, a blend's amounts). `knob="always"` for a setting
  or a popover made to be dragged; children are drawn on the track (the
  buffer band). Other input props (onPointerUp, onBlur) pass through.
- **`<NumberField>`**: a number box with its unit, saved on blur or Enter.
- **`<SearchField>`**: the magnifier search box in a page header.
- **`<ProgressRing fraction doneCheck label>`**: how far something has got
  (a book being prepared). `doneCheck` turns it into a check disc when full.
- **Icons: `ui/icons/`** (`import { IconClose, PlayGlyph } from "../ui/icons"`).
  Every icon draws in **`<Icon size grid weight filled>`**, `currentColor`,
  `aria-hidden`. A new icon goes in one of its files (`app`, `small`,
  `player`, `bookmark`), never as an inline `<svg>` in a feature.
- **`<Modal>`**: every dialog. Overlay, panel, header with title and ✕,
  Escape (or `onEscape`), click beside it to close, focus moved in, kept
  in, and handed back. No `onClose` = a dialog that can't be dismissed.
  `onSubmit` makes it a form. Don't use `useEscapeToClose` or
  `useModalFocus` for a dialog yourself.
- **`<ModalHeader>`**: the header bar alone, for a panel laid out like a
  dialog (the docked voice picker).
- **`<Popover label onClose>`**: the floating card every popover sits on
  (speed, reading settings, bookmarks, search). Escape closes it and gives
  focus back. Your class places it (`top`/`right`/`width`), nothing else.
- **`<Menu label onClose>`**: a list of actions on a popover: focus on the
  checked or current item (else the first), arrows/Home/End, Escape, Tab.
  `inline` for a list inside a bigger `<Popover>`. `search` puts a search
  field at the top of a long list (focused on opening, Enter picks the first
  item; the feature filters the items); `footer` keeps items in view under it.
- **`anchor` / `align`** on `<Popover>` and `<Menu>`: placed next to that
  element (fixed, below it or above when there is more room, never clipped
  by a scrolling parent). Without it, the feature's class places it.
- **`<MenuItem onSelect icon description checked current trailing danger
  muted twoLines>`**: one row. `checked` makes it a radio choice with a ✓
  (`multiple`: any number of them).
  **`<MenuSeparator>`**, **`<MenuLabel>`** for a line and a small heading.
- **`useDropdown()`**: open state for a button that opens a menu or
  popover: `wrapRef` (holds both), `triggerRef`, `triggerProps`,
  `close(refocus)`; a press outside closes it.
- **`useOutsidePress(ref, active, fn)`**: the press-outside rule alone, when
  the open state lives elsewhere (one card menu open across the library).
- **`<Cover src size title mark>`**: every book cover: its shadow, its corners
  and the plain tile without a picture. `size` `xs` 24px to `2xl` 88px in rows,
  `hero` as high as its box, none for the full width (the library). `square`
  crops it, `lift` raises it on hover, `selected` rings it. Children lie on it
  (badges, a tick). In a feature use `components/CoverThumb`, which knows where
  a book's picture is.
- **`<ItemRow cover title meta trailing onOpen onPick>`**: a line about one
  thing in a list: cover, title over a quiet line, then its button or number.
  `onOpen` makes the title open it, `onPick` makes the whole row one button.
  `roomy` for a list that is the page (the queue), `active` for the chosen one.
  Children go under the quiet line. **`<ItemText>`** is the title and quiet
  line alone, for a table's cell.
- **`<ButtonRow align start>`**: buttons next to each other, wrapping when
  narrow. **`<ModalFooter start>`**: a dialog's last row: Cancel, then the main
  action at the right; `start` holds what belongs apart (Delete).
- **`<InlineConfirm label confirmLabel onConfirm onCancel>`**: "Are you sure?"
  in the place where it was asked. `layout="block"` puts the buttons under a
  longer text; `tone="normal"` when nothing is lost. Tests find its buttons by
  `data-confirm="yes"` and `"no"`.
- **`<ActionBar label text note>`**: the bar at the bottom of a page that says
  what is selected and what can be done with it. `asking` while it is a question.
- **`<Surface dark>`**: a box that is dark in both themes (the queue's banner):
  the colour tokens change inside it, so every part on it fits by itself. The
  background is the feature's.
- **`<PageHeader title>`**: a full page's title, tools (search, sort) as
  children at the right.
- **`<SectionTitle as size count folded onToggle>`**: the heading above a group. `lg` 20px a
  shelf, `md` 15px a section of a page, `sm` 14px a card (default), `label`
  13px muted a list in a dialog. `onToggle` makes it fold what is under it.
- **`<SectionHeader title count action>`**: a section's title with a line
  running to its action (the queue's "Completed ... Clear").
- **`<Card as rows>`**: the quiet filled box; `rows` puts a hairline between
  its children (a settings group).
- **`<Notice status action onDismiss floating>`**: one line across a page
  about something going on. `floating` lies over a text. Failure of the user's own click is `<ErrorText>`.
- **`<DropArea onFiles center>`**: where files can be dropped: a dashed frame
  that lights up under a drag. Put a `<FilePicker>` in it too.
- **`<EmptyState title action center>`**: what stands where a list or book
  would be: empty, loading (`role="status"`) or failed (`role="alert"`).
- **`<ProgressBar value label size tone>`**: a thin bar, 0 to 100; `null` is
  busy. No `label` only when the same number is next to it as text.
- **`<TaskProgress fraction label rateLabel etaS onCancel>`**: a long task: the
  bar with what it does, its speed, time left and Cancel.
- **`<StatusDot tone>`**: `ok`, `busy`, `error` or `off`, before a name.
- **`<LevelTag step>`**: how hard a word is (`N5`), over a line in the level's
  colour. `step` 1 is the easiest, 5 the hardest.
