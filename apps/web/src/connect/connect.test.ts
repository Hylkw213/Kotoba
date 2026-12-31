import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Chunk, Document, NowPlaying } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { createPlayerRuntime, type PlayerRuntime } from "../player/playerRuntime";
import { activeDevice, phoneName, showPhoneBar, useConnectStore } from "./connectStore";
import { HEARTBEAT_MS, LatestOnlySender, needsReport } from "./useDesktopReporter";
import { locateMediaMs } from "./timeline";

const client = vi.hoisted(() => ({
  postPhoneCommand: vi.fn(),
  putDesktopNowPlaying: vi.fn(),
  deleteDesktopNowPlaying: vi.fn(),
}));
vi.mock("../api/client", async (orig) => ({ ...(await orig<typeof import("../api/client")>()), ...client }));
const actions = vi.hoisted(() => ({
  play: vi.fn(),
  pause: vi.fn(),
  toggle: vi.fn(),
  chapterNav: vi.fn(),
  seekToChunkOffset: vi.fn(),
}));
vi.mock("../player/playerActions", () => actions);
vi.mock("../lib/navigate", () => ({ navigateToDoc: vi.fn() }));

import { buildDesktopState } from "./desktopState";
import { executeDesktopCommand } from "./commands";
import { transferHere, transferToPhone } from "./transfer";

const chunks = [
  { id: "c1", index: 0, block_id: "b1", sentence_ids: ["b1:s0"] },
  { id: "c2", index: 1, block_id: "b1", sentence_ids: ["b1:s1"] },
] as unknown as Chunk[];
const doc = { id: "d1", title: "Moby", status: "ready", speed: 1.5, total_words: 100 } as unknown as Document;

function ready(rt: PlayerRuntime, playbackState: "playing" | "paused" = "playing") {
  rt.docId = "d1";
  rt.engine = { currentPosition: () => ({ chunkId: "c2", offsetS: 3 }) } as never;
  useReaderStore.setState({
    currentDocId: "d1",
    currentDoc: doc,
    chunks,
    text: { chapters: [{ id: "ch1", title: "Loomings" }], blocks: [{ id: "b1", chapter_id: "ch1", sentences: [] }] } as never,
    currentChapterId: "ch1",
  });
  useAudioStore.setState({
    docId: "d1",
    playbackState,
    currentChunkId: "c2",
    currentSentenceId: "b1:s1",
    positionOffsetS: 3,
    chunkDurationsS: [10, 20],
  });
}

describe("buildDesktopState", () => {
  afterEach(() => {
    useReaderStore.setState({ currentDocId: null, currentDoc: null, chunks: [], text: null });
    useAudioStore.getState().reset();
  });

  it("reports media time at base speed and the same spot position persistence saves", () => {
    const rt = createPlayerRuntime();
    ready(rt);
    expect(buildDesktopState(rt)).toEqual({
      doc_id: "d1",
      title: "Moby",
      chapter_title: "Loomings",
      playing: true,
      position_ms: 13000,
      duration_ms: 30000,
      speed: 1.5,
      sentence_id: "b1:s1",
      offset_s: 3,
    });
  });

  it("is null with no book loaded", () => {
    expect(buildDesktopState(createPlayerRuntime())).toBeNull();
  });
});

describe("needsReport", () => {
  const state = { doc_id: "d1", title: "x", chapter_title: null, playing: true, position_ms: 10000, duration_ms: 99999, speed: 1, sentence_id: "s", offset_s: 0 };
  const last = { state, at: 1000 };
  it("sends the first report, state changes, heartbeats and seeks -- not steady playback", () => {
    expect(needsReport(null, state, 1000)).toBe(true);
    expect(needsReport(last, { ...state, position_ms: 12000 }, 3000)).toBe(false);
    expect(needsReport(last, { ...state, playing: false }, 3000)).toBe(true);
    expect(needsReport(last, { ...state, speed: 2 }, 3000)).toBe(true);
    expect(needsReport(last, { ...state, chapter_title: "II" }, 3000)).toBe(true);
    expect(needsReport(last, { ...state, position_ms: 12000 }, 1000 + HEARTBEAT_MS)).toBe(true);
    expect(needsReport(last, { ...state, position_ms: 60000 }, 3000)).toBe(true);
    expect(needsReport({ state: { ...state, playing: false }, at: 1000 }, { ...state, playing: false, position_ms: 10500 }, 9000)).toBe(false);
  });
});

