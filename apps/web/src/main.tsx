import "./ui/layers.css";
import "./ui/tokens.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { CrashOnPurpose } from "./dev/crashOnPurpose";
import { ServerSignIn } from "./components/ServerSignIn";
import { serverState } from "./lib/server";
import { keepComposingKeysFromApp } from "./lib/composing";
import "@fontsource/opendyslexic/400.css";
import "@fontsource/opendyslexic/700.css";
import "./styles.css";

window.addEventListener("unhandledrejection", (e) => {
  console.error("[unhandledrejection]", e.reason);
});

keepComposingKeysFromApp();

const rootEl = document.getElementById("root");
if (!rootEl) throw new Error("missing #root element");

const server = serverState();

createRoot(rootEl).render(
  <StrictMode>
    <ErrorBoundary>
      <CrashOnPurpose />
      {server === "setup" || server === "signin" ? <ServerSignIn setup={server === "setup"} /> : <App />}
    </ErrorBoundary>
  </StrictMode>,
);
