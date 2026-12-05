import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";

import { decodeProbe, probeResultMatches } from "../../runtime/browser/webextension/probe.mjs";
import { installProbeListener } from "../../runtime/browser/webextension/protocol.mjs";

const builder = fileURLToPath(new URL("../../scripts/browser_extension.mjs", import.meta.url));
const schema = {
  abiVersion: 1,
  imports: [],
  exports: [{ name: "id", parameters: ["u64"], result: "u64" }],
};
const maxU64 = "18446744073709551615";
const probe = { export: "id", arguments: [maxU64], result: maxU64 };

// Hand-authored WASM identity function for the package test.
const identityWasm = Buffer.from("0061736d0100000001060160017e017e0302010007060102696400000a0601040020000b", "hex");
const bytesSchema = {
  abiVersion: 1,
  imports: [],
  exports: [{ name: "copy_bytes", parameters: ["bytes"], result: "bytes" }],
  maxBytes: 16_384,
};
const word = [0, 127, 128, 255];
const bytesProbe = { export: "copy_bytes", arguments: [word], result: word };

// This unit module copies one word through the owned-buffer adapter.
function bytesFixture() {
  const i32 = 0x7f;
  const getInput = [0x41, 0x80, 0x80, 0x04];
  const getOutput = [0x41, 0x80, 0x80, 0x05];
  const sections = [
    [1, [2, 0x60, 0, 1, i32, 0x60, 1, i32, 1, i32]],
    [3, [4, 0, 0, 0, 1]],
    [5, [1, 1, 4, 64]],
    [7, [5, ...[
      ["input_offset", 0, 0], ["output_offset", 0, 1], ["buffer_limit", 0, 2],
      ["invoke_bytes", 0, 3], ["ouro_browser_internal_memory", 2, 0],
    ].flatMap(([name, kind, index]) => [name.length, ...Buffer.from(name), kind, index])]],
    [10, [4, ...[
      getInput, getOutput, [0x41, 0x80, 0x80, 0x01],
      [...getOutput, ...getInput, 0x28, 2, 0, 0x36, 2, 0, 0x20, 0],
    ].flatMap((instructions) => [instructions.length + 2, 0, ...instructions, 0x0b])]],
  ];
  return Buffer.from([
    0, 97, 115, 109, 1, 0, 0, 0,
    ...sections.flatMap(([id, payload]) => [id, payload.length, ...payload]),
  ]);
}

async function setup(t) {
  const parent = resolve(tmpdir());
  const dir = await mkdtemp(join(parent, "ouro-browser-extension-"));
  assert.equal(dirname(dir), parent);
  t.after(() => rm(dir, { recursive: true }));
  const inputs = ["module.wasm", "abi.json", "probe.json"].map((name) => join(dir, name));
  await Promise.all([
    writeFile(inputs[0], identityWasm),
    writeFile(inputs[1], JSON.stringify(schema)),
    writeFile(inputs[2], JSON.stringify(probe)),
  ]);
  return { dir, inputs };
}

test("packs independent MV3 profiles with local assets and no permissions", async (t) => {
  const { dir, inputs } = await setup(t);
  for (const profile of ["chrome", "firefox"]) {
    const output = join(dir, profile);
    const stdout = execFileSync(process.execPath, [builder, profile, ...inputs, output], { encoding: "utf8" });
    assert.equal(stdout, `PACKAGED ${profile} ${output}\n`);

    const manifest = JSON.parse(await readFile(join(output, "manifest.json"), "utf8"));
    const entry = "webextension/background.mjs";
    assert.equal(manifest.manifest_version, 3);
    assert.deepEqual(manifest.background, profile === "chrome"
      ? { service_worker: entry, type: "module" }
      : { scripts: [entry], type: "module" });
    assert.deepEqual(Object.keys(manifest).sort(), [
      "action", "background", "content_security_policy", "manifest_version", "name", "version",
    ]);
    assert.equal(manifest.content_security_policy.extension_pages,
      "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; object-src 'none'");

    const receipt = JSON.parse(await readFile(join(output, "build.json"), "utf8"));
    assert.equal(receipt.profile, profile);
    for (const [file, hash] of Object.entries(receipt.sha256)) {
      const bytes = await readFile(join(output, file));
      assert.equal(createHash("sha256").update(bytes).digest("hex"), hash);
    }

    const { runPackagedProbe } = await import(pathToFileURL(join(output, "webextension/probe.mjs")));
    const dataUrls = new Map(await Promise.all(
      ["module.wasm", "abi.json", "probe.json"].map(async (name) => [
        name, `data:application/octet-stream;base64,${(await readFile(join(output, name))).toString("base64")}`,
      ]),
    ));
    const runtime = { getURL: (name) => dataUrls.get(name) };
    assert.equal(await runPackagedProbe(runtime), null);
    const failedProbe = Buffer.from(JSON.stringify({ ...probe, result: "0" })).toString("base64");
    dataUrls.set("probe.json", `data:application/json;base64,${failedProbe}`);
    assert.equal(await runPackagedProbe(runtime), "assertion");
    assert.deepEqual(await readFile(join(output, "module.wasm")), identityWasm);
    assert.deepEqual(await readFile(join(output, "abi.json")), await readFile(inputs[1]));
  }
});

