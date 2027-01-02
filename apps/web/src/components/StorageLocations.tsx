/** The drives (or folders) audio is kept on, as in Steam's storage settings:
 * each with the space on it, which one new audio goes to, and adding or
 * removing one. Moving books between them goes on in the background; what is
 * being moved is shown under the list. On the Storage page. */
import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { StorageDoc, StorageDrive, StorageLocation, StorageLocations as Locations, StorageMove } from "../api/types";
import { getDesktopBridge } from "../lib/desktop";
import { formatBytes } from "../lib/format";
import {
  Button,
  Card,
  Checkbox,
  ErrorText,
  Hint,
  IconButton,
  InlineConfirm,
  Menu,
  MenuItem,
  Modal,
  ModalFooter,
  Notice,
  Radio,
  RowButton,
  SectionHeader,
  SelectMenu,
  TaskProgress,
  TextButton,
  TextInput,
  cx,
  useDropdown,
} from "../ui";
import { IconAdd, IconEllipsis, IconNavDisk, IconStar } from "../ui/icons";

const INTERNAL = "internal";
// What the api keeps free on a drive (`audio_moves.HEADROOM_BYTES`).
const KEPT_FREE = 200_000_000;
const fitsOn = (l: StorageLocation, bytes: number) => l.free_bytes == null || bytes + KEPT_FREE <= l.free_bytes;
const books = (n: number) => `${n} ${n === 1 ? "book" : "books"}`;
const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

export interface Storage {
  data: Locations | null;
  error: string | null;
  /** Does it and shows the list it answers with; throws what went wrong. */
  change: (job: () => Promise<Locations>) => Promise<Locations>;
  move: (docIds: string[], to: string, allFrom?: string) => Promise<void>;
  cancelMove: (docId: string) => Promise<void>;
}

export function useStorageLocations(): Storage {
  const [data, setData] = useState<Locations | null>(null);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(true);
  // Only the last answer counts: a slow one must not undo a newer one.
  const asked = useRef(0);

  const change = useCallback(async (job: () => Promise<Locations>) => {
    const n = ++asked.current;
    const next = await job();
    if (mounted.current && n === asked.current) {
      setData(next);
      setError(null);
    }
    return next;
  }, []);
  const refresh = useCallback(async () => {
    try {
      await change(api.getStorageLocations);
    } catch (e) {
      if (mounted.current) setError(message(e));
    }
  }, [change]);

  useEffect(() => {
    mounted.current = true;
    void refresh();
    // Sent every second while a book is moved, and when a drive comes or goes.
    const sub = subscribeToEvents(globalEventsUrl(), { "storage.changed": () => void refresh() }, undefined, () => void refresh());
    return () => {
      mounted.current = false;
      sub.close();
    };
  }, [refresh]);

  const move = useCallback(async (ids: string[], to: string, allFrom?: string) => void (await change(() => (allFrom ? api.moveAudio(ids, to, allFrom) : api.moveAudio(ids, to)))), [change]);
  const cancelMove = useCallback(
    async (id: string) => {
      await api.cancelAudioMove(id).catch((e) => setError(message(e)));
      await refresh();
    },
    [refresh],
  );
  return { data, error, change, move, cancelMove };
}

