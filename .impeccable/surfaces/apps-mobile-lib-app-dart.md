---
version: 1
slug: "apps-mobile-lib-app-dart"
primary_target: "apps/mobile/lib/app.dart"
related_targets: []
---

# Surface: Kotoba phone companion (apps/mobile, Flutter, Android)

Scope: restyle every phone screen (library, book, downloads, pairing,
settings, full player + read-along, mini-player) to the desktop's look,
plus loading and error states. No new features in this pass (word-click,
a chapters sheet and audio modes are out of scope). Mode: Operate.
Platform: android (Material 3 governs structure, navigation and
interaction; the brand is expressed through theming).

## Direction contract

THESIS: the phone app is the desktop Kotoba in your pocket. It uses the same colourless neutral palette with the covers as the only colour, and it is built from stock Material 3 components so it behaves like a first-class Android app (Spotify/Audible-on-Android level of craft). It refuses the teal-sage seed theme and Material You wallpaper colours.

OWN-WORLD: a static ColorScheme instead of dynamic colour. Dark: surface #1E1E1E, surfaceContainerLow #232323, surfaceContainer #2A2A2A, surfaceContainerHigh #2C2C2E, outlineVariant #3A3A3C, onSurface #F5F5F7, onSurfaceVariant #98989D, primary #E8E8E8, onPrimary #111111, secondaryContainer #3A3A3C, onSecondaryContainer #F5F5F7. Light: surface #FFFFFF, surfaceContainerLow #FAFAFA, surfaceContainer #F5F5F7, outlineVariant #E5E5EA, onSurface #1D1D1F, onSurfaceVariant #6E6E73, primary #1D1D1F, onPrimary #FFFFFF, secondaryContainer #E8E8ED. Error uses Material's red roles. Roboto with the M3 type scale. Covers have 4dp corners and a soft shadow. Icons are Material Symbols Rounded, outlined weight. The play button is a filled circle in primary/onPrimary.

STORY: open the app and see the library as a cover grid. Tap a book to open its page; tap play and the mini-player appears above the navigation bar. Tap the mini-player for the full player with read-along. Every wait shows a skeleton of what is coming; every failure says what happened and offers Try again.

FIRST VIEWPORT: a top app bar with "Library" as a large title and search; a "Continue" row of covers with thin progress bars; then an "All books" grid of 3 columns on a phone, with title (titleSmall) and author or progress (bodySmall) under each cover. Navigation bar at the bottom (Library, Downloads, Settings) with a pill indicator in secondaryContainer. The mini-player (64dp, surfaceContainerHigh, cover 48, title + chapter, play/pause, a 2dp progress line along its top) docks above the navigation bar.

FORM: category standard (canon), carried over from the desktop decision (PRODUCT.md standing preference). seed: none (unavailable)

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
