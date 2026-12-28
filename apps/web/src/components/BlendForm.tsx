import { useState } from "react";
import type { BlendComponent } from "../api/types";
import { ListenButton, type Listen } from "./ListenButton";
import { IconClose } from "../ui/icons";
import { Button, ButtonRow, IconButton, Slider, TextInput } from "../ui";

export const MIN_BLEND = 2;
export const MAX_BLEND = 4;

export interface BlendPart {
  id: string;
  name: string;
  weight: number;
}

/** Whole percentages that add up to 100, for display: what rounding down
 * leaves goes to the largest remainders. Empty/zero-sum -> zeros. */
export function percentages(weights: number[]): number[] {
  const sum = weights.reduce((a, b) => a + b, 0);
  if (sum <= 0) return weights.map(() => 0);
  const exact = weights.map((w) => (w / sum) * 100);
  const result = exact.map(Math.floor);
  const order = exact.map((e, i) => [e - result[i], i]).sort((a, b) => b[0] - a[0] || a[1] - b[1]);
  const left = 100 - result.reduce((a, b) => a + b, 0);
  for (const [, i] of order.slice(0, left)) result[i] += 1;
  return result;
}

/** The voice panel's footer while blending: the voices ticked in the list
 * above it, how much of each, and a name. It can't be saved without a name:
 * that is what the player bar and the library show. */
export function BlendForm({
  parts,
  listen,
  onTry,
  loading,
  busy,
  onWeight,
  onRemove,
  onCancel,
  onCreate,
}: {
  parts: BlendPart[];
  listen: Listen;
  /** A sample of the blend as it is now. */
  onTry: (components: BlendComponent[]) => Promise<string>;
  /** The voice model's name while it is still loading. */
  loading: string | null;
  busy: boolean;
  onWeight: (id: string, weight: number) => void;
  onRemove: (id: string) => void;
  onCancel: () => void;
  onCreate: (name: string) => void;
}) {
  const [name, setName] = useState("");
  const components = parts.map((p) => ({ voice: p.id, weight: p.weight }));
  const pcts = percentages(parts.map((p) => p.weight));
  const enough = parts.length >= MIN_BLEND;
  const ready = enough && name.trim() !== "" && !busy;

  return (
    <form
      className="blend-form"
      aria-label="Blend voices"
      onSubmit={(e) => {
        e.preventDefault();
        if (ready) onCreate(name.trim());
      }}
    >
      <p className="blend-form-hint" role="status">
        {enough
          ? parts.length < MAX_BLEND
            ? "Drag to set how much of each voice you hear."
            : `That's the most voices a blend can have (${MAX_BLEND}).`
          : `Pick ${parts.length === 0 ? "two" : "another"} voice${parts.length === 0 ? "s" : ""} from the list to blend.`}
        {enough && loading && ` ${loading} is still loading, so the first Listen takes a little longer.`}
      </p>
      {parts.map((p, i) => (
        <div className="blend-form-row" key={p.id}>
          <span className="blend-form-voice" title={p.name}>{p.name}</span>
          <Slider
            knob="always"
            min={1}
            max={100}
            label={`Amount of ${p.name}`}
            valueText={`${pcts[i]}%`}
            value={p.weight}
            onChange={(v) => onWeight(p.id, v)}
          />
          <span className="blend-form-pct" data-testid="blend-pct">{pcts[i]}%</span>
          <IconButton
            size="sm"
            round
            className="voice-row-icon"
            label={`Remove ${p.name} from the blend`}
            onClick={() => onRemove(p.id)}
          >
            <IconClose />
          </IconButton>
        </div>
      ))}
      {enough && (
        <TextInput
          className="blend-form-name"
          placeholder="Name your blend"
          aria-label="Blend name"
          required
          maxLength={60}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      )}
      <ButtonRow
        align="end"
        start={
          <ListenButton
          listen={listen}
          recipe={JSON.stringify(components)}
          make={() => onTry(components)}
          disabled={!enough || busy}
        />
        }
      >
        <Button className="voice-picker-manage" onClick={onCancel}>
          Cancel
        </Button>
        <Button variant="primary" type="submit" className="settings-save" disabled={!ready}>
          {busy ? "Creating…" : "Create and use"}
        </Button>
      </ButtonRow>
    </form>
  );
}
