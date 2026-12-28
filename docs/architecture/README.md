# Architecture model

A [Structurizr](https://structurizr.com) workspace describing Kotoba in the
[C4 model](https://c4model.com): one text file, `workspace.dsl`, from which
every diagram, the prose sections and the decision records are rendered.

```
workspace.dsl    the model (elements + relationships) and every view
docs/            prose sections, ordered by filename
decisions/       decision records (ADRs) -- the reasoning, including what failed
```

## Viewing it

```sh
just diagrams          # http://localhost:8080
```

Leave it running while you edit `workspace.dsl` — the server re-reads the
file on every page load, so changes show up on refresh. It needs no GPU and
starts no engine, so unlike the rest of the stack this one belongs on the
laptop.

```sh
just diagrams-check    # parse-check the model, start nothing
```

Both recipes use the `structurizr/structurizr` image (the consolidated
tooling — `structurizr/lite` is retired and prints a deprecation banner)
and pull it on first use. It writes a `workspace.json` and a
`.structurizr/` directory next to the DSL, and refuses to start if it
cannot — which is why the recipes pass `--user`, so those files end up
owned by you rather than root. Both are gitignored: they hold manual
diagram layouts, and every view here sets `autolayout`, so nothing is lost
by not keeping them.

A third command is worth knowing about:

```sh
docker run --rm --user "$(id -u):$(id -g)" \
    -v "$PWD/docs/architecture:/usr/local/structurizr" \
    structurizr/structurizr inspect -w /usr/local/structurizr/workspace.dsl
```

`inspect` applies Structurizr's own modelling rules, and it earned its keep
on the first run: it caught a deployment node that had silently dropped out
of its own diagram for being empty (a node holding no container instance is
excluded), and a relationship that described a build-time import as if it
were a runtime call. One of its rules is switched off in `workspace.dsl`,
with the reason stated there.

## What's in it

| View | What it answers |
|---|---|
| `SystemContext` | Who uses it, and what it depends on outside itself |
| `Containers` | **Start here.** The desktop app, the reader, the api, four engines, four stores |
| `ApiComponents` | Everything inside the API (dense — the two below are easier) |
| `ApiSynthesisPath` | What decides a chunk needs audio, and who runs it |
| `ApiIngestionPath` | Upload or folder import through to a readable document |
| `ApiLearning` | A translation beside the book, and looking up its words |
| `ReaderComponents` | The player: four framework-free classes and one React file |
| `EngineComponents` | Inside an engine process; all but the backend is shared |
| `Ingestion`, `Playback`, `BackgroundGeneration` | The three flows worth tracing end to end |
| `SynthesisLoop` | One turn of the scheduler's loop, at component level |
| `DesktopDeployment` | What users run, on Linux and Windows |
| `DevelopmentDeployment` | The laptop edits and runs; arch-server is optional, for the GPU and for releases |

The decision records are the part with the longest shelf life. Diagrams go
stale; "we tried `forkserver` and it still hung" does not.

## Keeping it honest

This model describes structure that is enforced or documented elsewhere —
`docker-compose.yml`, `apps/api/app/engines.yaml`, each module's own
docstring, `CLAUDE.md`. When one of those changes shape (a new container, a
new engine, a service that starts talking to something new), update
`workspace.dsl` in the same change and run `just diagrams-check`.

It deliberately does **not** restate anything that would have to be kept in
sync line by line: no per-endpoint lists, no schema columns, no file
inventories. Those live in the code, in `schema.sql`'s column comments, and
in `README.md`. A description here is worth writing only if it explains
something the code cannot say about itself.

Adding a decision record: copy the shape of an existing one
(`# N. Title`, `Date:`, `## Status`, `## Context`, `## Decision`,
`## Consequences`, `## Source`), number it next in sequence, and mark what
it supersedes if anything. ADR 9 supersedes part of ADR 8 — that's the
pattern to follow rather than editing history.
