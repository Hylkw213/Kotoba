---
version: 1
slug: "apps-web-src-app-tsx"
primary_target: "apps/web/src/App.tsx"
related_targets: []
---

# Surface: Kotoba app shell (library + player)

Scope: the whole apps/web shell (library and player first, then the
reader, settings and panels). Mode: Operate. Build path: code-led.
Chosen sketch: .impeccable/mocks/decision/final.html (the standing exit,
category standard, refined over 7 rounds with the user).

## Direction contract

THESIS: Kotoba is a library app that is already familiar: Apple Music, Spotify or Audible on the desktop, executed at their craft level. It refuses themed chrome. Character comes from precision, and the covers are the only colour.

OWN-WORLD: dark-first neutral greys (content #1E1E1E, sidebar #2A2A2A, player #181818, ink #F5F5F7, secondary #98989D, separators #3A3A3C). The accent is colourless (#E8E8E8 fills, white round play button). Type is the system UI stack with a real scale (28 page title, 20 section, 14/600 titles, 12-13 meta). Icons are simple 1.6px strokes. Covers are uncropped, 2-4px radius, with a soft shadow. Light theme follows the same rules.

STORY: open the app, see Continue and then All books, click a cover, and it plays. Glance back from a half-width tile and the player bar says what's playing and where. Every action is one the user already knows from those apps.

FIRST VIEWPORT: sidebar (Kotoba; Library: All, On phone; Other: Settings, Trash). Main: "Library" title + search, Continue row with progress, All books grid. The player is a full-width 88px bottom bar in three zones: left cover 56 + title + author + bookmark; centre previous chapter / back 15 / white 36px play-pause / forward 15 / next chapter over the elapsed, track and remaining-time row; right speed, chapters, sleep, volume.

FORM: category standard (canon), chosen as the standing exit after three rolls. seed:fdb5606a150e55c8

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## Open decisions
- Where "Making audio" (generation queue) status lives now that the
  sidebar item is gone (critique P1: slow work must stay visible).
- How Documents / Downloads / Generation / Phone / Trash fold into All + On phone.
- Light-theme values; the reader view; settings dialog restyle.
