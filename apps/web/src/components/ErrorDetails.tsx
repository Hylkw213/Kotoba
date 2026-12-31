import "../setup.css";

/** The technical side of an error, folded away. */
export function ErrorDetails({ details }: { details?: string }) {
  if (!details) return null;
  return (
    <details className="setup-error-details">
      <summary>Show details</summary>
      <pre>{details}</pre>
    </details>
  );
}
