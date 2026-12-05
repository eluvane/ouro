import { compileBrowserModule, instantiateBrowserExports } from "../../runtime/browser/abi.mjs";
import { createTaskScheduler, defineAsync } from "../../runtime/browser/tasks.mjs";
import { equal, requireCondition } from "./wasm_conformance_assert.mjs";

const schema = {
  abiVersion: 1,
  imports: [],
  exports: [
    { name: "begin_choice", parameters: ["bool"], result: "u64" },
    { name: "complete_choice", parameters: ["u64", "bool"], result: "u8" },
    { name: "cancel_choice", parameters: ["u64"], result: "bool" },
    { name: "reuse_scopes", parameters: [], result: null },
    { name: "live_bytes", parameters: [], result: "u64" },
  ],
};

export async function checkRetainedClosure(bytes) {
  const module = await compileBrowserModule(bytes);
  equal(WebAssembly.Module.imports(module).length, 0, "closure imports");
  equal(WebAssembly.Module.exports(module).length, schema.exports.length, "closure exports");
  const library = instantiateBrowserExports(schema, module);
  const {
    begin_choice: begin,
    complete_choice: complete,
    cancel_choice: cancel,
    reuse_scopes: reuseScopes,
    live_bytes: liveBytes,
  } = library.exports;
  const scheduler = createTaskScheduler();
  const clock = scheduler.grant("Clock");

  try {
    reuseScopes();
    const baseline = liveBytes();
    let retainedBytes;
    let previousToken = 0n;

    for (let index = 0; index < 64; ++index) {
      const initial = index % 2 === 0;
      const eventValue = index < 32;
      const token = begin(initial);
      requireCondition(token > previousToken, "closure generation must advance");
      equal(begin(initial), 0n, "busy root slot");
      equal(complete(previousToken, eventValue), 0, "stale completion");
      equal(cancel(previousToken), false, "stale cancellation");
      retainedBytes ??= liveBytes() - baseline;
      requireCondition(retainedBytes > 0n, "closure must occupy live storage");
      equal(liveBytes(), baseline + retainedBytes, "retained root bytes");

      let deliver;
      const event = defineAsync(clock, async ({ complete: deliverEvent }) => {
        deliver = () => deliverEvent(eventValue);
        await new Promise((resolve) => setTimeout(resolve, 0));
        reuseScopes();
        equal(liveBytes(), baseline + retainedBytes, "root bytes after temporary allocations");
        equal(deliver(), true, "first timer completion");
      }, "Clock");

      const task = scheduler.start(event);
      const result = await scheduler.join(task);
      equal(result.state, "completed", "timer task state");
      equal(result.value, eventValue, "timer event value");
      const expected = initial !== result.value ? 2 : 1;
      equal(complete(token, result.value), expected, "retained closure result");
      equal(deliver(), false, "duplicate timer delivery");
      equal(complete(token, result.value), 0, "duplicate closure completion");
      equal(liveBytes(), baseline, "root release after success");
      equal(scheduler.closeTask(task), true, "completed task close");
      previousToken = token;
    }

    const token = begin(true);
    let deliver;
    let started;
    const entered = new Promise((resolve) => { started = resolve; });
    const event = defineAsync(clock, ({ complete: deliverEvent }) => {
      deliver = () => deliverEvent(true);
      started();
    }, "Clock");
    const task = scheduler.start(event);
    await entered;
    equal(liveBytes(), baseline + retainedBytes, "root bytes before cancellation");
    equal(scheduler.cancel(task), true, "scheduler cancellation");
    const result = await scheduler.join(task);
    equal(result.state, "cancelled", "cancelled task state");
    equal(result.code, "cancelled", "cancelled task code");
    equal(cancel(token), true, "closure cancellation");
    equal(deliver(), false, "late delivery after cancellation");
    equal(complete(token, true), 0, "completion after cancellation");
    equal(cancel(token), false, "duplicate closure cancellation");
    equal(liveBytes(), baseline, "root release after cancellation");
    equal(scheduler.closeTask(task), true, "cancelled task close");

    previousToken = token;
    for (let index = 0; index < 10_000; ++index) {
      const initial = index % 2 === 0;
      const eventValue = index % 4 < 2;
      const checkpoint = index === 0 || (index + 1) % 1000 === 0;
      const nextToken = begin(initial);
      requireCondition(nextToken > previousToken, "repeated closure generation");
      if (checkpoint) equal(liveBytes(), baseline + retainedBytes, "repeated closure retained bytes");
      equal(complete(nextToken, eventValue), initial !== eventValue ? 2 : 1, "repeated closure result");
      if (checkpoint) {
        equal(complete(nextToken, eventValue), 0, "repeated closure token released");
        equal(liveBytes(), baseline, "repeated closure root released");
      }
      previousToken = nextToken;
    }
  } finally {
    scheduler.close();
    library.close();
  }
}
