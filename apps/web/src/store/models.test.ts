import { describe, expect, it } from "vitest";
import type { VoiceModel } from "../api/types";
import { visibleEngines } from "./models";

const model = (id: string, enabled: boolean) => ({ id, enabled }) as VoiceModel;

describe("visibleEngines", () => {
  it("hides engines whose model isn't downloaded from voice pickers", () => {
    const engines = [{ id: "kokoro" }, { id: "kitten" }, { id: "zonos" }] as never[];
    const shown = visibleEngines(engines, [model("kokoro", true), model("kitten", false), model("zonos", true)]);
    expect(shown.map((e: { id: string }) => e.id)).toEqual(["kokoro", "zonos"]);
  });

  it("offers every engine before the models have loaded", () => {
    const engines = [{ id: "kokoro" }, { id: "kitten" }] as never[];
    expect(visibleEngines(engines, [])).toHaveLength(2);
  });
});
