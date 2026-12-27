import { useState } from "react";
import { server, serverName } from "../lib/server";
import { Button, Card, ErrorText, Hint, SectionTitle, TextInput } from "../ui";
import "../settings.css";

const MIN_LENGTH = 8;

function PasswordField({ id, label, value, onChange, isNew, focus }: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  isNew?: boolean;
  focus?: boolean;
}) {
  return (
    <>
      <label className="settings-label" htmlFor={id}>{label}</label>
      <TextInput
        id={id}
        type="password"
        autoComplete={isNew ? "new-password" : "current-password"}
        autoFocus={focus}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
    </>
  );
}

/** Two new passwords that have to be the same; what is wrong, or null. */
export function newPasswordProblem(first: string, second: string): string | null {
  if (first.length < MIN_LENGTH) return `Use at least ${MIN_LENGTH} characters.`;
  return first === second ? null : "Those passwords aren't the same.";
}

/** An always-on server's page before the app: its password, or choosing one
 * on the first visit. Reloads into the app. */
export function ServerSignIn({ setup, onDone = () => window.location.reload() }: { setup: boolean; onDone?: () => void }) {
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    const problem = setup ? newPasswordProblem(password, again) : password ? null : "Enter the server's password.";
    setError(problem);
    if (problem) return;
    setBusy(true);
    try {
      await (setup ? server.setUp(code, password) : server.signIn(password));
      onDone();
    } catch (err) {
      setError(err instanceof TypeError ? "Can't reach the server. Try again." : err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }

  return (
    <main className="server-signin">
      <Card as="section" className="server-signin-card">
        <form onSubmit={(e) => void submit(e)}>
          <SectionTitle as="h2" size="lg">{setup ? "Set up Kotoba" : serverName()}</SectionTitle>
          {setup && (
            <>
              <Hint>
                Choose a password for this server. Browsers and phones ask for it once. The code shows that the server is
                yours: it is in the server&apos;s log (<code>docker compose logs server</code>).
              </Hint>
              <label className="settings-label" htmlFor="server-code">Code from the log</label>
              <TextInput id="server-code" autoFocus autoComplete="off" autoCapitalize="characters" spellCheck={false} value={code} onChange={(e) => setCode(e.target.value)} />
            </>
          )}
          <PasswordField id="server-password" label="Password" value={password} onChange={setPassword} isNew={setup} focus={!setup} />
          {setup && <PasswordField id="server-password-again" label="Password again" value={again} onChange={setAgain} isNew />}
          {error && <ErrorText>{error}</ErrorText>}
          <Button type="submit" variant="primary" size="lg" disabled={busy}>
            {setup ? "Set password" : "Sign in"}
          </Button>
          {window.location.protocol === "http:" && (
            <Hint>
              This page isn&apos;t encrypted, so someone on your network could read the password. Use one you don&apos;t
              use anywhere else.
            </Hint>
          )}
        </form>
      </Card>
    </main>
  );
}

/** Settings > Server: another password. */
export function ChangePassword({ onChanged }: { onChanged: () => void }) {
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const problem = newPasswordProblem(password, again);
    setError(problem);
    if (problem || busy) return;
    setBusy(true);
    try {
      await server.changePassword(current, password);
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }

  return (
    <form className="settings-backup server-password" onSubmit={(e) => void submit(e)}>
      <PasswordField id="server-current" label="Current password" value={current} onChange={setCurrent} focus />
      <PasswordField id="server-new" label="New password" value={password} onChange={setPassword} isNew />
      <PasswordField id="server-new-again" label="New password again" value={again} onChange={setAgain} isNew />
      {error && <ErrorText className="settings-error">{error}</ErrorText>}
      <div className="settings-backup-actions">
        <Button type="submit" disabled={busy}>Change password</Button>
      </div>
    </form>
  );
}
