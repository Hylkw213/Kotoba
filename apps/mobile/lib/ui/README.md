# lib/ui: the phone app's parts

Atomic design, the same rules as the web app: `docs/ui-atomic-design.md`.
Import everything from `ui/ui.dart`. Each part has a widget test in
`test/ui_parts_test.dart`; `test/atomic_guard_test.dart` fails when a
screen builds one of these by hand.

| Level | Folder | Parts |
|---|---|---|
| tokens | `lib/theme/kotoba_theme.dart` | colours, text styles, button and sheet themes |
| atoms | `atoms/` | `PlayButton` |
| molecules | `molecules/` | `showConfirmDialog`, `showTextInputDialog`, `showSheet`, `showMessage` / `messageSnackBar` |

- **`PlayButton(playing, onPressed, busy, large)`**: the round filled
  play/pause button (mini player, player, the computer's remote). `busy`
  shows a spinner; `large` is the player screen's 56px one.
- **`showConfirmDialog(context, title, message, confirmLabel, destructive)`**:
  every yes/no question. True when the action was chosen; `destructive`
  paints the action red.
- **`showTextInputDialog(context, title, label, confirmLabel, initial)`**:
  asks for one line of text (a new name). Null when cancelled.
- **`showSheet(context, builder, maxHeightFactor, seeThrough, maxWidth)`**:
  every bottom sheet. Keeps clear of the system bars; `maxHeightFactor`
  caps its height; `seeThrough` leaves the page undimmed.
- **`showMessage(context, text, actionLabel, onAction, top)`**: a brief
  message (snackbar) replacing the one before; `top` floats it at the top
  (the player). `messageSnackBar` is the same snackbar for a caller that
  holds its own `ScaffoldMessengerState`.
