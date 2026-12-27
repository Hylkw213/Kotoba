import { useState } from "react";
import { useCollectionsStore } from "../store/collections";
import { useReaderStore } from "../store/reader";
import { Button, EmptyState, ErrorText, Hint, IconButton, Modal, TextInput } from "../ui";

/** "Collections" manage dialog: create, rename, reorder, delete. Deleting a
 * collection never deletes the books in it. */
export function CollectionsDialog({ onClose }: { onClose: () => void }) {
  const collections = useCollectionsStore((s) => s.collections);
  const st = useCollectionsStore.getState;
  const folders = useReaderStore((s) => s.settings?.collection_folders ?? false);
  const [newName, setNewName] = useState("");
  const [editing, setEditing] = useState<{ id: string; name: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function run(fn: () => Promise<unknown>): Promise<void> {
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  function move(i: number, delta: number): void {
    const ids = collections.map((c) => c.id);
    const j = i + delta;
    if (j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    void run(() => st().reorder(ids));
  }

  return (
    <Modal title="Collections" className="collections-dialog" onClose={onClose}>
      <div className="collections-body">
        <form
          className="collections-new"
          onSubmit={(e) => {
            e.preventDefault();
            const name = newName.trim();
            if (!name) return;
            void run(async () => {
              await st().create(name);
              setNewName("");
            });
          }}
        >
          <TextInput
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            placeholder="New collection"
            aria-label="New collection name"
            autoFocus
          />
          <Button type="submit" disabled={!newName.trim()}>
            Add
          </Button>
        </form>
        {collections.length === 0 && <EmptyState>No collections yet.</EmptyState>}
        {folders && collections.length > 1 && (
          <Hint>A book in several collections has its file in the folder of the highest one here. Changing the order moves files.</Hint>
        )}
        <ul className="collections-list">
          {collections.map((c, i) => (
            <li key={c.id} className="collections-row">
              {editing?.id === c.id ? (
                <form
                  className="collections-rename"
                  onSubmit={(e) => {
                    e.preventDefault();
                    const name = editing.name.trim();
                    if (!name) return;
                    void run(async () => {
                      await st().rename(c.id, name);
                      setEditing(null);
                    });
                  }}
                >
                  <TextInput
                    value={editing.name}
                    onChange={(e) => setEditing({ id: c.id, name: e.target.value })}
                    aria-label={`Rename ${c.name}`}
                    autoFocus
                  />
                  <Button type="submit">Save</Button>
                </form>
              ) : (
                <>
                  <span className="collections-name">{c.name}</span>
                  <span className="collections-count">
                    {c.book_count} book{c.book_count === 1 ? "" : "s"}
                  </span>
                  <IconButton size="sm" label={`Move ${c.name} up`} disabled={i === 0} onClick={() => move(i, -1)}>
                    ↑
                  </IconButton>
                  <IconButton size="sm"
                    label={`Move ${c.name} down`}
                    disabled={i === collections.length - 1}
                    onClick={() => move(i, 1)}
                  >
                    ↓
                  </IconButton>
                  <Button size="sm" onClick={() => setEditing({ id: c.id, name: c.name })}>
                    Rename
                  </Button>
                  <Button variant="danger" size="sm"
                    className="danger"
                    onClick={() => {
                      if (confirm(`Delete the collection "${c.name}"? The books in it are not deleted.`)) {
                        void run(() => st().remove(c.id));
                      }
                    }}
                  >
                    Delete
                  </Button>
                </>
              )}
            </li>
          ))}
        </ul>
        {error && <ErrorText>{error}</ErrorText>}
      </div>
    </Modal>
  );
}
