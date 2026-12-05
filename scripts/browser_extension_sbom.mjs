import { createHash } from "node:crypto";
import { lstat, opendir, realpath } from "node:fs/promises";
import { basename, dirname, join, resolve } from "node:path";

import {
  appIdentity, checkPath, portableAssetPath, readBoundedInput, regularDirectory, sameFile,
} from "./browser_extension_app.mjs";
import { parseProbeJson, probeFileLimits } from "../runtime/browser/webextension/probe.mjs";

const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");
const digestPattern = /^[0-9a-f]{64}$/;
const isDigest = (value) => typeof value === "string" && digestPattern.test(value);
const hashes = (content) => [{ alg: "SHA-256", content }];
const record = (value) => value && typeof value === "object" && !Array.isArray(value);
const artifacts = ["module.wasm", "abi.json", "abi.mjs"];
const requiredFiles = [
  ...artifacts, "build.json", "manifest.json", "background.mjs", "popup.html", "popup.mjs",
  "webextension/probe.mjs", "webextension/protocol.mjs",
];
const maxEntries = 4096;
const maxFiles = 48;
const maxPackageBytes = 8 * 1024 * 1024;
const maxReceiptBytes = probeFileLimits["manifest.json"];

function requireEvidence(valid, message) {
  if (!valid) throw new Error(message);
}

async function inventory(root) {
  const entries = new Map([["", await lstat(root, { bigint: true })]]);
  const seen = new Set();
  const pending = [""];
  let files = 0;
  while (pending.length) {
    const prefix = pending.pop();
    const dir = join(root, prefix);
    await checkPath(dir);
    requireEvidence(entries.get(prefix).isDirectory(), `${prefix || "."}: expected a regular directory`);
    let count = 0;
    for await (const child of await opendir(dir)) {
      const name = prefix ? `${prefix}/${child.name}` : child.name;
      portableAssetPath(name);
      const key = name.toLowerCase();
      requireEvidence(!seen.has(key), `conflicting packaged path: ${name}`);
      requireEvidence(entries.size < maxEntries, `packaged inventory exceeds ${maxEntries} entries`);
      seen.add(key);
      const info = await lstat(join(root, name), { bigint: true });
      requireEvidence(info.isDirectory() || (info.isFile() && info.nlink === 1n),
        `${name}: expected a regular file or directory without links`);
      entries.set(name, info);
      if (info.isDirectory()) pending.push(name);
      else requireEvidence(++files <= maxFiles, `package exceeds ${maxFiles} files`);
      count++;
    }
    requireEvidence(count, `${prefix || "."}: unexpected empty packaged directory`);
  }
  return entries;
}

async function readPackage(path) {
  const root = await regularDirectory(path);
  const before = await inventory(root);
  const files = new Map();
  let remaining = maxPackageBytes;
  for (const name of [...before.keys()].sort()) {
    if (!before.get(name).isFile()) continue;
    const limit = name === "build.json" ? maxReceiptBytes
      : Object.hasOwn(probeFileLimits, name) ? probeFileLimits[name] : 256 * 1024;
    const bytes = await readBoundedInput(join(root, name), name, Math.min(limit, remaining), true);
    files.set(name, { bytes, digest: sha256(bytes) });
    remaining -= bytes.length;
  }
  const after = await inventory(root);
  requireEvidence(before.size === after.size && [...before].every(([name, info]) =>
    after.has(name) && sameFile(info, after.get(name))), "packaged inventory changed during reading");
  for (const name of requiredFiles) requireEvidence(files.has(name), `missing packaged file: ${name}`);
  return files;
}

function verifiedReceipts(files, compilerBytes) {
  const build = parseProbeJson(files.get("build.json").bytes);
  requireEvidence(build?.kind === "ouro.browser-extension-app.v1" && record(build.sha256) &&
    (build.profile === "chrome" || build.profile === "firefox"), "expected an ordinary packaged app build receipt");
  requireEvidence(Object.keys(build.sha256).length === files.size - 1, "packaged file inventory differs from build.json");
  for (const [name, expected] of Object.entries(build.sha256)) {
    portableAssetPath(name);
    requireEvidence(name !== "build.json" && files.has(name), `unexpected build receipt path: ${name}`);
    requireEvidence(files.get(name).digest === expected, `${name}: hash differs from build.json`);
  }
  const compilerHash = sha256(compilerBytes);
  requireEvidence(build.compilerReceiptSha256 === compilerHash, "compiler receipt hash differs from build.json");
  const compiler = parseProbeJson(compilerBytes);
  requireEvidence(compiler?.kind === "ouro.browser-library.v1" && compiler.target?.abi_version === 1 &&
    typeof build.libraryProfile === "string" && compiler.target.profile === build.libraryProfile,
    "compiler receipt target differs from build.json");
  for (const name of artifacts) {
    requireEvidence(files.get(name).digest === compiler.artifacts?.[name]?.sha256,
      `${name}: hash differs from the compiler receipt`);
  }
  return { build, compiler, compilerHash };
}

