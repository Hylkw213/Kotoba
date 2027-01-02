import { useCallback, useRef, useState, type ReactNode } from "react";
import type { Collection } from "../api/types";
import { normalizeForSearch } from "../lib/bookSearch";
import { Button, EmptyState, ErrorText, Modal, SearchField, TextInput, cx } from "../ui";

/** From this many the dialog keeps one height, so it doesn't jump while the
 * list is searched. */
const MANY = 8;

/** Runs a change and keeps what went wrong, for the foot of the dialog. */
export function useRun() {
  const [error, setError] = useState<string | null>(null);
  const run = useCallback(async (fn: () => Promise<unknown>): Promise<boolean> => {
    setError(null);
    try {
      await fn();
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      return false;
    }
  }, []);
  return { error, setError, run };
}

/** What every dialog with the list of collections shares: finding one, a
 * "New collection" button that is always in view and opens a row to name it,
 * and a list that scrolls between them and the foot. The dialog renders the
 * rows (`children`, each an `<li className="collections-item">`). */
export function CollectionsFrame({
  title,
  lead,
  collections,
  create,
  createLabel = "Add",
  running: { error, setError, run },
  editing,
  onStopEditing,
  reordering,
  foot,
  onClose,
  children,
}: {
  title: string;
  /** What it is about: the book, or how many. */
  lead?: string;
  collections: Collection[];
  /** Makes the collection, and what else the dialog does with a new one. */
  create: (name: string) => Promise<unknown>;
  createLabel?: string;
  running: ReturnType<typeof useRun>;
  /** A row is being changed: Escape leaves that first. */
  editing?: boolean;
  onStopEditing?: (refocus: boolean) => void;
  reordering?: boolean;
  foot?: (searching: boolean) => ReactNode;
  onClose: () => void;
  children: (c: Collection, searching: boolean) => ReactNode;
}) {
  const [text, setText] = useState("");
  const [adding, setAdding] = useState(false);
  const listRef = useRef<HTMLUListElement>(null);
  const addRef = useRef<HTMLButtonElement>(null);
  const name = text.trim();
  const q = normalizeForSearch(name);
  const found = q ? collections.filter((c) => normalizeForSearch(c.name).includes(q)) : collections;
  const footer = foot?.(q !== "");

  const stopAdding = () => {
    setAdding(false);
    setError(null);
    addRef.current?.focus();
  };

  async function add(newName: string): Promise<void> {
    if (collections.some((c) => c.name.toLowerCase() === newName.toLowerCase())) {
      setError(`You already have a collection called “${newName}”.`);
      return;
    }
    if (!(await run(() => create(newName)))) return;
    setText("");
    stopAdding();
    // It is the last one.
    requestAnimationFrame(() => listRef.current?.lastElementChild?.scrollIntoView?.({ block: "nearest" }));
  }

  return (
    <Modal
      title={title}
      className={cx("collections-dialog", collections.length > MANY && "many")}
      onClose={onClose}
      onEscape={adding ? stopAdding : editing ? () => onStopEditing?.(true) : onClose}
      initialFocus=".collections-top input, .collections-top button"
    >
      {lead && <p className="collections-lead" dir="auto">{lead}</p>}
      <div className="collections-top">
        {collections.length > 0 && (
          <SearchField
            value={text}
            onChange={(v) => {
              setText(v);
              setAdding(false);
              onStopEditing?.(false);
            }}
            label="Find a collection"
            placeholder="Find a collection"
          />
        )}
        <Button
          ref={addRef}
          onClick={() => {
            onStopEditing?.(false);
            setAdding(true);
          }}
        >
          New collection
        </Button>
      </div>
      {found.length === 0 && !adding && (
        <EmptyState className="collections-none">{collections.length === 0 ? "No collections yet." : `No collection called “${name}”.`}</EmptyState>
      )}
      {(found.length > 0 || adding) && (
        <ul ref={listRef} className={cx("collections-items", reordering && "is-reordering")}>
          {adding && (
            <li className="collections-item">
              {/* What was searched for and isn't there is likely its name. */}
              <NameRow name={found.length === 0 ? name : ""} label="New collection name" action={createLabel} onCancel={stopAdding} onSave={add} />
            </li>
          )}
          {found.map((c) => children(c, q !== ""))}
        </ul>
      )}
      {(error || footer) && (
        <div className="collections-foot">
          {error && <ErrorText>{error}</ErrorText>}
          {footer}
        </div>
      )}
    </Modal>
  );
}

/** A row while its name is typed: a new collection, or one that is renamed. */
export function NameRow({
  name,
  label,
  action,
  onSave,
  onCancel,
}: {
  name: string;
  label: string;
  action: string;
  onSave: (name: string) => Promise<unknown>;
  onCancel: () => void;
}) {
  const [text, setText] = useState(name);
  const [saving, setSaving] = useState(false);
  const next = text.trim();
  return (
    <form
      className="collections-rename"
      onSubmit={(e) => {
        e.preventDefault();
        if (!next || saving) return;
        setSaving(true);
        void onSave(next).finally(() => setSaving(false));
      }}
    >
      <TextInput
        size="sm"
        value={text}
        onChange={(e) => setText(e.target.value)}
        onFocus={(e) => e.target.select()}
        placeholder="Name"
        aria-label={label}
        autoFocus
      />
      <Button size="sm" onClick={onCancel}>
        Cancel
      </Button>
      <Button size="sm" type="submit" variant="primary" disabled={!next || saving}>
        {action}
      </Button>
    </form>
  );
}
