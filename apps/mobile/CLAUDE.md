# apps/mobile: building UI

The phone app follows the same **atomic design** rules as the web app:
read `docs/ui-atomic-design.md` before adding or changing anything on
screen.

- Shared parts go in `lib/ui/atoms/` and `lib/ui/molecules/`, exported from
  `lib/ui/ui.dart`, listed in `lib/ui/README.md`. Screens (`lib/screens/`,
  `lib/player/`, `lib/widgets/`) are organisms built from them.
- Colours only from `Theme.of(context).colorScheme`, text styles from the
  theme; hex values live only in `lib/theme/kotoba_theme.dart`.
- No `showDialog` + `AlertDialog`, bare `showModalBottomSheet`, ad hoc
  `ButtonStyle` or one-off `SnackBar` in a screen: use (or add) the part in
  `lib/ui/` -- `showConfirmDialog`, `showTextInputDialog`, `showSheet`,
  `showMessage`/`messageSnackBar`, `NoticeBanner`, `PlayButton` and the
  buttons in `lib/ui/atoms/buttons.dart` -- and move every existing
  copy to it in the same change. `test/atomic_guard_test.dart` fails on
  copies.
- Parts take parameters, not app data (no stores, api or models inside
  `lib/ui/`), and each has a widget test.

Corners come from `Radii` in `lib/theme/tokens.dart`, colours from the theme.
`tokens.dart` is generated from the web's `tokens.css`: never edit it, see
`docs/design-system.md`.

Files never import each other in a circle, and only screens (and `app.dart`)
import `lib/screens/`: `test/import_guard_test.dart` checks both. What screens
share is lower down: `Deps` in `lib/deps.dart`, the open tab in
`lib/state/home_tab.dart`; otherwise hand a part a callback.