describe("LatestOnlySender", () => {
  it("runs one at a time and keeps only the newest pending", async () => {
    const order: string[] = [];
    let release!: () => void;
    const s = new LatestOnlySender();
    s.send(() => new Promise<void>((r) => { release = () => { order.push("a"); r(); }; }));
    s.send(async () => { order.push("b"); });
    s.send(async () => { order.push("c"); });
    release();
    await new Promise((r) => setTimeout(r, 0));
    expect(order).toEqual(["a", "c"]);
  });
});

describe("locateMediaMs", () => {
  it("walks chunk durations and clamps to the book", () => {
    expect(locateMediaMs(doc, chunks, [10, 20], 13000)).toEqual({ chunkId: "c2", offsetS: 3 });
    expect(locateMediaMs(doc, chunks, [10, 20], 5000)).toEqual({ chunkId: "c1", offsetS: 5 });
    expect(locateMediaMs(doc, chunks, [10, 20], 999999)?.chunkId).toBe("c2");
  });
});

describe("executeDesktopCommand", () => {
  let rt: PlayerRuntime;
  beforeEach(() => {
    Object.values(actions).forEach((f) => f.mockReset());
    rt = createPlayerRuntime();
    ready(rt, "paused");
  });
  afterEach(() => {
    useReaderStore.setState({ currentDocId: null, currentDoc: null, chunks: [], text: null });
    useAudioStore.getState().reset();
  });

  it("maps play/pause/toggle/chapter", async () => {
    await executeDesktopCommand(rt, { action: "play" });
    await executeDesktopCommand(rt, { action: "pause" });
    await executeDesktopCommand(rt, { action: "toggle" });
    await executeDesktopCommand(rt, { action: "chapter", delta: -1 });
    expect(actions.play).toHaveBeenCalled();
    expect(actions.pause).toHaveBeenCalled();
    expect(actions.toggle).toHaveBeenCalled();
    expect(actions.chapterNav).toHaveBeenCalledWith(rt, -1, { keepPaused: true });
  });

  it("chapter keeps the play state: paused stays paused, playing keeps playing", async () => {
    await executeDesktopCommand(rt, { action: "chapter", delta: 1 });
    expect(actions.chapterNav).toHaveBeenLastCalledWith(rt, 1, { keepPaused: true });
    useAudioStore.setState({ playbackState: "playing" });
    await executeDesktopCommand(rt, { action: "chapter", delta: 1 });
    expect(actions.chapterNav).toHaveBeenLastCalledWith(rt, 1, { keepPaused: false });
  });

  it("seek and skip never call play", async () => {
    await executeDesktopCommand(rt, { action: "seek", position_ms: 5000 });
    await executeDesktopCommand(rt, { action: "skip", delta_ms: 4000 });
    expect(actions.play).not.toHaveBeenCalled();
    expect(actions.toggle).not.toHaveBeenCalled();
  });

  it("seek and skip resolve media time to a chunk offset (skip scales by speed)", async () => {
    await executeDesktopCommand(rt, { action: "seek", position_ms: 5000 });
    expect(actions.seekToChunkOffset).toHaveBeenLastCalledWith(rt, "c1", 5);
    // now at 13 s media; +4000 ms * 1.5 speed = 19 s -> c2 @ 9 s
    await executeDesktopCommand(rt, { action: "skip", delta_ms: 4000 });
    expect(actions.seekToChunkOffset).toHaveBeenLastCalledWith(rt, "c2", 9);
  });

  it("speed is clamped and saved; stop pauses and unloads", async () => {
    const updateSettings = vi.fn().mockResolvedValue(undefined);
    const closeDocument = vi.fn();
    useReaderStore.setState({ updateSettings: updateSettings as never, closeDocument: closeDocument as never });
    await executeDesktopCommand(rt, { action: "speed", speed: 9 });
    expect(updateSettings).toHaveBeenCalledWith({ speed: 3.5 });
    // The web player supports 0.05 steps (settings PATCH): 1.27 snaps to 1.25.
    await executeDesktopCommand(rt, { action: "speed", speed: 1.27 });
    expect(updateSettings).toHaveBeenLastCalledWith({ speed: 1.25 });
    await executeDesktopCommand(rt, { action: "stop" });
    expect(actions.pause).toHaveBeenCalled();
    expect(closeDocument).toHaveBeenCalled();
  });

  it("ignores player commands when nothing is loaded", async () => {
    useReaderStore.setState({ currentDoc: null });
    await executeDesktopCommand(rt, { action: "play" });
    expect(actions.play).not.toHaveBeenCalled();
  });

  it("open: writes the spot, then plays once the book is ready", async () => {
    const savePos = vi.fn().mockResolvedValue(undefined);
    useReaderStore.setState({ updateDocumentPositionById: savePos as never });
    // Same book already loaded here.
    const applyEngine = { seekToChunk: vi.fn(), currentPosition: () => ({ chunkId: "c1", offsetS: 0 }) };
    rt.engine = applyEngine as never;
    await executeDesktopCommand(rt, { action: "open", doc_id: "d1", sentence_id: "b1:s1", offset_s: 2, autoplay: true });
    expect(actions.pause).toHaveBeenCalled(); // pause first so the save can't overwrite
    expect(savePos).toHaveBeenCalledWith("d1", { position_sentence_id: "b1:s1", position_offset_s: 2 });
    expect(applyEngine.seekToChunk).toHaveBeenCalledWith("c2", 2);
    expect(actions.play).toHaveBeenCalled();
    expect(rt.settled).toMatchObject({ chunkId: "c2", offsetS: 2 });
  });

  it("open: a spot that couldn't be saved is still to be saved", async () => {
    useReaderStore.setState({ updateDocumentPositionById: vi.fn().mockRejectedValue(new Error("away")) as never });
    rt.engine = { seekToChunk: vi.fn(), currentPosition: () => ({ chunkId: "c1", offsetS: 0 }) } as never;
    await executeDesktopCommand(rt, { action: "open", doc_id: "d1", sentence_id: "b1:s1", offset_s: 2, autoplay: false });
    expect(rt.settled).toBeNull();
    expect(rt.unsaved).toMatchObject({ chunkId: "c2", offsetS: 2 });
  });
});