test("rejects mismatched ABI before publishing and preserves existing output", async (t) => {
  const { dir, inputs } = await setup(t);
  const output = join(dir, "extension");
  await writeFile(inputs[1], JSON.stringify({ ...schema, exports: [{ ...schema.exports[0], name: "wrong" }] }));
  const mismatch = spawnSync(process.execPath, [builder, "chrome", ...inputs, output], { encoding: "utf8" });
  assert.equal(mismatch.status, 1);
  assert.match(mismatch.stderr, /abi\.json: WASM exports differ/);
  assert.ok(!(await readdir(dir)).includes("extension"));

  await writeFile(inputs[1], JSON.stringify(schema));
  await mkdir(output);
  await writeFile(join(output, "existing.txt"), "keep");
  const exists = spawnSync(process.execPath, [builder, "chrome", ...inputs, output], { encoding: "utf8" });
  assert.equal(exists.status, 1);
  assert.match(exists.stderr, /EEXIST/);
  assert.deepEqual(await readdir(output), ["existing.txt"]);
  assert.equal(await readFile(join(output, "existing.txt"), "utf8"), "keep");

  await writeFile(inputs[2], JSON.stringify(probe).padEnd(8193));
  const oversized = spawnSync(process.execPath, [builder, "chrome", ...inputs, output], { encoding: "utf8" });
  assert.equal(oversized.status, 1);
  assert.match(oversized.stderr, /probe\.json must be a regular file of at most 8192 bytes/);
});

test("refuses a module with a startup function", async (t) => {
  const { dir, inputs } = await setup(t);
  const output = join(dir, "extension");
  const start = Buffer.from("0061736d010000000104016000000302010007060102696400000801000a05010300000b", "hex");
  assert.equal(WebAssembly.validate(start), true);
  await writeFile(inputs[0], start);
  await writeFile(inputs[1], JSON.stringify({ ...schema, exports: [{ name: "id", parameters: [], result: null }] }));
  await writeFile(inputs[2], '{"export":"id","arguments":[],"result":null}');
  const result = spawnSync(process.execPath, [builder, "chrome", ...inputs, output], { encoding: "utf8" });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /WASM start sections are forbidden/);
  assert.ok(!(await readdir(dir)).includes("extension"));
});

test("binds the package to the exact module and ABI in a supplied compiler receipt", async (t) => {
  const { dir, inputs } = await setup(t);
  const output = join(dir, "extension");
  const receiptPath = join(dir, "manifest.json");
  const digest = (bytes) => createHash("sha256").update(bytes).digest("hex");
  const receipt = JSON.stringify({
    kind: "ouro.browser-library.v1",
    artifacts: {
      "module.wasm": { sha256: digest(identityWasm) },
      "abi.json": { sha256: digest(await readFile(inputs[1])) },
    },
  }).padEnd(80 * 1024);
  await writeFile(receiptPath, receipt);
  const args = ["firefox", ...inputs, output, "--compiler-receipt", receiptPath];
  execFileSync(process.execPath, [builder, ...args]);
  const packaged = JSON.parse(await readFile(join(output, "build.json"), "utf8"));
  assert.equal(packaged.compilerReceiptSha256, digest(receipt));
  await writeFile(receiptPath, receipt.padEnd(1024 * 1024 + 1));
  const oversized = spawnSync(process.execPath, [builder, ...args], { encoding: "utf8" });
  assert.equal(oversized.status, 1);
  assert.match(oversized.stderr, /compiler receipt must be a regular file of at most 1048576 bytes/);

  const withLoader = JSON.parse(receipt);
  withLoader.artifacts["abi.mjs"] = { sha256: packaged.sha256["abi.mjs"] };
  await writeFile(receiptPath, JSON.stringify(withLoader));
  const withLoaderArgs = ["firefox", ...inputs, join(dir, "current"), "--compiler-receipt", receiptPath];
  execFileSync(process.execPath, [builder, ...withLoaderArgs]);
  withLoader.artifacts["abi.mjs"].sha256 = "0".repeat(64);
  await writeFile(receiptPath, JSON.stringify(withLoader));
  const staleLoader = spawnSync(process.execPath, [builder, ...withLoaderArgs], { encoding: "utf8" });
  assert.equal(staleLoader.status, 1);
  assert.match(staleLoader.stderr, /abi\.mjs hash differs from the compiler receipt/);

  await writeFile(inputs[1], JSON.stringify(schema, null, 2));
  const mismatch = spawnSync(process.execPath, [builder, ...args], { encoding: "utf8" });
  assert.equal(mismatch.status, 1);
  assert.match(mismatch.stderr, /abi\.json hash differs from the compiler receipt/);
});

