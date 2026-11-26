## Summary

<!-- What does this change and why? -->

## Related issue

<!-- Fixes #123, or "none" -->

## Checklist

- [ ] I ran the tests for the packages I touched (see CONTRIBUTING.md; no need for the full `just test`).
- [ ] `CHANGELOG.md` has an entry under "Unreleased".
- [ ] If I touched the engine contract: `engines/common/schemas.py` and `apps/api/app/engine_schemas.py` are identical, and `just contract` passes.
- [ ] If I changed Python dependencies (textpipe, api, Kokoro): I reran `scripts/lock-desktop-runtime.sh` and included `apps/desktop/runtime/`.
- [ ] If the change is architectural: I added or updated an ADR in `docs/architecture/decisions/`.
- [ ] I agree my contribution is licensed under PolyForm Noncommercial 1.0.0.
