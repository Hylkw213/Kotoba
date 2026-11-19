# kotoba.overlay

An Omarchy shell plugin (kind `service`) that shows the sentence Kotoba is
reading at the top of your screen, over other apps (a game, say) while the
Kotoba window is hidden. It is a theme-styled, click-through card below the
bar in the style of Live Captions: a translucent dark rounded panel (about 60%
of the screen wide, max 900 px, fixed width) in the system sans-serif font. The
previous sentence sits above in one dimmed line (cut on the left), the current
sentence below (up to 3 lines) with the word being spoken in the theme accent
colour and upcoming words slightly dimmer. A new sentence fades/slides in.

## How it works

With "Show text overlay on screen" on (Kotoba Settings, Reading defaults; off
by default, desktop app only), the app writes
`$XDG_RUNTIME_DIR/kotoba/now-reading.json`:

```json
{ "visible": true, "text": "The sentence.", "title": "Book title",
  "prev": "The sentence before.", "wordStart": 4, "wordEnd": 12, "updated": 1760000000000 }
```

`wordStart`/`wordEnd` are char offsets of the spoken word within `text`
(-1/-1 when unknown: no highlight). The file is rewritten per word (~3-5 Hz).

`Service.qml` watches that file (plus a 2 s re-check, since a watch can't see a
file that doesn't exist yet) and draws the card while `visible` is true.
Unparseable reads are ignored, and a visible state older than 90 s is treated
as a crashed app and hidden.

## Install

```sh
just install-overlay            # or scripts/install-omarchy-overlay.sh
omarchy-shell shell rescanPlugins
```

This symlinks the plugin into the Omarchy user plugin dir
(`~/.config/omarchy/plugins/kotoba.overlay`) and adds
`{ "id": "kotoba.overlay" }` to `plugins[]` in `~/.config/omarchy/shell.json`
(backing the file up first). Remove with
`scripts/install-omarchy-overlay.sh --uninstall`.

## Mute key

`omarchy-shell kotoba-overlay toggle` (also `show`, `hide`, `state`) hides the
overlay regardless of the app's setting. Bind it in
`~/.config/hypr/bindings.lua`, in the same style as the other bindings:

```lua
o.bind("SUPER + SHIFT + K", "Kotoba overlay", "omarchy-shell kotoba-overlay toggle")
```
