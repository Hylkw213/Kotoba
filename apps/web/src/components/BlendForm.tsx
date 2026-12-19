import { useState } from "react";
import { IconClose } from "./modalIcons";

export const MIN_BLEND = 2;
export const MAX_BLEND = 4;

export interface BlendPart {
  id: string;
  name: string;
  weight: number;
}

/** Weight percentages (rounded) for display; empty/zero-sum -> zeros. */
export function percentages(weights: number[]): number[] {
  const sum = weights.reduce((a, b) => a + b, 0);
  return weights.map((w) => (sum > 0 ? Math.round((w / sum) * 100) : 0));
}

/** The voice panel's footer while blending: the voices ticked in the list
 * above it, how much of each, and a name. An empty name uses the suggested
 * one ("Heart + Alloy"). */
export function BlendForm({
  parts,
  busy,
  onWeight,
  onRemove,
  onCancel,
  onCreate,
}: {
  parts: BlendPart[];
  busy: boolean;
  onWeight: (id: string, weight: number) => void;
  onRemove: (id: string) => void;
  onCancel: () => void;
  onCreate: (name: string) => void;
}) {
  const [name, setName] = useState("");
  const pcts = percentages(parts.map((p) => p.weight));
  const suggested = parts.map((p) => p.name).join(" + ").slice(0, 60);
  const enough = parts.length >= MIN_BLEND;

  return (
    <form
      className="blend-form"
      aria-label="Blend voices"
      onSubmit={(e) => {
        e.preventDefault();
        if (enough && !busy) onCreate(name.trim() || suggested);
      }}
    >
      <p className="blend-form-hint" role="status">
        {enough
          ? parts.length < MAX_BLEND
            ? "Drag to set how much of each voice you hear."
            : `That's the most voices a blend can have (${MAX_BLEND}).`
          : `Pick ${parts.length === 0 ? "two" : "another"} voice${parts.length === 0 ? "s" : ""} from the list to blend.`}
      </p>
      {parts.map((p, i) => (
        <div className="blend-form-row" key={p.id}>
          <span className="blend-form-voice" title={p.name}>{p.name}</span>
          <input
            type="range"
            min={1}
            max={100}
            aria-label={`Amount of ${p.name}`}
            aria-valuetext={`${pcts[i]}%`}
            value={p.weight}
            onChange={(e) => onWeight(p.id, Number(e.target.value))}
          />
          <span className="blend-form-pct" data-testid="blend-pct">{pcts[i]}%</span>
          <button
            type="button"
            className="voice-row-icon"
            aria-label={`Remove ${p.name} from the blend`}
            onClick={() => onRemove(p.id)}
          >
            <IconClose />
          </button>
        </div>
      ))}
      {enough && (
        <input
          type="text"
          className="blend-form-name"
          placeholder={suggested}
          aria-label="Blend name"
          maxLength={60}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      )}
      <div className="voice-picker-confirm-actions">
        <button type="button" className="voice-picker-manage" onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" className="settings-save" disabled={!enough || busy}>
          {busy ? "Creating…" : "Create and use"}
        </button>
      </div>
    </form>
  );
}