describe("device helpers", () => {
  it("phoneName prefers the phone-reported name, then pairing name, then generic", () => {
    const st = (device_name: string | null) =>
      ({ state: { device_name } as NowPlaying, receivedAt: 0 });
    expect(phoneName(st("Hylkw's A72"), { connected: true, device_name: "SM-A725F" })).toBe("Hylkw's A72");
    expect(phoneName(st(null), { connected: true, device_name: "SM-A725F" })).toBe("SM-A725F");
    expect(phoneName(null, { connected: false, device_name: null })).toBe("your phone");
  });
  it("activeDevice: playing wins; else last played; else loaded desktop", () => {
    const base = { desktopPlaying: false, phonePlaying: false, desktopLoaded: true };
    expect(activeDevice({ ...base, desktopPlaying: true })).toBe("desktop");
    expect(activeDevice({ ...base, phonePlaying: true })).toBe("phone");
    expect(activeDevice(base)).toBe("desktop");
    expect(activeDevice({ ...base, desktopLoaded: false })).toBe("phone");
    expect(activeDevice({ ...base, desktopPlayedAt: 100, phonePlayedAt: 200 })).toBe("phone");
    expect(activeDevice({ ...base, desktopPlayedAt: 300, phonePlayedAt: 200 })).toBe("desktop");
  });
  it("showPhoneBar sequences", () => {
    const paused = { desktopPlaying: false, phonePlaying: false, desktopLoaded: true };
    // transfer to phone: desktop played at 100, phone plays at 200 -> bar shows
    expect(showPhoneBar({ ...paused, phonePlaying: true, desktopPlayedAt: 100, phonePlayedAt: 200 })).toBe(true);
    // ...then phone paused from the bar: still "Paused on phone"
    expect(showPhoneBar({ ...paused, desktopPlayedAt: 100, phonePlayedAt: 200 })).toBe(true);
    // Play here (desktop at 300) -> hidden, and stays hidden once desktop pauses
    expect(showPhoneBar({ ...paused, desktopPlaying: true, desktopPlayedAt: 300, phonePlayedAt: 200 })).toBe(false);
    expect(showPhoneBar({ ...paused, desktopPlayedAt: 300, phonePlayedAt: 200 })).toBe(false);
    // phone starts playing while desktop paused -> shows
    expect(showPhoneBar({ ...paused, phonePlaying: true, desktopPlayedAt: 300, phonePlayedAt: 400 })).toBe(true);
    // nothing loaded here -> phone
    expect(showPhoneBar({ ...paused, desktopLoaded: false })).toBe(true);
  });
  it("setPhone records the last playing receipt", () => {
    const st = useConnectStore;
    st.setState({ phone: null, phonePlayedAt: 0 });
    const np = (playing: boolean) => ({ doc_id: "d1", playing } as NowPlaying);
    st.getState().setPhone(np(false));
    expect(st.getState().phonePlayedAt).toBe(0);
    st.getState().setPhone(np(true));
    const t = st.getState().phonePlayedAt;
    expect(t).toBeGreaterThan(0);
    st.getState().setPhone(np(false));
    expect(st.getState().phonePlayedAt).toBe(t);
    st.setState({ phone: null, phonePlayedAt: 0 });
  });
});

