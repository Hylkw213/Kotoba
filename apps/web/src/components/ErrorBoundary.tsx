import { Component, type ErrorInfo, type ReactNode } from "react";
import "../errorBoundary.css";
import { Button } from "../ui";

interface State {
  error: Error | null;
  componentStack: string;
}

/** Shows a readable error panel instead of a blank window when rendering
 * throws. The console.error is forwarded to the desktop app's log file. */
export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null, componentStack: "" };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("Unhandled render error:", error, info.componentStack);
    this.setState({ componentStack: info.componentStack ?? "" });
  }

  render() {
    const { error, componentStack } = this.state;
    if (!error) return this.props.children;
    return (
      <div className="error-boundary" role="alert">
        <div className="error-boundary-panel">
          <h1>Something went wrong</h1>
          <p className="error-boundary-message">{error.message}</p>
          <details>
            <summary>Details</summary>
            <pre>{`${error.stack ?? ""}\n\nComponent stack:${componentStack}`}</pre>
          </details>
          <Button variant="primary" size="lg" onClick={() => window.location.reload()}>
            Reload
          </Button>
        </div>
      </div>
    );
  }
}
