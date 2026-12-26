/** What a file chosen on this computer looks like, read before it is added:
 * an EPUB's own cover, title and author, or a PDF's first page. The api does
 * the same more thoroughly once the book is in (`textpipe/covers.py`). */

export interface BookPreview {
  cover: Blob | null;
  title: string;
  author: string;
}

/** Bigger parts of a file aren't unpacked for a thumbnail. */
const MAX_BYTES = 25 * 1024 * 1024;
const PDF_COVER_WIDTH = 144;

interface ZipEntry {
  method: number;
  packed: number;
  size: number;
  offset: number;
}

/** The files in a zip, from the list at its end; only that list is read. */
async function zipEntries(file: Blob): Promise<Map<string, ZipEntry>> {
  const tailStart = Math.max(0, file.size - 65_557); // the end record and the longest comment
  const tail = new DataView(await file.slice(tailStart).arrayBuffer());
  let end = tail.byteLength - 22;
  while (end >= 0 && tail.getUint32(end, true) !== 0x06054b50) end--;
  if (end < 0) throw new Error("not a zip file");
  const listStart = tail.getUint32(end + 16, true);
  const list = new DataView(await file.slice(listStart, listStart + tail.getUint32(end + 12, true)).arrayBuffer());
  const entries = new Map<string, ZipEntry>();
  for (let at = 0; at + 46 <= list.byteLength && list.getUint32(at, true) === 0x02014b50; ) {
    const nameLength = list.getUint16(at + 28, true);
    const name = new TextDecoder().decode(new Uint8Array(list.buffer, at + 46, nameLength));
    entries.set(name, {
      method: list.getUint16(at + 10, true),
      packed: list.getUint32(at + 20, true),
      size: list.getUint32(at + 24, true),
      offset: list.getUint32(at + 42, true),
    });
    at += 46 + nameLength + list.getUint16(at + 30, true) + list.getUint16(at + 32, true);
  }
  return entries;
}

async function unzip(file: Blob, entry: ZipEntry | undefined): Promise<ArrayBuffer | null> {
  if (!entry || entry.size > MAX_BYTES || (entry.method !== 0 && entry.method !== 8)) return null;
  const head = new DataView(await file.slice(entry.offset, entry.offset + 30).arrayBuffer());
  const start = entry.offset + 30 + head.getUint16(26, true) + head.getUint16(28, true);
  const packed = await file.slice(start, start + entry.packed).arrayBuffer();
  if (entry.method === 0) return packed;
  return new Response(new Response(packed).body!.pipeThrough(new DecompressionStream("deflate-raw"))).arrayBuffer();
}

/** `href` in the file `base` -> its path in the zip. */
function resolvePath(base: string, href: string): string {
  try {
    return decodeURIComponent(new URL(href, `http://book/${base}`).pathname.slice(1));
  } catch {
    return "";
  }
}

async function epubPreview(file: Blob): Promise<BookPreview> {
  const zip = await zipEntries(file);
  const text = async (path: string) => new TextDecoder().decode((await unzip(file, zip.get(path))) ?? new ArrayBuffer(0));
  const xml = async (path: string) => new DOMParser().parseFromString(await text(path), "application/xml");
  const all = (doc: Document, tag: string) => [...doc.getElementsByTagNameNS("*", tag)];

  const container = await xml("META-INF/container.xml");
  const opfPath = all(container, "rootfile")[0]?.getAttribute("full-path") ?? "";
  const opf = await xml(opfPath);
  const words = (tag: string) => all(opf, tag).map((el) => (el.textContent ?? "").replace(/\s+/g, " ").trim()).filter(Boolean);

  const items = all(opf, "item").map((el) => ({
    id: el.getAttribute("id"),
    path: resolvePath(opfPath, el.getAttribute("href") ?? ""),
    type: el.getAttribute("media-type") ?? "",
    properties: (el.getAttribute("properties") ?? "").split(/\s+/),
  }));
  const image = (path: string) => items.find((i) => i.path === path && i.type.startsWith("image/"));
  const firstImageOn = async (path: string | undefined) => {
    if (!path) return undefined;
    for (const m of (await text(path)).matchAll(/<(?:img|image)\b[^>]*?\s(?:src|(?:xlink:)?href)\s*=\s*["']([^"']+)/gi)) {
      const found = image(resolvePath(path, m[1]));
      if (found) return found;
    }
    return undefined;
  };

  // The same order as the api: declared, then the cover page, then the first page.
  const declared = all(opf, "meta").filter((m) => m.getAttribute("name") === "cover").map((m) => m.getAttribute("content"));
  const guide = all(opf, "reference").find((r) => r.getAttribute("type")?.toLowerCase() === "cover")?.getAttribute("href");
  const guidePath = guide ? resolvePath(opfPath, guide) : undefined;
  const firstPage = all(opf, "itemref")
    .map((ref) => items.find((i) => i.id === ref.getAttribute("idref")))
    .find((i) => i && !i.properties.includes("nav"));
  const item =
    items.find((i) => i.id && declared.includes(i.id) && i.type.startsWith("image/")) ??
    items.find((i) => i.properties.includes("cover-image")) ??
    (guidePath ? (image(guidePath) ?? (await firstImageOn(guidePath))) : undefined) ??
    (await firstImageOn(firstPage?.path));
  const data = item && (await unzip(file, zip.get(item.path)).catch(() => null));
  return {
    cover: data ? new Blob([data], { type: item.type }) : null,
    title: words("title")[0] ?? "",
    author: words("creator").slice(0, 2).join(", "),
  };
}

async function pdfPreview(file: Blob, signal: AbortSignal): Promise<BookPreview> {
  const { openPdfFile } = await import("./pdf");
  let failed: (err: unknown) => void = () => {};
  const broken = new Promise<never>((_, reject) => (failed = reject));
  broken.catch(() => {});
  const { pdf, close } = await openPdfFile(file, signal, failed);
  try {
    const canvas = document.createElement("canvas");
    const draw = async () => {
      const page = await pdf.getPage(1);
      const viewport = page.getViewport({ scale: PDF_COVER_WIDTH / page.getViewport({ scale: 1 }).width });
      canvas.width = Math.ceil(viewport.width);
      canvas.height = Math.ceil(viewport.height);
      await page.render({ canvas, viewport }).promise;
    };
    await Promise.race([draw(), broken]);
    // A PDF's own title is often a leftover ("Microsoft Word - draft3"): the file name says more.
    return { cover: await new Promise((done) => canvas.toBlob(done)), title: "", author: "" };
  } finally {
    close();
  }
}

/** One file at a time: fifty chosen books aren't all opened at once. */
let queue: Promise<unknown> = Promise.resolve();

/** null: nothing to show for this file (another format, damaged, locked). */
export function readBookPreview(file: File, signal: AbortSignal): Promise<BookPreview | null> {
  const name = file.name.toLowerCase();
  const read = async () => {
    if (signal.aborted) return null;
    try {
      if (name.endsWith(".epub") || file.type === "application/epub+zip") return await epubPreview(file);
      if (name.endsWith(".pdf") || file.type === "application/pdf") return await pdfPreview(file, signal);
    } catch {
      // Not the place to report it: adding the book does.
    }
    return null;
  };
  const result = queue.then(read);
  queue = result;
  return result;
}
