import assert from "node:assert/strict";
import test from "node:test";
import { createCancelToken, createTaskScheduler, defineAsync, TaskError } from "./tasks.mjs";

function deferredOperation(scheduler, options) {
  let accept;
  const started = new Promise((resolve) => { accept = resolve; });
  const description = defineAsync(scheduler.grant("Network"), (callbacks) => { accept(callbacks); });
  const task = scheduler.start(description, options);
  return { task, started, joined: scheduler.join(task) };
}

test("task diagnostics correlate states and report only scheduler metadata", async () => {
  const scheduler = createTaskScheduler({ maxTraceEntries: 32 });
  try {
    const first = deferredOperation(scheduler);
    const second = deferredOperation(scheduler);
    const firstId = scheduler.traceId(first.task);
    const secondId = scheduler.traceId(second.task);
    assert.notEqual(firstId, secondId);
    const payload = { body: "sample body", token: "sample token" };
    const hostCode = "sample private reason";
    (await first.started).complete(payload, 8);
    (await second.started).fail(hostCode);
    assert.equal((await first.joined).value, payload);
    assert.equal((await second.joined).code, hostCode);
    scheduler.close();
    const { events, dropped } = scheduler.drainTrace();
    assert.equal(dropped, 0);
    assert.equal(scheduler.traceId(first.task), null);
    const states = (id) => events.filter((event) => event.taskId === id).map((event) => event.event);
    assert.deepEqual(states(firstId), ["created", "running", "suspended", "completion-queued", "completed"]);
    assert.deepEqual(states(secondId), ["created", "running", "suspended", "completion-queued", "failed"]);
    assert.equal(events.find((entry) => entry.event === "failed").code, "provider-failure");
    const queued = events.find((entry) => entry.taskId === firstId && entry.event === "completion-queued");
    assert.equal(queued.queuedBytes, 8);
    assert.equal(queued.queuedEntries, 1);
    let previous = 0;
    for (const event of events) {
      const fields = ["event", "queuedBytes", "queuedEntries", "taskId", "timeMs"];
      if (event.event === "failed") fields.unshift("code");
      assert.deepEqual(Object.keys(event).sort(), fields);
      assert.ok(Number.isFinite(event.timeMs) && event.timeMs >= previous);
      previous = event.timeMs;
    }
    assert.doesNotMatch(JSON.stringify(events), /sample body|sample token|sample private reason/);
    assert.deepEqual(scheduler.drainTrace(), { events: [], dropped: 0 });
  } finally {
    scheduler.close();
  }
});

test("trace capacity bounds retained events and draining restores capacity", async () => {
  for (const maxTraceEntries of [-1, 0.5, 1025]) {
    assert.throws(() => createTaskScheduler({ maxTraceEntries }), { code: "invalid-task-limits" });
  }
  for (const maxTraceEntries of [0, 1]) {
    const scheduler = createTaskScheduler({ maxTraceEntries });
    try {
      const action = defineAsync(scheduler.grant("Crypto"), () => {});
      const first = scheduler.start(action);
      assert.equal(scheduler.traceId(first), maxTraceEntries ? 1 : null);
      assert.equal(scheduler.cancel(first), true);
      const snapshot = scheduler.drainTrace();
      assert.equal(snapshot.events.length, maxTraceEntries);
      assert.equal(snapshot.dropped, maxTraceEntries);
      const second = scheduler.start(action);
      const refilled = scheduler.drainTrace().events;
      assert.equal(refilled.length, maxTraceEntries);
      if (maxTraceEntries) assert.notEqual(refilled[0].taskId, snapshot.events[0].taskId);
      scheduler.close();
      assert.equal((await scheduler.join(second)).state, "lost");
      const lost = scheduler.drainTrace().events;
      if (maxTraceEntries) assert.equal(lost[0].code, "context-closed");
    } finally {
      scheduler.close();
    }
  }
});