function relativeLogicalPath(name) {
  return Buffer.byteLength(name) <= 512 && !/[\x00-\x1f\\:]/.test(name) &&
    name.split("/").every((part) => part && part !== "." && part !== "..");
}

function noticeProperty(prefix, name, digest) {
  requireEvidence(relativeLogicalPath(name) && isDigest(digest),
    `invalid recorded notice path or hash: ${JSON.stringify(name)}`);
  return { name: `${prefix}:${name}`, value: digest };
}

function libraries(lock) {
  if (lock === undefined) return [];
  requireEvidence(lock?.lockVersion === 2 && isDigest(lock.sha256) && record(lock.packages), "invalid package lock evidence");
  const names = Object.keys(lock.packages).sort();
  requireEvidence(new Set(names.map((name) => name.toLowerCase())).size === names.length, "duplicate locked package name");
  const components = lock.components;
  requireEvidence(components === undefined ||
    (record(components) && Object.keys(components).sort().every((name, index) => name === names[index]) &&
      Object.keys(components).length === names.length), "package components differ from verified lock packages");
  return names.map((name) => {
    const treeDigest = lock.packages[name];
    requireEvidence(/^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?$/.test(name) &&
      typeof treeDigest === "string" && /^sha256:[0-9a-f]{64}$/.test(treeDigest), "invalid locked package evidence");
    const component = { type: "library", "bom-ref": `library:${name}`, name };
    const properties = [{ name: "ouro:package:treeDigest", value: treeDigest }];
    if (components !== undefined) {
      const detail = components[name];
      requireEvidence(record(detail) && typeof detail.version === "string" && detail.version.length &&
        record(detail.notices), `${name}: invalid package component evidence`);
      component.version = detail.version;
      for (const path of Object.keys(detail.notices).sort()) {
        properties.push(noticeProperty("ouro:package:noticeSha256", path, detail.notices[path]));
      }
    }
    return { ...component, properties };
  });
}

function buildMetadata({ build, compiler, compilerHash }) {
  const properties = [
    { name: "ouro:build:compilerReceiptSha256", value: compilerHash },
    { name: "ouro:build:extensionProfile", value: build.profile },
    { name: "ouro:build:libraryProfile", value: build.libraryProfile },
  ];
  if (compiler.packageLock) properties.push({ name: "ouro:build:packageLockSha256", value: compiler.packageLock.sha256 });
  const toolchain = compiler.toolchain ?? {};
  requireEvidence(record(toolchain), "invalid build toolchain evidence");
  const tools = [];
  for (const [name, versionField, hashField] of [
    ["Ouro compiler", null, "compilerSha256"], ["Clang", "llvmVersion", "clangSha256"],
    ["LLD", "llvmVersion", "lldSha256"], ["Emscripten SDK", "emscriptenVersion", null],
    ["Binaryen wasm-opt", "binaryenVersion", "binaryenSha256"], ["Node.js", "nodeVersion", "nodeSha256"],
  ]) {
    const version = versionField === null ? undefined : toolchain[versionField];
    const hash = hashField === null ? undefined : toolchain[hashField];
    if (version === undefined && hash === undefined) continue;
    requireEvidence(version === undefined || (typeof version === "string" && version.length), `${name}: invalid recorded version`);
    requireEvidence(hash === undefined || isDigest(hash), `${name}: invalid recorded hash`);
    tools.push({ type: "application", name, ...(version === undefined ? {} : { version }),
      ...(hash === undefined ? {} : { hashes: hashes(hash) }) });
  }
  for (const [field, value] of [["emscriptenRevision", toolchain.emscriptenRevision], ["packagerNode", build.node]]) {
    if (typeof value === "string" && value.length) properties.push({ name: `ouro:build:${field}`, value });
  }
  if (compiler.notices !== undefined) {
    requireEvidence(record(compiler.notices), "invalid build notice evidence");
    for (const path of Object.keys(compiler.notices).sort()) {
      const notice = compiler.notices[path];
      if (notice?.status === "missing" && notice.sha256 === undefined) continue;
      requireEvidence(notice?.status === "present", "invalid build notice evidence");
      properties.push(noticeProperty("ouro:build:noticeSha256", path, notice.sha256));
    }
  }
  return { properties, ...(tools.length ? { tools: { components: tools } } : {}) };
}

