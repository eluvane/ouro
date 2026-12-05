import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtemp, rmdir, unlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

const script = fileURLToPath(new URL("../../scripts/browser_wasm_measure.mjs", import.meta.url));
// Hand-authored test modules share a private memory section and the same function export.
const moduleHeader = "0061736d0100000001060160017f017f03020100050401010440070a0106696e766572740000";
const invert = "0a070105002000450b";
const identity = "0a0601040020000b";
const loop = "0a0b01090003400c000b41000b";
const memory = { initial_bytes: 262144, max_bytes: 4194304 };
const schema = { abiVersion: 1, imports: [], exports: [{ name: "invert", parameters: ["bool"], result: "bool" }] };

function digest(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

async function setup(t, code) {
  const dir = await mkdtemp(join(tmpdir(), "ouro-browser-wasm-measure-"));
  const wasm = Buffer.from(moduleHeader + code, "hex");
  const abi = Buffer.from(JSON.stringify(schema));
  const receipt = {
    kind: "ouro.browser-library.v1",
    target: { profile: "wasm32-browser-bool-v1", memory },
    artifacts: {
      "module.wasm": { sha256: digest(wasm) },
      "abi.json": { sha256: digest(abi) },
    },
  };
  const files = { "module.wasm": wasm, "abi.json": abi, "manifest.json": JSON.stringify(receipt).padEnd(80 * 1024) };
  await Promise.all(Object.entries(files).map(([name, bytes]) => writeFile(join(dir, name), bytes)));
  t.after(async () => {
    await Promise.all(Object.keys(files).map((name) => unlink(join(dir, name))));
    await rmdir(dir);
  });
  return { dir, wasm };
}

function run(...args) {
  const result = spawnSync(process.execPath, [script, ...args], { encoding: "utf8", timeout: 6000 });
  assert.ifError(result.error);
  return result;
}

test("measures the default probe and reports artifact identity and timing distribution", async (t) => {
  const { dir, wasm } = await setup(t, invert);
  const result = run(dir);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stderr, "");
  const report = JSON.parse(result.stdout);
  assert.equal(report.kind, "ouro.browser-wasm-measure.v1");
  assert.equal(report.host.node, process.version);
  assert.deepEqual(report.artifacts["module.wasm"], { bytes: wasm.length, sha256: digest(wasm) });
  assert.deepEqual(report.probe.input, { export: "invert", arguments: [true], result: false });
  assert.deepEqual(report.linearMemory, {
    declaredBytes: { initial: memory.initial_bytes, maximum: memory.max_bytes }, observedBytes: null,
  });
  assert.ok(report.compileMs >= 0);
  assert.ok(report.instantiateMs >= 0);
  const { warmupCalls, sampleCount, callsPerSample, batchMeanMicrosecondsPerCall } = report.calls;
  assert.deepEqual({ warmupCalls, sampleCount, callsPerSample }, { warmupCalls: 1024, sampleCount: 31, callsPerSample: 128 });
  const { samples, min, median, p95, max } = batchMeanMicrosecondsPerCall;
  assert.equal(samples.length, sampleCount);
  assert.ok(samples.every((value) => Number.isFinite(value) && value >= 0));
  const ranked = [...samples].sort((left, right) => left - right);
  assert.deepEqual([min, median, p95, max], [ranked[0], ranked[15], ranked[29], ranked[30]]);
});

test("fails before timing a mismatched runtime artifact", async (t) => {
  const { dir } = await setup(t, invert);
  await writeFile(join(dir, "abi.json"), "{}");
  const result = run(dir);
  assert.equal(result.status, 1);
  assert.equal(result.stdout, "");
  assert.match(result.stderr, /manifest\.json: SHA-256 mismatch for abi\.json/);
});

test("fails when the export returns the wrong probe value", async (t) => {
  const { dir } = await setup(t, identity);
  const result = run(dir);
  assert.equal(result.status, 1);
  assert.equal(result.stdout, "");
  assert.match(result.stderr, /probe result differs from the expected value/);
});

test("terminates the measurement when a call does not return by the deadline", async (t) => {
  const { dir } = await setup(t, loop);
  const result = run(dir);
  assert.equal(result.status, 1);
  assert.equal(result.stdout, "");
  assert.match(result.stderr, /measurement exceeded 3000 ms/);
});
