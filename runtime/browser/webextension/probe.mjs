import * as abiAdapter from "../abi.mjs";

export const probeFileLimits = Object.freeze({
  "module.wasm": abiAdapter.MAX_BROWSER_MODULE_BYTES,
  "abi.json": 64 * 1024,
  "manifest.json": 1024 * 1024,
  "probe.json": 8 * 1024,
});
export const maxByteProbeFileBytes = 256 * 1024;

const DECLARED_FIELDS = ["export", "arguments", "result"];
const EXPORT_NAME = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/;
const DECIMAL_INTEGER = /^(?:0|-?[1-9][0-9]{0,19})$/;
const MAX_U64_DECIMAL = "18446744073709551615";
const MIN_I64_MAGNITUDE = "9223372036854775808";
const maxWireArguments = 32;
const maxWireOctets = 16 * 1024;

class ProbeError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

export function dataField(record, field) {
  const descriptor = Object.getOwnPropertyDescriptor(record, field);
  return descriptor?.enumerable && Object.hasOwn(descriptor, "value") ? descriptor.value : undefined;
}

export function isWireExportName(value) {
  return typeof value === "string" && EXPORT_NAME.test(value);
}

function boundedListLength(value, limit) {
  if (!Array.isArray(value)) return undefined;
  const length = Object.getOwnPropertyDescriptor(value, "length").value;
  return length <= limit && Reflect.ownKeys(value).length === length + 1 ? length : undefined;
}

function isOctet(value, canonical) {
  return Number.isInteger(value) && value >= 0 && value <= 255 && (!canonical || !Object.is(value, -0));
}

function copyOctets(value, label, maxBytes, canonical, Output = Uint8Array) {
  if (!Number.isSafeInteger(maxBytes) || maxBytes < 0) {
    throw new ProbeError("probe", "the byte probe requires a bounded ABI byte limit");
  }
  const length = boundedListLength(value, maxBytes);
  if (length === undefined) {
    throw new ProbeError("probe", `${label} must be an array of at most ${maxBytes} octets`);
  }
  const octets = new Output(length);
  for (let index = 0; index < length; index += 1) {
    const octet = dataField(value, index);
    if (!isOctet(octet, canonical)) {
      throw new ProbeError("probe", `${label} contains an invalid octet at index ${index}`);
    }
    octets[index] = octet;
  }
  return octets;
}

function isWireDecimal(value) {
  if (typeof value !== "string" || !DECIMAL_INTEGER.test(value)) return false;
  const negative = value.startsWith("-");
  const magnitude = negative ? value.slice(1) : value;
  const limit = negative ? MIN_I64_MAGNITUDE : MAX_U64_DECIMAL;
  return magnitude.length < limit.length || (magnitude.length === limit.length && magnitude <= limit);
}

function isWireScalar(value) {
  return value === null || typeof value === "boolean" ||
    (Number.isInteger(value) && !Object.is(value, -0) && value >= -0x8000_0000 && value <= 0xffff_ffff) ||
    isWireDecimal(value);
}

export function copyWireValue(value, octetLimit = maxWireOctets) {
  return isWireScalar(value) ? value : copyOctets(value, "wire value", octetLimit, true, Array);
}

export function copyWireArguments(value) {
  const length = boundedListLength(value, maxWireArguments);
  if (length === undefined) throw new ProbeError("probe", "expected a bounded list of wire arguments");
  const args = new Array(length);
  let remaining = maxWireOctets;
  for (let index = 0; index < length; index += 1) {
    const copy = copyWireValue(dataField(value, index), remaining);
    if (Array.isArray(copy)) remaining -= copy.length;
    args[index] = copy;
  }
  return args;
}

