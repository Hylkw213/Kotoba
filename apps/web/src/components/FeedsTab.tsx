import { useCallback, useEffect, useState } from "react";
import * as api from "../api/client";
import type { Feed, FeedItem } from "../api/types";
import { formatRelativeDate } from "../lib/relativeDate";
import { useReaderStore } from "../store/reader";
import { AddLinkForm } from "./AddLinkForm";
import { uploadErrorMessage } from "./Upload";

/** "Feeds" (#140, proof of concept): RSS and Atom feeds and their items. An
 * item is only a line here until you choose **Listen** (makes a document and
 * opens it) or **Save** (makes it and stays). Feeds are fetched when they
 * are added and with **Refresh**, never by themselves. */
export function FeedsTab({ onSelect }: { onSelect: (docId: string) => void }) {
  const documents = useReaderStore((s) => s.documents);
  const trackDocument = useReaderStore((s) => s.trackDocument);
  const [feeds, setFeeds] = useState<Feed[] | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [items, setItems] = useState<{ feedId: string; list: FeedItem[] } | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [confirmingRemove, setConfirmingRemove] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busyItem, setBusyItem] = useState<string | null>(null);
  const [itemError, setItemError] = useState<{ id: string; text: string } | null>(null);

  const selected = feeds?.find((f) => f.id === selectedId) ?? feeds?.[0] ?? null;
  const feedId = selected?.id ?? null;

  const loadFeeds = useCallback(async () => {
    try {
      setFeeds(await api.listFeeds());
    } catch (err) {
      setFeeds((f) => f ?? []);
      setError(uploadErrorMessage(err));
    }
  }, []);

  useEffect(() => {
    void loadFeeds();
  }, [loadFeeds]);

  const refreshedAt = selected?.refreshed_at;
  useEffect(() => {
    setConfirmingRemove(false);
    if (!feedId) return;
    let current = true;
    api.listFeedItems(feedId).then(
      (list) => current && setItems({ feedId, list }),
      (err) => current && setError(uploadErrorMessage(err)),
    );
    return () => {
      current = false;
    };
  }, [feedId, refreshedAt]);

  async function addFeed(url: string): Promise<void> {
    const feed = await api.addFeed(url);
    setError(null);
    await loadFeeds();
    setSelectedId(feed.id);
  }

  async function refresh(): Promise<void> {
    if (!feedId || refreshing) return;
    setRefreshing(true);
    setError(null);
    try {
      const feed = await api.refreshFeed(feedId);
      setFeeds((all) => all?.map((f) => (f.id === feed.id ? feed : f)) ?? null);
    } catch (err) {
      setError(uploadErrorMessage(err));
    } finally {
      setRefreshing(false);
    }
  }

  async function remove(): Promise<void> {
    if (!feedId) return;
    setError(null);
    try {
      await api.deleteFeed(feedId);
      setSelectedId(null);
      await loadFeeds();
    } catch (err) {
      setError(uploadErrorMessage(err));
    }
  }

  async function makeDocument(item: FeedItem, open: boolean): Promise<void> {
    if (!feedId || busyItem) return;
    setBusyItem(item.id);
    setItemError(null);
    try {
      const doc = await api.createDocumentFromFeedItem(feedId, item.id);
      trackDocument(doc);
      setItems((s) =>
        s && s.feedId === feedId
          ? { ...s, list: s.list.map((i) => (i.id === item.id ? { ...i, document_id: doc.id } : i)) }
          : s,
      );
      if (open) onSelect(doc.id);
    } catch (err) {
      setItemError({ id: item.id, text: uploadErrorMessage(err) });
    } finally {
      setBusyItem(null);
    }
  }

  const shown = items && items.feedId === feedId ? items.list : null;
  const docIds = new Set(documents.map((d) => d.id));

  return (
    <div className="library-panel feeds">
      <AddLinkForm
        label="Link to a feed or site"
        placeholder="Paste the link of a feed, or of a site that has one"
        button="Add feed"
        busyText="Adding…"
        onAdd={addFeed}
      />
      {error && (
        <p className="add-link-error" role="alert">
          {error}
        </p>
      )}
      {feeds?.length === 0 && (
        <p className="library-tab-message">No feeds yet. Add one to see its articles here and listen to them.</p>
      )}
      {selected && (
        <>
          <div className="feeds-toolbar">
            <select aria-label="Feed" value={selected.id} onChange={(e) => setSelectedId(e.target.value)}>
              {feeds!.map((f) => (
                <option key={f.id} value={f.id}>
                  {f.title}
                </option>
              ))}
            </select>
            <button type="button" disabled={refreshing} onClick={() => void refresh()}>
              {refreshing ? "Refreshing…" : "Refresh"}
            </button>
            {confirmingRemove ? (
              <>
                <button type="button" className="feeds-danger" onClick={() => void remove()}>
                  Remove feed
                </button>
                <button type="button" onClick={() => setConfirmingRemove(false)}>
                  Cancel
                </button>
                <span className="feeds-note">Articles you saved stay.</span>
              </>
            ) : (
              <button type="button" onClick={() => setConfirmingRemove(true)}>
                Remove…
              </button>
            )}
          </div>
          {shown?.length === 0 && <p className="library-tab-message">This feed has no articles.</p>}
          <ul className="feeds-items" aria-label={`Articles in ${selected.title}`}>
            {shown?.map((item) => {
              const savedId = item.document_id && docIds.has(item.document_id) ? item.document_id : null;
              const busy = busyItem === item.id;
              const meta = [item.author, item.published_at && formatRelativeDate(item.published_at)].filter(Boolean);
              return (
                <li key={item.id} className="feeds-item">
                  <div className="feeds-item-text">
                    <h3>{item.title}</h3>
                    {meta.length > 0 && <p className="feeds-item-meta">{meta.join(" · ")}</p>}
                    {item.summary && item.summary !== item.title && <p className="feeds-item-summary">{item.summary}</p>}
                    {itemError?.id === item.id && (
                      <p className="add-link-error" role="alert">
                        {itemError.text}
                      </p>
                    )}
                  </div>
                  <div className="feeds-item-actions">
                    {savedId ? (
                      <button type="button" onClick={() => onSelect(savedId)}>
                        Open
                      </button>
                    ) : item.url ? (
                      <>
                        <button type="button" disabled={busyItem !== null} onClick={() => void makeDocument(item, true)}>
                          {busy ? "Getting it…" : "Listen"}
                        </button>
                        <button type="button" disabled={busyItem !== null} onClick={() => void makeDocument(item, false)}>
                          Save
                        </button>
                      </>
                    ) : null}
                    {item.url && (
                      <a href={item.url} target="_blank" rel="noreferrer">
                        Original
                      </a>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </div>
  );
}
