/** One run for a burst of calls: at most one at a time and one per `ms`, and
 * always one after the last call. For "fetch it all again" on server events: a
 * script that changes 100 books sends 100 of them, and answers that overlap
 * could leave an old one on screen. */
export function coalesce(run: () => Promise<unknown>, ms = 250): () => void {
  let busy = false;
  let again = false;
  async function loop() {
    busy = true;
    do {
      await new Promise((r) => setTimeout(r, ms));
      again = false;
      await run().catch(() => {});
    } while (again);
    busy = false;
  }
  return () => {
    again = true;
    if (!busy) void loop();
  };
}