export function StorageLocations({
  storage,
  docs,
  selected,
  onSelect,
}: {
  storage: Storage;
  docs: StorageDoc[];
  /** The one whose books the page shows; null for all. */
  selected: string | null;
  onSelect: (id: string | null) => void;
}) {
  const { data, error, change, move, cancelMove } = storage;
  const [adding, setAdding] = useState(false);
  const [added, setAdded] = useState<StorageLocation | null>(null);
  const [emptying, setEmptying] = useState<StorageLocation | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  if (!data) return error ? <ErrorText>{error}</ErrorText> : null;

  async function add(path: string): Promise<void> {
    const before = new Set(data!.locations.map((l) => l.id));
    const next = await change(() => api.addStorageLocation(path));
    setAdded(next.locations.find((l) => !before.has(l.id)) ?? null);
  }

  const act = (job: () => Promise<unknown>) => {
    setFailed(null);
    job().catch((e) => setFailed(message(e)));
  };
  const moving = data.moves.find((m) => m.state === "moving");
  const waiting = data.moves.filter((m) => m.state === "waiting");
  // One message for all that went wrong the same way: a full drive stops every book.
  const failures = new Map<string, StorageMove[]>();
  for (const m of data.moves.filter((m) => m.state === "failed")) {
    const why = `${m.to} ${m.error?.replace(/[\d.]+ [GM]B/g, "")}`;
    failures.set(why, [...(failures.get(why) ?? []), m]);
  }
  const on = (id: string) => docs.filter((d) => (d.location_id ?? INTERNAL) === id);
  const name = (id: string) => data.locations.find((l) => l.id === id)?.name ?? "another drive";
  const fallback = data.locations.find((l) => l.is_default && !l.available);

  return (
    <section className="storage-places" aria-label="Where audio is stored">
      <SectionHeader title="Where audio is stored" />
      <Card as="ul" rows className="storage-places-list">
        {data.locations.map((l) => (
          <Place
            key={l.id}
            at={l}
            used={on(l.id).reduce((n, d) => n + d.total_bytes, 0)}
            several={data.locations.length > 1}
            selected={selected === l.id}
            onSelect={() => onSelect(selected === l.id ? null : l.id)}
            onEmpty={() => setEmptying(l)}
            onDefault={() => act(() => change(() => api.setDefaultStorageLocation(l.id)))}
            onRemove={(forget) => act(() => change(() => api.removeStorageLocation(l.id, forget)))}
          />
        ))}
        <li>
          <RowButton highlight className="storage-place-add" onClick={() => setAdding(true)}>
            <IconAdd />
            Add drive
          </RowButton>
        </li>
      </Card>
      {fallback && (
        <Hint>
          {fallback.name} isn’t connected. Until it is, audio for new books goes to Kotoba’s own folder.
        </Hint>
      )}
      {failed && <ErrorText>{failed}</ErrorText>}
      {moving && (
        <div className="storage-places-move">
          <TaskProgress
            stage="Moving"
            fraction={moving.total_bytes ? moving.done_bytes / moving.total_bytes : 0}
            indeterminate={!moving.total_bytes}
            label={`Moving ${moving.title} to ${name(moving.to)}${
              moving.total_bytes ? ` · ${formatBytes(moving.done_bytes)} of ${formatBytes(moving.total_bytes)}` : ""
            }${waiting.length ? ` · ${waiting.length} more` : ""}`}
            // The waiting ones first, or the next one would begin.
            onCancel={() => void [...waiting, moving].reduce((p, m) => p.then(() => cancelMove(m.doc_id)), Promise.resolve())}
          />
        </div>
      )}
      {!moving && waiting.length > 0 && (
        <Notice
          className="storage-places-move"
          action={
            <Button size="sm" onClick={() => void Promise.all(waiting.map((m) => cancelMove(m.doc_id)))}>
              Cancel
            </Button>
          }
        >
          {books(waiting.length)} waiting to move to {name(waiting[0].to)}. Kotoba waits while a book is being exported or a drive isn’t
          connected.
        </Notice>
      )}
      {[...failures.values()].map((of) => (
          <Notice
            key={of[0].doc_id}
            className="storage-places-move"
            status="error"
            role="alert"
            action={
              <Button size="sm" onClick={() => act(() => move(of.map((m) => m.doc_id), of[0].to))}>
                Try again
              </Button>
            }
            onDismiss={() => void Promise.all(of.map((m) => cancelMove(m.doc_id)))}
          >
            {of.length === 1
              ? `${of[0].title} wasn’t moved: ${of[0].error}`
              : `${books(of.length)} weren’t moved to ${name(of[0].to)}. The first, ${of[0].title}: ${of[0].error}`}
          </Notice>
        ))}
      {emptying && (
        <MoveAudioDialog
          title={`Move the books on ${emptying.name}`}
          from={emptying.id}
          docs={on(emptying.id)}
          locations={data.locations}
          onClose={() => setEmptying(null)}
          onMove={(to) => move(on(emptying.id).map((d) => d.doc_id), to, emptying.id)}
        />
      )}
      {adding && <AddDriveDialog onAdd={add} onClose={() => setAdding(false)} />}
      {added && (
        <AddedDialog
          at={added}
          docs={docs.filter((d) => (d.location_id ?? INTERNAL) !== added.id && !d.away)}
          onClose={() => setAdded(null)}
          onDone={async (makeDefault, ids) => {
            if (makeDefault) await change(() => api.setDefaultStorageLocation(added.id));
            if (ids.length > 0) await move(ids, added.id);
          }}
        />
      )}
    </section>
  );
}

