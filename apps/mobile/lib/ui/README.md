# lib/ui: the phone app's parts

Atomic design, the same rules as the web app: `docs/ui-atomic-design.md`.
Import everything from `ui/ui.dart`. Each part has a widget test in
`test/ui_parts_test.dart`; `test/atomic_guard_test.dart` fails when a
screen builds one of these by hand.

| Level | Folder | Parts |
|---|---|---|
| tokens | `lib/theme/tokens.dart` (generated: `docs/design-system.md`), `kotoba_theme.dart` | colours, text styles, button and sheet themes |
| atoms | `atoms/` | `PlayButton`, `TouchIconButton`, `OptionButton`, `DangerTextButton`, `IconLabelButton`, `TurtleIcon`, `ProgressLine`, `Loading`, `ProgressButton`, `SampleButton`, `ownDirection` |
| molecules | `molecules/` | `NoticeBanner`, `showConfirmDialog`, `showTextInputDialog`, `showSheet`, `showFormSheet`, `showTopSheet`, `DropdownChip`, `ChoiceTile`, `showMessage` / `messageSnackBar`, `TaskProgress`, `SectionHeader`, `SectionTitle`, `GroupCard`, `ItemRow`, `ItemHeader` |

- **`PlayButton(playing, onPressed, busy, large)`**: the round filled
  play/pause button (mini player, player, the computer's remote). `busy`
  shows a spinner; `large` is the player screen's 56px one.
- **`TouchIconButton(icon, tooltip, size)`**: an icon button with a set
  touch size (48, or 44 in the player's transport row).
- **`OptionButton(selected, child)`**: one of a few full-width options,
  filled when selected (which place to continue from).
- **`DangerTextButton`**: a text button that deletes, in the error colour.
- **`IconLabelButton(icon, label, active)`**: an icon over a short label
  (the player's speed, chapters, sleep, bookmark row).
- **`TurtleIcon(active)`**: the desktop's turtle, which Material lacks.
- **`ProgressLine(value, size, label)`**: every thin bar. `size` `edge` (2,
  along a player bar), `row` (3), `task` (4). A null `value` just moves.
- **`Loading(inset)`**: the spinner while a page loads; `inset` in a list or a
  sheet.
- **`ProgressButton(value, icon, what)`**: a button in a ring that fills
  (saving a book to the phone).
- **`SampleButton(name, playing, loading)`**: hear a voice.
- **`ownDirection(text)`**: a book's title, chapter or quote for a line of the
  app's own: a Hebrew or Arabic one keeps its "!" at its end.
- **`SectionHeader(text, count, small, rule, trailing, inset)`**: every
  heading over a part of a page, with the room around it. `small` is a muted
  label over a group (settings); `rule` runs a line to `trailing` (Downloads).
  **`SectionTitle`** is the heading alone, inside a card.
- **`GroupCard(children, strong)`**: the quiet rounded box: a group of settings;
  `strong`, a shade darker, for the books being prepared.
- **`ItemRow(cover, title, meta, lines, side, trailing)`**: a book in a list:
  its cover, the title over a quiet line, what is going on, its button.
  **`ItemHeader`** is the same at the top of a sheet of actions.
- **`NoticeBanner(message, icon, isError, edgeToEdge, actionLabel)`**: a
  notice with one action; `edgeToEdge` under an app bar, otherwise an
  inset card (the player).
- **`showConfirmDialog(context, title, message, confirmLabel, destructive)`**:
  every yes/no question. True when the action was chosen; `destructive`
  paints the action red.
- **`showTextInputDialog(context, title, label, confirmLabel, initial)`**:
  asks for one line of text (a new name). Null when cancelled.
- **`showSheet(context, builder, maxHeightFactor, seeThrough, maxWidth)`**:
  every bottom sheet. Keeps clear of the system bars; `maxHeightFactor`
  caps its height; `seeThrough` leaves the page undimmed.
- **`showFormSheet(context, child)`**: a bottom sheet to type in: above the
  keyboard, and it scrolls when that leaves too little room.
- **`showTopSheet(context, builder)`**: a page that slides down from the
  top and back up when closed (the computer's books, opened from its name
  in the Library).
- **`DropdownChip(options, value, onChanged)`**: a chip that shows the
  chosen one of a few options and opens a menu of them, each with a count
  and a line about it (the Library's audio filter).
- **`ChoiceTile(title, options, value, onChanged, subtitle)`**: a settings row
  that picks one of a few: the chosen one muted at the end, a menu of them on a
  tap anywhere on the row (skip times, the theme).
- **`showMessage(context, text, actionLabel, onAction, top)`**: a brief
  message (snackbar) replacing the one before; `top` floats it at the top
  (the player). `messageSnackBar` is the same snackbar for a caller that
  holds its own `ScaffoldMessengerState`.
- **`TaskProgress(label, fraction)`**: what the computer is doing now, with a
  bar under it; without a fraction the bar just moves.
