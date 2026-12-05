import { compileBrowserModule, instantiateBrowserExports, validateBrowserAbiSchema } from "./abi.mjs";
import { measurementSampleCount, summarizeSamples } from "./browser_wasm_samples.mjs";
import {
  decodeProbe, maxByteProbeFileBytes, parseProbeJson, probeFileLimits, probeResultMatches,
} from "./webextension/probe.mjs";

const targetMs = 8;
const timeLimitMs = 64;
const maxCalls = 32 * 1024;
const maxBytesPerSample = 256 * 1024;

async function readAsset(name, maxBytes = probeFileLimits[name]) {
  try {
    const response = await fetch(new URL(name, import.meta.url), {
      redirect: "error",
      signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) throw new Error(`HTTP status ${response.status}`);
    const bytes = await response.arrayBuffer();
    if (bytes.byteLength > maxBytes) throw new Error(`expected at most ${maxBytes} bytes`);
    return bytes;
  } catch (error) {
    throw new Error(`${name}: ${error.message}`, { cause: error });
  }
}

async function assetInfo(input) {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", input));
  return { bytes: input.byteLength, sha256: Array.from(digest, (byte) => byte.toString(16).padStart(2, "0")).join("") };
}

function measureInstance(schema, module, { name, args, expected }, calls) {
  const bindStart = performance.now();
  const instance = instantiateBrowserExports(schema, module);
  const bindMs = performance.now() - bindStart;
  try {
    const run = instance.exports[name];
    const callStart = performance.now();
    for (let call = 0; call < calls; call += 1) {
      if (!probeResultMatches(run(...args), expected)) {
        throw new Error(`${name}: probe result differs from the expected value`);
      }
    }
    return { bindMs, checkedCallsMs: performance.now() - callStart };
  } finally {
    instance.close();
  }
}

function calibrate(schema, module, spec) {
  const bytesPerCall = spec.expected instanceof Uint8Array ? spec.args[0].byteLength + spec.expected.byteLength : 0;
  const byteLimitedCalls = bytesPerCall ? Math.floor(maxBytesPerSample / bytesPerCall) : maxCalls;
  const maxCallsPerSample = Math.min(maxCalls, byteLimitedCalls);
  if (maxCallsPerSample === 0) throw new Error(`${spec.name}: one call exceeds the calibration byte budget`);
  const start = performance.now();
  let callsPerSample = 1;
  let checkedCallBatchMs;
  let elapsedMs;
  let outcome;
  while (outcome === undefined) {
    checkedCallBatchMs = measureInstance(schema, module, spec, callsPerSample).checkedCallsMs;
    elapsedMs = performance.now() - start;
    if (checkedCallBatchMs >= targetMs) {
      outcome = "target-reached";
    } else if (callsPerSample === maxCallsPerSample) {
      outcome = byteLimitedCalls < maxCalls ? "byte-limit" : "call-limit";
    } else if (elapsedMs >= timeLimitMs) {
      outcome = "time-limit";
    } else {
      callsPerSample = Math.min(2 * callsPerSample, maxCallsPerSample);
    }
  }
  return {
    callsPerSample,
    calibration: { targetMs, timeLimitMs, maxCallsPerSample, maxBytesPerSample, elapsedMs, checkedCallBatchMs, outcome },
  };
}

async function measure() {
  const abi = await readAsset("abi.json");
  const schema = validateBrowserAbiSchema(parseProbeJson(abi));
  const probeLimit = Object.hasOwn(schema, "maxBytes") ? maxByteProbeFileBytes : probeFileLimits["probe.json"];
  const probe = await readAsset("probe.json", probeLimit);
  const spec = decodeProbe(schema, parseProbeJson(probe));

  const readStart = performance.now();
  const wasm = await readAsset("module.wasm");
  const readWasmMs = performance.now() - readStart;
  const compileStart = performance.now();
  const module = await compileBrowserModule(new Uint8Array(wasm));
  const compileMs = performance.now() - compileStart;
  const first = measureInstance(schema, module, spec, 1);

  const { callsPerSample, calibration } = calibrate(schema, module, spec);
  const bindSamples = [];
  const callSamples = [];
  for (let index = 0; index < measurementSampleCount; index += 1) {
    const { bindMs, checkedCallsMs } = measureInstance(schema, module, spec, callsPerSample);
    bindSamples.push(bindMs);
    callSamples.push(checkedCallsMs);
  }
  const [wasmInfo, abiInfo, probeInfo] = await Promise.all([assetInfo(wasm), assetInfo(abi), assetInfo(probe)]);
  return {
    kind: "ouro.browser-extension-wasm-measure.v1",
    host: { userAgent: navigator.userAgent },
    artifacts: { "module.wasm": wasmInfo, "abi.json": abiInfo, "probe.json": probeInfo },
    export: spec.name,
    first: { readWasmMs, compileMs, bindMs: first.bindMs, checkedCallMs: first.checkedCallsMs },
    repeated: {
      sampleCount: measurementSampleCount,
      callsPerSample,
      calibration,
      bindMs: summarizeSamples(bindSamples),
      checkedCallBatchMs: summarizeSamples(callSamples),
    },
  };
}

const status = document.getElementById("status");
try {
  const report = await measure();
  document.getElementById("report").textContent = JSON.stringify(report);
  status.textContent = "PASS";
} catch (error) {
  status.textContent = `FAIL ${error.message}`;
}
