import { createHash } from "node:crypto";
import { mkdir, open, readFile, rmdir, unlink } from "node:fs/promises";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { appPackagePaths, readAppFiles, readBoundedInput } from "./browser_extension_app.mjs";
import { extensionSbom } from "./browser_extension_sbom.mjs";
import * as scalarAdapter from "../runtime/browser/abi.mjs";
import {
  decodeProbe,
  maxByteProbeFileBytes,
  parseProbeJson,
  probeFileLimits,
} from "../runtime/browser/webextension/probe.mjs";

const profiles = new Set(["chrome", "firefox"]);
const assetNames = [
  "abi.mjs",
  "webextension/background.mjs",
  "webextension/popup.mjs",
  "webextension/probe.html",
  "webextension/probe.mjs",
  "webextension/protocol.mjs",
];
const ownedBytesProfile = "wasm32-browser-bytes-v1";
const scalarProfiles = new Set(["wasm32-browser-bool-v1", "wasm32-browser-u64-v1", "wasm32-browser-scalar-v1"]);
const csp = "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; object-src 'none'";
const runtimeSource = new URL("../runtime/browser/", import.meta.url);
const maxRuntimeScriptBytes = 256 * 1024;

function readInput(path, name, maxBytes = probeFileLimits[name]) {
  return readBoundedInput(path, name, maxBytes);
}

function validateInput(path, check) {
  try {
    return check();
  } catch (error) {
    throw new Error(`${path}: ${error.message}`, { cause: error });
  }
}

function json(value) {
  return `${JSON.stringify(value, null, 2)}\n`;
}