function decodeValue(type, wireValue, label, maxBytes, canonical) {
  if (type === "bytes") return copyOctets(wireValue, label, maxBytes, canonical);
  let value = wireValue;
  if (type === "u64" || type === "i64") {
    if (!isWireDecimal(value)) {
      throw new ProbeError("probe", `${label} must use a decimal string for ${type}`);
    }
    value = BigInt(value);
  }
  if ((type === null ? value !== null : !abiAdapter.isBrowserScalar(type, value)) ||
      (canonical && Object.is(value, -0))) {
    throw new ProbeError("probe", `${label} is outside the ${type ?? "null"} value range`);
  }
  return type === null ? undefined : value;
}

function decodeArguments(entry, values, maxBytes, canonical = false) {
  const length = entry.parameters.length;
  if (boundedListLength(values, length) !== length) {
    throw new ProbeError("probe", "probe must supply a dense list of declared arguments");
  }
  return entry.parameters.map((type, index) =>
    decodeValue(type, dataField(values, index), `argument ${index}`, maxBytes, canonical));
}

export function decodeProbe(schema, value) {
  if (value === null || typeof value !== "object" || Reflect.ownKeys(value).length !== DECLARED_FIELDS.length ||
      !DECLARED_FIELDS.every((field) => dataField(value, field) !== undefined)) {
    throw new ProbeError("probe", "probe must contain export, arguments and result");
  }
  const entry = schema.exports.find(({ name }) => name === dataField(value, "export"));
  if (!entry) throw new ProbeError("probe", "probe must name a declared export");
  const args = decodeArguments(entry, dataField(value, "arguments"), schema.maxBytes);
  const expected = decodeValue(entry.result, dataField(value, "result"), "result", schema.maxBytes);
  return { name: entry.name, args, expected };
}

async function loadAsset(runtime, name, maxBytes = probeFileLimits[name]) {
  try {
    const response = await fetch(runtime.getURL(name), {
      redirect: "error",
      signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) throw new Error("asset response");
    if (!response.body) return new Uint8Array();
    const reader = response.body.getReader();
    const bytes = new Uint8Array(maxBytes);
    let length = 0;
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) return bytes.subarray(0, length);
        if (value.byteLength > maxBytes - length) throw new Error("asset size");
        bytes.set(value, length);
        length += value.byteLength;
      }
    } catch (error) {
      void reader.cancel().catch(() => {});
      throw error;
    } finally {
      reader.releaseLock();
    }
  } catch {
    throw new ProbeError("asset", `${name} could not be loaded`);
  }
}

export function parseProbeJson(bytes) {
  return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
}

export function probeResultMatches(actual, expected) {
  if (!(expected instanceof Uint8Array)) return actual === expected;
  return actual instanceof Uint8Array && actual.length === expected.length &&
    actual.every((octet, index) => octet === expected[index]);
}

function ownedSnapshot(actual, expected, input) {
  return probeResultMatches(actual, expected) && actual.buffer instanceof ArrayBuffer &&
    actual.byteOffset === 0 && actual.byteLength === actual.buffer.byteLength &&
    actual.buffer !== input.buffer;
}

function runOwnedBytesProbe(call, input, expected) {
  const original = input.slice();
  const first = call(input);
  if (!ownedSnapshot(first, expected, input) || !probeResultMatches(input, original)) return false;
  const second = call(input);
  return ownedSnapshot(second, expected, input) && first.buffer !== second.buffer &&
    probeResultMatches(first, expected) && probeResultMatches(input, original);
}

async function loadPackagedAbi(runtime) {
  const abi = await loadAsset(runtime, "abi.json");
  try {
    return abiAdapter.validateBrowserAbiSchema(parseProbeJson(abi));
  } catch {
    throw new ProbeError("probe", "invalid packaged ABI");
  }
}

async function loadPackagedSpec(runtime) {
  const schema = await loadPackagedAbi(runtime);
  const maxProbeBytes = Object.hasOwn(schema, "maxBytes") ? maxByteProbeFileBytes : probeFileLimits["probe.json"];
  const probe = await loadAsset(runtime, "probe.json", maxProbeBytes);
  try {
    return { schema, spec: decodeProbe(schema, parseProbeJson(probe)) };
  } catch {
    throw new ProbeError("probe", "invalid packaged probe");
  }
}

