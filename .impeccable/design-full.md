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

## Overview

**Creative North Star: "The Quiet Shelf"**

Kotoba is a grey shelf with colourful books on it. The chrome is a run of near-neutral greys, the accent is itself grey or white, and the only real colour on screen comes from the book covers and, when a book plays, the sentence being read. Everything else steps back. The app should feel like a library app the visitor already knows (the desktop players of Apple Music, Spotify or Audible) built at that level of craft, so that every action is one they have done before and the attention goes to the book.

Character comes from precision rather than decoration: a real type scale on the system font, hairline separators instead of boxes, 1.6px stroke icons, covers with a soft shadow, and one bright control, the round play button. Kotoba refuses themed chrome: no brand colour washes, no gradients behind the shell, no Material You wallpaper colours on the phone. Dark and light themes follow the same rules and switch with the system.

The desktop app (`apps/web`, loaded by Electron) and the Android phone app (`apps/mobile`, Flutter) share one palette. The phone expresses it through a static Material 3 `ColorScheme` and stock Material components, so it behaves like a native Android app while looking like the desktop one.

**Key Characteristics:**
- Neutral greys for every surface; covers are the colour.
- A colourless accent: `#e8e8e8` on dark, `#1d1d1f` on light.
- System UI type with a real scale; a serif only where the user reads a book.
- Flat surfaces separated by 1px hairlines; shadows only on covers and floating layers.
- One persistent player bar, three zones, the round play button at its centre.

## Colors

A ladder of near-neutral greys with a faint cool cast, a colourless accent, and two quiet status colours.

### Primary
- **Bright Play** (`#ffffff` dark / `#1d1d1f` light): the fill of the play/pause button, the strongest mark on screen. Its glyph is **On-Play** (`#111111` / `#ffffff`).
- **Silver Accent** (`#e8e8e8` dark / `#1d1d1f` light): progress fills, checked switches, the active nav icon, focus on the panel divider. It is grey on purpose.

### Neutral
- **Page** (`#1e1e1e` / `#ffffff`): the main content area (`--bg`).
- **Sidebar** (`#2a2a2a` / `#f5f5f7`): the navigation column and the PDF page-view backdrop (`--bg-sidebar`).
- **Player Floor** (`#181818` / `#fafafa`): the docked player bar, the deepest surface in dark (`--bg-player`).
- **Raised** (`#2c2c2e` / `#ffffff`): popovers, modals, inputs, cover placeholders, nav hover (`--bg-raised`).
- **Selected** (`#3a3a3c` / `#e8e8ed`): the active nav item, soft-button hover (`--bg-selected`).
- **Hairline** (`#3a3a3c` / `#e5e5ea`): every border and separator, and scrollbar thumbs (`--border`).
- **Ink** (`#f5f5f7` / `#1d1d1f`) and **Muted Ink** (`#98989d` / `#6e6e73`): primary text, and meta, section labels, idle icons and times (`--text`, `--text-muted`).
- **Track** (`#4d4d4d` / `#d1d1d6`): the unfilled part of seek, volume and progress bars (`--track`).

### Status
- **Danger** (`#ff6961` / `#c62828`): failures and destructive actions (`--danger`, `--badge-failed`).
- **Ready Green** (`#67c587` / `#2e7d4f`): the "ready" badge only (`--badge-ready`).

### Phone mapping
The Flutter theme (`apps/mobile/lib/theme/kotoba_theme.dart`) holds the same neutrals as `ColorScheme` roles: `surface` = Page, `surfaceContainer` = Sidebar, `surfaceContainerHigh` = Raised, `outlineVariant` = Hairline, `onSurface` = Ink, `primary` = Silver Accent, `secondaryContainer` = Selected (the navigation pill). It adds `surfaceContainerLow` (`#232323` / `#fafafa`) for cards and sheets, uses `#68686d` for light `onSurfaceVariant` so it keeps 4.5:1 on `surfaceContainerHigh`, and takes Material's red roles for errors. All hex values live in that one file; widgets read roles.

### Named Rules
**The Both Themes Rule.** Every colour exists in dark and light. On the desktop a new colour is a CSS custom property set in `:root` and again in the `prefers-color-scheme: dark` block of `styles.css`; on the phone it is a role in both `ColorScheme`s. A hard-coded hex in a component rule is a bug.

**The Covers Are the Colour Rule.** Chrome stays in the grey ladder so covers carry the hue. Status colours mark state on a small badge or a line of text, never a large surface.

## Typography