test("the JSON probe represents every u64 exactly and rejects noncanonical integers", () => {
  assert.deepEqual(decodeProbe(schema, probe), {
    name: "id", args: [18446744073709551615n], expected: 18446744073709551615n,
  });
  for (const invalid of [Number(maxU64), "-0", "00", "-1", "18446744073709551616", "1e10"]) {
    assert.throws(() => decodeProbe(schema, { ...probe, arguments: [invalid] }), /argument 0/);
  }
});

test("byte probe JSON uses bounded octets and independent typed values", () => {
  const decoded = decodeProbe(bytesSchema, bytesProbe);
  assert.deepEqual(decoded.args[0], Uint8Array.from(word));
  assert.deepEqual(decoded.expected, Uint8Array.from(word));
  assert.notEqual(decoded.args[0].buffer, decoded.expected.buffer);
  assert.equal(probeResultMatches(decoded.args[0], decoded.expected), true);
  assert.equal(probeResultMatches(word, decoded.expected), false);
  assert.equal(probeResultMatches(Uint8Array.of(0, 127, 128, 254), decoded.expected), false);
  assert.equal(probeResultMatches(123, 123), true);
  assert.equal(probeResultMatches(123, "123"), false);
  for (const invalid of [[-1], [256], [1.1], ["255"], [null], "ff", Array(1)]) {
    assert.throws(() => decodeProbe(bytesSchema, { ...bytesProbe, arguments: [invalid] }), /argument 0/);
  }
  assert.throws(() =>
    decodeProbe({ ...bytesSchema, maxBytes: 3 }, bytesProbe), /at most 3 octets/);
});