async function loadPackagedModule(runtime) {
  const wasm = await loadAsset(runtime, "module.wasm");
  return abiAdapter.compileBrowserModule(wasm);
}

function withPackagedLibrary(schema, module, run) {
  const instance = abiAdapter.instantiateBrowserExports(schema, module);
  try {
    return run(instance.exports);
  } finally {
    instance.close();
  }
}

function encodeWireValue(value) {
  if (value instanceof Uint8Array) return Array.from(value);
  if (typeof value === "bigint") return value.toString();
  if (Object.is(value, -0)) return 0;
  return value ?? null;
}

export async function loadPackagedCall(runtime) {
  const { spec } = await loadPackagedSpec(runtime);
  return { name: spec.name, arguments: spec.args.map(encodeWireValue), expected: encodeWireValue(spec.expected) };
}

function decodeExportArguments(schema, name, wireArgs) {
  const entry = schema.exports.find((candidate) => candidate.name === name);
  if (!entry) throw new ProbeError("argument", "export is not declared by the packaged ABI");
  try {
    return decodeArguments(entry, wireArgs, schema.maxBytes, true);
  } catch {
    throw new ProbeError("argument", "arguments do not match the packaged ABI");
  }
}

export function bindPackagedExport(runtime, exportName) {
  if (!isWireExportName(exportName)) throw new ProbeError("argument", "expected one packaged export name");
  let prepared;
  return async (name, wireArgs) => {
    if (name !== exportName) throw new ProbeError("argument", "export is not authorized");
    const cached = prepared;
    const schema = cached?.schema ?? await loadPackagedAbi(runtime);
    const args = decodeExportArguments(schema, name, wireArgs);
    const module = cached?.module ?? await loadPackagedModule(runtime);
    return withPackagedLibrary(schema, module, (exports) => {
      // Instance validation approves the pair before application code runs.
      prepared ??= { schema, module };
      return encodeWireValue(exports[name](...args));
    });
  };
}

export async function invokePackagedExport(runtime, name, wireArgs) {
  const { schema, spec } = await loadPackagedSpec(runtime);
  if (name !== spec.name) throw new ProbeError("argument", "export is not authorized by the packaged probe");
  const args = decodeExportArguments(schema, name, wireArgs);
  const module = await loadPackagedModule(runtime);
  return withPackagedLibrary(schema, module, (exports) => encodeWireValue(exports[name](...args)));
}

export function matchPackagedResult(expected, actual) {
  try {
    if (!Array.isArray(expected)) return Object.is(expected, actual) && isWireScalar(expected);
    const length = boundedListLength(expected, maxWireOctets);
    if (length === undefined || boundedListLength(actual, length) !== length) return false;
    for (let index = 0; index < length; index += 1) {
      const octet = dataField(expected, index);
      if (!isOctet(octet, true) || !Object.is(octet, dataField(actual, index))) return false;
    }
    return true;
  } catch {
    return false;
  }
}

export async function runPackagedProbe(runtime) {
  let packaged;
  try {
    packaged = await loadPackagedSpec(runtime);
  } catch (failure) {
    if (probeErrorCode(failure) === "probe") return "probe";
    throw failure;
  }
  const { schema, spec } = packaged;
  const module = await loadPackagedModule(runtime);
  return withPackagedLibrary(schema, module, (exports) => {
    const call = exports[spec.name];
    const passed = spec.expected instanceof Uint8Array
      ? runOwnedBytesProbe(call, spec.args[0], spec.expected)
      : probeResultMatches(call(...spec.args), spec.expected);
    return passed ? null : "assertion";
  });
}

const ABI_ERRORS = new Set([
  "module", "imports", "exports", "signature", "startup", "execution", "trap", "argument", "result", "closed", "memory",
  "input-limit", "invalid-output", "output-limit",
]);

export function probeErrorCode(error) {
  if (error instanceof ProbeError) return error.code;
  if (error instanceof abiAdapter.BrowserAbiError && ABI_ERRORS.has(error.code)) return error.code;
  return "internal";
}
