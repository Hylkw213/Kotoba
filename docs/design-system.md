# The design system

Three layers, each made only from the one before it:

1. **Tokens**: every colour, text size, weight, space, corner, shadow and
   layer. One file: `apps/web/src/ui/tokens.css`.
2. **Parts** (atoms and molecules): `apps/web/src/ui/`, `apps/mobile/lib/ui/`.
   The rules are in [ui-atomic-design.md](ui-atomic-design.md), the lists in
   each folder's `README.md`.
3. **Features and pages**: parts, placed.

## See it

Open **`/gallery.html`** on the web dev server: every part in every variant,
every icon and every token, in your system's light or dark theme. From the hub:
`http://<worktree>.localhost:7000/gallery.html`. It isn't in the built app. A
part missing from it (`src/gallery/Gallery.tsx`) fails the guard test. The
phone's parts aren't in it.

## Tokens

CSS outside `tokens.css` never writes a raw value for these; the guard test
says which token to use.

| What | Tokens | Notes |
| --- | --- | --- |
| Colour | `--bg*`, `--fill*`, `--border`, `--hairline`, `--text*`, `--accent`, `--play-*`, `--danger`, `--badge-*`, ... | Named by use, not by look. Neutral greys: covers are the only colour. Light and dark live side by side in the file. |
| Text size | `--font-size-xs` 11 · `sm` 12 · `md` 13 (controls, help) · `lg` 14 (rows) · `xl` 15 · `2xl` 17 · `3xl` 20 · `4xl` 24 · `5xl` 28 (page title) | The reader's text scales with the reader's own setting instead. |
| Weight, line height | `--weight-regular/medium/bold`, `--leading-tight/snug/normal` | |
| Space | `--space-1` … `--space-11` = 2 4 6 8 10 12 16 20 24 32 40 px | Gaps, padding, margins. Widths, heights and anything over 40px are layout and stay plain numbers. |
| Corners | `--radius-xs` 2 · `sm` 4 · `md` 6 (inside a control) · `lg` 8 (controls) · `xl` 12 (cards, popovers, dialogs) · `full` | `50%` for a circle is fine. |
| Shadow | `--cover-shadow`, `--shadow-raised/floating/popover/dialog` | |
| Layer | `--z-sticky` … `--z-setup` | 1 to 5 are free inside one component. |

**Changing one**: edit `tokens.css`, run `npm run ui:tokens` in `apps/web`,
look at the gallery. **Adding one**: only when no token means the same thing;
name it for its use, and give it a dark value.

Media queries can't read variables, so breakpoints stay plain numbers.

## The phone

`npm run ui:tokens` writes `apps/mobile/lib/theme/tokens.dart` (`LightTokens`,
`DarkTokens`, `Space`, `Radii`) from `tokens.css`; a web test fails when it is
out of date. Never edit it by hand. `kotoba_theme.dart` maps those colours onto
Material's colour roles, so changing `--text` or `--border` changes both apps.
Material roles the web has no match for, and the few greys the phone needs
darker for contrast, are still written in `kotoba_theme.dart`. Corners come
from `Radii` (the guard checks); text sizes are Material's own, and spacing in
the phone's screens is not on the tokens yet.
