/** EventSource wrapper with typed named events.
 *
 * Reconnection is handled by the browser's native `EventSource` (it
 * automatically retries with a backoff after the connection drops — see
 * the WHATWG spec's "reestablish the connection" step); we just need to
 * re-attach listeners once, which `EventSource` preserves across
 * reconnects since it's the same object.
 *
 * It gives up for good, though, when the answer is an error instead of a
 * stream, as the desktop app's 502 while the api restarts is: then we open
 * a new one (`RETRY_MS`).
 *
 * Callers (App.tsx, PlayerContext, ExportDialog, ExportsPanel, ...) each
 * subscribe to the same per-doc URL independently, which used to mean one
 * `EventSource` (one HTTP connection) per subscriber — 2-3 long-lived
 * connections per open document, competing with audio fetches for the
 * browser's 6-per-host HTTP/1.1 connection limit. Instead we keep a
 * registry of one shared `EventSource` per URL, ref-counted across
 * subscribers: the first `subscribeToEvents` call for a URL opens the
 * socket, later calls attach their own handlers to the same socket, and
 * `close()` detaches only that subscriber's handlers. The socket itself
 * closes once the last subscriber has closed — after a short grace period,
 * so a document switch that closes and immediately re-subscribes to the
 * same URL doesn't tear down and reopen the connection.
 */

export type SSEHandler<T> = (data: T) => void;

export interface SSESubscription {
  close: () => void;
}

const CLOSE_GRACE_MS = 250;
const RETRY_MS = 2000;
/** `EventSource.CLOSED`. */
const CLOSED = 2;

interface SharedConnection {
  source: EventSource;
  refCount: number;
  closeTimer: ReturnType<typeof setTimeout> | null;
  retryTimer: ReturnType<typeof setTimeout> | null;
  /** Something may have been sent that didn't reach us. */
  missed: boolean;
  /** Per-subscriber listeners, keyed by event name, so a subscriber only
   * ever sees the events it registered for and one subscriber's throwing
   * handler can't stop another's from running. */
  listenersByEvent: Map<string, Set<SSEHandler<any>>>;
  errorHandlers: Set<(ev: Event) => void>;
  reconnectHandlers: Set<() => void>;
}

const connections = new Map<string, SharedConnection>();

function getOrCreateConnection(url: string): SharedConnection {
  const existing = connections.get(url);
  if (existing) {
    if (existing.closeTimer !== null) {
      clearTimeout(existing.closeTimer);
      existing.closeTimer = null;
    }
    return existing;
  }

  const conn: SharedConnection = {
    source: new EventSource(url),
    refCount: 0,
    closeTimer: null,
    retryTimer: null,
    missed: false,
    listenersByEvent: new Map(),
    errorHandlers: new Set(),
    reconnectHandlers: new Set(),
  };

  listenTo(conn, url);
  connections.set(url, conn);
  return conn;
}

/** Hooks `conn` up to its (new) `source`. */
function listenTo(conn: SharedConnection, url: string): void {
  const { source } = conn;
  for (const eventName of conn.listenersByEvent.keys()) dispatchFrom(conn, eventName);

  source.addEventListener("open", () => {
    if (conn.missed) for (const handler of conn.reconnectHandlers) handler();
    conn.missed = true;
  });

  source.addEventListener("error", (ev) => {
    // Also when it is the first try (the api was still starting): what is on
    // screen was loaded before the events came through.
    conn.missed = true;
    if (source.readyState === CLOSED && conn.retryTimer === null) {
      conn.retryTimer = setTimeout(() => {
        conn.retryTimer = null;
        conn.source = new EventSource(url);
        listenTo(conn, url);
      }, RETRY_MS);
    }
    for (const handler of conn.errorHandlers) {
      try {
        handler(ev);
      } catch (err) {
        // Don't let one subscriber's error handler break others.
        console.error("SSE error handler threw", err);
      }
    }
  });
}

function addEventDispatcher(conn: SharedConnection, eventName: string) {
  if (conn.listenersByEvent.has(eventName)) return;
  conn.listenersByEvent.set(eventName, new Set());
  dispatchFrom(conn, eventName);
}

function dispatchFrom(conn: SharedConnection, eventName: string) {
  const handlers = conn.listenersByEvent.get(eventName)!;
  conn.source.addEventListener(eventName, (ev) => {
    const raw = (ev as MessageEvent<string>).data;
    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      // Not JSON: handlers expect typed data, so drop rather than pass a raw string.
      console.warn(`SSE "${eventName}" event had non-JSON data; dropped`, raw);
      return;
    }
    for (const handler of handlers) {
      try {
        handler(parsed);
      } catch (err) {
        // Isolate one subscriber's handler failure from the rest.
        console.error(`SSE "${eventName}" handler threw`, err);
      }
    }
  });
}

/** `handlers` maps SSE `event:` names to typed callbacks; the payload is
 * JSON-parsed from `data:` before being passed to the handler.
 */
export function subscribeToEvents(
  url: string,
  handlers: Record<string, SSEHandler<any>>,
  onError?: (ev: Event) => void,
  /** The connection is back after a drop, or came late: what was sent
   * meanwhile is lost. */
  onReconnect?: () => void,
): SSESubscription {
  const conn = getOrCreateConnection(url);
  conn.refCount += 1;

  const ownHandlers: Array<[string, SSEHandler<any>]> = [];
  for (const [eventName, handler] of Object.entries(handlers)) {
    addEventDispatcher(conn, eventName);
    conn.listenersByEvent.get(eventName)!.add(handler);
    ownHandlers.push([eventName, handler]);
  }

  if (onError) {
    conn.errorHandlers.add(onError);
  }

  if (onReconnect) conn.reconnectHandlers.add(onReconnect);

  let closed = false;
  return {
    close: () => {
      if (closed) return;
      closed = true;

      for (const [eventName, handler] of ownHandlers) {
        conn.listenersByEvent.get(eventName)?.delete(handler);
      }
      if (onError) {
        conn.errorHandlers.delete(onError);
      }

      if (onReconnect) conn.reconnectHandlers.delete(onReconnect);

      conn.refCount -= 1;
      if (conn.refCount <= 0 && conn.closeTimer === null) {
        conn.closeTimer = setTimeout(() => {
          if (conn.refCount <= 0) {
            if (conn.retryTimer !== null) clearTimeout(conn.retryTimer);
            conn.source.close();
            connections.delete(url);
          }
        }, CLOSE_GRACE_MS);
      }
    },
  };
}

export function docEventsUrl(docId: string): string {
  return `/api/docs/${docId}/events`;
}

export function globalEventsUrl(): string {
  return "/api/events";
}
