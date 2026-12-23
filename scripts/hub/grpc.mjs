// A tiny gRPC client for the Android emulator's control service
// (emulator_controller.proto in the SDK's emulator/lib), with only node:
// gRPC is HTTP/2 with length-prefixed protobuf messages, and the hub needs a
// handful of messages, so they are written and read by hand here (the
// hub has no npm dependencies). Field numbers are the proto's.

import http2 from "node:http2";

// ---------------------------------------------------------------- protobuf

function varint(n) {
  let v = BigInt.asUintN(64, BigInt(n)); // negative int32s are 10 bytes, as protobuf wants
  const out = [];
  do {
    let b = Number(v & 0x7fn);
    v >>= 7n;
    if (v) b |= 0x80;
    out.push(b);
  } while (v);
  return Buffer.from(out);
}

/** A message from [[field, value], ...]: a number is a varint, a string,
 * Buffer or nested array a length-delimited field (nested arrays are
 * messages). null and undefined values are left out. */
export function encode(fields) {
  const parts = [];
  for (const [num, value] of fields) {
    if (value === null || value === undefined) continue;
    if (typeof value === "number" || typeof value === "bigint" || typeof value === "boolean") {
      parts.push(varint((num << 3) | 0), varint(typeof value === "boolean" ? Number(value) : value));
    } else {
      const body = Array.isArray(value) ? encode(value) : Buffer.from(value);
      parts.push(varint((num << 3) | 2), varint(body.length), body);
    }
  }
  return Buffer.concat(parts);
}

/** A message as { field: [values] }: varints as Numbers, length-delimited
 * fields as Buffers (decode them again for a nested message). */
export function decode(buf) {
  const out = {};
  let i = 0;
  const readVarint = () => {
    let v = 0n, shift = 0n, b;
    do { b = buf[i++]; v |= BigInt(b & 0x7f) << shift; shift += 7n; } while (b & 0x80);
    return v;
  };
  while (i < buf.length) {
    const key = Number(readVarint());
    const num = key >> 3, wire = key & 7;
    let value;
    if (wire === 0) value = Number(readVarint());
    else if (wire === 2) { const len = Number(readVarint()); value = buf.subarray(i, i + len); i += len; }
    else if (wire === 1) { value = buf.subarray(i, i + 8); i += 8; }
    else if (wire === 5) { value = buf.subarray(i, i + 4); i += 4; }
    else throw new Error(`protobuf: wire type ${wire}`);
    (out[num] ||= []).push(value);
  }
  return out;
}

const frame = (msg) => {
  const head = Buffer.alloc(5);
  head.writeUInt32BE(msg.length, 1);
  return Buffer.concat([head, msg]);
};

// ---------------------------------------------------------------- client

const SERVICE = "/android.emulation.control.EmulatorController/";

export class EmulatorClient {
  constructor(port, token) {
    this.port = port;
    this.token = token;
    this.session = null;
  }

  connect() {
    if (this.session && !this.session.closed && !this.session.destroyed) return this.session;
    this.session = http2.connect(`http://127.0.0.1:${this.port}`);
    this.session.on("error", () => {}); // a call's own stream reports it
    return this.session;
  }

  close() { this.session?.close(); this.session = null; }

  /** One call: returns { stream, messages } where messages is an async
   * iterator of decoded-from-wire Buffers, and stream.write(buffer) sends
   * another message (client streaming). */
  call(method, first, { clientStream = false } = {}) {
    const stream = this.connect().request({
      ":method": "POST",
      ":path": SERVICE + method,
      "content-type": "application/grpc",
      te: "trailers",
      ...(this.token ? { authorization: `Bearer ${this.token}` } : {}),
    });
    if (first) stream.write(frame(first));
    if (!clientStream) stream.end();
    const send = (msg) => { if (!stream.closed && !stream.destroyed) stream.write(frame(msg)); };
    let status = null;
    stream.on("trailers", (t) => { status = t; });
    stream.on("response", (h) => { if (h["grpc-status"] && h["grpc-status"] !== "0") status = h; });
    async function* messages() {
      let buf = Buffer.alloc(0);
      for await (const chunk of stream) {
        buf = buf.length ? Buffer.concat([buf, chunk]) : chunk;
        while (buf.length >= 5) {
          const len = buf.readUInt32BE(1);
          if (buf.length < 5 + len) break;
          yield buf.subarray(5, 5 + len);
          buf = buf.subarray(5 + len);
        }
      }
      if (status && status["grpc-status"] && status["grpc-status"] !== "0") {
        throw new Error(`${method}: grpc ${status["grpc-status"]} ${decodeURIComponent(status["grpc-message"] || "")}`);
      }
    }
    return { stream, send, messages: messages() };
  }

  async unary(method, msg) {
    const { messages } = this.call(method, msg);
    let last = null;
    for await (const m of messages) last = m;
    return last;
  }

  // ---- the messages the hub uses

  /** Screen frames as PNG, scaled to fit width x height. */
  screenshots({ width, height }) {
    return this.call("streamScreenshot", encode([[1, 0 /* PNG */], [3, width], [4, height]]));
  }

  async status() {
    const s = decode(await this.unary("getStatus", Buffer.alloc(0)));
    const conf = {};
    for (const e of decode(s[5]?.[0] ?? Buffer.alloc(0))[1] ?? []) {
      const kv = decode(e);
      conf[kv[1]?.[0]?.toString()] = kv[2]?.[0]?.toString();
    }
    return { booted: !!s[3]?.[0], width: Number(conf["hw.lcd.width"]), height: Number(conf["hw.lcd.height"]) };
  }

  /** A stream of input events, in order: send(touch(...)) / send(key(...)). */
  inputs() { return this.call("streamInputEvent", null, { clientStream: true }); }

  /** Sound as 16-bit stereo PCM at `rate`, in real time. */
  audio(rate = 44100) {
    return this.call("streamAudio", encode([[1, rate], [2, 1 /* stereo */], [3, 1 /* S16 */], [4, 1 /* real time */]]));
  }
}

/** InputEvent{touch_event}: touches [{ x, y, id, pressure }] in device pixels;
 * pressure 0 lifts that finger. */
export const touch = (touches) =>
  encode([[2, touches.map((t) => [1, [[1, Math.round(t.x)], [2, Math.round(t.y)], [3, t.id ?? 0], [4, t.pressure], [7, 1 /* never expire */]]])]]);

/** InputEvent{key_event}: a DOM key name ("a", "Enter", "Backspace",
 * "GoBack", "GoHome", "AppSwitch", "Power"), down, up or press (both). */
export const key = (name, type = "press") =>
  encode([[1, [[2, { down: 0, up: 1, press: 2 }[type]], [4, name]]]]);

/** InputEvent{wheel_event}. */
export const wheel = (dx, dy) => encode([[6, [[1, Math.round(dx)], [2, Math.round(dy)]]]]);