function Place({
  at,
  used,
  several,
  selected,
  onSelect,
  onEmpty,
  onDefault,
  onRemove,
}: {
  at: StorageLocation;
  used: number;
  several: boolean;
  selected: boolean;
  onSelect: () => void;
  onEmpty: () => void;
  onDefault: () => void;
  onRemove: (forget: boolean) => void;
}) {
  const menu = useDropdown();
  const [asking, setAsking] = useState(false);
  const total = at.total_bytes ?? 0;
  const free = at.free_bytes ?? 0;
  const other = Math.max(0, total - free - used);
  const blocked = at.available && at.books > 0;
  return (
    <li className={cx("storage-place", selected && "selected")} data-location-id={at.id}>
      <IconNavDisk className="storage-place-icon" />
      <div className="storage-place-main">
        <div className="storage-place-line">
          <span className="storage-place-name">
            {several ? (
              <TextButton aria-pressed={selected} title="Show only its books" onClick={onSelect}>
                {at.name}
              </TextButton>
            ) : (
              at.name
            )}
          </span>
          {several && at.is_default && (
            <span className="storage-place-default">
              <IconStar on /> New audio goes here
            </span>
          )}
          <span className="storage-place-space">
            {!at.available ? "Not connected" : total > 0 ? `${formatBytes(free)} free of ${formatBytes(total)}` : ""}
          </span>
        </div>
        {at.available && total > 0 && (
          <div className="disk-usage-bar storage-place-bar" aria-hidden="true">
            {used > 0 && <span className="disk-seg ready" style={{ flexGrow: used }} />}
            {other > 0 && <span className="disk-seg listening" style={{ flexGrow: other }} />}
            <span className="storage-place-free" style={{ flexGrow: free }} />
          </div>
        )}
        <Hint className="storage-place-path">
          {at.path}
          {at.available ? ` · ${formatBytes(used)} of audio` : ` · ${books(at.books)}, kept until it is back`}
        </Hint>
        {asking && (
          <InlineConfirm
            layout="block"
            label={`Remove ${at.name}`}
            confirmLabel="Remove"
            tone={at.books > 0 ? "danger" : "normal"}
            onCancel={() => setAsking(false)}
            onConfirm={() => {
              setAsking(false);
              onRemove(at.books > 0);
            }}
          >
            {at.books > 0
              ? `Remove a drive that won’t come back? ${books(at.books)} on it will have no audio, until it is made again. To keep it, connect the drive.`
              : "Stop keeping audio here? No audio is on it now."}
          </InlineConfirm>
        )}
      </div>
      {several && (
        <span ref={menu.wrapRef}>
          <IconButton ref={menu.triggerRef} size="sm" label={`Options for ${at.name}`} {...menu.triggerProps}>
            <IconEllipsis />
          </IconButton>
          {menu.open && (
            <Menu label={at.name} anchor={menu.triggerRef} onClose={menu.close}>
              <MenuItem
                disabled={at.is_default}
                onSelect={() => {
                  menu.close(true);
                  onDefault();
                }}
              >
                Put new audio here
              </MenuItem>
              <MenuItem
                disabled={!at.available || (at.books === 0 && used === 0)}
                onSelect={() => {
                  menu.close(true);
                  onEmpty();
                }}
              >
                Move its books…
              </MenuItem>
              {at.id !== INTERNAL && (
                <MenuItem
                  disabled={blocked}
                  description={blocked ? "Move its books to another drive first" : undefined}
                  onSelect={() => {
                    menu.close(true);
                    setAsking(true);
                  }}
                >
                  Remove…
                </MenuItem>
              )}
            </Menu>
          )}
        </span>
      )}
    </li>
  );
}