test("an owned-bytes bundle requires the exact profile and the trusted compiler adapter hash", async (t) => {
  const { dir, inputs } = await setup(t);
  const [wasmPath, abiPath, probePath] = inputs;
  const wasm = bytesFixture();
  const abi = JSON.stringify(bytesSchema);
  const adapter = await readFile(new URL("../../runtime/browser/bytes.mjs", import.meta.url));
  await Promise.all([
    writeFile(wasmPath, wasm),
    writeFile(abiPath, abi),
    writeFile(probePath, JSON.stringify(bytesProbe).padEnd(10 * 1024)),
  ]);
  const digest = (data) => createHash("sha256").update(data).digest("hex");
  const artifacts = {
    "module.wasm": { sha256: digest(wasm) },
    "abi.json": { sha256: digest(abi) },
    "abi.mjs": { sha256: digest(adapter) },
  };
  const receipt = {
    kind: "ouro.browser-library.v1",
    target: { profile: "wasm32-browser-bytes-v1", abi_version: 1, max_buffer_bytes: bytesSchema.maxBytes },
    artifacts,
  };
  const receiptPath = join(dir, "compiler-receipt.json");
  const output = join(dir, "extension");
  const args = ["chrome", ...inputs, output];
  function reject(extra, message) {
    const result = spawnSync(process.execPath, [builder, ...args, ...extra], { encoding: "utf8" });
    assert.equal(result.status, 1);
    assert.match(result.stderr, message);
  }
  reject([], /owned-bytes profile requires --compiler-receipt/);
  const receiptArgs = ["--compiler-receipt", receiptPath];
  await writeFile(receiptPath, JSON.stringify({ ...receipt, target: { ...receipt.target, abi_version: 2 } }));
  reject(receiptArgs, /expected the wasm32-browser-bytes-v1 compiler receipt with ABI version 1/);
  await writeFile(receiptPath, JSON.stringify({ ...receipt, target: { ...receipt.target, max_buffer_bytes: 32 } }));
  reject(receiptArgs, /owned-bytes limit differs from the compiler receipt/);
  await writeFile(receiptPath, JSON.stringify({
    ...receipt, artifacts: { ...artifacts, "abi.mjs": { sha256: "wrong" } },
  }));
  reject(receiptArgs, /abi\.mjs hash differs from the compiler receipt/);
  assert.ok(!(await readdir(dir)).includes("extension"));

  await writeFile(receiptPath, JSON.stringify(receipt));
  execFileSync(process.execPath, [builder, ...args, ...receiptArgs]);
  const packaged = JSON.parse(await readFile(join(output, "build.json"), "utf8"));
  assert.equal(packaged.libraryProfile, receipt.target.profile);
  assert.equal(packaged.sha256["abi.mjs"], artifacts["abi.mjs"].sha256);
  assert.deepEqual(await readFile(join(output, "abi.mjs")), adapter);
  assert.deepEqual(await readFile(join(output, "module.wasm")), wasm);
  const { runPackagedProbe } = await import(pathToFileURL(join(output, "webextension/probe.mjs")));
  const dataUrls = new Map(await Promise.all(
    ["module.wasm", "abi.json", "probe.json"].map(async (name) => [
      name, `data:application/octet-stream;base64,${(await readFile(join(output, name))).toString("base64")}`,
    ]),
  ));
  assert.equal(await runPackagedProbe({ getURL: (name) => dataUrls.get(name) }), null);
});

test("registers synchronously, bounds cold requests and uses browser sender metadata", async () => {
  let listen;
  let runs = 0;
  let complete;
  const pending = new Promise((resolve) => { complete = resolve; });
  const runtime = {
    id: "extension",
    getURL: (name) => `moz-extension://test/${name}`,
    onMessage: { addListener: (listener) => { listen = listener; } },
  };
  installProbeListener(runtime, () => { runs += 1; return pending; });
  assert.equal(runs, 0);
  assert.equal(typeof listen, "function");

  const sender = { id: runtime.id, url: runtime.getURL("webextension/probe.html") };
  const request = { version: 1, id: "request", operation: "run-probe" };
  const replies = [];
  const collect = (reply) => { replies.push(reply); };
  assert.equal(listen({ ...request, sender }, { ...sender, url: "https://example.test/" }, collect), false);
  assert.equal(listen(request, { ...sender, tab: { id: 1 }, frameId: 2 }, collect), false);
  assert.deepEqual(replies, []);
  assert.equal(runs, 0);
  assert.equal(listen({ ...request, version: 0 }, { ...sender, tab: { id: 1 }, frameId: 0 }, collect), false);
  assert.equal(listen({ ...request, payload: "anything" }, sender, collect), false);
  assert.deepEqual(replies, [
    { version: 1, id: "request", error: "protocol" },
    { version: 1, id: "request", error: "protocol" },
  ]);

  const response = new Promise((resolve) => { assert.equal(listen(request, sender, resolve), true); });
  assert.equal(listen({ ...request, id: "second" }, sender, collect), false);
  assert.deepEqual(replies.at(-1), { version: 1, id: "second", error: "busy" });
  assert.equal(runs, 1);
  complete(null);
  assert.deepEqual(await response, { version: 1, id: "request", result: "pass" });
});

test("a startup failure has a fixed reply and releases the pending request", async () => {
  let listen;
  const runtime = {
    id: "extension",
    getURL: (name) => `chrome-extension://test/${name}`,
    onMessage: { addListener: (listener) => { listen = listener; } },
  };
  let first = true;
  installProbeListener(runtime, async () => {
    if (first) {
      first = false;
      throw new Error("local detail");
    }
    return null;
  });
  const sender = { id: runtime.id, url: runtime.getURL("webextension/probe.html") };
  const request = { version: 1, id: "request", operation: "run-probe" };
  const send = () => new Promise((resolve) => { assert.equal(listen(request, sender, resolve), true); });
  assert.deepEqual(await send(), { version: 1, id: "request", error: "internal" });
  assert.deepEqual(await send(), { version: 1, id: "request", result: "pass" });
});
