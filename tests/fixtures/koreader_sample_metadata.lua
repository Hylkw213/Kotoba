-- KOReader-compatible metadata file (Lua format)
-- This is a sample metadata.epub.lua file as written by Kotoba and read by KOReader
-- Reference: github.com/koreader/koreader (frontend/docsettings.lua)
--
-- File location: <book_filename>.sdr/metadata.epub.lua
-- Load via: dofile("path/to/metadata.epub.lua")
--
-- Fields explained:
--   percent_finished: Float 0.0-1.0, drives the library progress bar and resume position estimate
--   last_xpointer: XPointer string (DOM path), drives exact resume position in KOReader
--   bookmarks: Array of bookmark tables with position/notes/timestamp
--   statistics: Reading stats (informational, not used for positioning)

return {
  -- Essential: the reading position as a KOReader XPointer
  -- XPointer grammar: /body[1]/DocFragment[SPINE_IDX]/body[1]/TAG[BLOCK_IDX]/span[SPAN_IDX]/text()[1].0
  -- - SPINE_IDX: 1-based chapter index in the EPUB spine
  -- - TAG: Block element name (h2 for headings, p for paragraphs)
  -- - BLOCK_IDX: 1-based position among same-tag siblings
  -- - SPAN_IDX: 1-based position among <span> children (sentences)
  -- - .0: Character offset (always 0 for sentence-level positioning)
  ["last_xpointer"] = "/body[1]/DocFragment[2]/body[1]/p[8]/span[3]/text()[1].0",

  -- Essential: reading progress as a fraction
  -- This is calculated as: sentence.char_start / last_block.char_end
  -- Used by KOReader for library display and progress bar
  ["percent_finished"] = 0.2847,

  -- Optional: array of bookmarks (user-placed markers with optional notes)
  ["bookmarks"] = {
    {
      -- Page is informational; for EPUB typically matches spine index
      ["page"] = 1,
      -- XPointer to the bookmarked position (same format as last_xpointer)
      ["xpointer"] = "/body[1]/DocFragment[1]/body[1]/p[3]/span[2]/text()[1].0",
      -- Optional user notes associated with this bookmark
      ["notes"] = "Important definition here",
      -- ISO8601 timestamp of when the bookmark was created
      ["datetime"] = "2026-09-18T10:15:30+00:00",
    },
    {
      ["page"] = 2,
      ["xpointer"] = "/body[1]/DocFragment[2]/body[1]/h2[1]/span[1]/text()[1].0",
      ["notes"] = "Chapter start - key concepts introduced",
      ["datetime"] = "2026-09-18T12:45:15+00:00",
    },
    {
      -- Bookmark without notes is also valid
      ["page"] = 5,
      ["xpointer"] = "/body[1]/DocFragment[5]/body[1]/p[12]/span[1]/text()[1].0",
      ["datetime"] = "2026-09-18T14:20:00+00:00",
    },
  },

  -- Optional: reading statistics (used by KOReader for library display only)
  ["statistics"] = {
    -- Total time spent reading this document (seconds)
    ["total_time_spent"] = 3450,
  },

  -- Optional: document metadata (added by modern KOReader)
  ["title"] = "Sample Document",
  ["author"] = "Example Author",

  -- Reserved fields (other KOReader features, not used by Kotoba export)
  -- ["highlight"] = { ... }     -- Highlight ranges (future)
  -- ["annotations"] = { ... }   -- Annotations (future)
  -- ["series"] = "Series Name"  -- Series metadata
}
