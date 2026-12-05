const capabilityNames = new Set([
  "Network", "Storage", "Crypto", "Clock", "ExtensionMessaging", "UI",
]);
const authorities = new WeakMap();
const descriptions = new WeakMap();
const cancellationTokens = new WeakMap();
const schedulerCodes = new Set([
  "cancelled", "completion-queue-full", "context-closed", "host-exception",
  "invalid-completion", "task-closed", "timeout",
]);

export class TaskError extends Error {
  constructor(code) {
    super(code);
    this.name = "TaskError";
    this.code = code;
  }
}

export function defineAsync(authority, operation, requiredCapability) {
  const grant = authorities.get(authority);
  if (!grant || (requiredCapability !== undefined && grant.name !== requiredCapability)) {
    throw new TaskError("invalid-capability");
  }
  if (typeof operation !== "function") throw new TaskError("invalid-operation");
  const description = Object.freeze({});
  descriptions.set(description, { grant, operation });
  return description;
}

export function createCancelToken() {
  const token = Object.freeze({});
  const state = { cancelled: false, listeners: new Set() };
  cancellationTokens.set(token, state);
  return Object.freeze({
    token,
    cancel() {
      if (state.cancelled) return false;
      state.cancelled = true;
      const aborts = [];
      // Settle all tasks before abort listeners can reenter a scheduler.
      for (const listener of state.listeners) listener(aborts);
      for (const abort of aborts) abort();
      return true;
    },
  });
}

function createCompletionGate() {
  // A stale callback keeps this gate, but finish detaches the task and scheduler.
  const gate = { deliver: null };
  return {
    gate,
    complete(value, byteLength = 0) {
      return gate.deliver?.(true, value, byteLength) ?? false;
    },
    fail(code) {
      return gate.deliver?.(false, code, 0) ?? false;
    },
  };
}

function outcome(state, code) {
  return Object.freeze({ state, code });
}

function observeOperation(returned, fail) {
  if (returned !== undefined) Promise.resolve(returned).catch(() => fail("host-exception"));
}

