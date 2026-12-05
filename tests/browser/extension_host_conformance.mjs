import { createBrowserStorage } from "../../runtime/browser/storage.mjs";
import { createTaskScheduler } from "../../runtime/browser/tasks.mjs";
import { checkDigestApplication } from "./checked_wasm_async_app.mjs";
import { equal, requireCondition } from "./wasm_conformance_assert.mjs";

const expectedDigest = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";
const recordKey = "public-digest";

async function run(scheduler, description, phase) {
  const task = scheduler.start(description);
  try {
    const result = await scheduler.join(task);
    requireCondition(result.state === "completed", `${phase}: ${result.code}`);
    return result.value;
  } finally {
    scheduler.closeTask(task);
  }
}

function hex(bytes) {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export async function checkPublicDigest(readBytes, scheduler, exchange) {
  const digest = await checkDigestApplication(readBytes, scheduler, scheduler.grant("Crypto"), exchange);
  equal(hex(digest), expectedDigest, "SHA-256 of abc");
  return digest;
}

export function deleteConformanceDatabase(name) {
  return new Promise((resolve, reject) => {
    const request = indexedDB.deleteDatabase(name);
    request.onsuccess = () => resolve();
    request.onerror = () => reject(new Error(`delete conformance database: ${request.error?.name}`));
    request.onblocked = () => reject(new Error("conformance database connection remained open"));
  });
}

export async function writePublicDigest(readBytes, scheduler, name, exchange) {
  const storage = createBrowserStorage({ authority: scheduler.grant("Storage"), name, maxValueBytes: 32 });
  const digest = await checkPublicDigest(readBytes, scheduler, exchange);
  const written = await run(scheduler, storage.compareAndSwap(recordKey, null, digest), "IndexedDB write");
  equal(written.kind, "written", "CAS outcome");
  equal(written.revision, 1, "committed revision");
}

export async function readPublicDigest(scheduler, name) {
  const storage = createBrowserStorage({ authority: scheduler.grant("Storage"), name, maxValueBytes: 32 });
  const record = await run(scheduler, storage.read(recordKey), "IndexedDB read");
  equal(record.kind, "record", "persisted record");
  equal(record.revision, 1, "persisted revision");
  equal(hex(record.bytes), expectedDigest, "persisted public digest");
}

export async function checkExtensionHost(readBytes) {
  requireCondition(location.protocol === "chrome-extension:" || location.protocol === "moz-extension:",
    "expected an installed extension origin");
  const name = `ouro-host-conformance-${crypto.randomUUID()}`;
  const writer = createTaskScheduler();
  const reader = createTaskScheduler();
  try {
    await writePublicDigest(readBytes, writer, name);
    writer.close();
    await readPublicDigest(reader, name);
  } finally {
    writer.close();
    reader.close();
    await deleteConformanceDatabase(name);
  }
}
