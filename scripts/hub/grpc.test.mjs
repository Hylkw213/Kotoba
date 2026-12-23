// node --test scripts/hub/
import test from "node:test";
import assert from "node:assert/strict";
import { encode, decode, touch, key } from "./grpc.mjs";
import { packageFor } from "./phone.mjs";

test("encode: varints, strings and nested messages, as protobuf writes them", () => {
  // ImageFormat{format: RGB888 (2), width: 300}: 08 02 18 ac 02
  assert.deepEqual([...encode([[1, 2], [3, 300]])], [0x08, 0x02, 0x18, 0xac, 0x02]);
  assert.deepEqual([...encode([[4, "ab"]])], [0x22, 0x02, 0x61, 0x62]);
  assert.deepEqual([...encode([[1, [[1, 1]]]])], [0x0a, 0x02, 0x08, 0x01]);
  assert.equal(encode([[1, null], [2, undefined]]).length, 0);
  // A negative int32 is ten bytes.
  assert.equal(encode([[1, -1]]).length, 11);
});

test("decode reads back what encode wrote", () => {
  const m = decode(encode([[1, 7], [4, Buffer.from([1, 2, 3])], [5, 123456789]]));
  assert.equal(m[1][0], 7);
  assert.deepEqual([...m[4][0]], [1, 2, 3]);
  assert.equal(m[5][0], 123456789);
});

test("touch: InputEvent{touch_event} with rounded device pixels", () => {
  const ev = decode(touch([{ x: 10.6, y: 20.2, id: 1, pressure: 1 }]));
  const t = decode(decode(ev[2][0])[1][0]);
  assert.deepEqual([t[1][0], t[2][0], t[3][0], t[4][0]], [11, 20, 1, 1]);
  // pressure 0 lifts the finger: the field is still sent
  assert.equal(decode(decode(decode(touch([{ x: 0, y: 0, pressure: 0 }]))[2][0])[1][0])[4][0], 0);
});

test("key: InputEvent{key_event} with the key's name and type", () => {
  const k = decode(decode(key("GoBack", "up"))[1][0]);
  assert.equal(k[2][0], 1);
  assert.equal(k[4][0].toString(), "GoBack");
});

test("packageFor: a valid Android id per worktree", () => {
  assert.equal(packageFor("hub-phone"), "app.kotoba.companion.hub_hub_phone");
  assert.equal(packageFor("dev"), "app.kotoba.companion.hub_dev");
  assert.match(packageFor("chaos-3"), /^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$/);
});