/** Does `job` and closes, or stays open: when it answers false, or fails
 * (then it says why). */
function useJob(onClose: () => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async (job: () => Promise<void | boolean>) => {
    setBusy(true);
    setError(null);
    try {
      if ((await job()) === false) setBusy(false);
      else onClose();
    } catch (e) {
      setError(message(e));
      setBusy(false);
    }
  };
  return { busy, error, run };
}

const ELSEWHERE = "";

/** The drives there are, each with its space, or a place the user looks up
 * themselves: in the system's folder picker, or typed in a browser. */
function AddDriveDialog({ onAdd, onClose }: { onAdd: (path: string) => Promise<void>; onClose: () => void }) {
  const [drives, setDrives] = useState<StorageDrive[] | null>(null);
  const [choice, setChoice] = useState(ELSEWHERE);
  const [path, setPath] = useState("");
  const { busy, error, run } = useJob(onClose);
  const pick = getDesktopBridge()?.pickStorageFolder;
  const typing = choice === ELSEWHERE && !pick;

  useEffect(() => {
    let there = true;
    api
      .getStorageDrives()
      .catch(() => [])
      .then((found) => {
        if (!there) return;
        setDrives(found);
        // The one with the most room is most likely the one meant.
        setChoice([...found].sort((a, b) => b.free_bytes - a.free_bytes)[0]?.path ?? ELSEWHERE);
      });
    return () => {
      there = false;
    };
  }, []);

  async function add(): Promise<boolean> {
    const folder = choice || (pick ? await pick() : path.trim());
    if (!folder) return false; // closed the picker: back to this dialog
    await onAdd(folder);
    return true;
  }

  return (
    <Modal title="Add a drive for audio" className="storage-dialog" onClose={onClose} onSubmit={() => void run(add)}>
      <div className="storage-dialog-body">
        {drives && (
          <SelectMenu
            label="Drive"
            className="storage-dialog-drive"
            value={choice}
            onChange={setChoice}
            options={[
              drives.map((d) => [d.path, `${d.name} – ${formatBytes(d.free_bytes)} free of ${formatBytes(d.total_bytes)}`] as const),
              [[ELSEWHERE, "Let me choose another location"] as const],
            ].filter((group) => group.length > 0)}
          />
        )}
        {drives && typing && (
          <>
            <label htmlFor="storage-path">Folder</label>
            <TextInput id="storage-path" value={path} placeholder="/mnt/harddrive" onChange={(e) => setPath(e.target.value)} />
          </>
        )}
        <Hint>
          {choice ? `${choice}. Kotoba makes its own folder on it.` : "On a drive with other things on it, Kotoba makes its own folder."}
        </Hint>
        {drives?.length === 0 && (
          <Hint>No other drive was found. Is yours missing? Open it in your file manager first, so that it is connected.</Hint>
        )}
        {error && <ErrorText>{error}</ErrorText>}
      </div>
      <ModalFooter>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" type="submit" disabled={busy || !drives || (typing && !path.trim())}>
          Add
        </Button>
      </ModalFooter>
    </Modal>
  );
}

