---
name: Kotoba Companion
description: The desktop Kotoba in your pocket. Colourless neutrals, covers as the only colour, stock Material 3 structure.
colors:
  light-primary: "#1D1D1F"
  light-on-primary: "#FFFFFF"
  light-secondary: "#48484A"
  light-tertiary: "#6E6E73"
  light-surface: "#FFFFFF"
  light-surface-container-low: "#FAFAFA"
  light-surface-container: "#F5F5F7"
  light-surface-container-high: "#EFEFF2"
  light-surface-container-highest: "#E8E8ED"
  light-secondary-container: "#E8E8ED"
  light-tertiary-container: "#EFEFF4"
  light-on-surface: "#1D1D1F"
  light-on-surface-variant: "#68686D"
  light-outline: "#8E8E93"
  light-outline-variant: "#E5E5EA"
  light-error: "#B3261E"
  light-error-container: "#F9DEDC"
  light-on-error-container: "#410E0B"
  light-inverse-surface: "#2C2C2E"
  dark-primary: "#E8E8E8"
  dark-on-primary: "#111111"
  dark-secondary: "#C7C7CC"
  dark-tertiary: "#98989D"
  dark-surface: "#1E1E1E"
  dark-surface-dim: "#181818"
  dark-surface-container-low: "#232323"
  dark-surface-container: "#2A2A2A"
  dark-surface-container-high: "#2C2C2E"
  dark-surface-container-highest: "#3A3A3C"
  dark-secondary-container: "#3A3A3C"
  dark-tertiary-container: "#2C2C2E"
  dark-on-surface: "#F5F5F7"
  dark-on-surface-variant: "#98989D"
  dark-outline: "#6E6E73"
  dark-outline-variant: "#3A3A3C"
  dark-error: "#FF6961"
  dark-error-container: "#8C1D18"
  dark-on-error-container: "#F9DEDC"
  dark-inverse-surface: "#F5F5F7"
typography:
  headline-medium:
    fontFamily: "Roboto"
    fontSize: "28px"
    fontWeight: 400
    lineHeight: "36px"
  headline-small:
    fontFamily: "Roboto"
    fontSize: "24px"
    fontWeight: 400
    lineHeight: "32px"
  title-large:
    fontFamily: "Roboto"
    fontSize: "22px"
    fontWeight: 400
    lineHeight: "28px"
  title-medium:
    fontFamily: "Roboto"
    fontSize: "16px"
    fontWeight: 500
    lineHeight: "24px"
    letterSpacing: "0.15px"
  title-small:
    fontFamily: "Roboto"
    fontSize: "14px"
    fontWeight: 500
    lineHeight: "20px"
    letterSpacing: "0.1px"
  body-large:
    fontFamily: "Roboto"
    fontSize: "16px"
    fontWeight: 400
    lineHeight: "24px"
    letterSpacing: "0.5px"
  body-medium:
    fontFamily: "Roboto"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: "20px"
    letterSpacing: "0.25px"
  body-small:
    fontFamily: "Roboto"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: "16px"
    letterSpacing: "0.4px"
  label-large:
    fontFamily: "Roboto"
    fontSize: "14px"
    fontWeight: 500
    lineHeight: "20px"
    letterSpacing: "0.1px"
  label-medium:
    fontFamily: "Roboto"
    fontSize: "12px"
    fontWeight: 500
    lineHeight: "16px"
    letterSpacing: "0.5px"
  read-along:
    fontFamily: "Roboto"
    fontSize: "16px"
    fontWeight: 400
    lineHeight: "25.6px"
rounded:
  progress: "2px"
  cover: "4px"
  card-hit: "8px"
  card: "12px"
  group: "16px"
  sheet: "28px"
  scanner: "28px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
  xxl: "32px"
  gutter: "16px"
  grid-gap: "12px"
