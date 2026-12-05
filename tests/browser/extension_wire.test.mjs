import assert from "node:assert/strict";
import { copyFile, mkdir, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import test from "node:test";
import {
  bindPackagedExport, decodeProbe, invokePackagedExport, loadPackagedCall, matchPackagedResult,
  probeErrorCode, runPackagedProbe,
} from "../../runtime/browser/webextension/probe.mjs";

const maxU64 = "18446744073709551615";
const minI64 = "-9223372036854775808";
const i64Identities = "0061736d0100000001060160017e017e0303020000070f020269640000" +
  "0668696464656e00010a0b02040020000b040020000b";
const i32Identities = i64Identities.replace("017e017e", "017f017f");
const voidFunction = "0061736d010000000104016000000302010007060102696400000a05010300010b";
const increment = "0061736d010000000105016000017f030201000606017f0141000b07060102696400000a0d010b00230041016a240023000b";
const divide = "0061736d0100000001060160017f017f0302010007060102696400000a09010700410a20006d0b";
const bytesFunction = "0061736d01000000010a026000017f60017f017f03050400000001050401010440075d050c696e7075" +
  "745f6f666673657400000d6f75747075745f6f666673657400010c6275666665725f6c696d697400020c696e766f6b65" +
  "5f627974657300031c6f75726f5f62726f777365725f696e7465726e616c5f6d656d6f727902000a2904060041808004" +
  "0b0600418080050b0600418080010b1200418080054180800428020036020020000b";

function scalarAbi(type) {
  const names = type === null ? ["id"] : ["id", "hidden"];
  return { abiVersion: 1, imports: [], exports: names.map((name) => ({
    name, parameters: type === null ? [] : [type], result: type,
  })) };
}

function packageRuntime(schema, probe, wasmHex) {
  const files = new Map([
    ["abi.json", Buffer.from(JSON.stringify(schema))],
    ["module.wasm", Buffer.from(wasmHex, "hex")],
  ]);
  if (probe !== undefined) files.set("probe.json", Buffer.from(JSON.stringify(probe)));
  const requested = [];
  return {
    requested,
    getURL(name) {
      requested.push(name);
      return `data:application/octet-stream;base64,${files.get(name).toString("base64")}`;
    },
  };
}

test("loads the packaged call and invokes only the named export with exact u64", async () => {
  const runtime = packageRuntime(scalarAbi("u64"), { export: "id", arguments: ["7"], result: "7" }, i64Identities);
  assert.deepEqual(await loadPackagedCall(runtime), { name: "id", arguments: ["7"], expected: "7" });
  assert.deepEqual(runtime.requested, ["abi.json", "probe.json"]);
  await assert.rejects(invokePackagedExport(runtime, "hidden", [maxU64]), { code: "argument" });
  assert.equal(runtime.requested.includes("module.wasm"), false);
  assert.equal(await invokePackagedExport(runtime, "id", [maxU64]), maxU64);
  assert.equal(runtime.requested.filter((name) => name === "module.wasm").length, 1);
  assert.equal(await runPackagedProbe(runtime), null);
});

test("a bound export reuses its prepared library across inputs and needs no probe fixture", async () => {
  const runtime = packageRuntime(scalarAbi("u64"), undefined, i64Identities);
  const invoke = bindPackagedExport(runtime, "id");
  await assert.rejects(invoke("hidden", ["1"]), { code: "argument" });
  assert.deepEqual(runtime.requested, []);
  assert.equal(await invoke("id", ["1"]), "1");
  assert.equal(await invoke("id", [maxU64]), maxU64);
  await assert.rejects(invoke("hidden", ["1"]), { code: "argument" });
  assert.deepEqual(runtime.requested, ["abi.json", "module.wasm"]);
  assert.equal(await bindPackagedExport(runtime, "id")("id", ["2"]), "2");
  assert.deepEqual(runtime.requested, ["abi.json", "module.wasm", "abi.json", "module.wasm"]);
});

test("a bound export can retry after invalid module bytes or a mismatched signature", async () => {
  const invalid = packageRuntime(scalarAbi("u64"), undefined, "00");
  const mismatch = packageRuntime(scalarAbi("u64"), undefined, i32Identities);
  const valid = packageRuntime(scalarAbi("i32"), undefined, i32Identities);
  let active = invalid;
  const invoke = bindPackagedExport({ getURL: (name) => active.getURL(name) }, "id");
  await assert.rejects(invoke("id", ["1"]), { code: "module" });
  active = mismatch;
  await assert.rejects(invoke("id", ["1"]), { code: "signature" });
  active = valid;
  assert.equal(await invoke("id", [42]), 42);
  assert.equal(await invoke("id", [10]), 10);
  for (const fixture of [invalid, mismatch, valid]) {
    assert.deepEqual(fixture.requested, ["abi.json", "module.wasm"]);
  }
});

test("a bound export retains its prepared module after a per-call trap", async () => {
  const abi = { abiVersion: 1, imports: [], exports: [{ name: "id", parameters: ["i32"], result: "i32" }] };
  const runtime = packageRuntime(abi, undefined, divide);
  const invoke = bindPackagedExport(runtime, "id");
  await assert.rejects(invoke("id", [0]), { code: "trap" });
  assert.equal(await invoke("id", [2]), 5);
  assert.deepEqual(runtime.requested, ["abi.json", "module.wasm"]);
});

test("retains legacy scalar types and returns void as null", async () => {
  for (const [type, value, wasm] of [
    ["i64", minI64, i64Identities], ["i32", -2147483648, i32Identities], ["u32", 4294967295, i32Identities],
    ["bool", true, i32Identities], ["u8", 255, i32Identities], [null, null, voidFunction],
  ]) {
    const args = type === null ? [] : [value];
    const runtime = packageRuntime(scalarAbi(type), { export: "id", arguments: args, result: value }, wasm);
    assert.equal(await invokePackagedExport(runtime, "id", args), value);
    assert.equal(matchPackagedResult(value, value), true);
  }
  const legacy = decodeProbe(scalarAbi("i32"), { export: "id", arguments: [-0], result: -0 });
  assert.equal(Object.is(legacy.args[0], -0), true);
  assert.equal(Object.is(legacy.expected, -0), true);
});

test("each invocation starts a fresh library and calls it once", async () => {
  const abi = { abiVersion: 1, imports: [], exports: [{ name: "id", parameters: [], result: "i32" }] };
  const runtime = packageRuntime(abi, { export: "id", arguments: [], result: 1 }, increment);
  assert.equal(await invokePackagedExport(runtime, "id", []), 1);
  assert.equal(await invokePackagedExport(runtime, "id", []), 1);
  runtime.requested.length = 0;
  const invoke = bindPackagedExport(runtime, "id");
  assert.equal(await invoke("id", []), 1);
  assert.deepEqual(await Promise.all([invoke("id", []), invoke("id", [])]), [1, 1]);
  assert.deepEqual(runtime.requested, ["abi.json", "module.wasm"]);
});

test("rejects malformed wire arguments without evaluating accessors or loading wasm", async () => {
  const runtime = packageRuntime(scalarAbi("u64"), { export: "id", arguments: ["0"], result: "0" }, i64Identities);
  let accessed = false;
  const accessor = Object.defineProperty(["0"], "0", { enumerable: true, get() { accessed = true; return "0"; } });
  const withExtra = Object.assign(["0"], { field: "extra" });
  for (const args of [null, "0", [], Array(1), ["0", "0"], [0], [0n], ["01"], ["-0"], ["1\n"],
    ["18446744073709551616"], accessor, withExtra]) {
    await assert.rejects(invokePackagedExport(runtime, "id", args), { code: "argument" });
  }
  assert.equal(accessed, false);
  assert.equal(runtime.requested.includes("module.wasm"), false);
  const i32 = packageRuntime(scalarAbi("i32"), { export: "id", arguments: [0], result: 0 }, i32Identities);
  await assert.rejects(invokePackagedExport(i32, "id", [-0]), { code: "argument" });
});

test("owned-bytes calls return independent dense JSON octets", async (t) => {
  const directory = await mkdtemp(join(tmpdir(), "ouro-extension-wire-"));
  t.after(() => rm(directory, { recursive: true }));
  await mkdir(join(directory, "webextension"));
  await Promise.all([
    copyFile(new URL("../../runtime/browser/bytes.mjs", import.meta.url), join(directory, "abi.mjs")),
    copyFile(new URL("../../runtime/browser/webextension/probe.mjs", import.meta.url),
      join(directory, "webextension", "probe.mjs")),
  ]);
  const wire = await import(pathToFileURL(join(directory, "webextension", "probe.mjs")));
  const schema = { abiVersion: 1, imports: [], maxBytes: 16 * 1024, exports: [
    { name: "id", parameters: ["bytes"], result: "bytes" },
  ] };
  const sample = [0, 127, 128, 255];
  const runtime = packageRuntime(schema, { export: "id", arguments: [sample], result: sample }, bytesFunction);
  const packaged = await wire.loadPackagedCall(runtime);
  assert.deepEqual(packaged, { name: "id", arguments: [sample], expected: sample });
  packaged.arguments[0][0] = 99;
  const first = await wire.invokePackagedExport(runtime, "id", [sample]);
  const second = await wire.invokePackagedExport(runtime, "id", [sample]);
  first[0] = 10;
  assert.deepEqual(second, sample);
  assert.equal(wire.matchPackagedResult(packaged.expected, second), true);
  assert.equal(await wire.runPackagedProbe(runtime), null);

  let accessed = false;
  const accessor = Object.defineProperty([0], "0", { enumerable: true, get() { accessed = true; return 0; } });
  for (const octets of [[-0], [-1], [256], [0.1], ["0"], Array(1), new Array(16 * 1024 + 1), accessor]) {
    await assert.rejects(wire.invokePackagedExport(runtime, "id", [octets]), { code: "argument" });
    assert.equal(wire.matchPackagedResult([0], octets), false);
  }
  assert.equal(accessed, false);
});

test("result comparisons accept only exact canonical wire values", () => {
  assert.equal(matchPackagedResult([0, 255], [0, 255]), true);
  assert.equal(matchPackagedResult(maxU64, maxU64), true);
  for (const [expected, actual] of [
    [[0], [1]], [[0], [0, 0]], [[0], Uint8Array.of(0)], [false, 0], [0, "0"], [0, -0],
    ["01", "01"], ["18446744073709551616", "18446744073709551616"], [Infinity, Infinity],
    [4294967296, 4294967296], [undefined, undefined],
  ]) assert.equal(matchPackagedResult(expected, actual), false);
});

test("packaged asset errors remain fixed and oversized streams are cancelled", async (t) => {
  const malformed = packageRuntime(scalarAbi("u64"), { export: "missing", arguments: ["0"], result: "0" }, i64Identities);
  await assert.rejects(loadPackagedCall(malformed), (error) => probeErrorCode(error) === "probe");
  assert.equal(await runPackagedProbe(malformed), "probe");
  let cancelled = false;
  t.mock.method(globalThis, "fetch", async () => new Response(new ReadableStream({
    start(controller) { controller.enqueue(new Uint8Array(64 * 1024 + 1)); },
    cancel() { cancelled = true; },
  })));
  await assert.rejects(loadPackagedCall({ getURL: (name) => name }), (error) => probeErrorCode(error) === "asset");
  assert.equal(cancelled, true);
});