export function createTaskScheduler({
  maxTasks = 64,
  maxQueueEntries = 32,
  maxQueueBytes = 1024 * 1024,
  maxTraceEntries = 0,
} = {}) {
  if (!Number.isSafeInteger(maxTasks) || maxTasks < 1
      || !Number.isSafeInteger(maxQueueEntries) || maxQueueEntries < 1
      || !Number.isSafeInteger(maxQueueBytes) || maxQueueBytes < 0
      || !Number.isInteger(maxTraceEntries) || maxTraceEntries < 0 || maxTraceEntries > 1024) {
    throw new TaskError("invalid-task-limits");
  }

  const owner = Symbol();
  const handles = new WeakSet();
  const tasks = new Map();
  const events = new Map();
  let queuedEntries = 0;
  let queuedBytes = 0;
  let scheduled = null;
  let insideOperation = false;
  let closed = false;
  let trace = [];
  let dropped = 0;
  let nextTaskId = 1;

  function record(task, event, code) {
    if (!maxTraceEntries) return;
    if (trace.length >= maxTraceEntries) {
      dropped += 1;
      return;
    }
    trace.push(Object.freeze({
      taskId: task.traceId, event, timeMs: performance.now(), queuedEntries, queuedBytes,
      ...(code === undefined ? {} : { code: schedulerCodes.has(code) ? code : "provider-failure" }),
    }));
  }

  function checkReentry() {
    if (insideOperation) throw new TaskError("task-reentry");
  }

  function ownedTask(handle) {
    checkReentry();
    if (!handles.has(handle)) throw new TaskError("invalid-task");
    return tasks.get(handle);
  }

  function dropEvent(task) {
    const event = events.get(task);
    events.delete(task);
    if (event) {
      queuedEntries -= 1;
      queuedBytes -= event.bytes;
    }
  }

  function abortOperation(controller) {
    if (insideOperation) queueMicrotask(() => controller.abort());
    else controller.abort();
  }

  function finish(task, result, aborts) {
    if (!task.resolve) return false;
    dropEvent(task);
    if (task.timeout !== null) clearTimeout(task.timeout);
    if (task.unsubscribe) task.unsubscribe();
    if (task.gate) task.gate.deliver = null;

    const { controller, resolve } = task;
    task.state = result.state;
    record(task, result.state, result.state === "completed" ? undefined : result.code);
    task.resolve = null;
    task.operation = null;
    task.controller = null;
    task.unsubscribe = null;
    task.gate = null;
    task.timeout = null;
    resolve(result);
    if (controller && result.state !== "completed") {
      if (aborts) aborts.push(() => abortOperation(controller));
      else abortOperation(controller);
    }
    return true;
  }

  function scheduleTurn() {
    // Give the host an event-loop turn between operations and completions.
    if (scheduled === null && events.size > 0) scheduled = setTimeout(runTurn, 0);
  }

  function enqueueCompletion(task, success, value, bytes) {
    if ((task.state !== "running" && task.state !== "suspended") || events.has(task)) return false;

    let result;
    if (success && Number.isSafeInteger(bytes) && bytes >= 0) {
      result = Object.freeze({ state: "completed", value });
    } else {
      const code = !success && typeof value === "string" && value.length > 0 && value.length <= 64
        ? value : "invalid-completion";
      result = outcome("failed", code);
      bytes = 0;
    }
    if (queuedEntries >= maxQueueEntries || bytes > maxQueueBytes - queuedBytes) {
      return finish(task, outcome("failed", "completion-queue-full"));
    }
    events.set(task, { result, bytes });
    queuedEntries += 1;
    queuedBytes += bytes;
    record(task, "completion-queued");
    scheduleTurn();
    return true;
  }

  function runOperation(task) {
    const { gate, complete, fail } = createCompletionGate();
    const operation = task.operation;
    task.operation = null;
    task.controller = new AbortController();
    task.gate = gate;
    task.state = "running";
    record(task, task.state);
    gate.deliver = (success, value, bytes) => enqueueCompletion(task, success, value, bytes);

    insideOperation = true;
    try {
      const returned = operation(Object.freeze({ signal: task.controller.signal, complete, fail }));
      observeOperation(returned, fail);
    } catch {
      fail("host-exception");
    } finally {
      insideOperation = false;
    }
    if (task.state === "running") {
      task.state = "suspended";
      record(task, task.state);
    }
  }

  function runTurn() {
    scheduled = null;
    const next = events.entries().next();
    if (next.done) return;
    const [task, completion] = next.value;
    dropEvent(task);
    if (completion) finish(task, completion.result);
    else runOperation(task);
    scheduleTurn();
  }

  return Object.freeze({
    grant(name) {
      checkReentry();
      if (closed) throw new TaskError("context-closed");
      if (!capabilityNames.has(name)) throw new TaskError("invalid-capability");
      const authority = Object.freeze({});
      authorities.set(authority, Object.freeze({ owner, name }));
      return authority;
    },

    start(description, options = {}) {
      checkReentry();
      if (closed) throw new TaskError("context-closed");
      const action = descriptions.get(description);
      if (!action || action.grant.owner !== owner) throw new TaskError("invalid-description");
      if (options === null || typeof options !== "object") throw new TaskError("invalid-task-options");
      const { cancelToken, timeoutMs, clock } = options;
      if (closed) throw new TaskError("context-closed");
      const tokenState = cancellationTokens.get(cancelToken);
      if (cancelToken !== undefined && !tokenState) throw new TaskError("invalid-cancel-token");
      if (timeoutMs !== undefined) {
        const grant = authorities.get(clock);
        if (!grant || grant.owner !== owner || grant.name !== "Clock") {
          throw new TaskError("invalid-capability");
        }
        if (!Number.isInteger(timeoutMs) || timeoutMs < 0 || timeoutMs > 0x7fffffff) {
          throw new TaskError("invalid-timeout");
        }
      }
      if (tasks.size >= maxTasks) throw new TaskError("task-limit");

      const handle = Object.freeze({});
      const task = {
        state: "created", operation: action.operation, resolve: null,
        gate: null, controller: null, timeout: null, unsubscribe: null,
      };
      task.future = new Promise((resolve) => { task.resolve = resolve; });
      handles.add(handle);
      tasks.set(handle, task);
      if (maxTraceEntries) {
        task.traceId = nextTaskId++;
        record(task, task.state);
      }

      if (tokenState?.cancelled) {
        finish(task, outcome("cancelled", "cancelled"));
      } else if (timeoutMs === 0) {
        finish(task, outcome("cancelled", "timeout"));
      } else {
        if (tokenState) {
          const onCancel = (aborts) => finish(task, outcome("cancelled", "cancelled"), aborts);
          tokenState.listeners.add(onCancel);
          task.unsubscribe = () => tokenState.listeners.delete(onCancel);
        }
        if (timeoutMs !== undefined) {
          task.timeout = setTimeout(() => finish(task, outcome("cancelled", "timeout")), timeoutMs);
        }
        events.set(task, null);
        scheduleTurn();
      }
      return handle;
    },

    join(handle) {
      const task = ownedTask(handle);
      return task?.future ?? Promise.resolve(outcome("lost", closed ? "context-closed" : "task-closed"));
    },

    cancel(handle) {
      const task = ownedTask(handle);
      return task ? finish(task, outcome("cancelled", "cancelled")) : false;
    },

    traceId(handle) {
      return ownedTask(handle)?.traceId ?? null;
    },

    drainTrace() {
      checkReentry();
      const snapshot = Object.freeze({ events: Object.freeze(trace), dropped });
      trace = [];
      dropped = 0;
      return snapshot;
    },

    closeTask(handle) {
      const task = ownedTask(handle);
      if (!task) return false;
      tasks.delete(handle);
      finish(task, outcome("lost", "task-closed"));
      return true;
    },

    close() {
      checkReentry();
      if (closed) return false;
      closed = true;
      const aborts = [];
      for (const task of tasks.values()) finish(task, outcome("lost", "context-closed"), aborts);
      tasks.clear();
      if (scheduled !== null) clearTimeout(scheduled);
      scheduled = null;
      for (const abort of aborts) abort();
      return true;
    },
  });
}
