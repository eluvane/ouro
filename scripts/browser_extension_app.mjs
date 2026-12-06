import { constants } from "node:fs";
import { lstat, open, realpath } from "node:fs/promises";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";

const entryNames = ["popup.html", "popup.mjs", "background.mjs"];
const adapterNames = ["tasks", "crypto-provider", "storage", "dom"];
const reservedNames = new Set([
  ...entryNames, "app.json", "abi.json", "abi.mjs", "build.json", "manifest.json", "module.wasm", "probe.json", "webextension",
]);
const maxConfigBytes = 16 * 1024;
const maxAssets = 32;
const maxAssetBytes = 256 * 1024;
const maxAppBytes = 2 * 1024 * 1024;
const portableComponent = /^[A-Za-z0-9_-][A-Za-z0-9_.-]*$/;
const deviceName = /^(?:aux|con|nul|prn|com[0-9]|lpt[0-9])(?:\.|$)/i;
const versionSyntax = /^(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){0,3}$/;

function checkFile(info, path, name, maxBytes) {
  if (!info.isFile() || info.size > maxBytes) {
    throw new Error(`${path}: ${name} must be a regular file of at most ${maxBytes} bytes`);
  }
}

export function sameFile(before, after) {
  return before.dev === after.dev && before.ino === after.ino && before.mode === after.mode &&
    before.size === after.size && before.nlink === after.nlink &&
    before.mtimeNs === after.mtimeNs && before.ctimeNs === after.ctimeNs;
}

export async function checkPath(path) {
  if (relative(path, await realpath(path)) !== "") {
    throw new Error(`${path}: symbolic links and redirected paths are unsupported`);
  }
}

export async function readBoundedInput(path, name, maxBytes, confined = false) {
  const before = confined ? await lstat(path, { bigint: true }) : undefined;
  if (before) {
    if (before.isSymbolicLink() || before.nlink > 1n) throw new Error(`${path}: links are unsupported`);
    checkFile(before, path, name, maxBytes);
    await checkPath(path);
  }
  const flags = constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0);
  const file = await open(path, confined ? flags : "r");
  try {
    const info = await file.stat({ bigint: confined });
    checkFile(info, path, name, maxBytes);
    if (before && !sameFile(before, info)) throw new Error(`${path}: file changed before reading`);
    const buffer = Buffer.alloc(Number(info.size) + 1);
    let offset = 0;
    while (offset < buffer.length) {
      const { bytesRead } = await file.read(buffer, offset, buffer.length - offset);
      if (bytesRead === 0) break;
      offset += bytesRead;
    }
    if (offset !== Number(info.size)) throw new Error(`${path}: ${name} size changed during the read`);
    if (before) {
      if (!sameFile(info, await file.stat({ bigint: true })) ||
          !sameFile(before, await lstat(path, { bigint: true }))) {
        throw new Error(`${path}: file changed during reading`);
      }
      await checkPath(path);
    }
    return buffer.subarray(0, offset);
  } finally {
    await file.close();
  }
}

export async function regularDirectory(path) {
  const absolute = resolve(path);
  const before = await lstat(absolute, { bigint: true });
  if (!before.isDirectory()) throw new Error(`${absolute}: expected a regular directory`);
  const canonical = await realpath(absolute);
  const after = await lstat(canonical, { bigint: true });
  if (!after.isDirectory() || before.dev !== after.dev || before.ino !== after.ino) {
    throw new Error(`${absolute}: directory changed during resolution`);
  }
  return canonical;
}

function contains(root, path) {
  const remainder = relative(root, path);
  return !isAbsolute(remainder) && remainder !== ".." && !remainder.startsWith(`..${sep}`);
}

export async function appPackagePaths(library, app, output) {
  const absolute = resolve(output);
  const [libraryRoot, appRoot, parent] = await Promise.all([
    regularDirectory(library), regularDirectory(app), realpath(dirname(absolute)).then(regularDirectory),
  ]);
  const destination = join(parent, basename(absolute));
  if (contains(libraryRoot, destination) || contains(appRoot, destination)) {
    throw new Error(`${output}: output must be outside the app and library directories`);
  }
  return { libraryRoot, appRoot, destination };
}

