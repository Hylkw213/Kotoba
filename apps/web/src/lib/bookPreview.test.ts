// @vitest-environment node
// @ts-expect-error -- jsdom comes without types; only its DOMParser is used
import { JSDOM } from "jsdom";
import { deflateRawSync } from "node:zlib";
import { beforeAll, describe, expect, it } from "vitest";
import { readBookPreview } from "./bookPreview";

beforeAll(() => {
  globalThis.DOMParser = new JSDOM().window.DOMParser;
});

/** A zip; every other file in it is packed. */
function zip(files: Record<string, string>): Uint8Array<ArrayBuffer> {
  const parts: Buffer[] = [];
  const list: Buffer[] = [];
  let offset = 0;
  Object.entries(files).forEach(([name, text], i) => {
    const raw = Buffer.from(text);
    const data = i % 2 ? deflateRawSync(raw) : raw;
    const head = Buffer.alloc(30);
    head.writeUInt32LE(0x04034b50, 0);
    head.writeUInt16LE(Buffer.byteLength(name), 26);
    const entry = Buffer.alloc(46);
    entry.writeUInt32LE(0x02014b50, 0);
    entry.writeUInt16LE(i % 2 ? 8 : 0, 10);
    entry.writeUInt32LE(data.length, 20);
    entry.writeUInt32LE(raw.length, 24);
    entry.writeUInt16LE(Buffer.byteLength(name), 28);
    entry.writeUInt32LE(offset, 42);
    list.push(entry, Buffer.from(name));
    parts.push(head, Buffer.from(name), data);
    offset += 30 + Buffer.byteLength(name) + data.length;
  });
  const directory = Buffer.concat(list);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt32LE(directory.length, 12);
  end.writeUInt32LE(offset, 16);
  return new Uint8Array(Buffer.concat([...parts, directory, end]));
}

function epub(opf: string, more: Record<string, string> = {}): File {
  const files = {
    "META-INF/container.xml": `<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles></container>`,
    "OPS/book.opf": `<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/">${opf}</package>`,
    ...more,
  };
  return new File([zip(files)], "x.epub");
}

const read = (file: File) => readBookPreview(file, new AbortController().signal);
const about = `<dc:title> A Different
  Kind of Power </dc:title><dc:creator>Jacinda Ardern</dc:creator>`;

describe("readBookPreview", () => {
  it("reads the title, the author and a declared cover", async () => {
    const book = await read(
      epub(
        `<metadata>${about}<meta name="cover" content="c"/></metadata><manifest><item id="c" href="img/my%20cover.jpg" media-type="image/jpeg"/></manifest>`,
        { "OPS/img/my cover.jpg": "COVER" },
      ),
    );
    expect(book).toMatchObject({ title: "A Different Kind of Power", author: "Jacinda Ardern" });
    expect(await book!.cover!.text()).toBe("COVER");
    expect(book!.cover!.type).toBe("image/jpeg");
  });

  it("finds a cover marked the EPUB 3 way", async () => {
    const book = await read(epub(`<manifest><item id="a" href="a.png" media-type="image/png" properties="cover-image"/></manifest>`, { x: "", "OPS/a.png": "THREE" }));
    expect(await book!.cover!.text()).toBe("THREE");
    expect(book!.title).toBe("");
  });

  it("falls back to the first picture on the first page, past the contents", async () => {
    const book = await read(
      epub(
        `<metadata>${about}</metadata><manifest><item id="n" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/><item id="p" href="text/p.xhtml" media-type="application/xhtml+xml"/><item id="i" href="i.png" media-type="image/png"/></manifest><spine><itemref idref="n"/><itemref idref="p"/></spine>`,
        { "OPS/text/p.xhtml": `<html><head><title/></head><body><svg><image width="1" xlink:href="../i.png"/></svg></body></html>`, "OPS/i.png": "FIRST" },
      ),
    );
    expect(await book!.cover!.text()).toBe("FIRST");
  });

  it("has the title without a cover, and nothing for a damaged file or another format", async () => {
    expect(await read(epub(`<metadata>${about}</metadata>`))).toMatchObject({ title: "A Different Kind of Power", cover: null });
    expect(await read(new File(["not a zip"], "x.epub"))).toBeNull();
    expect(await read(new File(["text"], "x.txt"))).toBeNull();
  });
});