function sha256(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

function verifyCompilerReceipt(path, bytes, wasm, abi, loader, maxBufferBytes, { forApp = false } = {}) {
  const ownedBytes = maxBufferBytes !== undefined;
  return validateInput(path, () => {
    const receipt = parseProbeJson(bytes);
    if (receipt?.kind !== "ouro.browser-library.v1") {
      throw new Error("expected an ouro.browser-library.v1 receipt");
    }
    const profile = receipt.target?.profile;
    if (ownedBytes && (profile !== ownedBytesProfile || receipt.target.abi_version !== 1)) {
      throw new Error(`expected the ${ownedBytesProfile} compiler receipt with ABI version 1`);
    }
    if (ownedBytes && receipt.target.max_buffer_bytes !== maxBufferBytes) {
      throw new Error("owned-bytes limit differs from the compiler receipt");
    }
    if (!ownedBytes && profile === ownedBytesProfile) {
      throw new Error("the owned-bytes compiler receipt requires an owned-bytes ABI");
    }
    if (forApp && !ownedBytes && (!scalarProfiles.has(profile) || receipt.target?.abi_version !== 1)) {
      throw new Error("expected a scalar browser compiler receipt with ABI version 1");
    }
    const artifacts = [["module.wasm", wasm], ["abi.json", abi]];
    if (forApp || ownedBytes || Object.hasOwn(receipt.artifacts ?? {}, "abi.mjs")) artifacts.push(["abi.mjs", loader]);
    for (const [file, artifactBytes] of artifacts) {
      if (receipt.artifacts?.[file]?.sha256 !== sha256(artifactBytes)) {
        throw new Error(`${file} hash differs from the compiler receipt`);
      }
    }
    return { sha256: sha256(bytes), profile };
  });
}

async function publish(output, entries) {
  const files = [];
  const directories = new Set();
  await mkdir(output);
  try {
    for (const [name, bytes] of entries) {
      let parent = output;
      for (const part of name.split("/").slice(0, -1)) {
        parent = join(parent, part);
        if (!directories.has(parent)) {
          await mkdir(parent);
          directories.add(parent);
        }
      }
      const path = join(output, name);
      const file = await open(path, "wx");
      files.push(path);
      try {
        await file.writeFile(bytes);
      } finally {
        await file.close();
      }
    }
  } catch (error) {
    try {
      for (const path of files) await unlink(path);
      for (const path of [...directories].reverse()) await rmdir(path);
      await rmdir(output);
    } catch (cleanup) {
      throw new Error(`${error.message}. Output cleanup failed: ${cleanup.message}`, { cause: error });
    }
    throw error;
  }
}

async function validateLibrary(wasmPath, abiPath, wasm, declared, adapter) {
  const module = await adapter.compileBrowserModule(wasm).catch((error) => {
    throw new Error(`${wasmPath}: ${error.message}`, { cause: error });
  });
  return validateInput(`${wasmPath} + ${abiPath}`, () => adapter.validateBrowserModuleSurface(declared, module));
}

function makeManifest(profile, name, version, background, popup, policy = csp) {
  return {
    manifest_version: 3,
    name,
    version,
    background: profile === "chrome" ? { service_worker: background, type: "module" }
      : { scripts: [background], type: "module" },
    action: { default_popup: popup },
    content_security_policy: { extension_pages: policy },
  };
}

async function publishExtension(output, manifest, payload, evidence) {
  const manifestJson = json(manifest);
  const receipt = {
    ...evidence,
    sha256: Object.fromEntries([...payload, ["manifest.json", manifestJson]].map(
      ([name, bytes]) => [name, sha256(bytes)],
    )),
  };
  await publish(output, [...payload, ["build.json", json(receipt)], ["manifest.json", manifestJson]]);
}

async function packageProbe(args) {
  const [profile, wasmPath, abiPath, probePath, output, receiptFlag, receiptPath] = args;
  const hasReceipt = args.length === 7 && receiptFlag === "--compiler-receipt";
  if ((args.length !== 5 && !hasReceipt) || !profiles.has(profile)) {
    throw new Error(
      "usage: node scripts/browser_extension.mjs <chrome|firefox> <module.wasm> <abi.json> <probe.json> <new-output-dir> [--compiler-receipt <manifest.json>]",
    );
  }
  const [wasm, abi] = await Promise.all([
    readInput(wasmPath, "module.wasm"),
    readInput(abiPath, "abi.json"),
  ]);
  const declared = validateInput(abiPath, () => parseProbeJson(abi));
  const ownedBytes = Object.hasOwn(declared ?? {}, "maxBytes");
  if (ownedBytes && !hasReceipt) {
    throw new Error(`${abiPath}: the owned-bytes profile requires --compiler-receipt`);
  }
  const adapter = ownedBytes ? await import("../runtime/browser/bytes.mjs") : scalarAdapter;
  const sourceProbe = await readInput(probePath, "probe.json", ownedBytes ? maxByteProbeFileBytes : undefined);
  const schema = await validateLibrary(wasmPath, abiPath, wasm, declared, adapter);
  validateInput(probePath, () => decodeProbe(schema, parseProbeJson(sourceProbe)));
  const assets = new Map(await Promise.all(assetNames.map(async (name) => {
    const file = ownedBytes && name === "abi.mjs" ? "bytes.mjs" : name;
    return [name, await readFile(new URL(file, runtimeSource))];
  })));
  const receipt = hasReceipt ? verifyCompilerReceipt(receiptPath,
    await readInput(receiptPath, "compiler receipt", probeFileLimits["manifest.json"]),
    wasm, abi, assets.get("abi.mjs"), schema.maxBytes) : undefined;
  const manifest = makeManifest(profile, "Ouro browser probe", "0.1.0", "webextension/background.mjs",
    "webextension/probe.html");
  const payload = [
    ...assets,
    ["module.wasm", wasm],
    ["abi.json", abi],
    ["probe.json", sourceProbe],
  ];
  await publishExtension(output, manifest, payload, {
    profile,
    libraryProfile: ownedBytes ? ownedBytesProfile : undefined,
    node: process.version,
    compilerReceiptSha256: receipt?.sha256,
  });
  process.stdout.write(`PACKAGED ${profile} ${output}\n`);
}

async function packageApp(args) {
  const [profile, library, app, output] = args;
  if (args.length !== 4 || !profiles.has(profile)) {
    throw new Error(
      "usage: node scripts/browser_extension.mjs app <chrome|firefox> <compiled-library-dir> <app-dir> <new-output-dir>",
    );
  }
  const { libraryRoot, appRoot, destination } = await appPackagePaths(library, app, output);
  const wasmPath = join(libraryRoot, "module.wasm");
  const abiPath = join(libraryRoot, "abi.json");
  const receiptPath = join(libraryRoot, "manifest.json");
  const [wasm, abi, loader, receiptBytes] = await Promise.all([
    readBoundedInput(wasmPath, "module.wasm", probeFileLimits["module.wasm"], true),
    readBoundedInput(abiPath, "abi.json", probeFileLimits["abi.json"], true),
    readBoundedInput(join(libraryRoot, "abi.mjs"), "abi.mjs", maxRuntimeScriptBytes, true),
    readBoundedInput(receiptPath, "compiler receipt", probeFileLimits["manifest.json"], true),
  ]);
  const declared = validateInput(abiPath, () => parseProbeJson(abi));
  const ownedBytes = Object.hasOwn(declared ?? {}, "maxBytes");
  const adapter = ownedBytes ? await import("../runtime/browser/bytes.mjs") : scalarAdapter;
  const schema = await validateLibrary(wasmPath, abiPath, wasm, declared, adapter);
  const receipt = verifyCompilerReceipt(receiptPath, receiptBytes, wasm, abi, loader, schema.maxBytes, { forApp: true });
  const runtimeFile = (name) => readBoundedInput(fileURLToPath(new URL(name, runtimeSource)),
    name, maxRuntimeScriptBytes, true);
  const expectedLoader = await runtimeFile(ownedBytes ? "bytes.mjs" : "abi.mjs");
  if (!loader.equals(expectedLoader)) {
    throw new Error(`${join(libraryRoot, "abi.mjs")}: loader differs from the selected Ouro adapter`);
  }
  const { name, version, adapters, files } = await readAppFiles(appRoot);
  const runtime = await Promise.all([
    ["webextension/protocol.mjs", "webextension/protocol.mjs"],
    ["webextension/probe.mjs", "webextension/probe.mjs"],
    ...adapters.map((adapter) => [`webextension/${adapter}.mjs`, `${adapter}.mjs`]),
  ].map(async ([destination, source]) => [destination, await runtimeFile(source)]));
  const manifest = makeManifest(profile, name, version, "background.mjs", "popup.html",
    `${csp}; style-src 'self'; img-src 'self'`);
  await publishExtension(destination, manifest, [
    ...files, ...runtime, ["module.wasm", wasm], ["abi.json", abi], ["abi.mjs", loader],
  ], {
    kind: "ouro.browser-extension-app.v1",
    profile,
    libraryProfile: receipt.profile,
    node: process.version,
    compilerReceiptSha256: receipt.sha256,
  });
  process.stdout.write(`PACKAGED APP ${profile} ${output}\n`);
}

async function main(args) {
  if (args[0] === "sbom") {
    if (args.length !== 3) {
      throw new Error("usage: node scripts/browser_extension.mjs sbom <packaged-app-dir> <compiler-receipt>");
    }
    process.stdout.write(json(await extensionSbom(args[1], args[2])));
    return;
  }
  return args[0] === "app" ? packageApp(args.slice(1)) : packageProbe(args);
}

main(process.argv.slice(2)).catch((error) => {
  process.stderr.write(`browser extension: ${error.message}\n`);
  process.exitCode = 1;
});
