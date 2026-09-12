/** EventSource wrapper with typed named events.
 *
 * Reconnection is handled by the browser's native `EventSource` (it
 * automatically retries with a backoff after the connection drops — see
 * the WHATWG spec's "reestablish the connection" step); we just need to
 * re-attach listeners once, which `EventSource` preserves across
 * reconnects since it's the same object.
 */

export type SSEHandler<T> = (data: T) => void;

export interface SSESubscription {
  close: () => void;
}

/** `handlers` maps SSE `event:` names to typed callbacks; the payload is
 * JSON-parsed from `data:` before being passed to the handler.
 */
export function subscribeToEvents(
  url: string,
  handlers: Record<string, SSEHandler<any>>,
  onError?: (ev: Event) => void,
): SSESubscription {
  const source = new EventSource(url);

  for (const [eventName, handler] of Object.entries(handlers)) {
    source.addEventListener(eventName, (ev) => {
      const raw = (ev as MessageEvent<string>).data;
      try {
        handler(JSON.parse(raw));
      } catch {
        handler(raw);
      }
    });
  }

  if (onError) {
    source.addEventListener("error", onError);
  }

  return {
    close: () => source.close(),
  };
}

export function docEventsUrl(docId: string): string {
  return `/api/docs/${docId}/events`;
}

export function globalEventsUrl(): string {
  return "/api/events";
}
