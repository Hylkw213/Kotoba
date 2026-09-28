## System context

![](embed:SystemContext)

The system has one human user and two external dependencies, both narrow.

**Hugging Face Hub** supplies every model weight, and is contacted only at
image-build and prefetch time. Once `just models` has run and
`HF_HUB_OFFLINE=1` is set, no engine makes a network call at load time.

**KOReader on a Kindle** is not integrated with in any conventional sense.
It shares the same folder of books and leaves a `.sdr` position sidecar
beside each one it opens; Kotoba reads those sidecars to pick up where the
Kindle left off. There is no API between them, and no catalog database
belonging to either — the shared filesystem is the whole interface
(ADR 19).
