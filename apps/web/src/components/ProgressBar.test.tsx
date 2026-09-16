import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProgressBar } from "./ProgressBar";

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  root.unmount();
  document.body.removeChild(container);
});

describe("ProgressBar", () => {
  it("renders with fraction as width percentage", () => {
    act(() => {
      root.render(<ProgressBar fraction={0.5} />);
    });
    const fill = container.querySelector(".progress-bar-fill") as HTMLElement;
    expect(fill).toBeTruthy();
    expect(fill?.style.width).toBe("50%");
  });

  it("clamps fraction between 0 and 100%", () => {
    act(() => {
      root.render(<ProgressBar fraction={1.5} />);
    });
    const fill = container.querySelector(".progress-bar-fill") as HTMLElement;
    expect(fill?.style.width).toBe("100%");

    act(() => {
      root.unmount();
    });
    root = createRoot(container);

    act(() => {
      root.render(<ProgressBar fraction={-0.5} />);
    });
    const fill2 = container.querySelector(".progress-bar-fill") as HTMLElement;
    expect(fill2?.style.width).toBe("0%");
  });

  it("sets aria-valuenow to percentage", () => {
    act(() => {
      root.render(<ProgressBar fraction={0.75} stage="Uploading" />);
    });
    const bar = container.querySelector('[role="progressbar"]') as HTMLElement;
    expect(bar?.getAttribute("aria-valuenow")).toBe("75");
  });

  it("renders label when provided", () => {
    act(() => {
      root.render(<ProgressBar fraction={0.5} label="Processing files…" />);
    });
    const label = container.querySelector(".progress-bar-label");
    expect(label?.textContent).toBe("Processing files…");
  });

  it("renders rate label when provided", () => {
    act(() => {
      root.render(<ProgressBar fraction={0.5} rateLabel="2.5× realtime" />);
    });
    const rateLabel = container.querySelector(".progress-bar-rate");
    expect(rateLabel?.textContent).toBe("2.5× realtime");
  });

  it("formats eta as seconds", () => {
    act(() => {
      root.render(<ProgressBar fraction={0.5} etaS={30} />);
    });
    const eta = container.querySelector(".progress-bar-eta");
    expect(eta?.textContent).toBe("~30s left");
  });

  it("formats eta as minutes when >= 60s", () => {
    act(() => {
      root.render(<ProgressBar fraction={0.5} etaS={125} />);
    });
    const eta = container.querySelector(".progress-bar-eta");
    expect(eta?.textContent).toBe("~2 min left");
  });

  it("does not show eta when etaS is undefined or <= 0", () => {
    act(() => {
      root.render(<ProgressBar fraction={0.5} etaS={0} />);
    });
    let eta = container.querySelector(".progress-bar-eta");
    expect(eta).toBeFalsy();

    act(() => {
      root.unmount();
    });
    root = createRoot(container);

    act(() => {
      root.render(<ProgressBar fraction={0.5} />);
    });
    eta = container.querySelector(".progress-bar-eta");
    expect(eta).toBeFalsy();
  });

  it("renders cancel button when onCancel provided", () => {
    const onCancel = vi.fn();
    act(() => {
      root.render(<ProgressBar fraction={0.5} onCancel={onCancel} />);
    });
    const cancelBtn = container.querySelector(".progress-bar-cancel") as HTMLButtonElement;
    expect(cancelBtn).toBeTruthy();
    expect(cancelBtn?.textContent).toBe("Cancel");

    cancelBtn?.click();
    expect(onCancel).toHaveBeenCalled();
  });

  it("adds indeterminate class when indeterminate=true", () => {
    act(() => {
      root.render(<ProgressBar fraction={0} indeterminate={true} />);
    });
    const bar = container.querySelector(".progress-bar");
    expect(bar?.classList.contains("progress-bar-indeterminate")).toBe(true);
  });

  it("does not render fill when indeterminate=true", () => {
    act(() => {
      root.render(<ProgressBar fraction={0.5} indeterminate={true} />);
    });
    const fill = container.querySelector(".progress-bar-fill");
    expect(fill).toBeFalsy();
  });

  it("uses stage in aria-label when provided", () => {
    act(() => {
      root.render(<ProgressBar fraction={0.33} stage="Encoding" />);
    });
    const bar = container.querySelector('[role="progressbar"]') as HTMLElement;
    expect(bar?.getAttribute("aria-label")).toBe("Encoding progress: 33%");
  });

  it("renders all info elements together", () => {
    const onCancel = vi.fn();
    act(() => {
      root.render(
        <ProgressBar
          fraction={0.6}
          label="3 / 5 chunks"
          rateLabel="1.8× realtime"
          etaS={90}
          onCancel={onCancel}
        />
      );
    });
    expect(container.querySelector(".progress-bar-label")?.textContent).toBe("3 / 5 chunks");
    expect(container.querySelector(".progress-bar-rate")?.textContent).toBe("1.8× realtime");
    expect(container.querySelector(".progress-bar-eta")?.textContent).toBe("~2 min left");
    expect(container.querySelector(".progress-bar-cancel")).toBeTruthy();
  });
});