describe("transfer", () => {
  let rt: PlayerRuntime;
  const phone = (over: Partial<NowPlaying> = {}): NowPlaying => ({
    doc_id: "d1", export_id: null, title: "Moby", chapter_title: null, playing: false, position_ms: 0, duration_ms: 1,
    speed: 1, sentence_id: "b1:s1", offset_s: 2, updated_at: "", device_name: "Pixel", ...over,
  });
  beforeEach(() => {
    Object.values(actions).forEach((f) => f.mockReset());
    Object.values(client).forEach((f) => f.mockReset().mockResolvedValue(undefined));
    rt = createPlayerRuntime();
    ready(rt, "playing");
    useReaderStore.setState({ updateDocumentPositionById: vi.fn().mockResolvedValue(undefined) as never });
    useConnectStore.setState({ phone: null, remote: { connected: true, device_name: "Pixel" } });
  });
  afterEach(() => {
    useReaderStore.setState({ currentDocId: null, currentDoc: null, chunks: [], text: null });
    useAudioStore.getState().reset();
    useConnectStore.setState({ phone: null });
  });

  it("to the phone: pauses here, sends open{doc, sentence, offset, autoplay}", async () => {
    expect(await transferToPhone(rt)).toBe("ok");
    expect(actions.pause).toHaveBeenCalled();
    expect(client.postPhoneCommand).toHaveBeenCalledWith({
      action: "open", doc_id: "d1", sentence_id: "b1:s1", offset_s: 3, autoplay: true,
    });
  });

  it("to the phone: not connected leaves playback alone", async () => {
    useConnectStore.setState({ remote: { connected: false, device_name: null } });
    expect(await transferToPhone(rt)).toBe("not_connected");
    expect(actions.pause).not.toHaveBeenCalled();
    expect(client.postPhoneCommand).not.toHaveBeenCalled();
  });

  it("here: pauses a playing phone, then opens its book at its spot and plays", async () => {
    useConnectStore.getState().setPhone(phone({ playing: true }));
    // The phone reports its pause right after the command.
    client.postPhoneCommand.mockImplementation(async () => {
      setTimeout(() => useConnectStore.getState().setPhone(phone({ playing: false, sentence_id: "b1:s1", offset_s: 2.5 })), 5);
    });
    rt.engine = { seekToChunk: vi.fn(), currentPosition: () => ({ chunkId: "c1", offsetS: 0 }) } as never;
    expect(await transferHere(rt)).toBe(true);
    expect(client.postPhoneCommand).toHaveBeenCalledWith({ action: "pause" });
    expect(useReaderStore.getState().updateDocumentPositionById).toHaveBeenCalledWith("d1", {
      position_sentence_id: "b1:s1", position_offset_s: 2.5,
    });
    expect(actions.play).toHaveBeenCalled();
  });

  it("here: nothing on the phone -> false", async () => {
    expect(await transferHere(rt)).toBe(false);
  });
});