components:
  cover:
    backgroundColor: "{colors.light-surface-container-high}"
    textColor: "{colors.light-on-surface-variant}"
    rounded: "{rounded.cover}"
    typography: "{typography.title-small}"
  doc-card:
    textColor: "{colors.light-on-surface}"
    rounded: "{rounded.card-hit}"
    typography: "{typography.title-small}"
  mini-player:
    backgroundColor: "{colors.light-surface-container-high}"
    textColor: "{colors.light-on-surface}"
    height: "62px"
    padding: "7px 4px 7px 8px"
  play-button:
    backgroundColor: "{colors.light-primary}"
    textColor: "{colors.light-on-primary}"
    size: "56px"
    rounded: "28px"
  play-button-mini:
    backgroundColor: "{colors.light-primary}"
    textColor: "{colors.light-on-primary}"
    size: "48px"
  navigation-bar:
    backgroundColor: "{colors.light-surface-container}"
    height: "72px"
  navigation-indicator:
    backgroundColor: "{colors.light-secondary-container}"
    textColor: "{colors.light-on-surface}"
  settings-group:
    backgroundColor: "{colors.light-surface-container-low}"
    rounded: "{rounded.group}"
  chip:
    backgroundColor: "{colors.light-surface-container-low}"
    textColor: "{colors.light-on-surface}"
    typography: "{typography.label-large}"
  chip-selected:
    backgroundColor: "{colors.light-secondary-container}"
  connection-banner-error:
    backgroundColor: "{colors.light-error-container}"
    textColor: "{colors.light-on-error-container}"
    padding: "8px 16px"
  bottom-sheet:
    backgroundColor: "{colors.light-surface-container-low}"
    rounded: "{rounded.sheet}"
  skeleton:
    backgroundColor: "{colors.light-surface-container-high}"
    rounded: "{rounded.cover}"
---

# Design System: Kotoba Companion

Describes the built Flutter app in `apps/mobile` (Android, Material 3). All hex values live in `lib/theme/kotoba_theme.dart`; widgets read colour roles from `ColorScheme`. The frontmatter lists light roles as the component references and both themes as colour entries; dark values are normative in the same file.

## Overview

**Creative North Star: "The Desktop in Your Pocket"**

The phone app is the desktop Kotoba carried over: the same colourless neutral palette, with book covers as the only colour on screen. It is built from stock Material 3 components (large collapsing app bar, navigation bar with a pill indicator, filled/outlined/text buttons, chips, bottom sheets, ListTiles) so it behaves like a first-class Android app. The brand is expressed through theming, not custom chrome.

The feel is quiet and utilitarian: a reading-and-listening tool that stays out of the way. Static colour only; no Material You wallpaper colours and no teal seed theme. Depth is tonal (surface-container steps plus hairline outline-variant borders); the only real shadows belong to covers.

**Key Characteristics:**
- Static, achromatic `ColorScheme`, light and dark, near-black / near-white primary.
- Roboto and the stock M3 type scale, no custom display face.
- Covers carry all the colour and the only soft shadows.
- Tonal layering via surface containers; surface tint disabled everywhere.
- Skeletons for waits; every failure names what happened and offers Try again.
- Edge-to-edge, transparent system bars with icon contrast set per theme.

## Colors

A grayscale system in cool-neutral Apple-style grays; the only chroma is error red and whatever is on a cover.

