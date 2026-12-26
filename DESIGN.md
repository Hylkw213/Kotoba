---
name: Kotoba
description: Your own books, read aloud on your own machine. A quiet grey shelf where the covers are the colour.
colors:
  page-dark: "#1e1e1e"
  sidebar-dark: "#2a2a2a"
  player-dark: "#181818"
  raised-dark: "#2c2c2e"
  selected-dark: "#3a3a3c"
  hairline-dark: "#3a3a3c"
  ink-dark: "#f5f5f7"
  ink-muted-dark: "#98989d"
  accent-dark: "#e8e8e8"
  track-dark: "#4d4d4d"
  play-dark: "#ffffff"
  on-play-dark: "#111111"
  danger-dark: "#ff6961"
  ready-dark: "#67c587"
  page-light: "#ffffff"
  sidebar-light: "#f5f5f7"
  player-light: "#fafafa"
  raised-light: "#ffffff"
  selected-light: "#e8e8ed"
  hairline-light: "#e5e5ea"
  ink-light: "#1d1d1f"
  ink-muted-light: "#6e6e73"
  accent-light: "#1d1d1f"
  track-light: "#d1d1d6"
  play-light: "#1d1d1f"
  on-play-light: "#ffffff"
  danger-light: "#c62828"
  ready-light: "#2e7d4f"
typography:
  page-title:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, system-ui, sans-serif"
    fontSize: "28px"
    fontWeight: 700
    lineHeight: 1.15
    letterSpacing: "-0.02em"
  section:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, system-ui, sans-serif"
    fontSize: "20px"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "-0.01em"
  brand:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, system-ui, sans-serif"
    fontSize: "17px"
    fontWeight: 700
    letterSpacing: "-0.01em"
  title:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, system-ui, sans-serif"
    fontSize: "14px"
    fontWeight: 600
    lineHeight: 1.3
  body:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 400
  meta:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 400
  label:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 600
  time:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, system-ui, sans-serif"
    fontSize: "11px"
    lineHeight: "16px"
    fontFeature: "tnum"
  reading:
    fontFamily: "Georgia, Iowan Old Style, Palatino Linotype, Book Antiqua, serif"
    fontSize: "19px"
    fontWeight: 400
    lineHeight: 1.65
rounded:
  hairline: "2px"
  cover: "4px"
  control: "6px"
  item: "8px"
  popover: "10px"
  surface: "12px"
  pill: "999px"
  round: "50%"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "28px"
  page: "32px"
components:
  sidebar:
    backgroundColor: "{colors.sidebar-dark}"
    width: "216px"
    padding: "22px 10px"
  nav-item:
    textColor: "{colors.ink-dark}"
    typography: "{typography.title}"
    rounded: "{rounded.item}"
    height: "32px"
    padding: "0 10px"
  nav-item-hover:
    backgroundColor: "{colors.raised-dark}"
  nav-item-active:
    backgroundColor: "{colors.selected-dark}"
  search-field:
    backgroundColor: "{colors.raised-dark}"
    textColor: "{colors.ink-muted-dark}"
    rounded: "{rounded.item}"
    height: "32px"
    width: "232px"
    padding: "0 10px"
  cover:
    backgroundColor: "{colors.raised-dark}"
    rounded: "{rounded.cover}"
    width: "140px"
  player-bar:
    backgroundColor: "{colors.player-dark}"
    textColor: "{colors.ink-dark}"
    typography: "{typography.meta}"
    height: "88px"
    padding: "0 16px"
  button-play:
    backgroundColor: "{colors.play-dark}"
    textColor: "{colors.on-play-dark}"
    rounded: "{rounded.round}"
    size: "36px"
  button-icon:
    textColor: "{colors.ink-muted-dark}"
    rounded: "{rounded.round}"
    size: "32px"
  button-icon-hover:
    textColor: "{colors.ink-dark}"
  button-soft:
    textColor: "{colors.ink-dark}"
    typography: "{typography.body}"
    rounded: "7px"
    height: "30px"
    padding: "0 12px"
  button-soft-hover:
    backgroundColor: "{colors.selected-dark}"
  progress-track:
    backgroundColor: "{colors.track-dark}"
    rounded: "{rounded.hairline}"
    height: "4px"
  popover:
    backgroundColor: "{colors.raised-dark}"
    rounded: "{rounded.popover}"
    padding: "6px"
  modal:
    backgroundColor: "{colors.raised-dark}"
    rounded: "{rounded.surface}"
    width: "24rem"
  toast:
    backgroundColor: "{colors.ink-dark}"
    textColor: "{colors.page-dark}"
    rounded: "{rounded.surface}"
    padding: "10px 10px 10px 16px"
