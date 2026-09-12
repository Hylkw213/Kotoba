import type { ReactNode } from "react";
import type { Block, DocumentText } from "../api/types";

/** Renders ONLY the given chapter's blocks (per the plan: `TextView`
 * renders one chapter at a time, not the whole document), one
 * `<span data-sentence-id>` per sentence. Skippable blocks (caption /
 * footnote / table) are styled muted with a small kind label; headings
 * (`title` / `section-header`) get their own heading elements.
 *
 * Word-level spans and click-to-seek land in M3 with the player — for now
 * sentence spans exist so that milestone doesn't need to touch this
 * component's structure, just add behavior to the spans.
 */
export function TextView({ text, chapterId }: { text: DocumentText; chapterId: string }) {
  const blocks = text.blocks.filter((b) => b.chapter_id === chapterId);

  if (blocks.length === 0) {
    return <div className="reader-empty">This chapter has no readable text.</div>;
  }

  return (
    <div className="reader-column">
      {blocks.map((block) => (
        <BlockView block={block} key={block.id} />
      ))}
    </div>
  );
}

function BlockSentences({ block }: { block: Block }): ReactNode {
  const parts: ReactNode[] = [];
  let cursor = 0;
  for (const sentence of block.sentences) {
    const start = sentence.char_start - block.char_start;
    const end = sentence.char_end - block.char_start;
    if (start > cursor) {
      parts.push(block.text.slice(cursor, start));
    }
    parts.push(
      <span className="sentence" data-sentence-id={sentence.id} key={sentence.id}>
        {block.text.slice(start, end)}
      </span>,
    );
    cursor = end;
  }
  if (cursor < block.text.length) {
    parts.push(block.text.slice(cursor));
  }
  return parts;
}

function BlockView({ block }: { block: Block }) {
  const content = <BlockSentences block={block} />;

  if (block.kind === "title") {
    return <h2 className="block-title">{content}</h2>;
  }
  if (block.kind === "section-header") {
    return <h3 className="block-section-header">{content}</h3>;
  }

  const classes = ["reader-block"];
  if (block.skippable) classes.push("skippable");
  if (block.kind === "list-item") classes.push("list-item");

  return (
    <p className={classes.join(" ")}>
      {block.skippable && <span className="skippable-label">{block.kind}</span>}
      {content}
    </p>
  );
}