### Primary
- **Ink** (#1D1D1F light) / **Pale Ink** (#E8E8E8 dark): primary. Play buttons, filled buttons, selected switch tracks, slider and progress fill. onPrimary is white (#FFFFFF) light and #111111 dark.

### Secondary
- **Graphite** (#48484A light) / **Fog** (#C7C7CC dark): secondary text-weight role, rarely used directly.
- **Pill Gray** (#E8E8ED light, #3A3A3C dark): secondaryContainer. Navigation indicator pill and selected chip fill, with onSecondaryContainer #1D1D1F / #F5F5F7.

### Tertiary
- **Steel** (#6E6E73 light) / **Dim Steel** (#98989D dark): tertiary. Its container (#EFEFF4 light, #2C2C2E dark) is the "On your computer" resume-offer card in the full player; the `newer` badge uses tertiary fill.

### Neutral
- **Paper** (#FFFFFF) / **Charcoal** (#1E1E1E): surface and scaffold, also AppBar background.
- Surface steps light: #FAFAFA (container-low: cards, chips, sheets, settings groups), #F5F5F7 (container: navigation bar), #EFEFF2 (container-high: mini-player, dialogs, search bar, skeleton, cover placeholder), #E8E8ED (highest).
- Surface steps dark: #181818 (dim/lowest), #232323 (low), #2A2A2A (container), #2C2C2E (high), #3A3A3C (highest, also surfaceBright).
- **Text:** onSurface #1D1D1F / #F5F5F7; onSurfaceVariant (secondary text, icons) #68686D / #98989D (4.5:1 on surfaceContainerHigh).
- **Lines:** outlineVariant #E5E5EA / #3A3A3C for dividers, card and chip borders; outline #8E8E93 / #6E6E73 for switch thumbs and outlines; slider and progress inactive tracks are outline at 40%.
- **Error:** #B3261E on container #F9DEDC (text #410E0B) light; #FF6961 on #8C1D18 (text #F9DEDC) dark. Used for the "can't reach / removed" connection banner, destructive menu labels and inline errors.
- **Inverse:** snackbar background #2C2C2E light / #F5F5F7 dark.

### Named Rules
**The Covers-Only-Colour Rule.** Chroma on screen comes from book covers and error states. Never introduce an accent, seed colour or dynamic colour.
**The Role-Not-Hex Rule.** Widgets use `ColorScheme` roles; hex lives only in the theme file. Known deviation: the Continue-row cover progress bar hard-codes white fill on a black 45% track (it sits over arbitrary cover art), and the `newer` badge hard-codes 12px text.

## Typography

**Font:** Roboto (platform default on Android; bundled fallback is the system), applied to the whole M3 text theme. No display or serif face.

**Character:** Plain system type at stock M3 sizes; hierarchy comes from the scale and from onSurface vs onSurfaceVariant, not from custom weights.

### Hierarchy
- **Headline medium** (400, 28/36): the expanded title of `SliverAppBar.large` ("Library"); collapses to title large (22/28). The theme deliberately sets no titleTextStyle so this is preserved.
- **Headline small** (400, 24/32): book title in the player without text, pairing headline, dialog titles.
- **Title medium** (500, 16/24): section headers in the library ("Continue", "All books"), ErrorState titles.
- **Title small** (500, 14/20): book titles under covers (max 2 lines), mini-player title, download row titles.
- **Body large** (400, 16/24): list and step text, status headlines.
- **Body medium** (400, 14/20): descriptions, settings subtitles (in onSurfaceVariant), snackbar and dialog content.
- **Body small** (400, 12/16): author or progress line under covers, captions, in onSurfaceVariant.
- **Label large** (500, 14): chips, settings section headers (onSurfaceVariant).
- **Label medium** (500, 12): navigation labels, count badges.
- **Read-along** (body large at height 1.6, 16px): book text in the full player; headings are 700 weight at +2px.

### Named Rules
**The Stock Scale Rule.** Use the M3 styles above; do not invent sizes. Cover placeholder titles are the one local variant: title small at weight 600.
**The Text-Scale Rule.** Grid and rail heights are computed from the active text scaler (`DocCard.extentFor`), so large system font settings never clip titles.

## Layout

Single-column phone layout with a 16px side gutter. The shell is three destinations, in this order: Library (where the app opens), Downloads, Settings, as a navigation bar 72px tall with always-visible labels, on every screen size (no side rail, also on wide windows and tablets: tried and dropped). The mini-player docks above it.

- **Maximum widths:** read-along lines 680px (centred, the whole width still scrolls); pairing and settings columns 600px; the QR scanner preview 360px.

- **Library:** `SliverAppBar.large` with search, sort and upload actions (search swaps in a pinned bar with an autofocus field; under 480px tall a small app bar instead, and under 360px wide the connection dot drops the computer's name). Then a "Continue" horizontal rail of 140x210 covers (12px gaps) with a 3px progress bar under the cover (theme colours, so it shows on any cover), a two-line title and a muted "8% read" caption (body small), then an "All books" grid: 3 columns under 600px width, otherwise width/160 clamped to 4-8 columns; 12px column gap, 16px row gap, 16px gutter. Cell height is cover (1.5x width) + 8 + two title lines + 2 + one caption line + 4.
- **Offline Library:** with the computer out of reach the Library holds only the books that play (a downloaded file or saved parts), under a quiet "Offline · showing books on this phone" line: every shelf, count, search and the Continue row see only those, the "On this phone" chip is left out (it would equal "All"), and selection (for downloading) is unavailable. Listening on the phone counts there, offline or not: when the phone's position is newer than the desktop's (or the desktop has none), the percentage comes from the phone's own position over the book's timeline on the phone, so captions, shelves and Continue agree with the player. Covers of books that play offline carry a small `download_done_rounded` badge (surface circle, bottom-left). There is no separate book page: a tap opens the player. Each card ends its meta line with a quiet `more_horiz_rounded` "⋯" (18px, onSurfaceVariant, 44px touch area reaching over the end of the title) that opens the book menu: an M3 bottom sheet with a 44x66 cover and the title/author header, plus a body-small state line ("55% read · #2 in your computer's queue · On this phone"), then ListTiles (outlined-style icons) in three groups split by inset dividers (state and audio: finished, prepare, queue, download; organizing: collection, details; upkeep: re-extract, then Delete in the error colour). The entries all need the computer: offline the list is replaced by one `wifi_off_rounded` row saying so. Edit details, Add to collection and Manage collections are form sheets (outlined fields, a filled or tonal primary action, Done/Cancel as text buttons). The shelf chip row ends with a Manage / New collection ActionChip. Selection mode (long-press a book, or the Select action): the app bar holds close, the count and Select all; the mini-player and navigation bar give way to a selection action bar on surfaceContainer with four equal-width labelled actions, a 24px icon over a label-medium word (Prepare, Collection, Finished, More; 38% when nothing is selected). More (the same ⋯ as the cards) opens a sheet headed "N books selected" with the rarer bulk actions: Mark as unfinished, Remove from queue (only when a selected book is queued), then, past a divider, Re-extract text and Delete in the error colour; Delete and Re-extract ask first, as they do for one book. Prepare is the one way to get audio made: its sheet picks the voice and carries two switches, Download to this phone (on at first, remembered while the app runs) and Prepare before other books (the front of the queue), so preparing, preparing next and downloading are not three separate buttons. In the sheet, models and voices are both pick-one lists with trailing radio icons (voices keep a leading play/stop button for their sample); the book's current model and voice carry a `current` tag; the warning that audio already made will be made again with a new voice sits pinned above the switches (info icon, body medium, onSurfaceVariant), not at the end of the voice list. The book menu follows the same rule: Prepare for a book that can be prepared, Download to this phone on its own only for one the computer already has or is making. Selection badges on covers are a 2px white ring inside a 1px black 38% keyline: empty (black 12% fill) or filled with primary and a check. The meta line shows the computer's queue state ("Preparing 40%", "Up next · #2") in place of reading progress while a book is queued.
- **Spacing rhythm:** 4 / 8 / 12 / 16 / 24 / 32px. Section headers use 16px top padding; settings headers 24px top, 8px bottom. ErrorState pads 24px and caps width at 360px.
- **Touch targets:** the theme pins `MaterialTapTargetSize.padded` and standard density on every platform, so chips and icon buttons keep a 48px touch area even when drawn smaller; buttons have a 64x48 minimum size; mini-player buttons are 48px; transport skip buttons are drawn at 44px (48px touch area from the padded tap target).
- Pull to refresh on the library. System bars are transparent and edge-to-edge; navigation-bar contrast enforcement is off.

## Elevation & Depth

Tonal, not shadowed. Every M3 elevation is 0 and surfaceTint is transparent, so surfaces separate by container step (surface, container-low, container, container-high) and by 1px outlineVariant borders on cards, chips and the outlined button. Only covers lift.

### Shadow Vocabulary
- **Cover lift** (`0 2px 8px`, shadow colour at 18% alpha): covers in the grid and rail.
- **Player cover** (`0 8px 24px`, shadow colour at 28% alpha, 8px radius wrapper): the large cover in the full player.
- **Mini-player and navigation bar:** no shadow; a 2px progress line along the mini-player's top edge (onSurface at 12% track, primary fill) is the divider.

### Named Rules
**The Tonal-Depth Rule.** Panels and bars step up through surface containers; shadows are reserved for covers. Never add elevation or tint to a bar, card, sheet or dialog.

## Shapes

Quiet, mostly small radii. Covers are 4px, the signature shape, so a shelf of books reads as books. Hit and ripple areas on cards are 8px; cards are 12px with a hairline border; settings groups are 16px; bottom sheets round their top corners at 28px (with drag handle); the QR scanner preview is 28px. Progress bars are 2px; the sentence highlight in read-along is a 3px-radius rect inflated by 3px. Play buttons are circles (filled IconButtons: 56px in the player, 48px in the mini-player). The nav indicator is the stock M3 pill.

## Components

Iconography: Flutter built-in Material icons, `_rounded` for actions and selected states, `_outlined` for inactive and quiet states (navigation unselected, sleep inactive, empty states). No custom icon set and no icon font beyond Flutter's. Sizes: 24 default, 18 inside chips, 20 in the player's action row, 24-32 for transport. Contract deviation: the contract asked for Material Symbols Rounded outlined weight; the build uses the built-in `Icons.*_rounded` / `_outlined` pairs.

### Cover and title-typeset placeholder
- Image covers: 4px clip, `BoxFit.cover` in grid and rail, natural aspect (contained) in the player and the Downloads list. Decoded at the size shown.
- Placeholder when there is no cover or it has not loaded: container-high fill, 4px radius. Under 80px wide it shows a `menu_book_rounded` icon in onSurfaceVariant (45% of width, 16-72px). At 80px or wider and with a title, the title is typeset top-left on the tile in title small, weight 600, onSurfaceVariant, up to 5 lines, padding 10% of width (8-16px).

### Library grid and Continue row
Described in Layout. Cards are plain InkWell columns (8px ripple), no surface of their own: cover, title (title small, 2 lines), caption (body small, onSurfaceVariant) showing author, progress or "Preparing…" / "Could not be prepared". Section headers pair title medium with a label-medium count.

### Docked mini-player
Material container-high bar, minimum 62px (one dp short of the contract's 64), directly above the navigation bar. It appears once a book has played: a book only opened from the Library (paused) doesn't replace the one playing until it is played. Content: 2px progress line on top, 48px cover (no shadow), title (title small) over subtitle (body small, "Playing · 12:03 · Chapter"), a filled 48px play/pause circle (spinner while loading) and a close icon. Tap anywhere else opens the full player.

### Full player, read-along and action row
Opens as a 300ms ease-out-cubic route. Top: collapse chevron and overflow menu. Then a 24px-gutter title/author block, an optional shadowed natural-aspect cover, a seek slider (primary active, outline at 40% inactive, 48px touch target) with elapsed/remaining, transport: back 15, a 56px filled play circle (32px icon), forward 15 (44px buttons; no chapter buttons: Chapters is the way to another chapter, kept compact so the read-along text gets the screen). Below, one always-visible, non-wrapping action row of equal-width text buttons, each a 20px icon over a label-medium label in onSurfaceVariant (onSurface when not at its default): Speed (`speed_rounded`, label is the speed, e.g. "1.0×"), Chapters (only with chapters), Sleep (`bedtime_outlined`; `bedtime_rounded` and the countdown as label while a timer runs) and Bookmark (`bookmark_add_outlined`). With the read-along text on screen the controls fold: a 3px display-only progress line between the two times (plus a small moon and countdown while a sleep timer runs), then one row of Speed, back 15, the 56px play circle, forward 15 and an unlabelled arrow (`keyboard_arrow_up_rounded`), which unfolds the full set (seek bar, chapters, Sleep, Bookmark) over 200ms; the down arrow folds it again. Without text the full set is always shown. Scrolled away from the voice (once the book has been played since it was opened; someone who only reads never sees it), a row under the text has a tonal "Back to current" and, at the start, a close button that shrinks it to a small tonal icon button in the text's bottom end corner; it is never gone altogether, so a misclick costs nothing. Speed, Chapters and Sleep open M3 bottom sheets. With the text on screen the app bar has an "Aa" button (18px, weight 500, onSurfaceVariant, never scaled) that opens the reading sheet: text size (80 to 200% in steps of 10, on top of Android's own font size), line spacing (1.4, 1.6, 2.0), font (Roboto or Android's serif), theme (for the whole app; also in Settings), sentence and word highlight on/off, strength and Reset. The sheet takes at most half the screen and has no scrim, so each change shows in the text above it; choices are ChoiceChips without a checkmark that wrap under their label at large text. The app bar's title is the voice: a text button (`record_voice_over_outlined`, 18px, and the voice's name or "Phone voice"), left out for audiobook files. It opens the voice sheet: "Ready on this phone" (the saved voice with its amount, then Android's voices, at most four until "Show all"), then "Needs your computer", a collapsed ExpansionTile. Voices are the Prepare sheet's pick-one rows plus a star for favourites; a voice on its way (asked for, or being downloaded) is one row above both sections. A sample that can't play now has no play button, and nothing in the sheet is an error state for being offline. Show/Hide text is a view setting and lives in the ⋮ menu, first, above the book actions. Read-along fills the space between the title block and the controls (a 260px pane only in the short-screen layout, where the whole player scrolls): body large at 1.6 line height, lines at most 680px, the current sentence tinted onSurface at 9% (dark) or 11% (light) and the current word marked with a 1px underline (a shape cue, not only colour); strength Subtle is 5% / 6% with a fainter underline, Strong is the outline role (at least 3:1 with the page) with a 3px onSurface underline; a paragraph taller than 60% of the pane is followed by its spoken line; a "locate" button with `my_location_rounded` returns to the playing text after the user scrolls. Auto-follow animates 300ms ease-out (instant with Remove animations) and scrolls the text pane only, never the page around it. Banners above the player (resume offer in tertiaryContainer, 12px-radius card; streaming status) use inline cards, not snackbars; when playback goes past parts not saved on the phone, the status banner says so for 6 seconds.

### Settings grouped sections
Settings is one screen that never scrolls at normal text size: the computer's row, then one group of Listening, Saved words (only when learning a language), Theme and About, each with a leading icon and no subtitle unless it has news (a new version on About). **A new setting goes on the page it belongs to, never on this screen**, and what another tab already shows (the space used, downloads pausing: Downloads) isn't repeated. The computer's row has its name and connection, with Reconnect at the end while there is none, otherwise a chevron to its page: pair again, certificate fingerprint, forget. Listening holds the switches, phone voice and listening time; About the version, updates and privacy policy. At the end of a row there is one kind of thing: a switch, the chosen value with `unfold_more_rounded` (`ChoiceTile`, a menu from the whole row), a chevron for a page, `open_in_new_rounded` for something outside the app, or an icon button. A setting shared with the computer says so only while a change is still waiting to be sent.

Labels in label large / onSurfaceVariant (in line with the rows' text, 24 top, 8 bottom), then a group: a 16px-radius Material on surfaceContainerLow, clip antialiased, ListTiles inside with onSurfaceVariant subtitles and icons. Destructive actions (forget/unpair) use `link_off_rounded` and error-coloured text.

### Pairing
Centred flow on surface (vertically too, in a column of at most 600px): large `qr_code_scanner_rounded` icon, headline small title, numbered steps in body large, a filled "Scan code" button (full M3 button, 64x48 min), a square scanner preview (at most 360px) clipped to 28px, a paste-link fallback, inline errors in the error colour, and an ErrorState with `no_photography_outlined` when the camera is unavailable.

### Skeleton and error states
Skeleton: container-high boxes (4px radius; lines use half-height radius; covers 1:1.5) that pulse to container-highest over 1400ms, reverse-repeating; static when the OS disables animations or uses accessible navigation; excluded from semantics. ErrorState: 32px onSurfaceVariant icon, title medium, body medium message in onSurfaceVariant, filled "Try again" button, optional secondary action and text button, centred with 24px padding, 360px max width. Connection banner: only when this phone was removed on the computer (revoked): a full-width errorContainer strip with a Pair text button. Connecting and searching are silent (Settings shows the status; the app bars show a small dot while connected); offline, the Library says so in its quiet offline line.

### System bars and launcher icon
Status and navigation bars are transparent (`kotobaOverlayStyle`): dark icons on light, light icons on dark, nav-bar contrast enforcement off, on both the Flutter and Android theme layers. The window background follows the theme (launch splash uses the OS background colour on API 21+). Launcher icon: adaptive, Material `menu_book` rounded glyph (Apache-2.0) in #F5F5F7 centred in the safe zone on a #1E1E1E background, with a monochrome layer for themed icons and an `ic_stat_kotoba` notification glyph.

### Other stock components
Switch: primary track and onPrimary thumb when on, outlined highest-container track when off; disabled switches fade to M3's 38% / 12%. Dialogs: container-high, headline small title. Snackbars: floating, inverse surface. Search bar: container-high, no elevation. Filled / outlined / text buttons share a 64x48 minimum size.

## Do's and Don'ts

### Do:
- **Do** take every colour from a `ColorScheme` role and keep the achromatic palette in both themes.
- **Do** use stock M3 components (large app bar, navigation bar, chips, sheets, ListTiles) and theme them rather than building custom ones.
- **Do** give covers 4px corners and the soft cover shadow; leave every other surface flat.
- **Do** show a skeleton for every wait and an ErrorState with "Try again" for every failure, saying what happened.
- **Do** pair a `_rounded` icon for active actions with an `_outlined` one for quiet states.
- **Do** compute list and grid extents from the text scaler and honour reduced-motion settings.
- **Do** keep 48px minimum touch targets and the 16px gutter.

### Don't:
- **Don't** use dynamic or seed-based colour, or add an accent colour.
- **Don't** add elevation, surface tint or shadows to bars, cards, sheets, dialogs or the mini-player.
- **Don't** override `titleTextStyle` on the AppBar theme; it would break the large collapsing title.
- **Don't** hard-code colours in widgets (the Continue-row progress overlay is a known exception, not a precedent).
- **Don't** introduce a display typeface or sizes outside the M3 scale.
- **Don't** signal state by colour alone; read-along keeps the 1px word underline.
