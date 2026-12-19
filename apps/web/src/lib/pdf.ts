/** Opens a book's original PDF with PDF.js. Everything comes from the app
 * itself: PDF.js and its worker are bundled, its data files (character maps,
 * standard fonts, image decoders) are copied to `/pdfjs/` by
 * `vite.config.ts`, and the file comes from the api in pieces, so that a big
 * scan doesn't have to be read whole.
 *
 * PDF.js is loaded on first use: most books never need it. */

import type { PDFDocumentProxy } from "pdfjs-dist";
import { docSourceUrl } from "../api/client";

export type { PDFDocumentProxy, PDFPageProxy, RenderTask } from "pdfjs-dist";

const CHUNK_BYTES = 256 * 1024;

export interface OpenPdf {
  pdf: PDFDocumentProxy;
  close: () => void;
}

async function fetchRange(url: string, begin: number, end: number, signal: AbortSignal): Promise<Response> {
  const res = await fetch(url, { headers: { Range: `bytes=${begin}-${end - 1}` }, signal });
  if (!res.ok) throw new Error(`couldn't read the PDF (${res.status})`);
  return res;
}

/** `signal` ends the opening; once open, use `close`. `onError` hears about a
 * part of the file that can't be read later on. */
export async function openPdf(docId: string, signal: AbortSignal, onError: (err: unknown) => void): Promise<OpenPdf> {
  const url = docSourceUrl(docId);
  const abort = new AbortController();
  const stop = () => abort.abort();
  signal.addEventListener("abort", stop, { once: true });
  let worker: Worker | null = null;
  try {
    signal.throwIfAborted();
    const [pdfjs, first] = await Promise.all([import("pdfjs-dist"), fetchRange(url, 0, CHUNK_BYTES, abort.signal)]);
    const initial = new Uint8Array(await first.arrayBuffer());
    const total = Number(/\/(\d+)$/.exec(first.headers.get("content-range") ?? "")?.[1] ?? initial.length);
    signal.throwIfAborted();

    // Own fetches instead of PDF.js's: it uses `fetch` for http(s) only, and
    // the desktop app's pages are on kotoba://.
    class ApiTransport extends pdfjs.PDFDataRangeTransport {
      requestDataRange(begin: number, end: number) {
        fetchRange(url, begin, end, abort.signal)
          .then((res) => res.arrayBuffer())
          .then((buf) => this.onDataRange(begin, new Uint8Array(buf)))
          .catch((err) => {
            if (!abort.signal.aborted) onError(err);
          });
      }
    }

    worker = new Worker(new URL("pdfjs-dist/build/pdf.worker.min.mjs", import.meta.url), { type: "module" });
    const dead = new Promise<never>((_, reject) => {
      worker!.addEventListener("error", (e) => reject(new Error(e.message || "the PDF viewer didn't start")));
      abort.signal.addEventListener("abort", () => reject(abort.signal.reason), { once: true });
    });
    dead.catch(() => {});
    const asset = (dir: string) => new URL(`/pdfjs/${dir}/`, document.baseURI).href;
    const task = pdfjs.getDocument({
      ...(total > initial.length
        ? { range: new ApiTransport(total, initial), rangeChunkSize: CHUNK_BYTES, disableAutoFetch: true, disableStream: true }
        : { data: initial }),
      worker: pdfjs.PDFWorker.create({ port: worker, verbosity: pdfjs.VerbosityLevel.ERRORS }),
      cMapUrl: asset("cmaps"),
      cMapPacked: true,
      standardFontDataUrl: asset("standard_fonts"),
      wasmUrl: asset("wasm"),
      iccUrl: asset("iccs"),
      useWorkerFetch: true,
      enableXfa: false,
      verbosity: pdfjs.VerbosityLevel.ERRORS,
    });
    const pdf = await Promise.race([task.promise, dead]);
    return {
      pdf,
      close: () => {
        stop();
        const w = worker;
        // `destroy` waits for the worker's answer; don't depend on it.
        void Promise.race([task.destroy(), new Promise((r) => setTimeout(r, 1000))])
          .catch(() => {})
          .finally(() => w?.terminate());
      },
    };
  } catch (err) {
    stop();
    worker?.terminate();
    throw err;
  } finally {
    signal.removeEventListener("abort", stop);
  }
}