function cInputComponents({ cInputs, notices }) {
  if (cInputs === undefined) return [];
  requireEvidence(record(cInputs?.files) && record(cInputs?.translationUnits),
    "C input evidence requires both files and translationUnits");
  const { files, translationUnits } = cInputs;
  const names = Object.keys(files).sort();
  const used = new Set();
  for (const [unit, inputs] of Object.entries(translationUnits)) {
    requireEvidence(Array.isArray(inputs) && inputs.includes(unit) && new Set(inputs).size === inputs.length &&
      inputs.every((path) => typeof path === "string" && Object.hasOwn(files, path)),
      `incomplete C input evidence for translation unit: ${JSON.stringify(unit)}`);
    for (const path of inputs) used.add(path);
  }
  requireEvidence(names.length && names.length === used.size, "C input files differ from the translation unit closure");

  const groups = [
    ["runtime/", "ouro-runtime", "Ouro runtime", "library", ["ouro/LICENSE"]],
    ["emscripten/system/lib/libc/musl/", "musl", "musl", "library", ["emscripten/system/lib/libc/musl/COPYRIGHT"]],
    ["emscripten/", "emscripten", "Emscripten system C and headers", "library", ["emscripten/LICENSE", "emscripten/AUTHORS"]],
    ["generated/", "generated", "Generated C", "data", []],
    ["clang-resource/", "clang-resource", "Clang resource headers", "data", []],
  ];
  const grouped = new Map(groups.map(([, id]) => [id, []]));
  for (const name of names) {
    const group = groups.find(([prefix]) => name.startsWith(prefix));
    requireEvidence(group && relativeLogicalPath(name) && isDigest(files[name]),
      `invalid recorded C input: ${JSON.stringify(name)}`);
    grouped.get(group[1]).push({
      type: "file", "bom-ref": `build:c-input:${name}`, name, hashes: hashes(files[name]),
      ...(Object.hasOwn(translationUnits, name) ? { properties: [{ name: "ouro:build:cInputRole", value: "translation-unit" }] } : {}),
    });
  }
  return groups.filter(([, id]) => grouped.get(id).length).map(([, id, name, type, noticeNames]) => {
    const properties = noticeNames.filter((path) => notices?.[path]?.status === "present")
      .map((path) => noticeProperty("ouro:build:noticeSha256", path, notices[path].sha256));
    return { type, "bom-ref": `build:c-group:${id}`, name, components: grouped.get(id),
      ...(properties.length ? { properties } : {}) };
  });
}

function ouroSourceComponent({ sourceUnits, source }) {
  if (sourceUnits === undefined) return undefined;
  requireEvidence(record(sourceUnits) && Object.keys(sourceUnits).length, "invalid checked Ouro source units");
  if (source !== undefined) {
    requireEvidence(record(source) && typeof source.path === "string" && isDigest(source.sha256) &&
      Object.hasOwn(sourceUnits, source.path) && sourceUnits[source.path] === source.sha256,
      "Ouro entry source hash differs from sourceUnits");
  }
  const components = Object.keys(sourceUnits).sort().map((name) => {
    requireEvidence(relativeLogicalPath(name) && name.endsWith(".ouro") && isDigest(sourceUnits[name]),
      `invalid recorded Ouro source: ${JSON.stringify(name)}`);
    return {
      type: "file", "bom-ref": `build:ouro-source:${name}`, name, hashes: hashes(sourceUnits[name]),
      ...(name === source?.path ? { properties: [{ name: "ouro:build:sourceRole", value: "entry" }] } : {}),
    };
  });
  return { type: "data", "bom-ref": "build:ouro-sources", name: "Checked Ouro sources", components };
}

export async function extensionSbom(packagePath, compilerReceiptPath) {
  const files = await readPackage(packagePath);
  const receipt = resolve(compilerReceiptPath);
  const receiptParent = await realpath(dirname(receipt));
  const bytes = await readBoundedInput(join(receiptParent, basename(receipt)), "compiler receipt", maxReceiptBytes, true);
  const evidence = verifiedReceipts(files, bytes);
  const manifest = parseProbeJson(files.get("manifest.json").bytes);
  requireEvidence(manifest?.manifest_version === 3, "expected a version 3 extension manifest");
  const app = { type: "application", "bom-ref": "extension", ...appIdentity(manifest.name, manifest.version) };
  const shipped = [...files].map(([name, file]) => ({
    type: "file", "bom-ref": `file:${name}`, name, hashes: hashes(file.digest),
  }));
  const used = libraries(evidence.compiler.packageLock);
  const buildInputs = cInputComponents(evidence.compiler);
  const formulaRef = buildInputs.length ? "build:wasm-c-inputs" : "build:wasm-ouro-inputs";
  const ouroSources = ouroSourceComponent(evidence.compiler);
  if (ouroSources !== undefined) buildInputs.push(ouroSources);
  return {
    $schema: "http://cyclonedx.org/schema/bom-1.6.schema.json",
    bomFormat: "CycloneDX",
    specVersion: "1.6",
    version: 1,
    metadata: { component: app, ...buildMetadata(evidence) },
    components: [...shipped, ...used],
    dependencies: [
      { ref: app["bom-ref"], dependsOn: shipped.map((file) => file["bom-ref"]) },
      ...(used.length ? [{ ref: "file:module.wasm", dependsOn: used.map((library) => library["bom-ref"]) }] : []),
    ],
    formulation: buildInputs.length ? [{ "bom-ref": formulaRef, components: buildInputs }] : undefined,
  };
}
