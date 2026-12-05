import { createBrowserTransport } from "../../runtime/browser/network.mjs";
import { createTaskScheduler } from "../../runtime/browser/tasks.mjs";
import { checked, concurrent, port } from "./extension_loopback_port.mjs";
import { equal, requireCondition } from "./wasm_conformance_assert.mjs";

const status = document.getElementById("status");
const scheduler = createTaskScheduler({ maxTraceEntries: checked ? 64 : 0 });
const origin = `http://127.0.0.1:${port}`;
const batch = Array.from({ length: 8 }, (_, index) => `batch-${index}`);
const endpoints = checked ? ["echo", "mismatch"] : concurrent ? [...batch, "release"]
  : ["utf8", "http-error", "redirect", "oversize", "malformed-utf8", "truncated", "timeout"];
const transport = createBrowserTransport({
  scheduler,
  authority: scheduler.grant("Network"),
  clock: scheduler.grant("Clock"),
  endpoints: Object.fromEntries(endpoints.map((id) => [id, `${origin}/${id}`])),
  allowLoopback: true,
  maxRequestBytes: 3,
  maxResponseBytes: 3,
});

async function request(id, { timeoutMs = 3000, method = "GET", body } = {}) {
  const task = transport.request(id, { method, body }, { timeoutMs });
  try {
    return await scheduler.join(task);
  } finally {
    scheduler.closeTask(task);
  }
}

function expectResponse(result, id, kind, code, text) {
  equal(result.state, "completed", `${id} task (${result.code ?? ""})`);
  equal(result.value.kind, kind, `${id} response kind`);
  equal(result.value.status, code, `${id} HTTP status`);
  equal(result.value.text, text, `${id} body`);
  equal(Object.fromEntries(result.value.headers)["content-type"], "text/plain; charset=utf-8", `${id} content type`);
}

async function expectFailure(id, code) {
  const result = await request(id);
  equal(result.state, "failed", `${id} task`);
  equal(result.code, code, `${id} code`);
}

async function checkConformance() {
  expectResponse(await request("utf8"), "utf8", "response", 200, "€");
  expectResponse(await request("http-error"), "http-error", "http-error", 503, "bad");
  await expectFailure("redirect", "redirect-denied");
  await expectFailure("oversize", "resource-limit");
  await expectFailure("malformed-utf8", "decode-failure");
  await expectFailure("truncated", "transport-error");
  const timeout = await request("timeout", { timeoutMs: 1500 });
  equal(timeout.state, "cancelled", "timeout task");
  equal(timeout.code, "timeout", "timeout code");
}

async function checkConcurrent() {
  const completed = [];
  await Promise.all(batch.map(async (id, index) => {
    const result = await request(id, { timeoutMs: 6000 });
    expectResponse(result, id, "response", 200, `v${index}`);
    completed.push(index);
    if (index === 1) {
      // The release follows task completion, independent of socket scheduling.
      const release = await request("release", { method: "POST" });
      equal(release.state, "completed", "release task");
      equal(release.value.status, 204, "release response");
    }
  }));
  requireCondition(completed.indexOf(1) < completed.indexOf(0), "batch-1 must complete before batch-0");
}

async function readBytes(name) {
  const response = await fetch(new URL(`../../${name}`, import.meta.url), { redirect: "error" });
  requireCondition(response.ok, `${name}: HTTP status ${response.status}`);
  return new Uint8Array(await response.arrayBuffer());
}

function checkedEcho(id) {
  return async (body) => {
    const sent = new TextDecoder("utf-8", { fatal: true }).decode(body);
    const result = await request(id, { method: "POST", body });
    expectResponse(result, id, "response", 200, sent);
    return new TextEncoder().encode(result.value.text);
  };
}

async function checkWorkflow() {
  const { deleteConformanceDatabase, readPublicDigest, writePublicDigest } =
    await import("./extension_host_conformance.mjs");
  const url = new URL(location.href);
  const pending = url.searchParams.get("read");
  if (pending !== null) {
    requireCondition(/^ouro-loopback-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(pending),
      "invalid loopback fixture database name");
    try {
      await readPublicDigest(scheduler, pending);
      status.dataset.phase = "read";
    } finally {
      await deleteConformanceDatabase(pending);
    }
    return;
  }

  const name = `ouro-loopback-${crypto.randomUUID()}`;
  try {
    let rejection;
    try {
      await writePublicDigest(readBytes, scheduler, name, checkedEcho("mismatch"));
    } catch (error) {
      rejection = error.message;
    }
    equal(rejection, "mismatch body: expected abc, got abd", "mismatched echo rejection");
    await writePublicDigest(readBytes, scheduler, name, checkedEcho("echo"));
    url.searchParams.set("read", name);
    history.replaceState(null, "", url);
    const reload = document.getElementById("reload");
    reload.addEventListener("click", () => location.reload(), { once: true });
    reload.hidden = false;
    status.dataset.phase = "written";
  } catch (error) {
    await deleteConformanceDatabase(name);
    throw error;
  }
}

function checkWorkflowTrace() {
  const { events, dropped } = scheduler.drainTrace();
  equal(dropped, 0, "workflow trace dropped entries");
  const expected = status.dataset.phase === "written" ? 4 : 1;
  equal(events.filter(({ event }) => event === "completed").length, expected, "workflow completed tasks");
  const fields = new Set(["taskId", "event", "timeMs", "queuedEntries", "queuedBytes", "code"]);
  requireCondition(events.every((entry) => Object.keys(entry).every((key) => fields.has(key))),
    "workflow trace must contain metadata only");
}

try {
  equal(["chrome-extension:", "moz-extension:"].includes(location.protocol), true, "extension origin");
  if (checked) {
    await checkWorkflow();
    checkWorkflowTrace();
  } else if (concurrent) await checkConcurrent();
  else await checkConformance();
  status.textContent = "PASS";
} catch (error) {
  status.textContent = `FAIL ${error.message}`;
} finally {
  scheduler.close();
}
