## System context

![](embed:SystemContext)

The system has one human user and three external dependencies, all narrow.

**Hugging Face Hub** supplies every model weight, and is contacted only to
download a voice model: Kokoro on the first start, the others when the user
turns them on (ADR 38). Language learning's two models, the edition matcher
and the translator, come from there too, when a book first needs them
(ADR 53). The versions are pinned. Synthesis needs no network.

**The dictionary sites** (CC-CEDICT, JMdict, WikDict, kaikki.org) supply the
offline dictionaries of language learning, one per pair of languages, and are
contacted only when the user downloads one.

**KOReader on a Kindle** is not integrated with in any conventional sense.
It shares the same folder of books and leaves a `.sdr` position sidecar
beside each one it opens; Kotoba reads those sidecars to pick up where the
Kindle left off. There is no API between them, and no catalog database
belonging to either — the shared filesystem is the whole interface
(ADR 19).
