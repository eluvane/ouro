import { createHash } from "node:crypto";
import { open } from "node:fs/promises";
import { cpus, release } from "node:os";
import { join } from "node:path";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";
import { isMainThread, parentPort, Worker, workerData } from "node:worker_threads";

import {
  decodeProbe, maxByteProbeFileBytes, parseProbeJson, probeFileLimits, probeResultMatches,
} from "../runtime/browser/webextension/probe.mjs";
import { measurementCallsPerSample, measurementSampleCount, summarizeSamples } from "./browser_wasm_samples.mjs";

const defaultProbe = fileURLToPath(new URL("../tests/browser/checked_wasm_bool_probe.json", import.meta.url));
const deadlineMs = 3000;
const maxWarmupCalls = 1024;

async function readInput(path, maxBytes) {
  const file = await open(path, "r");
  try {
    const stat = await file.stat();
    if (!stat.isFile() || stat.size > maxBytes) {
      throw new Error(`${path}: expected a regular file of at most ${maxBytes} bytes`);
    }
    const buffer = Buffer.alloc(stat.size + 1);
    let offset = 0;
    while (offset < buffer.length) {
      const { bytesRead } = await file.read(buffer, offset, buffer.length - offset);
      if (bytesRead === 0) break;
      offset += bytesRead;
    }
    if (offset !== stat.size) throw new Error(`${path}: file size changed during the read`);
    return buffer.subarray(0, offset);
  } finally {
    await file.close();
  }
}

function artifactInfo(bytes) {
  return { bytes: bytes.length, sha256: createHash("sha256").update(bytes).digest("hex") };
}

function parseInput(bytes, name) {
  try {
    return parseProbeJson(bytes);
  } catch (error) {
    throw new Error(`${name}: ${error.message}`, { cause: error });
  }
}

function checkReceipt(receipt, measured) {
  if (receipt?.kind !== "ouro.browser-library.v1" || typeof receipt.target?.profile !== "string") {
    throw new Error("manifest.json: expected a checked Ouro browser library receipt");
  }
  for (const [file, { sha256 }] of Object.entries(measured)) {
    if (receipt.artifacts?.[file]?.sha256 !== sha256) {
      throw new Error(`manifest.json: SHA-256 mismatch for ${file}`);
    }
  }
  const { initial_bytes: initial, max_bytes: maximum } = receipt.target.memory ?? {};
  if (!Number.isSafeInteger(initial) || !Number.isSafeInteger(maximum) || initial < 0 || maximum < initial) {
    throw new Error("manifest.json: invalid linear memory limits");
  }
  return { initial, maximum };
}

function repeatCall(run, { args, expected }, count) {
  for (let call = 0; call < count; call += 1) {
    if (!probeResultMatches(run(...args), expected)) throw new Error("probe result differs from the expected value");
  }
}

async function measure(artifactDir, probePath) {
  const [wasm, abi, manifest] = await Promise.all([
    readInput(join(artifactDir, "module.wasm"), probeFileLimits["module.wasm"]),
    readInput(join(artifactDir, "abi.json"), probeFileLimits["abi.json"]),
    readInput(join(artifactDir, "manifest.json"), probeFileLimits["manifest.json"]),
  ]);
  const artifacts = { "module.wasm": artifactInfo(wasm), "abi.json": artifactInfo(abi) };
  const receipt = parseInput(manifest, "manifest.json");
  const bytesProfile = receipt?.target?.profile === "wasm32-browser-bytes-v1";
  const probe = await readInput(probePath, bytesProfile ? maxByteProbeFileBytes : probeFileLimits["probe.json"]);
  const loaderURL = new URL(bytesProfile ? "../runtime/browser/bytes.mjs" : "../runtime/browser/abi.mjs", import.meta.url);
  if (bytesProfile || Object.hasOwn(receipt?.artifacts ?? {}, "abi.mjs")) {
    const loader = await readInput(loaderURL, 64 * 1024);
    artifacts["abi.mjs"] = artifactInfo(loader);
  }
  const declaredBytes = checkReceipt(receipt, artifacts);
  const adapter = await import(loaderURL.href);
  const schema = adapter.validateBrowserAbiSchema(parseInput(abi, "abi.json"));
  const wireProbe = parseInput(probe, probePath);
  const spec = decodeProbe(schema, wireProbe);
  const callsPerSample = measurementCallsPerSample(spec);
  const warmupCalls = Math.min(maxWarmupCalls, callsPerSample * 8);
  const compileStartMs = performance.now();
  const module = await adapter.compileBrowserModule(wasm);
  const compileMs = performance.now() - compileStartMs;
  const instantiateStartMs = performance.now();
  const instance = adapter.instantiateBrowserExports(schema, module);
  const instantiateMs = performance.now() - instantiateStartMs;
  const run = instance.exports[spec.name];
  const batchMeansUsPerCall = [];
  try {
    repeatCall(run, spec, warmupCalls);
    for (let sample = 0; sample < measurementSampleCount; sample += 1) {
      const sampleStartMs = performance.now();
      repeatCall(run, spec, callsPerSample);
      batchMeansUsPerCall.push((performance.now() - sampleStartMs) * 1000 / callsPerSample);
    }
  } finally {
    instance.close();
  }
  return {
    kind: "ouro.browser-wasm-measure.v1",
    host: {
      node: process.version,
      v8: process.versions.v8,
      platform: process.platform,
      release: release(),
      arch: process.arch,
      cpu: cpus()[0]?.model ?? null,
    },
    profile: receipt.target.profile,
    artifacts: { ...artifacts, "manifest.json": artifactInfo(manifest) },
    probe: { ...artifactInfo(probe), input: wireProbe },
    linearMemory: { declaredBytes, observedBytes: null },
    compileMs,
    instantiateMs,
    calls: {
      warmupCalls,
      sampleCount: measurementSampleCount,
      callsPerSample,
      batchMeanMicrosecondsPerCall: summarizeSamples(batchMeansUsPerCall),
    },
  };
}

async function runWorker(artifactDir, probePath) {
  // The deadline must still run while a synchronous Wasm call holds the worker.
  const worker = new Worker(new URL(import.meta.url), { workerData: { artifactDir, probePath } });
  let deadline;
  try {
    return await new Promise((resolve, reject) => {
      deadline = setTimeout(() => reject(new Error(`measurement exceeded ${deadlineMs} ms`)), deadlineMs);
      worker.once("message", resolve);
      worker.once("error", reject);
      worker.once("exit", (code) => reject(new Error(`measurement stopped with exit ${code}`)));
    });
  } finally {
    clearTimeout(deadline);
    await worker.terminate();
  }
}

async function main(args) {
  const [artifactDir, probePath = defaultProbe] = args;
  if (args.length < 1 || args.length > 2 || !artifactDir || !probePath) {
    throw new Error("usage: node scripts/browser_wasm_measure.mjs <artifact-dir> [probe.json]");
  }
  try {
    const report = await runWorker(artifactDir, probePath);
    process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
  } catch (error) {
    throw new Error(`${artifactDir}: ${error.message}`, { cause: error });
  }
}

if (isMainThread) {
  main(process.argv.slice(2)).catch((error) => {
    process.stderr.write(`browser wasm measure: ${error.message}\n`);
    process.exitCode = 1;
  });
} else {
  parentPort.postMessage(await measure(workerData.artifactDir, workerData.probePath));
}
