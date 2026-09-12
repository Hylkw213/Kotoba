from textpipe.extract import Box, Line, Page, RawDocument
from textpipe.layout import (
    base_role,
    classify,
    is_page_number_line,
    strip_running_headers_footers,
)


def _line(text: str) -> Line:
    return Line(text=text, bbox=(0, 0, 100, 10), spans=[])


def _page(page_number: int, header: str, footer: str, body: str, height: float = 800.0) -> Page:
    header_box = Box(index=0, boxclass="text", bbox=(0, 5, 400, 15), max_fontsize=9, header_level=0, lines=[_line(header)])
    body_box = Box(index=1, boxclass="text", bbox=(0, 100, 400, 700), max_fontsize=11, header_level=0, lines=[_line(body)])
    footer_box = Box(index=2, boxclass="text", bbox=(0, height - 15, 400, height - 5), max_fontsize=9, header_level=0, lines=[_line(footer)])
    return Page(page_number=page_number, width=400, height=height, boxes=[header_box, body_box, footer_box])


def test_base_role_mapping():
    assert base_role("page-header") == "drop"
    assert base_role("page-footer") == "drop"
    assert base_role("picture") == "drop"
    assert base_role("formula") == "drop"
    assert base_role("caption") == "skippable"
    assert base_role("footnote") == "skippable"
    assert base_role("table") == "skippable"
    assert base_role("text") == "speak"
    assert base_role("title") == "speak"
    assert base_role("section-header") == "speak"
    assert base_role("list-item") == "speak"


def test_is_page_number_line():
    assert is_page_number_line("42")
    assert is_page_number_line("xiv")
    assert is_page_number_line("Page 12")
    assert is_page_number_line("12 of 340")
    assert is_page_number_line("-42-")
    assert not is_page_number_line("This is a real sentence.")
    assert not is_page_number_line("")


def test_repeated_header_footer_detection_by_position_not_boxclass():
    # Not classified as page-header/page-footer by the layout model (still
    # "text"), but repeated at the top/bottom band across most pages ->
    # should be caught by the hashing heuristic.
    pages = []
    for i in range(10):
        pages.append(_page(i, "MY BOOK TITLE", str(i + 1), f"Body paragraph on page {i}."))
    raw = RawDocument(page_count=10, pages=pages, toc=[], metadata={})
    for page in raw.pages:
        for box in page.boxes:
            box.role = "speak"
    strip_running_headers_footers(raw)
    for page in raw.pages:
        header_box, body_box, footer_box = page.boxes
        assert header_box.role == "drop"
        assert footer_box.role == "drop"
        assert body_box.role == "speak"


def test_header_with_page_number_still_detected_after_digit_normalization():
    pages = []
    for i in range(6):
        pages.append(_page(i, f"CHAPTER {i + 1}", "", f"Body text {i}."))
    raw = RawDocument(page_count=6, pages=pages, toc=[], metadata={})
    for page in raw.pages:
        for box in page.boxes:
            box.role = "speak"
    strip_running_headers_footers(raw)
    # "CHAPTER 1", "CHAPTER 2", ... normalize (digits stripped) to the same
    # hash and should be recognized as a repeated running header even
    # though the literal text differs per page.
    for page in raw.pages:
        header_box = page.boxes[0]
        assert header_box.role == "drop"


def test_non_repeated_text_is_not_dropped():
    headings = [
        "On the Nature of Things",
        "A Study in Contrasts",
        "The Long Road Home",
        "Beneath the Willow Tree",
        "Notes from the Field",
        "A Quiet Afternoon",
    ]
    pages = []
    for i, heading in enumerate(headings):
        pages.append(_page(i, heading, "", f"Body text {i}."))
    raw = RawDocument(page_count=6, pages=pages, toc=[], metadata={})
    for page in raw.pages:
        for box in page.boxes:
            box.role = "speak"
    strip_running_headers_footers(raw)
    for page in raw.pages:
        header_box = page.boxes[0]
        assert header_box.role == "speak"


def test_classify_drops_page_number_only_boxes():
    page_num_box = Box(index=0, boxclass="text", bbox=(0, 0, 20, 10), max_fontsize=9, header_level=0, lines=[_line("42")])
    real_box = Box(index=1, boxclass="text", bbox=(0, 20, 400, 100), max_fontsize=11, header_level=0, lines=[_line("Real content here.")])
    page = Page(page_number=0, width=400, height=800, boxes=[page_num_box, real_box])
    raw = RawDocument(page_count=1, pages=[page], toc=[], metadata={})
    classify(raw)
    assert page_num_box.role == "drop"
    assert real_box.role == "speak"
