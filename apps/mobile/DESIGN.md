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

<!-- impeccable:design-map -->
Name: Kotoba Companion
Colors: primary: light-primary #1D1D1F; secondary: light-secondary-container #E8E8ED; neutral: light-surface #FFFFFF; error: light-error #B3261E; primary: dark-primary #E8E8E8 (+3 more in the sidecar)
Fonts: Roboto (headline-medium, headline-small, title-large, title-medium, title-small, body-large, body-medium, body-small, label-large, label-medium, read-along)
Type sizes: headline-medium 28px, headline-small 24px, title-large 22px, title-medium 16px, title-small 14px, body-large 16px, body-medium 14px, body-small 12px, label-large 14px, label-medium 12px (+1 more in the frontmatter)
Spacing: xs 4px, sm 8px, md 12px, lg 16px, xl 24px, xxl 32px, gutter 16px, grid-gap 12px
Radius: progress 2px, cover 4px, card-hit 8px, card 12px, group 16px, sheet 28px, scanner 28px
North Star: "The Desktop in Your Pocket"
Rules:
- The Covers-Only-Colour Rule. Chroma on screen comes from book covers and error states.
- The Role-Not-Hex Rule. Widgets use `ColorScheme` roles; hex lives only in the theme file.
- The Stock Scale Rule. Use the M3 styles above; do not invent sizes.
- The Text-Scale Rule. Grid and rail heights are computed from the active text scaler (`DocCard.extentFor`), so large system font settings never clip titles.
- The Tonal-Depth Rule. Panels and bars step up through surface containers; shadows are reserved for covers.
Elevation:
- Cover lift: 0 2px 8px
- Player cover: 0 8px 24px
- Mini-player and navigation bar: no shadow; a 2px progress line along the mini-player's top edge (onSurface at 12% track, primary fill) is the divider.
Don't:
- Don't use dynamic or seed-based colour, or add an accent colour.
- Don't add elevation, surface tint or shadows to bars, cards, sheets, dialogs or the mini-player.
- Don't override `titleTextStyle` on the AppBar theme; it would break the large collapsing title.
- Don't hard-code colours in widgets (the Continue-row progress overlay is a known exception, not a precedent).
- Don't introduce a display typeface or sizes outside the M3 scale.
- Don't signal state by colour alone; read-along keeps the 1px word underline.
Do:
- Do take every colour from a `ColorScheme` role and keep the achromatic palette in both themes.
- Do use stock M3 components (large app bar, navigation bar, chips, sheets, ListTiles) and theme them rather than building custom ones.
- Do give covers 4px corners and the soft cover shadow; leave every other surface flat.
- (+4 more)
Components (13): Docked mini-player, Settings grouped sections, Pairing, Other stock components, Cover, Doc Card, Mini-player, Play Button, Action Chip, Navigation Bar, Settings Group, Error State, Skeleton
Map: lib/theme/kotoba_theme.dart
Full: .impeccable/design-full.md (read a section when you need its detail)