export function portableAssetPath(path) {
  if (typeof path !== "string" || path.length > 240) throw new Error("expected a portable asset path");
  const parts = path.split("/");
  if (parts.some((part) => !portableComponent.test(part) || part.endsWith(".") || deviceName.test(part))) {
    throw new Error(`expected a portable asset path: ${JSON.stringify(path)}`);
  }
  return parts;
}

function assetPaths(list) {
  if (list === undefined) return [];
  if (!Array.isArray(list) || list.length > maxAssets) {
    throw new Error(`assets must be a list of at most ${maxAssets} relative paths`);
  }
  const seen = new Map();
  for (const path of list) {
    const parts = portableAssetPath(path);
    if (reservedNames.has(parts[0].toLowerCase())) throw new Error(`reserved asset path: ${path}`);
    let prefix = "";
    for (const [index, part] of parts.entries()) {
      prefix = prefix ? `${prefix}/${part}` : part;
      const key = prefix.toLowerCase();
      const isDirectory = index < parts.length - 1;
      if (seen.has(key) && (!isDirectory || seen.get(key) !== prefix)) {
        throw new Error(`conflicting asset path: ${path}`);
      }
      seen.set(key, isDirectory ? prefix : null);
    }
  }
  return list;
}

function appAdapters(list) {
  if (list === undefined) return [];
  if (!Array.isArray(list) || list.some((name) => !adapterNames.includes(name))) {
    throw new Error("adapters must be a list of tasks, crypto-provider, storage, or dom");
  }
  const selected = new Set(list);
  if (selected.size !== list.length) throw new Error("duplicate app adapter");
  if (selected.has("crypto-provider") || selected.has("storage")) selected.add("tasks");
  return adapterNames.filter((name) => selected.has(name));
}

export function appIdentity(name, version) {
  if (typeof name !== "string" || !name.length || name.length > 64 || name !== name.trim() ||
      /[\x00-\x1f\x7f]/.test(name)) {
    throw new Error("expected a trimmed name of 1 to 64 characters without controls");
  }
  if (typeof version !== "string" || !versionSyntax.test(version) ||
      version.split(".").some((part) => Number(part) > 65535) || !/[1-9]/.test(version)) {
    throw new Error("expected one to four version components from 0 to 65535, with a nonzero component");
  }
  return { name, version };
}

function appConfig(bytes) {
  const json = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  const value = JSON.parse(json);
  if (!value || typeof value !== "object" || Array.isArray(value) ||
      Object.keys(value).some((key) => !["name", "version", "assets", "adapters"].includes(key))) {
    throw new Error("expected app metadata with name, version and optional assets and adapters");
  }
  const fields = new Set();
  for (const [, token, colon] of json.matchAll(/("(?:[^"\\]|\\.)*")(\s*:)?/g)) {
    if (!colon) continue;
    const field = JSON.parse(token);
    if (fields.has(field)) throw new Error(`duplicate app metadata field ${JSON.stringify(field)}`);
    fields.add(field);
  }
  const { name, version, assets, adapters } = value;
  return { ...appIdentity(name, version), assets: assetPaths(assets), adapters: appAdapters(adapters) };
}

export async function readAppFiles(root) {
  const configPath = join(root, "app.json");
  const configBytes = await readBoundedInput(configPath, "app.json", maxConfigBytes, true);
  let config;
  try {
    config = appConfig(configBytes);
  } catch (error) {
    throw new Error(`${configPath}: ${error.message}`, { cause: error });
  }
  let remainingBytes = maxAppBytes;
  const files = [];
  for (const name of [...entryNames, ...config.assets]) {
    const bytes = await readBoundedInput(join(root, name), name, Math.min(maxAssetBytes, remainingBytes), true);
    remainingBytes -= bytes.length;
    files.push([name, bytes]);
  }
  return { name: config.name, version: config.version, adapters: config.adapters, files };
}