test("descriptions are cold and each start runs once on a later turn", async () => {
  const scheduler = createTaskScheduler({ maxTasks: 2 });
  let calls = 0;
  const description = defineAsync(scheduler.grant("Network"), ({ complete }) => {
    assert.equal(complete(++calls), true);
    assert.equal(complete(0), false);
  });
  const first = scheduler.start(description);
  const second = scheduler.start(description);
  assert.equal(calls, 0);
  const joined = scheduler.join(first);
  assert.equal(scheduler.join(first), joined);
  assert.deepEqual(await joined, { state: "completed", value: 1 });
  assert.deepEqual(await scheduler.join(second), { state: "completed", value: 2 });
  assert.equal(scheduler.cancel(first), false);
  assert.throws(() => scheduler.start(description), { code: "task-limit" });
  assert.equal(scheduler.closeTask(first), true);
  assert.equal(scheduler.closeTask(first), false);
  assert.deepEqual(await scheduler.join(first), { state: "lost", code: "task-closed" });
  const next = scheduler.start(description);
  assert.deepEqual(await scheduler.join(next), { state: "completed", value: 3 });
  scheduler.close();
});

test("capability, task and cancellation identities are checked", async () => {
  const scheduler = createTaskScheduler();
  const other = createTaskScheduler();
  const network = scheduler.grant("Network");
  const description = defineAsync(network, ({ complete }) => { complete(); }, "Network");
  assert.throws(() => scheduler.grant("unknown"), { code: "invalid-capability" });
  assert.throws(() => defineAsync({}, () => {}), { code: "invalid-capability" });
  assert.throws(() => defineAsync(network, () => {}, "Crypto"), { code: "invalid-capability" });
  assert.throws(() => other.start(description), { code: "invalid-description" });
  assert.throws(() => scheduler.start({}, {}), { code: "invalid-description" });
  assert.throws(() => scheduler.start(description, { cancelToken: {} }), { code: "invalid-cancel-token" });
  assert.throws(() => scheduler.start(description, { timeoutMs: 0, clock: other.grant("Clock") }),
    { code: "invalid-capability" });

  const handle = scheduler.start(description);
  assert.throws(() => other.join(handle), { code: "invalid-task" });
  assert.throws(() => scheduler.cancel({}), { code: "invalid-task" });
  assert.deepEqual(await scheduler.join(handle), { state: "completed", value: undefined });
  scheduler.close();
  other.close();
});

test("cancellation wins before operation start or completion delivery", async () => {
  const scheduler = createTaskScheduler();
  let calls = 0;
  const description = defineAsync(scheduler.grant("Network"), () => { calls += 1; });
  const beforeStart = scheduler.start(description);
  assert.equal(scheduler.cancel(beforeStart), true);
  assert.deepEqual(await scheduler.join(beforeStart), { state: "cancelled", code: "cancelled" });

  const pending = deferredOperation(scheduler);
  const { signal, complete, fail } = await pending.started;
  let aborted = 0;
  signal.addEventListener("abort", () => { aborted += 1; });
  assert.equal(calls, 0);
  assert.equal(complete(1), true);
  assert.equal(fail("duplicate"), false);
  assert.equal(scheduler.cancel(pending.task), true);
  assert.deepEqual(await pending.joined, { state: "cancelled", code: "cancelled" });
  assert.equal(signal.aborted, true);
  assert.equal(aborted, 1);
  assert.equal(complete(2), false);
  assert.equal(fail("late"), false);
  scheduler.close();
  assert.equal(aborted, 1);
});

test("token cancellation settles every subscribed task before notifying the host", async () => {
  const scheduler = createTaskScheduler({ maxQueueBytes: 0 });
  const source = createCancelToken();
  const options = { cancelToken: source.token };
  const first = deferredOperation(scheduler, options);
  const second = deferredOperation(scheduler, options);
  const firstHost = await first.started;
  const secondHost = await second.started;
  let reentrantCompletion;
  firstHost.signal.addEventListener("abort", () => { reentrantCompletion = secondHost.complete(1, 1); });

  assert.equal(source.cancel(), true);
  assert.equal(source.cancel(), false);
  assert.equal(reentrantCompletion, false);
  const cancelled = { state: "cancelled", code: "cancelled" };
  assert.deepEqual(await first.joined, cancelled);
  assert.deepEqual(await second.joined, cancelled);
  assert.equal(secondHost.signal.aborted, true);

  let calls = 0;
  const description = defineAsync(scheduler.grant("Network"), () => { calls += 1; });
  const third = scheduler.start(description, options);
  assert.deepEqual(await scheduler.join(third), cancelled);
  scheduler.close();
  assert.equal(calls, 0);
});