/** Right after adding one: what it was most likely added for. */
function AddedDialog({
  at,
  docs,
  onDone,
  onClose,
}: {
  at: StorageLocation;
  docs: StorageDoc[];
  onDone: (makeDefault: boolean, ids: string[]) => Promise<void>;
  onClose: () => void;
}) {
  const [makeDefault, setMakeDefault] = useState(true);
  const [moveAll, setMoveAll] = useState(true);
  const { busy, error, run } = useJob(onClose);
  const bytes = docs.reduce((n, d) => n + d.total_bytes, 0);
  const fits = fitsOn(at, bytes);
  return (
    <Modal title={`${at.name} was added`} className="storage-dialog" onClose={onClose}>
      <div className="storage-dialog-body">
        <Hint>{at.path}</Hint>
        {at.same_drive_as && <Hint>This is on the same drive as a place you already have, so it doesn’t save space there.</Hint>}
        <label className="storage-dialog-choice">
          <Checkbox checked={makeDefault} onChange={setMakeDefault} />
          Put new audio here
        </label>
        {docs.length > 0 && (
          <label className="storage-dialog-choice">
            <Checkbox checked={moveAll && fits} disabled={!fits} onChange={setMoveAll} />
            Move the audio you have here too ({books(docs.length)}, {formatBytes(bytes)})
          </label>
        )}
        {!fits && <Hint>It doesn’t all fit. Select the books to move on the Storage page.</Hint>}
        {error && <ErrorText>{error}</ErrorText>}
      </div>
      <ModalFooter>
        <Button
          variant="primary"
          disabled={busy}
          onClick={() => void run(() => onDone(makeDefault, moveAll && fits ? docs.map((d) => d.doc_id) : []))}
        >
          Done
        </Button>
      </ModalFooter>
    </Modal>
  );
}

export function MoveAudioDialog({
  title,
  from,
  docs,
  locations,
  onMove,
  onClose,
}: {
  title?: string;
  /** All books of this location, also those `docs` doesn't have. */
  from?: string;
  docs: StorageDoc[];
  locations: StorageLocation[];
  onMove: (to: string) => Promise<void>;
  onClose: () => void;
}) {
  const here = (to: string) => (from ? from === to : toMove(to).length === 0);
  const toMove = (to: string) => docs.filter((d) => (d.location_id ?? INTERNAL) !== to);
  const needed = (to: string) => toMove(to).reduce((n, d) => n + d.total_bytes, 0);
  const fits = (l: StorageLocation) => fitsOn(l, needed(l.id));
  const sameName = (l: StorageLocation) => locations.some((x) => x !== l && x.name === l.name);
  const usable = (l: StorageLocation) => l.available && fits(l) && !here(l.id);
  const [to, setTo] = useState(locations.find(usable)?.id ?? null);
  const { busy, error, run } = useJob(onClose);
  return (
    <Modal title={title ?? (docs.length === 1 ? `Move ${docs[0].title}` : `Move ${books(docs.length)}`)} className="storage-dialog" onClose={onClose}>
      <div className="storage-dialog-body" role="radiogroup" aria-label="Move to">
        {locations.map((l) => (
          <label key={l.id} className="storage-dialog-choice">
            <Radio name="storage-move-to" checked={to === l.id} disabled={!usable(l)} onChange={() => setTo(l.id)} />
            <span>
              {l.name}
              {sameName(l) && <Hint as="span" className="storage-dialog-note">{l.path}</Hint>}
              <Hint as="span" className="storage-dialog-note">
                {!l.available
                  ? "Not connected"
                  : here(l.id)
                    ? "Already here"
                    : `${l.free_bytes == null ? "" : `${formatBytes(l.free_bytes)} free`}${fits(l) ? "" : ", not enough"}`}
              </Hint>
            </span>
          </label>
        ))}
        <Hint>
          {to ? `${formatBytes(needed(to))} of audio and exports. ` : ""}You can go on listening meanwhile. The books themselves stay where they are.
        </Hint>
        {error && <ErrorText>{error}</ErrorText>}
      </div>
      <ModalFooter>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={busy || !to} onClick={() => to && void run(() => onMove(to))}>
          Move
        </Button>
      </ModalFooter>
    </Modal>
  );
}
