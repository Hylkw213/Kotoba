from textpipe.damage import cut_words, is_damaged

CLEAN = "Most investors would like a better return with less risk than the market offers."
CUT = "Mos t inves tors wou ld like a bet ter return w ith less risk than the market offers."


def test_a_bad_scan_is_damaged():
    # The words are whole in most places, as in a real bad scan.
    assert is_damaged([CLEAN] * 40 + [CUT] * 10)


def test_a_normal_book_is_not():
    assert not is_damaged([CLEAN] * 50)
    assert cut_words([CLEAN] * 50)[0] == 0


def test_two_words_that_also_exist_as_one_are_fine():
    # "may be" next to "maybe", "every day" next to "everyday".
    text = "It may be that we may go every day. Every man may see the day. Maybe an everyday thing."
    assert not is_damaged([text] * 50)


def test_a_few_cut_words_are_not_enough():
    assert not is_damaged([CLEAN] * 400 + [CUT] * 2)


def test_no_text():
    assert not is_damaged([])
