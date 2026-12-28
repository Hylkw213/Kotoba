# apps/web: building UI

This app (also the desktop app's window) is built in **atomic design**.
Before adding or changing anything on screen, read
`docs/ui-atomic-design.md` (the rules) and `src/ui/README.md` (the parts
there are).

The short version:

- Every control comes from `src/ui/` (`import { Button, Modal } from "../ui"`).
  Every dialog is a `<Modal>`, every text button a `<Button>`, every icon
  button an `<IconButton>`, the ✕ a `<CloseButton>`, every popover a
  `<Popover>`, every menu a `<Menu>` of `<MenuItem>`s opened with
  `useDropdown()`, every filter pill a `<Chip>`, every row of exclusive
  choices a `<SegmentedControl>`, every text box, dropdown and toggle a
  `<TextInput>`, `<Select>`, `<TextArea>` or `<Switch>`, every checkbox a
  `<Checkbox>`, every range a `<Slider>`, every clickable row or card a
  `<RowButton>`, every file chooser a `<FilePicker>`, help text a `<Hint>` and error
  text an `<ErrorText>`. Every icon comes from
  `src/ui/icons/` (no inline `<svg>` in a feature).
- Page titles, headings, cards, notices, empty or loading states and progress
  bars are parts too: `<PageHeader>`, `<SectionTitle>`, `<SectionHeader>`,
  `<Card>`, `<Notice>`, `<EmptyState>`, `<ProgressBar>`, `<TaskProgress>`.
- Colours, text sizes, weights, spaces, corners, shadows and layers are tokens
  from `src/ui/tokens.css` (`docs/design-system.md`), never raw values. After
  changing it: `npm run ui:tokens` (the phone's copy).
- See every part at `/gallery.html` on the dev server.
- Never copy a part's markup or CSS into a feature. A feature's CSS on a
  part is layout only (margin, width, placement); a different look is a
  new variant on the part, in `src/ui/`.
- A feature's CSS goes in its own file: in `src/styles/`, listed in
  `src/styles.css` (which only imports; its order matters), or beside its
  component and imported there.
- Writing something that already exists elsewhere in the app? Make it one
  part in `src/ui/` and switch every copy over in the same change.
- Parts take props, not app data: no store, api or `Document` in `src/ui/`.
- New part: `src/ui/atoms|molecules/Foo.tsx` + `Foo.css` (inside
  `@layer ui`, tokens only) + `Foo.test.tsx`, exported from `src/ui/index.ts`,
  one line in `src/ui/README.md`, shown in `src/gallery/Gallery.tsx`.
- `src/ui/atomic.guard.test.ts` fails on copies. Its baseline
  (`src/ui/atomic-baseline.json`, raw `<button>`/`<input>`/... per file)
  only goes down: `npm run ui:baseline` lowers it after you convert a
  file; never raise it by hand.
