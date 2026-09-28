# 2. The engine wire schema is deliberately duplicated

Date: 2026-09-12

## Status

Accepted

## Context

The API must validate what engine containers send back. Importing
`engines/common/schemas.py` from the API would drag `engines` — and
transitively torch — into the API image, for the sake of a few Pydantic
models.

## Decision

`apps/api/app/engine_schemas.py` is a **verbatim mirror** of
`engines/common/schemas.py`. The engines copy is the source of truth. Any
change to the contract's shape edits both files identically, in the same
change, followed by `just contract` against a running engine.

## Consequences

- The API image stays small and torch-free.
- The duplication is a real hazard, so it is defended procedurally rather
  than structurally: both files say so at the top, `CLAUDE.md` states the
  rule, and the contract test is the end-to-end check that they still
  agree.
- A shared third package was rejected as more packaging machinery than the
  ~110 lines it would deduplicate.

## Source

`engines/common/schemas.py`, `apps/api/app/engine_schemas.py`,
`tests/contract/test_engine_contract.py`