test("cancelling during host entry drops the result and defers abort listeners", async () => {
  const scheduler = createTaskScheduler();
  const source = createCancelToken();
  const observed = [];
  let task;
  let abortResult;
  const description = defineAsync(scheduler.grant("Network"), ({ signal, complete }) => {
    signal.addEventListener("abort", () => {
      observed.push("abort");
      abortResult = scheduler.join(task);
    });
    source.cancel();
    observed.push(complete("late"));
  });
  task = scheduler.start(description, { cancelToken: source.token });
  const cancelled = { state: "cancelled", code: "cancelled" };
  assert.deepEqual(await scheduler.join(task), cancelled);
  await Promise.resolve();
  assert.deepEqual(observed, [false, "abort"]);
  assert.deepEqual(await abortResult, cancelled);
  scheduler.close();
});

test("timeouts need a Clock authority from the task scheduler", async () => {
  const scheduler = createTaskScheduler();
  const clock = scheduler.grant("Clock");
  let calls = 0;
  const description = defineAsync(scheduler.grant("Network"), () => { calls += 1; });
  assert.throws(() => scheduler.start(description, { timeoutMs: 0 }), { code: "invalid-capability" });
  assert.throws(() => scheduler.start(description, { timeoutMs: 0x80000000, clock }),
    { code: "invalid-timeout" });
  const immediate = scheduler.start(description, { timeoutMs: 0, clock });
  assert.deepEqual(await scheduler.join(immediate), { state: "cancelled", code: "timeout" });
  assert.equal(calls, 0);

  const waiting = scheduler.start(description, { timeoutMs: 5, clock });
  assert.deepEqual(await scheduler.join(waiting), { state: "cancelled", code: "timeout" });
  scheduler.close();
});

test("completion order, entry quota and byte quota are deterministic", async () => {
  const scheduler = createTaskScheduler({ maxQueueEntries: 2, maxQueueBytes: 5 });
  const records = Array.from({ length: 5 }, () => deferredOperation(scheduler));
  const [first, second, tooMany, tooLarge, replacement] = await Promise.all(records.map((record) => record.started));
  const order = [];
  records[0].joined.then(() => order.push("first"));
  records[1].joined.then(() => order.push("second"));
  assert.equal(second.complete("two", 3), true);
  assert.equal(tooLarge.complete("byte overflow", 3), true);
  assert.equal(first.complete("one", 2), true);
  assert.equal(tooMany.complete("entry overflow"), true);
  assert.equal(tooMany.signal.aborted, true);
  assert.equal(tooLarge.signal.aborted, true);
  const overflow = { state: "failed", code: "completion-queue-full" };
  assert.deepEqual(await records[2].joined, overflow);
  assert.deepEqual(await records[3].joined, overflow);
  assert.deepEqual(await records[0].joined, { state: "completed", value: "one" });
  assert.deepEqual(await records[1].joined, { state: "completed", value: "two" });
  assert.deepEqual(order, ["second", "first"]);
  assert.equal(replacement.complete("released", 5), true);
  assert.deepEqual(await records[4].joined, { state: "completed", value: "released" });
  scheduler.close();
});

test("discarded completion releases its entry and bytes immediately", async () => {
  const scheduler = createTaskScheduler({ maxQueueEntries: 1, maxQueueBytes: 5 });
  const first = deferredOperation(scheduler);
  const second = deferredOperation(scheduler);
  const [left, right] = await Promise.all([first.started, second.started]);
  assert.equal(left.complete("first", 5), true);
  assert.equal(scheduler.cancel(first.task), true);
  assert.equal(right.complete("second", 5), true);
  assert.deepEqual(await second.joined, { state: "completed", value: "second" });
  scheduler.close();
});

