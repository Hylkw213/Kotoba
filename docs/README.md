# Documentation

Start with the [project README](../README.md) for what Kotoba is and how to
install it.

## Using Kotoba

- [Privacy policy of the phone app](privacy.md)
- [User guide](user-guide.md): the reader, playback, skip toggles, keyboard
  shortcuts, when audio gets generated, export, the library folder and
  trash, and the phone companion.
- [Configuration](configuration.md): GPU and ROCm, GPU sharing modes,
  `.env` options, model downloads, engines, and where data lives.
- [Troubleshooting](troubleshooting.md): common problems and fixes.

## Working on Kotoba

- [Development](development.md): running from source, `just` recipes, the
  dev loop, tests, repository layout.
- [The design system](design-system.md): the tokens (colours, sizes, spaces),
  the parts gallery, and how the phone shares them.
- [Building UI: atomic design](ui-atomic-design.md): the shared parts both
  apps are built from, and the rules for adding to them. Read before any UI
  change.
- [Desktop app](../apps/desktop/README.md): the Electron app, launch
  sequence, packaging.
- [Phone companion](../apps/mobile/README.md): the Flutter Android app.
- [Architecture](architecture/README.md): the C4 model and the decision
  records (`architecture/decisions/`).

## Design notes

Plans written while building features. They explain intent and trade-offs
and may describe work that has since changed.

- [Native desktop runtime plan](native-desktop-plan.md)
- [Desktop app plan](desktop-app-plan.md)
- [Windows desktop plan](windows-desktop-plan.md): the CPU-only Windows
  build and the options for GPU support there
- [Phone companion plan](phone-companion-plan.md)
- [Kotoba Connect](kotoba-connect.md): one listening session across
  desktop and phone
- [Phone app audit (2026-11-30)](mobile-audit-2026-11-30.md): a design and
  code audit of the phone app, with what has been fixed since
- [Audio retention plan](audio-retention-plan.md)
- [Listening features plan](listening-features-plan.md): bookmarks,
  sleep timer, skip/speed, collections, stats (all nine items
  implemented 2026-11-29, desktop + phone; device-only checks are listed in
  the plan)
- [Chaos testing plan](chaos-testing-plan.md): fault injection, fuzzing
  and kill tests to find bugs off the happy path
- [Chaos testing findings (2026-12-14)](chaos-findings-2026-12-14.md): what
  the first run over all five levels found, and what held up
- [Known PDF extraction gaps](known-gaps-pdf.md)
