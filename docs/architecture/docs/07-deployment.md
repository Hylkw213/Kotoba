## Deployment and operations

![](embed:ProductionDeployment)

Production is Docker Compose on `arch-server`, deployed by pushing
committed `main` from the laptop clone straight into the server's clone
over ssh — the repository is private and the server holds no GitHub key.
The server **suspends** rather than powers off: a real power-off, after
sitting off for hours, sometimes failed to come back over Wake-on-LAN,
while suspend keeps the NIC's standby power live and wakes in well under a
minute. This is configured deliberately, to the point that a literal
`poweroff` typed on the box is redirected to suspend.

![](embed:DevelopmentDeployment)

The laptop is an editor. The separation is enforced by tooling rather than
discipline (ADR 21): test recipes redirect themselves to the server, and a
`PreToolUse` hook blocks bare test and compose commands locally. The
server's *dev* checkout receives the working tree, uncommitted edits
included; the *production* checkout only ever receives committed `main`.

There is also a Kubernetes path (`k8s/`, minikube overlays) for running the
same images under kustomize, with a shorter idle-unload window because no
`amd.com/gpu` resource is requested and ROCm offers no k8s-level VRAM
partitioning.

### Tests

- `just test` — textpipe, API and web suites (redirected to the server).
- `just contract [url]` — the engine HTTP contract, against any engine.
- `just smoke` — compose up, upload, extract, synthesize, `ffprobe` the
  result, clean up.
- `just e2e` — Playwright against a running stack.
- `just prune` — reclaims orphaned docs, stale audio and old exports;
  dry-run by default.

A green run with a large skip count is not a full run: ffmpeg-dependent
tests skip rather than fail when ffmpeg is missing.
