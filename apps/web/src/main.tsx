import "./ui/layers.css";
import "./ui/tokens.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { CrashOnPurpose } from "./dev/crashOnPurpose";
import { keepComposingKeysFromApp } from "./lib/composing";
import { startLastLibrary } from "./lib/lastLibrary";
import { loadLaterParts } from "./lib/later";
import "@fontsource/opendyslexic/400.css";
import "@fontsource/opendyslexic/700.css";
import "./styles.css";

window.addEventListener("unhandledrejection", (e) => {
  console.error("[unhandledrejection]", e.reason);
});

keepComposingKeysFromApp();
startLastLibrary();

const rootEl = document.getElementById("root");
if (!rootEl) throw new Error("missing #root element");

createRoot(rootEl).render(
  <StrictMode>
    <ErrorBoundary>
      <CrashOnPurpose />
      <App />
    </ErrorBoundary>
  </StrictMode>,
);

// After the books, and after one that is opened right away.
setTimeout(() => void loadLaterParts(), 1500);
