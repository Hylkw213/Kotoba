/** Placeholder for M3. Kept as its own component now so the player
 * milestone only has to fill in behavior, not restructure the layout.
 */
export function PlayerBar() {
  return (
    <div className="player-bar">
      <button disabled aria-label="Play">
        ▶
      </button>
      <span>Playback arrives in M3</span>
    </div>
  );
}
