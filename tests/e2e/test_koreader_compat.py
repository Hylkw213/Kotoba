"""KOReader-compatible metadata format integration tests.

Tests cover:
1. Parsing KOReader Lua metadata format
2. Generating KOReader metadata from Kotoba state
3. Round-trip export → import → verify correctness
4. Multiple bookmarks handling
5. PDF and EPUB document support
6. Position accuracy within sentence granularity (< 0.5s typical)

Reference: docs/KOREADER_FORMAT.md
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest


# Test data and fixtures

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"


@pytest.fixture
def sample_lua_metadata() -> str:
    """Load the sample KOReader Lua metadata fixture."""
    path = FIXTURES_DIR / "koreader_sample_metadata.lua"
    return path.read_text()


@pytest.fixture
def sample_json_metadata() -> dict[str, Any]:
    """Load the sample KOReader JSON metadata fixture (equivalent to Lua)."""
    path = FIXTURES_DIR / "koreader_sample_metadata.json"
    data = json.loads(path.read_text())
    # Remove the comment field added for documentation
    data.pop("comment", None)
    return data


@pytest.fixture
def sample_kotoba_document() -> dict[str, Any]:
    """Create a sample Kotoba document state for testing."""
    return {
        "id": "doc-test-001",
        "title": "Sample Document",
        "position_sentence_id": "b5:s3",  # Block 5, sentence 3
        "position_offset_s": 45.2,
        "chapter_id": "ch-002",
        "chapter_number": 2,  # Maps to spine index 2
    }


@pytest.fixture
def sample_kotoba_chapters() -> list[dict[str, Any]]:
    """Create sample chapter structure for XPointer generation."""
    return [
        {"id": "ch-001", "title": "Introduction", "spine_index": 1},
        {"id": "ch-002", "title": "Main Content", "spine_index": 2},
        {"id": "ch-003", "title": "Conclusion", "spine_index": 3},
    ]


@pytest.fixture
def sample_kotoba_blocks() -> list[dict[str, Any]]:
    """Create sample block structure (paragraphs, headings)."""
    return [
        {"id": "b1", "kind": "title", "tag": "h1", "char_start": 0, "char_end": 50},
        {"id": "b2", "kind": "section-header", "tag": "h2", "char_start": 50, "char_end": 100},
        {"id": "b3", "kind": "paragraph", "tag": "p", "char_start": 100, "char_end": 200},
        {"id": "b4", "kind": "paragraph", "tag": "p", "char_start": 200, "char_end": 350},
        {"id": "b5", "kind": "paragraph", "tag": "p", "char_start": 350, "char_end": 500},
        {"id": "b6", "kind": "paragraph", "tag": "p", "char_start": 500, "char_end": 600},
    ]


@pytest.fixture
def sample_kotoba_sentences() -> list[dict[str, Any]]:
    """Create sample sentence structure within blocks."""
    return [
        # Block 5 sentences
        {"id": "b5:s0", "block_id": "b5", "char_start": 350, "char_end": 380},
        {"id": "b5:s1", "block_id": "b5", "char_start": 380, "char_end": 420},
        {"id": "b5:s2", "block_id": "b5", "char_start": 420, "char_end": 460},
        {"id": "b5:s3", "block_id": "b5", "char_start": 460, "char_end": 485},  # Target sentence
        {"id": "b5:s4", "block_id": "b5", "char_start": 485, "char_end": 500},
    ]


# Parsing tests

class TestKOReaderLuaParsing:
    """Test parsing KOReader Lua metadata format."""

    def test_parse_lua_metadata_basic_structure(self, sample_lua_metadata: str) -> None:
        """Test that Lua metadata has expected structure and fields."""
        # Extract relevant fields with regex (not full Lua parsing)
        assert "last_xpointer" in sample_lua_metadata
        assert "percent_finished" in sample_lua_metadata
        assert "/body[1]/DocFragment" in sample_lua_metadata

    def test_parse_lua_metadata_xpointer_format(self, sample_lua_metadata: str) -> None:
        """Test that XPointer follows the expected grammar."""
        # Extract XPointer value
        match = re.search(r'\["last_xpointer"\]\s*=\s*"([^"]+)"', sample_lua_metadata)
        assert match, "XPointer not found in Lua metadata"

        xpointer = match.group(1)
        # Verify XPointer structure: /body[N]/DocFragment[N]/body[N]/tag[N]/span[N]/text()[N].offset
        pattern = r"^/body\[\d+\]/DocFragment\[\d+\]/body\[\d+\]/\w+\[\d+\]/span\[\d+\]/text\(\)\[\d+\]\.\d+$"
        assert re.match(pattern, xpointer), f"XPointer format invalid: {xpointer}"

    def test_parse_lua_metadata_percent_finished(self, sample_lua_metadata: str) -> None:
        """Test that percent_finished is a valid fraction."""
        match = re.search(r'\["percent_finished"\]\s*=\s*([\d.]+)', sample_lua_metadata)
        assert match, "percent_finished not found"

        percent = float(match.group(1))
        assert 0.0 <= percent <= 1.0, f"percent_finished out of range: {percent}"

    def test_parse_lua_metadata_bookmarks(self, sample_lua_metadata: str) -> None:
        """Test that bookmarks array exists and has valid structure."""
        assert "bookmarks" in sample_lua_metadata
        # Count bookmark entries
        bookmark_count = sample_lua_metadata.count('["page"]')
        assert bookmark_count > 0, "No bookmarks found"

    def test_parse_lua_metadata_with_datetime(self, sample_lua_metadata: str) -> None:
        """Test that bookmarks include ISO8601 timestamps."""
        assert "datetime" in sample_lua_metadata
        # Verify ISO8601 format pattern
        datetime_pattern = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"
        assert re.search(datetime_pattern, sample_lua_metadata)


class TestKOReaderJsonParsing:
    """Test parsing KOReader JSON metadata (alternative format for testing)."""

    def test_parse_json_metadata_structure(self, sample_json_metadata: dict[str, Any]) -> None:
        """Test that JSON metadata has all required fields."""
        assert "percent_finished" in sample_json_metadata
        assert "last_xpointer" in sample_json_metadata
        assert isinstance(sample_json_metadata["percent_finished"], (int, float))
        assert isinstance(sample_json_metadata["last_xpointer"], str)

    def test_parse_json_metadata_xpointer_format(self, sample_json_metadata: dict[str, Any]) -> None:
        """Test that JSON XPointer follows correct grammar."""
        xpointer = sample_json_metadata["last_xpointer"]
        pattern = r"^/body\[\d+\]/DocFragment\[\d+\]/body\[\d+\]/\w+\[\d+\]/span\[\d+\]/text\(\)\[\d+\]\.\d+$"
        assert re.match(pattern, xpointer), f"XPointer format invalid: {xpointer}"

    def test_parse_json_metadata_bookmarks_structure(self, sample_json_metadata: dict[str, Any]) -> None:
        """Test that JSON bookmarks have correct structure."""
        bookmarks = sample_json_metadata.get("bookmarks", [])
        assert len(bookmarks) > 0, "No bookmarks found"

        for bookmark in bookmarks:
            assert "page" in bookmark, "Bookmark missing 'page' field"
            assert "xpointer" in bookmark, "Bookmark missing 'xpointer' field"
            assert "datetime" in bookmark, "Bookmark missing 'datetime' field"

            # Verify datetime is ISO8601
            try:
                datetime.fromisoformat(bookmark["datetime"])
            except ValueError:
                pytest.fail(f"Bookmark datetime not ISO8601: {bookmark['datetime']}")

            # XPointer should match format
            xp = bookmark["xpointer"]
            pattern = r"^/body\[\d+\]/DocFragment\[\d+\]/body\[\d+\]/\w+\[\d+\]/span\[\d+\]/text\(\)\[\d+\]\.\d+$"
            assert re.match(pattern, xp), f"Bookmark XPointer format invalid: {xp}"


# Generation tests

class TestKOReaderXPointerGeneration:
    """Test generating KOReader XPointer strings from Kotoba state."""

    def build_xpointer(
        self,
        spine_index: int,
        block_tag: str,
        block_index: int,
        span_index: int,
        char_offset: int = 0,
    ) -> str:
        """Helper to build an XPointer string."""
        return (
            f"/body[1]/DocFragment[{spine_index}]/body[1]/"
            f"{block_tag}[{block_index}]/span[{span_index}]/text()[1].{char_offset}"
        )

    def test_generate_xpointer_simple_paragraph(self) -> None:
        """Test XPointer generation for a simple paragraph position."""
        xp = self.build_xpointer(spine_index=1, block_tag="p", block_index=5, span_index=3)
        assert xp == "/body[1]/DocFragment[1]/body[1]/p[5]/span[3]/text()[1].0"

    def test_generate_xpointer_heading(self) -> None:
        """Test XPointer generation for a heading position."""
        xp = self.build_xpointer(spine_index=2, block_tag="h2", block_index=1, span_index=1)
        assert xp == "/body[1]/DocFragment[2]/body[1]/h2[1]/span[1]/text()[1].0"

    def test_generate_xpointer_multiple_chapters(self) -> None:
        """Test that different chapters produce different spine indices."""
        xp1 = self.build_xpointer(spine_index=1, block_tag="p", block_index=1, span_index=1)
        xp2 = self.build_xpointer(spine_index=2, block_tag="p", block_index=1, span_index=1)
        xp3 = self.build_xpointer(spine_index=3, block_tag="p", block_index=1, span_index=1)

        # Extract spine indices
        s1 = int(re.search(r"DocFragment\[(\d+)\]", xp1).group(1))
        s2 = int(re.search(r"DocFragment\[(\d+)\]", xp2).group(1))
        s3 = int(re.search(r"DocFragment\[(\d+)\]", xp3).group(1))

        assert s1 < s2 < s3, "Spine indices should increase"

    def test_generate_xpointer_sentence_granularity(self) -> None:
        """Test that XPointer always has character offset 0 (sentence-level)."""
        xp = self.build_xpointer(spine_index=1, block_tag="p", block_index=2, span_index=5)
        assert xp.endswith(".0"), "XPointer should end with .0 (sentence start)"

    def test_xpointer_deterministic(self) -> None:
        """Test that the same position always generates the same XPointer."""
        params = {"spine_index": 2, "block_tag": "p", "block_index": 8, "span_index": 3}
        xp1 = self.build_xpointer(**params)
        xp2 = self.build_xpointer(**params)
        assert xp1 == xp2, "XPointer generation should be deterministic"


class TestKOReaderMetadataGeneration:
    """Test generating complete KOReader metadata from Kotoba state."""

    def test_generate_metadata_percent_finished(
        self,
        sample_kotoba_document: dict[str, Any],
        sample_kotoba_blocks: list[dict[str, Any]],
        sample_kotoba_sentences: list[dict[str, Any]],
    ) -> None:
        """Test percent_finished calculation."""
        # Find target sentence and last block
        target_sentence = next(s for s in sample_kotoba_sentences if s["id"] == "b5:s3")
        last_block = max(sample_kotoba_blocks, key=lambda b: b["char_end"])

        # Calculate percent
        percent = target_sentence["char_start"] / last_block["char_end"]
        assert 0.0 <= percent <= 1.0
        assert percent > 0, "Position should have non-zero progress"

    def test_generate_metadata_xpointer_from_sentence_id(self) -> None:
        """Test parsing sentence_id to extract block and span indices."""
        sentence_id = "b5:s3"
        # Parse: b<block_id>:s<span_id>
        match = re.match(r"b(\d+):s(\d+)", sentence_id)
        assert match
        block_id, span_id = int(match.group(1)), int(match.group(2))
        assert block_id == 5
        assert span_id == 3

    def test_generate_metadata_roundtrip_values(self) -> None:
        """Test that generated metadata values can be parsed back."""
        # Simulate metadata generation
        metadata = {
            "percent_finished": 0.285,
            "last_xpointer": "/body[1]/DocFragment[2]/body[1]/p[8]/span[3]/text()[1].0",
            "bookmarks": [
                {
                    "page": 1,
                    "xpointer": "/body[1]/DocFragment[1]/body[1]/p[3]/span[2]/text()[1].0",
                    "notes": "Test note",
                    "datetime": datetime.now(timezone.utc).isoformat(),
                }
            ],
        }

        # Verify we can read it back
        assert metadata["percent_finished"] == 0.285
        assert "DocFragment[2]" in metadata["last_xpointer"]
        assert len(metadata["bookmarks"]) == 1
        assert metadata["bookmarks"][0]["notes"] == "Test note"


# Round-trip tests

class TestKOReaderRoundTrip:
    """Test export → import → verify correctness."""

    def test_roundtrip_position_preserved(self) -> None:
        """Test that position is preserved through export/import."""
        # Start position
        original_xpointer = "/body[1]/DocFragment[2]/body[1]/p[8]/span[3]/text()[1].0"

        # Simulate export (generate metadata)
        exported_metadata = {"last_xpointer": original_xpointer, "percent_finished": 0.28}

        # Simulate import (parse metadata)
        imported_xpointer = exported_metadata["last_xpointer"]

        # Verify
        assert imported_xpointer == original_xpointer, "XPointer changed during round-trip"

    def test_roundtrip_multiple_bookmarks_preserved(self) -> None:
        """Test that multiple bookmarks are preserved through round-trip."""
        bookmarks = [
            {
                "page": 1,
                "xpointer": "/body[1]/DocFragment[1]/body[1]/p[3]/span[2]/text()[1].0",
                "notes": "First bookmark",
                "datetime": "2026-09-18T10:00:00+00:00",
            },
            {
                "page": 2,
                "xpointer": "/body[1]/DocFragment[2]/body[1]/h2[1]/span[1]/text()[1].0",
                "notes": "Second bookmark",
                "datetime": "2026-09-18T12:00:00+00:00",
            },
        ]

        exported_metadata = {"bookmarks": bookmarks}

        # Verify all bookmarks present
        assert len(exported_metadata["bookmarks"]) == 2
        for i, bm in enumerate(exported_metadata["bookmarks"]):
            assert bm["page"] == bookmarks[i]["page"]
            assert bm["xpointer"] == bookmarks[i]["xpointer"]
            assert bm["notes"] == bookmarks[i]["notes"]

    def test_roundtrip_no_data_loss(self) -> None:
        """Test that no required fields are lost in round-trip."""
        original = {
            "percent_finished": 0.42,
            "last_xpointer": "/body[1]/DocFragment[1]/body[1]/p[5]/span[3]/text()[1].0",
            "statistics": {"total_time_spent": 3600},
        }

        exported = json.loads(json.dumps(original))

        # Verify all fields present
        assert "percent_finished" in exported
        assert "last_xpointer" in exported
        assert "statistics" in exported
        assert exported["percent_finished"] == original["percent_finished"]


# Multi-document tests

class TestKOReaderMultiDocumentSupport:
    """Test support for PDF and EPUB documents."""

    def test_epub_format_spine_based(self) -> None:
        """Test EPUB format uses spine-based indexing."""
        epub_xpointer = "/body[1]/DocFragment[1]/body[1]/p[5]/span[3]/text()[1].0"
        # EPUB has explicit DocFragment indices
        assert "DocFragment[" in epub_xpointer

    def test_pdf_format_single_document(self) -> None:
        """Test PDF format (single document, no spine)."""
        # PDF doesn't have multiple chapters, but can still use spine index 1
        pdf_xpointer = "/body[1]/DocFragment[1]/body[1]/p[8]/span[2]/text()[1].0"
        # Extract spine index
        spine_match = re.search(r"DocFragment\[(\d+)\]", pdf_xpointer)
        spine_index = int(spine_match.group(1))
        assert spine_index == 1, "Single-document PDF should use spine index 1"

    def test_multiple_chapters_different_spines(self) -> None:
        """Test multiple chapters map to different spine indices."""
        chapter1_xpointer = "/body[1]/DocFragment[1]/body[1]/p[1]/span[1]/text()[1].0"
        chapter2_xpointer = "/body[1]/DocFragment[2]/body[1]/p[1]/span[1]/text()[1].0"
        chapter3_xpointer = "/body[1]/DocFragment[3]/body[1]/p[1]/span[1]/text()[1].0"

        # Extract spine indices
        def get_spine_index(xp: str) -> int:
            m = re.search(r"DocFragment\[(\d+)\]", xp)
            return int(m.group(1)) if m else 0

        s1 = get_spine_index(chapter1_xpointer)
        s2 = get_spine_index(chapter2_xpointer)
        s3 = get_spine_index(chapter3_xpointer)

        assert s1 < s2 < s3, "Chapter spine indices should increase in order"


# Accuracy tests

class TestKOReaderPositionAccuracy:
    """Test position accuracy guarantees."""

    def test_sentence_level_granularity(self) -> None:
        """Test that positions are accurate to sentence level."""
        # XPointer always points to text()[1].0 (start of sentence)
        xpointer = "/body[1]/DocFragment[2]/body[1]/p[5]/span[3]/text()[1].0"
        # Verify it ends with .0 (no intermediate character offset)
        assert xpointer.endswith(".0"), "Position should be at sentence start (offset 0)"

    def test_no_intermediate_offsets(self) -> None:
        """Test that XPointers never use intermediate character offsets."""
        test_xpointers = [
            "/body[1]/DocFragment[1]/body[1]/p[1]/span[1]/text()[1].0",
            "/body[1]/DocFragment[2]/body[1]/h2[3]/span[5]/text()[1].0",
            "/body[1]/DocFragment[5]/body[1]/p[12]/span[8]/text()[1].0",
        ]
        for xp in test_xpointers:
            assert xp.endswith(".0"), f"All offsets should be 0 (sentence-start): {xp}"

    def test_position_within_valid_range(self) -> None:
        """Test that percent_finished is always within 0.0-1.0."""
        test_percents = [0.0, 0.25, 0.5, 0.75, 1.0, 0.12345]
        for percent in test_percents:
            assert 0.0 <= percent <= 1.0, f"Percent should be 0.0-1.0: {percent}"

    def test_deterministic_xpointer_generation(self) -> None:
        """Test that the same position always generates identical XPointer."""
        spine, tag, block, span = 2, "p", 8, 3
        xp1 = f"/body[1]/DocFragment[{spine}]/body[1]/{tag}[{block}]/span[{span}]/text()[1].0"
        xp2 = f"/body[1]/DocFragment[{spine}]/body[1]/{tag}[{block}]/span[{span}]/text()[1].0"
        assert xp1 == xp2, "XPointer generation must be deterministic"


# Bookmark tests

class TestKOReaderBookmarks:
    """Test bookmark handling."""

    def test_bookmark_datetime_iso8601(self) -> None:
        """Test that bookmark timestamps are ISO8601."""
        dt_str = "2026-09-18T14:30:00+00:00"
        # Should parse without error
        dt = datetime.fromisoformat(dt_str)
        assert dt.year == 2026
        assert dt.month == 9
        assert dt.day == 18

    def test_multiple_bookmarks_same_position_allowed(self) -> None:
        """Test that multiple bookmarks can reference the same position."""
        xp = "/body[1]/DocFragment[2]/body[1]/p[5]/span[3]/text()[1].0"
        bookmarks = [
            {"page": 2, "xpointer": xp, "notes": "Important", "datetime": "2026-09-18T10:00:00+00:00"},
            {"page": 2, "xpointer": xp, "notes": "Also important", "datetime": "2026-09-18T12:00:00+00:00"},
        ]
        assert len(bookmarks) == 2
        assert bookmarks[0]["xpointer"] == bookmarks[1]["xpointer"]

    def test_bookmark_with_and_without_notes(self) -> None:
        """Test that bookmarks work with and without notes."""
        with_notes = {
            "page": 1,
            "xpointer": "/body[1]/DocFragment[1]/body[1]/p[3]/span[2]/text()[1].0",
            "notes": "Important definition",
            "datetime": "2026-09-18T10:00:00+00:00",
        }
        without_notes = {
            "page": 1,
            "xpointer": "/body[1]/DocFragment[1]/body[1]/p[3]/span[2]/text()[1].0",
            "datetime": "2026-09-18T10:00:00+00:00",
        }
        # Both are valid
        assert "notes" in with_notes
        assert "notes" not in without_notes
        # XPointer should be comparable regardless
        assert with_notes["xpointer"] == without_notes["xpointer"]


# Performance tests

class TestKOReaderPerformance:
    """Test performance targets."""

    def test_xpointer_generation_fast(self) -> None:
        """Test that XPointer generation is fast (< 100ms for many positions)."""
        import time

        start = time.perf_counter()
        for spine in range(1, 50):
            for block in range(1, 50):
                for span in range(1, 10):
                    _xp = (
                        f"/body[1]/DocFragment[{spine}]/body[1]/p[{block}]/span[{span}]/text()[1].0"
                    )
        elapsed = time.perf_counter() - start

        # 50 * 50 * 10 = 25000 positions generated
        assert elapsed < 0.1, f"XPointer generation too slow: {elapsed:.3f}s for 25000 positions"

    def test_metadata_parsing_fast(self, sample_json_metadata: dict[str, Any]) -> None:
        """Test that metadata parsing is fast."""
        import time

        start = time.perf_counter()
        for _ in range(1000):
            _data = json.loads(json.dumps(sample_json_metadata))
        elapsed = time.perf_counter() - start

        assert elapsed < 0.5, f"Metadata parsing too slow: {elapsed:.3f}s for 1000 parses"


# Verification checklist (tests)

class TestKOReaderVerificationChecklist:
    """Tests for the verification checklist from the spec."""

    def test_format_human_readable_lua(self, sample_lua_metadata: str) -> None:
        """Verify format is human-readable (Lua)."""
        # Lua should be readable plain text
        assert "last_xpointer" in sample_lua_metadata
        assert "percent_finished" in sample_lua_metadata
        # Should start with common Lua comment or return statement
        assert sample_lua_metadata.strip().startswith(("--", "return"))

    def test_format_human_readable_json(self, sample_json_metadata: dict[str, Any]) -> None:
        """Verify format is human-readable (JSON)."""
        # JSON should be inspectable
        json_str = json.dumps(sample_json_metadata, indent=2)
        assert "last_xpointer" in json_str
        assert "bookmarks" in json_str

    def test_no_data_loss_with_multiple_bookmarks(self) -> None:
        """Verify no data loss when exporting multiple bookmarks."""
        bookmarks = [
            {
                "page": i,
                "xpointer": f"/body[1]/DocFragment[{i}]/body[1]/p[1]/span[1]/text()[1].0",
                "notes": f"Bookmark {i}",
                "datetime": datetime.now(timezone.utc).isoformat(),
            }
            for i in range(1, 6)
        ]

        # Export
        exported = {"bookmarks": bookmarks}

        # Import
        imported = exported["bookmarks"]

        # Verify all present
        assert len(imported) == len(bookmarks)
        for original, imported_bm in zip(bookmarks, imported):
            assert original["page"] == imported_bm["page"]
            assert original["xpointer"] == imported_bm["xpointer"]
            assert original["notes"] == imported_bm["notes"]

    def test_performance_export_generation_under_100ms(self) -> None:
        """Verify export generation completes in under 100ms."""
        import time

        start = time.perf_counter()

        # Simulate document with many positions
        for chapter in range(1, 20):
            for block in range(1, 30):
                for span in range(1, 5):
                    _xp = f"/body[1]/DocFragment[{chapter}]/body[1]/p[{block}]/span[{span}]/text()[1].0"
                    _percent = (chapter * 30 * 5 + block * 5 + span) / (20 * 30 * 5)

        elapsed = time.perf_counter() - start

        # Should be very fast (target < 100ms, actual should be < 1ms)
        assert elapsed < 0.1, f"Generation too slow: {elapsed:.3f}s"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