**UI Font:** the system stack (`-apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif`, `--font-ui`) on the desktop; Roboto with the Material 3 type scale on the phone. It reads as the platform itself.
**Reading Font:** Georgia and its relatives (`--font-serif`) for the book text in the reader and for bookmark excerpts. The reader also offers sans and OpenDyslexic.

### Hierarchy
- **Page title** (700, 28px, 1.15, -0.02em): one per page ("Library", "Settings").
- **Section** (700, 20px, 1.2, -0.01em): rows such as "Continue" and "All books".
- **Brand** (700, 17px, -0.01em): the "Kotoba" word at the top of the sidebar.
- **Title** (600, 14px, 1.3): book titles under covers, the player's title, nav items (400 idle, 600 active).
- **Body** (400, 13px): the workhorse for lists, settings, menus and inputs.
- **Meta** (400, 12px): authors, secondary lines, the player bar's base size.
- **Label** (600, 12px, Muted Ink): sidebar section headers ("Library", "Other").
- **Time** (11px, 16px line, tabular figures): elapsed and remaining time. Every `<time>` and `.tabular` uses tabular numbers.
- **Reading** (400, 19px × reader scale, 1.65, measure 68ch): book text. Headings inside the book switch to the UI font at 600.

The scale is tight at the small end (11 to 14px) because this is a dense tool. Don't add sizes between existing steps; 12.5px and 13.5px occur in the code but are drift, not new steps.

## Layout

The desktop shell is a row: a 216px sidebar (hideable, animating its width), a 5px draggable panel divider with a 1px visible line, and the main view with 32px padding. A full-width 88px player bar docks at the bottom; the layout stops above it via `--library-player-h`.

The library page is a page header (title and a 232px search field, 28px below it), a horizontally scrolling Continue row, then an auto-fill grid of covers (`minmax(--cover-w − 12px, 1fr)`, 28px gaps). `--cover-w` is 140px, 120px on narrow windows. The reader is a centred text column, 56px top and 64px bottom padding.

Spacing follows a 4px rhythm with 8, 12, 16, 28 and 32 as the common steps. The main breakpoint is 720px (six rules); others between 520px and 1150px fix single components. `hover: none` hides hover-only affordances on touch.

The player bar is a three-column grid (`minmax(120px, 1fr) minmax(min-content, 1.6fr) minmax(max-content, 1fr)`): the sides share the remaining width equally so the transport stays centred.

On the phone: a large-title top app bar, a 3-column cover grid, a 72dp navigation bar (Library, Downloads, Settings), and a mini-player docked above it. Touch targets are at least 48dp (buttons 64×48).

## Elevation & Depth

Surfaces are flat. Depth comes from tonal steps (Player Floor → Page → Sidebar → Raised) and 1px hairlines. Shadows appear only on covers and on layers that float above the page.

### Shadow Vocabulary
- **Cover** (`0 2px 8px rgba(0,0,0,0.35)` dark, `0.12` light; `--cover-shadow`): every book cover.
- **Popover** (`0 8px 28px rgba(0,0,0,0.35), 0 2px 6px rgba(0,0,0,0.2)`): chapter, audio-mode and reading-settings menus.
- **Modal** (`0 20px 60px rgba(0,0,0,0.45)`): dialogs such as Settings.
- **Toast** (`0 6px 20px rgba(0,0,0,0.28)`): the inverted toast.
- **Hairline ring** (`inset 0 0 0 1px var(--border)`): outlines a tile without adding depth.

On the phone, every Material surface sets `elevation: 0` and a clear `surfaceTintColor`; cards use an `outlineVariant` border instead.

## Shapes

Small, consistent radii that grow with the size of the thing: hairline bars 2px, covers 4px (4dp on the phone), inputs 6px, rows and nav items 8px, popovers 10px, modals, toasts and phone cards 12px, the phone's bottom sheet 28px at the top. Fully round for the play button, icon buttons and avatars; pill (999px) for scrollbar thumbs and chips.

Covers sit in a 2:3 frame. Icons are simple 1.6px strokes on the desktop and Material Symbols Rounded (outlined) on the phone.

## Components

### Sidebar navigation
*A quiet column the eye skips until it is needed.* 216px wide on Sidebar, 22px × 10px padding, a 1px Hairline on its right. The brand sits at the top; Label-style section headers group the items. **Nav items** are 32px tall, 8px radius, 10px horizontal padding, 10px gap between icon and text. Idle icons are Muted Ink; hover fills Raised; active fills Selected, sets weight 600 and turns the icon Silver Accent. The background changes in 120ms ease-out.

