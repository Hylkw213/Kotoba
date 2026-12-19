import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it } from "vitest";
import { SeekBar } from "./SeekBar";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it("doesn't claim a time left while only the start of the book is there", () => {
  const container = document.createElement("div");
  const root = createRoot(container);
  const left = (partial: boolean) => {
    act(() =>
      root.render(
        <SeekBar
          elapsedS={60}
          totalS={90}
          hasUnknownDurations={false}
          chunks={[]}
          chunkDurationsS={null}
          onSeekSentence={() => {}}
          partial={partial}
        />,
      ),
    );
    return container.querySelector(".player-bar-time-remaining")?.textContent;
  };
  expect(left(true)).toBe("--:--");
  expect(left(false)).toBe("-0:30");
  act(() => root.unmount());
});