---

# Design System: Kotoba

<!-- impeccable:design-map -->
Name: Kotoba
Colors: primary: accent-dark #e8e8e8; neutral: page-dark #1e1e1e; status: danger-dark #ff6961; primary: play-dark #ffffff; primary: on-play-dark #111111; primary: accent-light #1d1d1f (+22 more in the sidecar)
Fonts: -apple-system (page-title, section, brand, title, body, meta, label, time); Georgia (reading)
Type sizes: page-title 28px, section 20px, brand 17px, title 14px, body 13px, meta 12px, label 12px, time 11px, reading 19px
Spacing: xs 4px, sm 8px, md 12px, lg 16px, xl 28px, page 32px
Radius: hairline 2px, cover 4px, control 6px, item 8px, popover 10px, surface 12px, pill 999px, round 50%
North Star: "The Quiet Shelf"
Rules:
- The Both Themes Rule. Every colour exists in dark and light.
- The Covers Are the Colour Rule. Chrome stays in the grey ladder so covers carry the hue.
Elevation:
- Cover: 0 2px 8px rgba(0,0,0,0.35)
- Popover: 0 8px 28px rgba(0,0,0,0.35), 0 2px 6px rgba(0,0,0,0.2)
- Modal: 0 20px 60px rgba(0,0,0,0.45)
- Toast: 0 6px 20px rgba(0,0,0,0.28)
- Hairline ring: inset 0 0 0 1px var(--border)
Don't:
- Don't hard-code a hex value in a component rule or widget; read a token or role.
- Don't ship an animation without its reduced-motion fallback.
- Don't put a large coloured surface in the chrome; colour belongs to covers and small status marks.
- Don't add drop shadows to cards, rows or panels that sit on the page; use a Hairline.
- Don't turn on dynamic (wallpaper) colour or a seed-colour theme on the phone.
- Don't add font sizes between the existing steps (11, 12, 13, 14, 17, 20, 28px).
Do:
- Do add every new colour to both themes: a custom property in `:root` and in the dark block on the desktop, a role in both `ColorScheme`s on the phone.
- Do give every transition and animation a `prefers-reduced-motion: reduce` fallback (usually `transition: none` or `animation: none`), as the 11 existing blocks do.
- Do keep interface motion short: 120ms ease-out for hover colour, 150 to 220ms for small movements, `cubic-bezier(0.16, 1, 0.3, 1)` or `cubic-bezier(0.22, 1, 0.36, 1)` for things that enter.
- Do separate areas with 1px Hairlines and tonal steps; keep shadows for covers and floating layers.
- Do use tabular figures for times, counts and progress numbers.
- Do keep the player bar's three zones and the play button at the centre of the centre zone.
- (+1 more)
Components (16): Sidebar navigation, Book cover tile, Player bar, Inputs and search, Buttons, Popovers and modals, Toast, Read-along highlight (signature), Focus, Play Button, Icon Button, Soft Button, Nav Item, Search Field, Book Cover Tile, Progress Track
Map: apps/web
Map: apps/mobile
Map: apps/mobile/lib/theme/kotoba_theme.dart
Full: .impeccable/design-full.md (read a section when you need its detail)