test("concurrent batches recover task slots and both completion quotas", async (t) => {
  const scheduler = createTaskScheduler({ maxTasks: 8, maxQueueEntries: 4, maxQueueBytes: 12 });
  t.after(() => scheduler.close());
  const cancelled = { state: "cancelled", code: "cancelled" };
  const closed = { state: "lost", code: "task-closed" };
  const overflow = { state: "failed", code: "completion-queue-full" };

  for (let batch = 0; batch < 8; ++batch) {
    const records = Array.from({ length: 8 }, () => deferredOperation(scheduler));
    assert.throws(() => deferredOperation(scheduler), { code: "task-limit" });
    const hosts = await Promise.all(records.map(({ started }) => started));
    const payloads = hosts.map((_, index) => Uint8Array.of(batch, index, batch ^ index));
    const deliver = (index) => hosts[index].complete(payloads[index], payloads[index].byteLength);
    const completed = (index) => ({ state: "completed", value: payloads[index] });

    for (const index of [0, 1, 2, 3]) assert.equal(deliver(index), true);
    assert.equal(hosts[4].complete(new Uint8Array(0), 0), true);
    assert.equal(scheduler.cancel(records[1].task), true);
    assert.equal(scheduler.closeTask(records[2].task), true);
    assert.equal(deliver(1), false);
    assert.equal(deliver(2), false);
    assert.equal(hosts[5].complete(new Uint8Array(7), 7), true);
    assert.equal(deliver(6), true);
    assert.equal(deliver(7), true);

    assert.deepEqual(await Promise.all(records.map(({ joined }) => joined)), [
      completed(0), cancelled, closed, completed(3), overflow, overflow, completed(6), completed(7),
    ]);
    assert.deepEqual(hosts.map(({ signal }) => signal.aborted),
      [false, true, true, false, true, true, false, false]);
    for (const [index, { task }] of records.entries()) {
      assert.equal(scheduler.closeTask(task), index !== 2);
      assert.deepEqual(await scheduler.join(task), closed);
    }
  }
});

test("host failure, rejected Promise and synchronous reentry settle once", async () => {
  const scheduler = createTaskScheduler();
  const grant = scheduler.grant("Crypto");
  let first;
  const reentrant = defineAsync(grant, ({ complete }) => {
    assert.throws(() => scheduler.join(first), { code: "task-reentry" });
    assert.throws(() => scheduler.start(reentrant), { code: "task-reentry" });
    complete("ok");
    return Promise.reject(new Error("late"));
  });
  first = scheduler.start(reentrant);
  const rejected = scheduler.start(defineAsync(grant, async () => { throw new Error("host"); }));
  const thrown = scheduler.start(defineAsync(grant, () => { throw new Error("host"); }));
  const reported = scheduler.start(defineAsync(grant, ({ fail }) => { fail("provider-error"); }));
  const malformed = scheduler.start(defineAsync(grant, ({ complete }) => { complete("data", -1); }));
  assert.deepEqual(await scheduler.join(first), { state: "completed", value: "ok" });
  assert.deepEqual(await scheduler.join(rejected), { state: "failed", code: "host-exception" });
  assert.deepEqual(await scheduler.join(thrown), { state: "failed", code: "host-exception" });
  assert.deepEqual(await scheduler.join(reported), { state: "failed", code: "provider-error" });
  assert.deepEqual(await scheduler.join(malformed), { state: "failed", code: "invalid-completion" });
  scheduler.close();
});

test("context close and task close discard pending work and invalidate callbacks", async () => {
  const scheduler = createTaskScheduler();
  const individual = deferredOperation(scheduler);
  const host = await individual.started;
  assert.equal(scheduler.closeTask(individual.task), true);
  assert.deepEqual(await individual.joined, { state: "lost", code: "task-closed" });
  assert.equal(host.signal.aborted, true);

  const first = deferredOperation(scheduler);
  const source = createCancelToken();
  const second = deferredOperation(scheduler, { cancelToken: source.token });
  const [left, right] = await Promise.all([first.started, second.started]);
  let reentrantCompletion;
  left.signal.addEventListener("abort", () => {
    source.cancel();
    reentrantCompletion = right.complete("stale");
  });
  let calls = 0;
  const description = defineAsync(scheduler.grant("Network"), () => { calls += 1; });
  const queued = scheduler.start(description);
  const queuedResult = scheduler.join(queued);
  assert.equal(left.complete("queued completion"), true);
  assert.equal(scheduler.close(), true);
  assert.equal(scheduler.close(), false);
  assert.equal(reentrantCompletion, false);
  assert.equal(host.complete("stale"), false);
  assert.equal(left.signal.aborted, true);
  assert.equal(right.signal.aborted, true);
  const lost = { state: "lost", code: "context-closed" };
  assert.deepEqual(await first.joined, lost);
  assert.deepEqual(await second.joined, lost);
  assert.deepEqual(await queuedResult, lost);
  assert.deepEqual(await scheduler.join(queued), lost);
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(calls, 0);
  assert.throws(() => scheduler.start(description), { name: "TaskError", code: "context-closed" });
  assert.throws(() => createTaskScheduler({ maxTasks: 0 }), TaskError);
});
