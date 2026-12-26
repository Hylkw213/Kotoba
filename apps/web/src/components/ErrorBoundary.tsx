import { Component, type ErrorInfo, type ReactNode } from "react";
import "../errorBoundary.css";
import { writeClipboard } from "../lib/clipboard";
import { Button, EmptyState } from "../ui";
import { IconChevronRight, KotobaMark } from "../ui/icons";

interface State {
  error: Error | null;
  componentStack: string;
  copied: "" | "Copied" | "Couldn't copy";
}

/** Where it broke, a call per line, without what every line repeats: the
 * app's own address and the dev server's version numbers. */
export function readableStack(error: Error, componentStack: string, origin = window.location.origin): string {
  const tidy = (stack: string) =>
    stack
      .replaceAll(`${origin}/`, "")
      .replace(/\?[tv]=\w+/g, "")
      .replace(/@fs\/\S*\/(?=[^\s/]+$)/gm, "")
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean);
  const calls = tidy(error.stack ?? "");
  // Chromium repeats the message at the top of the stack, Firefox doesn't.
  if (calls[0]?.endsWith(error.message.split("\n").at(-1)!.trim())) calls.shift();
  const parts = tidy(componentStack);
  return [...calls, ...(parts.length ? ["", "Component stack:", ...parts] : [])].join("\n");
}

/** Shows what happened instead of a blank window when rendering throws. The
 * console.error is forwarded to the desktop app's log file. */
export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null, componentStack: "", copied: "" };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("Unhandled render error:", error, info.componentStack);
    this.setState({ componentStack: info.componentStack ?? "" });
  }

  copy = async () => {
    const { error, componentStack } = this.state;
    if (!error) return;
    try {
      await writeClipboard(`Kotoba crashed: ${error.message}\n\n${readableStack(error, componentStack)}`);
      this.setState({ copied: "Copied" });
    } catch {
      this.setState({ copied: "Couldn't copy" });
    }
  };

  render() {
    const { error, componentStack, copied } = this.state;
    if (!error) return this.props.children;
    return (
      <main className="error-boundary">
        <KotobaMark silent className="error-boundary-mark" />
        <EmptyState
          center
          role="alert"
          className="error-boundary-text"
          title="Something went wrong"
          action={
            <>
              <Button variant="primary" size="lg" onClick={() => window.location.reload()}>
                Reload
              </Button>
              <Button size="lg" className="error-boundary-copy" onClick={() => void this.copy()}>
                <span aria-live="polite">{copied || "Copy error"}</span>
              </Button>
            </>
          }
        >
          Kotoba ran into a problem and stopped. Your books are still here; reload to carry on.
        </EmptyState>
        <details className="error-boundary-details">
          <summary>
            <IconChevronRight />
            Details
          </summary>
          <div className="error-boundary-report">
            <p className="error-boundary-message">{error.message}</p>
            <pre tabIndex={0} aria-label="Where it broke">{readableStack(error, componentStack)}</pre>
          </div>
        </details>
      </main>
    );
  }
}