### Book cover tile
*The colour of the app.* A 2:3 cover at 4px radius with the cover shadow, Raised behind it while the image loads. Title (Title style, one line, ellipsis) and author or progress (Meta, Muted Ink) sit 8px below. A menu button appears top right on hover or focus. In the Continue row a 4px progress bar runs under the cover.

### Player bar
*The one thing always there.* 88px, Player Floor, 1px Hairline on top, 16px gap between zones. Left: a 56px cover, title, author and a bookmark button. Centre: previous chapter, back 15s, the play button, forward 15s, next chapter (16px apart), over a row of elapsed time, the seek track and remaining time. Right: speed, chapters, sleep timer, volume. **Icon buttons** are 32px round, Muted Ink, Ink on hover or when active (120ms). The **play button** is a 36px Bright Play circle with an On-Play glyph; it grows to 1.06 on hover, presses to 0.97, and dims to 45% opacity when nothing is loaded. **Tracks** are 4px at 2px radius in Track, filled with Silver Accent, inside a 16px-tall hit area.

On the phone the **mini-player** is 64dp on `surfaceContainerHigh`: a 48dp cover, title and chapter, play/pause, and a 2dp progress line along its top. Tapping it opens the full player with read-along.

### Inputs and search
Plain inputs, selects and textareas take Raised, Ink, a 1px Hairline and 6px radius, so the browser's white controls never appear in dark. The **search field** is 32px tall, 232px wide, 8px radius, with a Muted Ink magnifier; focus draws a 2px focus outline around the whole field.

### Buttons
There is no global button class; buttons are styled where they live. The patterns that repeat:
- **Soft button** (dialogs and settings): 30px tall, 12px padding, 7px radius, no border, filled with Ink at 10%, weight 500; hover fills Selected.
- **Icon button**: round, transparent, Muted Ink turning Ink on hover.
- **Play button**: the only Bright Play fill, as above.
On the phone, FilledButton uses primary/onPrimary, Outlined and Text buttons use onSurface with an outlineVariant border, all at least 64×48.

### Popovers and modals
**Popovers** (chapters, audio mode, reading settings) open 8px below their trigger: Raised, 1px Hairline, 10px radius, 6px padding, 2px gap between 8px-radius rows, the popover shadow. **Modals** are 24rem wide, Raised, 12px radius, a Hairline border and the modal shadow, capped at 85vh.

### Toast
An inverted bar: Ink background with Page-coloured text, 12px radius, 14px text, an optional action button, sliding in over 180ms (`cubic-bezier(0.16, 1, 0.3, 1)`). On the phone, a floating SnackBar on `inverseSurface`.

### Read-along highlight (signature)
*The second source of colour, made of contrast instead of hue.* The sentence being read gets a soft fill (Ink at 6% light, 9% dark) and the current word a 1px Muted Ink underline, so the highlight never relies on tint alone. The reader's settings offer **subtle** (3.5% / 5%) and **strong** (`#8f8f93` / `#6e6e72` behind full-strength text, at least 3:1 against the page, with a 3px Ink underline on the word). The phone uses the same three strengths (`sentenceHighlight`, `wordHighlight`).

### Focus
Every focusable element shows a 2px outline in `--focus` (black at 45% on light, white at 55% on dark) 2px outside it. Never remove it without putting an equal ring in its place.

## Do's and Don'ts

### Do:
- **Do** add every new colour to both themes: a custom property in `:root` and in the dark block on the desktop, a role in both `ColorScheme`s on the phone.
- **Do** give every transition and animation a `prefers-reduced-motion: reduce` fallback (usually `transition: none` or `animation: none`), as the 11 existing blocks do.
- **Do** keep interface motion short: 120ms ease-out for hover colour, 150 to 220ms for small movements, `cubic-bezier(0.16, 1, 0.3, 1)` or `cubic-bezier(0.22, 1, 0.36, 1)` for things that enter.
- **Do** separate areas with 1px Hairlines and tonal steps; keep shadows for covers and floating layers.
- **Do** use tabular figures for times, counts and progress numbers.
- **Do** keep the player bar's three zones and the play button at the centre of the centre zone.
- **Do** use stock Material 3 components on the phone and theme them, rather than drawing custom ones.

### Don't:
- **Don't** hard-code a hex value in a component rule or widget; read a token or role.
- **Don't** ship an animation without its reduced-motion fallback.
- **Don't** put a large coloured surface in the chrome; colour belongs to covers and small status marks.
- **Don't** add drop shadows to cards, rows or panels that sit on the page; use a Hairline.
- **Don't** turn on dynamic (wallpaper) colour or a seed-colour theme on the phone.
- **Don't** add font sizes between the existing steps (11, 12, 13, 14, 17, 20, 28px).
