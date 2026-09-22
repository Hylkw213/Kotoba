/**
 * "Ready to fly?" screen (M7.4, plan's "Reachability" #8): verifies, on
 * demand, every precondition the plan's "Reachability" section lists for
 * the app to actually load in airplane mode -- a controlling service
 * worker, persisted storage, a cached app shell -- plus, per downloaded
 * book, REAL coverage (`offline/download.ts`'s `getBookCoverage`, never a
 * manifest flag alone). The point of this screen is exactly the plan's
 * framing: "the gap is known on the ground, not discovered in the air."
 *
 * Every check here re-verifies from the actual browser API at the moment
 * the screen is opened (or "Recheck" is tapped) -- it does not trust
 * anything cached from an earlier registration/download pass in this
 * session, for the same reason `getBookCoverage` never trusts the
 * manifest alone: Chrome can silently evict storage between visits.
 */

import { useEffect, useState } from "react";
import { useReaderStore } from "../../src/store/reader";
import { isShellCacheName } from "../offline/cacheKeys";
import { listManifests, openDb } from "../offline/db";
import { describeChapterCoverage, getBookCoverage, openDownloadDeps, type BookCoverageResult } from "../offline/download";

interface InfraChecks {
  swControlling: boolean;
  storagePersisted: boolean;
  shellCached: boolean;
}

interface BookRow {
  docId: string;
  title: string;
  result: BookCoverageResult | null;
}

async function checkInfra(): Promise<InfraChecks> {
  const swControlling = "serviceWorker" in navigator && !!navigator.serviceWorker.controller;

  let storagePersisted = false;
  try {
    storagePersisted = (await navigator.storage?.persisted?.()) ?? false;
  } catch {
    storagePersisted = false;
  }

  let shellCached = false;
  try {
    const names = await caches.keys();
    for (const name of names) {
      if (!isShellCacheName(name)) continue;
      const cache = await caches.open(name);
      if (await cache.match("/index.html")) {
        shellCached = true;
        break;
      }
    }
  } catch {
    shellCached = false;
  }

  return { swControlling, storagePersisted, shellCached };
}

async function loadBookRows(titleByDocId: Map<string, string>): Promise<BookRow[]> {
  const db = await openDb();
  const manifests = await listManifests(db);
  const rows: BookRow[] = [];
  for (const manifest of manifests) {
    const deps = await openDownloadDeps(manifest.docId);
    const result = await getBookCoverage(manifest.docId, deps);
    rows.push({
      docId: manifest.docId,
      title: titleByDocId.get(manifest.docId) ?? manifest.docId,
      result,
    });
  }
  return rows;
}

function CheckRow({ ok, label, hint }: { ok: boolean; label: string; hint?: string }) {
  return (
    <div className={`mobile-preflight-check${ok ? " ok" : " bad"}`}>
      <span className="mobile-preflight-check-icon" aria-hidden="true">
        {ok ? "✓" : "✗"}
      </span>
      <span className="mobile-preflight-check-label">{label}</span>
      {!ok && hint && <span className="mobile-preflight-check-hint">{hint}</span>}
    </div>
  );
}

export function Preflight({ onClose }: { onClose: () => void }) {
  const documents = useReaderStore((s) => s.documents);
  const [infra, setInfra] = useState<InfraChecks | null>(null);
  const [books, setBooks] = useState<BookRow[] | null>(null);
  const [loading, setLoading] = useState(true);

  async function runChecks(): Promise<void> {
    setLoading(true);
    const titleByDocId = new Map(documents.map((d) => [d.id, d.title]));
    const [infraResult, bookRows] = await Promise.all([checkInfra(), loadBookRows(titleByDocId)]);
    setInfra(infraResult);
    setBooks(bookRows);
    setLoading(false);
  }

  useEffect(() => {
    void runChecks();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const allInfraGreen = !!infra && infra.swControlling && infra.storagePersisted && infra.shellCached;

  return (
    <div className="mobile-preflight-overlay" onClick={onClose}>
      <div className="mobile-preflight" onClick={(e) => e.stopPropagation()}>
        <div className="mobile-preflight-header">
          <h2>Ready to fly?</h2>
          <button type="button" className="mobile-icon-button" aria-label="Close" onClick={onClose}>
            &times;
          </button>
        </div>

        {loading ? (
          <div className="mobile-preflight-loading">Checking...</div>
        ) : (
          <>
            <div className={`mobile-preflight-verdict${allInfraGreen ? " ok" : " bad"}`}>
              {allInfraGreen
                ? "The app shell is ready to load offline."
                : "Not ready yet -- see below."}
            </div>

            <section className="mobile-preflight-section">
              <h3>Offline shell</h3>
              <CheckRow
                ok={!!infra?.swControlling}
                label="Service worker controlling this page"
                hint="Reload the app once, then check again."
              />
              <CheckRow
                ok={!!infra?.storagePersisted}
                label="Storage persisted"
                hint="Chrome may evict downloaded books under storage pressure."
              />
              <CheckRow
                ok={!!infra?.shellCached}
                label="App shell cached"
                hint="Reload once while online so the shell can be cached."
              />
            </section>

            <section className="mobile-preflight-section">
              <h3>Books</h3>
              {!books || books.length === 0 ? (
                <div className="mobile-preflight-no-books">No books downloaded yet.</div>
              ) : (
                <ul className="mobile-preflight-books">
                  {books.map((row) => (
                    <li key={row.docId} className="mobile-preflight-book">
                      <span className="mobile-preflight-book-title">{row.title}</span>
                      {row.result ? (
                        <span className="mobile-preflight-book-coverage">
                          {Math.round(row.result.coverage.fraction * 100)}% -- {describeChapterCoverage(row.result.coverage.chapters)}
                          {row.result.stale && <span className="mobile-download-stale"> -- stale</span>}
                        </span>
                      ) : (
                        <span className="mobile-preflight-book-coverage">Not available offline</span>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </>
        )}

        <button type="button" className="mobile-preflight-recheck" onClick={() => void runChecks()} disabled={loading}>
          Recheck
        </button>
      </div>
    </div>
  );
}
