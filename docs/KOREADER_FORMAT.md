# KOReader-Compatible Metadata Format Specification

## Overview

This document specifies the metadata format used for exporting reading position and bookmarks to be compatible with [KOReader](https://github.com/koreader/koreader), a popular open-source e-reader application. The format enables seamless position synchronization when copying documents from Kotoba to a jailbroken Kindle device running KOReader.

**Key principle:** KOReader persists reading position in a sidecar file next to the book file itself, using Lua format. This design allows position data to be transferred simply by copying files to a device—no server sync, no account needed.

## Format Overview

### File Structure

```
book.epub                          # The EPUB document (generated or original)
book.sdr/                          # Sidecar folder (named from book minus extension)
  metadata.epub.lua                # Position metadata in Lua format
```

For PDFs:
```
document.pdf                       # The PDF document
document.sdr/                      # Sidecar folder
  metadata.pdf.lua                 # Position metadata in Lua format
```

### Lua Metadata File Format

The metadata file is a valid Lua chunk that returns a table. KOReader loads it via `dofile()`.

**Basic structure:**
```lua
return {
  ["percent_finished"] = 0.42,     -- Float, 0.0-1.0, for library display only
  ["last_xpointer"] = "...",       -- XPointer string, drives resume position
  ["bookmarks"] = {                -- Optional, array of bookmark tables
    {
      ["page"] = 42,               -- Numeric page/chapter identifier
      ["xpointer"] = "...",        -- XPointer to the bookmarked position
      ["notes"] = "Important bit", -- Optional user notes
      ["datetime"] = "2026-09-18T15:30:00+00:00", -- ISO8601 timestamp
    },
  },
  ["statistics"] = {               -- Optional reading statistics
    ["total_time_spent"] = 7200,    -- Seconds (informational)
  },
}
```

### XPointer Format (EPUB)

The `last_xpointer` field uses a DOM-based path format (XPointer, compatible with crengine's implementation in KOReader):

```
/body[1]/DocFragment[SPINE_INDEX]/body[1]/TAG[BLOCK_INDEX]/span[SPAN_INDEX]/text()[1].0
```

**Components:**
- `body[1]`: The EPUB document root (always `[1]`, implicit, kept explicit for compatibility)
- `DocFragment[SPINE_INDEX]`: The spine entry (chapter) position, 1-based
- `body[1]`: The chapter body (always `[1]`)
- `TAG[BLOCK_INDEX]`: Block element (`h2`, `p`, etc.) and its 1-based position among same-tag siblings
- `span[SPAN_INDEX]`: Sentence span and its 1-based position among `<span>` children
- `text()[1].0`: The first (and only) text node, character offset 0 (start of sentence)

**Examples:**
```
/body[1]/DocFragment[1]/body[1]/h2[1]/span[1]/text()[1].0
  → First spine chapter, first h2, first span, start

/body[1]/DocFragment[14]/body[1]/p[45]/span[12]/text()[1].0
  → 14th chapter, 45th paragraph, 12th sentence span, start

/body[1]/DocFragment[2]/body[1]/p[1]/span[1]/text()[1].0
  → Second chapter, first paragraph, first sentence, start
```

**Why this format?**
- Deterministic: Kotoba controls every byte of the generated EPUB, so sibling counts are predictable
- Compatible: KOReader's crengine parser treats explicit `[N]` indices the same across all versions (even if newer versions omit them for sole children, they still parse them correctly)
- Durable: Text rewording changes `text()` indices but not the path structure

### Internal Field Mapping

Kotoba's internal position model maps to KOReader's format as follows:

| Internal Field | KOReader Field | Mapping |
|---|---|---|
| `documents.position_sentence_id` | `last_xpointer` (span index) | Extracted from sentence ID `"b{block}:s{span}"` format, used to build the XPointer |
| `documents.position_offset_s` | *(unused for positioning)* | Audio offset in seconds; KOReader has no audio, so this is informational only |
| `documents.chapter_id` | `last_xpointer` (spine index) | Chapter's position in the spine, converted to 1-based `DocFragment[N]` index |
| `documents.title` | Lua metadata (cosmetic) | Stored in `percent_finished` context or chapter structure |

**Note on `position_offset_s`:** Kotoba's position model includes an audio time offset for where playback should resume. KOReader operates at sentence granularity, so the export targets the *start* of the sentence (character offset 0 in the XPointer), which is the most accurate mapping available.

## Export Format Examples

### Example 1: Simple Position

**Kotoba state:**
```python
{
  "position_sentence_id": "b5:s3",  # Block 5, sentence 3
  "chapter_id": "ch-001",            # Chapter 1
  "position_offset_s": 45.2,         # Audio time (informational)
}
```

**Generated KOReader metadata (`book.sdr/metadata.epub.lua`):**
```lua
return {
  ["percent_finished"] = 0.15,
  ["last_xpointer"] = "/body[1]/DocFragment[1]/body[1]/p[5]/span[3]/text()[1].0",
  ["statistics"] = {
    ["total_time_spent"] = 271,  -- 45.2s + overhead
  },
}
```

### Example 2: Multiple Bookmarks

**Generated metadata with bookmarks:**
```lua
return {
  ["percent_finished"] = 0.32,
  ["last_xpointer"] = "/body[1]/DocFragment[2]/body[1]/p[12]/span[1]/text()[1].0",
  ["bookmarks"] = {
    {
      ["page"] = 1,
      ["xpointer"] = "/body[1]/DocFragment[1]/body[1]/p[2]/span[1]/text()[1].0",
      ["notes"] = "Key introduction paragraph",
      ["datetime"] = "2026-09-18T10:15:00+00:00",
    },
    {
      ["page"] = 2,
      ["xpointer"] = "/body[1]/DocFragment[2]/body[1]/h2[2]/span[1]/text()[1].0",
      ["notes"] = "Main theorem",
      ["datetime"] = "2026-09-18T14:30:00+00:00",
    },
  },
  ["statistics"] = {
    ["total_time_spent"] = 1800,
  },
}
```

### Example 3: PDF Document

**For a PDF (no spine, single document):**
```lua
return {
  ["percent_finished"] = 0.23,
  ["last_xpointer"] = "/body[1]/DocFragment[1]/body[1]/p[8]/span[2]/text()[1].0",
}
```

## Round-Trip Export/Import Guarantees

### Correctness Properties

1. **Position Accuracy:** Export position is accurate to the sentence level (0s character offset). Given the same document and spine structure, importing into KOReader resumes at the exact sentence.

2. **No Data Loss:** All required fields (`last_xpointer`, `percent_finished`) are present in the export. Bookmarks and statistics are preserved when present.

3. **Deterministic Reconstruction:** Kotoba generates the EPUB structure deterministically:
   - Chapters map to spine entries in order
   - Blocks (paragraphs, headings) render in document order with consistent tag names
   - Sentences render as ordered `<span>` children within each block
   - Therefore, the sibling indices in the XPointer are reproducible

### Round-Trip Example

**Start state:**
```
Current position: Block 5, Sentence 3, Chapter 2, Time 90s
```

**Export to KOReader metadata:**
```lua
return {
  ["percent_finished"] = 0.18,
  ["last_xpointer"] = "/body[1]/DocFragment[2]/body[1]/p[5]/span[3]/text()[1].0",
}
```

**Import (open in KOReader):**
- KOReader parses the XPointer
- Navigates spine entry 2 → Chapter 2
- Finds paragraph[5] → Block 5
- Locates span[3] → Sentence 3
- Resumes reading at character 0 of that span

**Result:** Same position, exact match.

## Compatibility Notes

### Supported KOReader Versions

This format is compatible with:
- **KOReader 2024.10+** (tested reference)
- **Older versions:** The format remains compatible because:
  - Explicit `[N]` indices are always parsed correctly
  - Newer crengine versions may omit `[N]` for sole children (optimization), but the parser treats missing index as `[1]`
  - So a writer emitting explicit `[N]` always produces valid output for any version

### Device Compatibility

- **Jailbroken Kindle devices** running KOReader
- **Generic e-readers** with KOReader installed
- **Desktop/mobile** with KOReader installed (via file sync)

### Format Limitations

- **Audio information not preserved:** KOReader has no audio subsystem, so `position_offset_s` is not exported
- **Highlight/annotation content:** Not supported in v1 (reserved for future)
- **Images:** Not included in the generated EPUB (v1 simplification)
- **Formatting:** Simplified to semantic block elements (`h2`, `p`); character-level formatting (bold, italic) not preserved

## Technical Implementation Guide

### XPointer Generation Algorithm

When generating an XPointer for a position:

1. **Locate the chapter:** Find the chapter index in the spine (1-based)
2. **Locate the block:** Count same-tag siblings of the target block among the chapter's direct children (1-based)
3. **Locate the sentence span:** Count `<span>` children within the block (1-based)
4. **Construct the path:**
   ```
   /body[1]/DocFragment[{chapter_idx}]/body[1]/{tag}[{block_idx}]/span[{span_idx}]/text()[1].0
   ```

### Percent Finished Calculation

```python
# Where sentence is the target position, last_block is the final block
percent_finished = sentence.char_start / last_block.char_end
# Clamped to 0.0-1.0
percent_finished = max(0.0, min(1.0, percent_finished))
```

### Lua String Generation

```python
# No Lua runtime needed—just template the string
lua_table = f'''return {{
  ["percent_finished"] = {percent_finished:.4f},
  ["last_xpointer"] = "{escaped_xpointer}",
}}'''
```

Where `escaped_xpointer` escapes any `"` or `\` characters per Lua string literal rules.

## Performance Targets

- **Export generation:** < 100ms for typical documents (whole EPUB + metadata)
- **Import parse time:** Minimal (KOReader's `dofile()` + table extraction, already optimized)
- **Metadata file size:** Typically < 1 KB (just position pointers, not content)

## Verification Checklist

- [ ] **Format is human-readable:** Lua table is inspectable without custom tools
- [ ] **KOReader tools can parse it:** Real device imports and resumes at the correct position
- [ ] **No data loss in round-trip:** Export → import → position matches
- [ ] **Performance < 100ms:** Measured on realistic documents
- [ ] **Bookmarks preserved:** If exported, appear on device
- [ ] **Multi-chapter documents:** Spine indexing correct for all chapters
- [ ] **PDF and EPUB:** Both document types generate valid metadata

## References

- **KOReader repository:** https://github.com/koreader/koreader
- **crengine XPointer implementation:** https://github.com/koreader/crengine/blob/master/src/lvtinydom.cpp (lines 11618+)
- **EPUB3 specification:** https://www.w3.org/publishing/epub32/
