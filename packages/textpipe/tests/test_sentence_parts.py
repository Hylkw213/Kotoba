"""Long sentences cut into parts, and the voice that still reads them whole."""

from textpipe.chunk import chunk_block
from textpipe.sentence_parts import MAX_CHARS, split_parts
from textpipe.types import Block, PipelineOptions, Sentence

COACH = (
    "Subía caminando entre el barro pegado a la caja desvencijada del carruaje, y a su lado iban los demás compañeros "
    "de viaje, no ciertamente movidos del deseo de hacer ejercicio, poco agradable dadas las circunstancias, sino porque "
    "rampa, arneses, fango, diligencia y caballos eran tan pesados, que éstos últimos habían declarado ya tres veces sus "
    "deseos de no seguir adelante, amén de otra que intentaron dar media vuelta, con el propósito sedicioso de volverse "
    "a Blackheath."
)


def _parts(text):
    return [text[s:e] for s, e in split_parts(text)]


def _block(text, spans):
    sentences = [
        Sentence(id=f"b0:s{i}", block_id="b0", char_start=s, char_end=e, continues=c) for i, (s, e, c) in enumerate(spans)
    ]
    return Block(
        id="b0", chapter_id="c0", kind="text", page=0, text=text, char_start=0, char_end=len(text), sentences=sentences
    )


def test_a_long_sentence_is_cut_at_its_clauses():
    parts = _parts(COACH)
    assert len(parts) == 4
    assert parts[2].startswith("sino porque rampa, arneses, fango, diligencia")  # a list stays together
    assert parts[3].startswith("amén de otra")
    assert " ".join(parts) == COACH


def test_what_stays_whole():
    assert len(_parts("A short one, with a comma, and another.")) == 1
    assert len(_parts("word " * 80)) == 1  # nothing to cut at but spaces
    assert len(_parts("It cost 1,000,000 or 2,000,000 " * 8)) == 1


def test_chinese_and_japanese_parts_are_shorter():
    text = "陪審たちが、ひっくりかえされたショックからすこし立ちなおり、石板と石筆がみつかってかえされると、みんなすぐにこの事故のけいかを、こまごまと書きつけはじめました。"
    parts = _parts(text)
    assert len(parts) == 2 and "".join(parts) == text
    assert max(map(len, parts)) < MAX_CHARS / 2.5


def test_the_voice_reads_the_same_as_before():
    text = "A first one. " + COACH + " And a last one."
    at = text.index(COACH)
    end = at + len(COACH)
    whole = [(0, at - 1, False), (at, end, False), (end + 1, len(text), False)]
    cut = [whole[0], *((at + s, at + e, i > 0) for i, (s, e) in enumerate(split_parts(COACH))), whole[2]]
    before = chunk_block(text, _block(text, whole), PipelineOptions())
    after = chunk_block(text, _block(text, cut), PipelineOptions())
    assert [c.text_hash for c in after] == [c.text_hash for c in before]
    assert [c.continues for c in after] == [c.continues for c in before]
    assert any(c.continues for c in after) and not after[0].continues
    # Every part is in a chunk, in order.
    ids = list(dict.fromkeys(i for c in after for i in c.sentence_ids))
    assert ids == [f"b0:s{i}" for i in range(len(cut))]
