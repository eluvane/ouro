import { createTaskScheduler, defineAsync } from "../tasks.mjs";
import { runPackagedProbe } from "./probe.mjs";
import { installProbeListener } from "./protocol.mjs";

const scheduler = createTaskScheduler({ maxTasks: 1, maxTraceEntries: 16 });
const clock = scheduler.grant("Clock");
const contextId = crypto.randomUUID();
let blocked = false;
let requests = 0;
let completed = 0;

globalThis.ouroPendingRestart = Object.freeze({
  suspend() { blocked = true; },
  snapshot() { return { contextId, requests, completed, trace: scheduler.drainTrace() }; },
});

const runtime = chrome.runtime;
installProbeListener(runtime, async () => {
  requests += 1;
  const description = defineAsync(clock, ({ complete }) => {
    if (!blocked) complete(undefined);
  });
  const task = scheduler.start(description, { timeoutMs: 20000, clock });
  try {
    const result = await scheduler.join(task);
    if (result.state !== "completed") return "internal";
    const checked = await runPackagedProbe(runtime);
    if (checked === null) completed += 1;
    return checked;
  } finally {
    scheduler.closeTask(task);
  }
});
