import { createPublicCryptoProvider } from "../../runtime/browser/crypto-provider.mjs";
import { equal, equalSequence, requireCondition } from "./wasm_conformance_assert.mjs";

const rejected = [0];
const ready = [0, 0];
const sample = new TextEncoder().encode("abc");

function holdDigest(authority) {
  let entered;
  let release;
  let finish;
  const started = new Promise((resolve) => { entered = resolve; });
  const released = new Promise((resolve) => { release = resolve; });
  const finished = new Promise((resolve) => { finish = resolve; });
  const provider = createPublicCryptoProvider({
    authority,
    crypto: {
      subtle: {
        async digest(algorithm, input) {
          const result = globalThis.crypto.subtle.digest(algorithm, input);
          entered();
          try {
            const [digest, failed] = await Promise.all([result, released]);
            if (failed) throw new Error("controlled digest failure");
            return digest;
          } finally {
            finish();
          }
        },
      },
    },
  });
  return { provider, started, release, finished };
}

function checkApplicationPolicy(step) {
  const pending = [1, 11];
  const digest = new Uint8Array(32).fill(7);
  const submit = (visibility, body, context = 11) => step(Uint8Array.of(...ready, 0, context, visibility, ...body));
  const event = (tag, context, body = []) => step(Uint8Array.of(...pending, tag, context, ...body));
  equalSequence(submit(0, sample), rejected, "nonpublic request");
  equalSequence(submit(2, sample), rejected, "unknown visibility");
  equalSequence(submit(1, []), rejected, "empty request");
  for (let context = 0; context <= 255; context += 1) {
    const allowed = context >= 1 && context <= 16;
    equalSequence(submit(1, sample, context), allowed ? [1, context, ...sample] : rejected,
      `submit with context ${context}`);
    const cancel = step(Uint8Array.of(1, context, 2, context));
    equalSequence(cancel, allowed ? [3] : rejected, `restore and cancel context ${context}`);
  }
  equalSequence(submit(1, new Uint8Array(65)), rejected, "oversize request");
  equalSequence(submit(1, new Uint8Array(16 * 1024 - 5)), rejected, "maximum ABI input");
  equalSequence(submit(1, new Uint8Array(64)), [1, 11, ...new Uint8Array(64)], "maximum request");
  equalSequence(event(0, 12, [1, ...sample]), rejected, "second request while pending");
  equalSequence(event(1, 10, digest), rejected, "stale completion");
  equalSequence(event(1, 11, digest.subarray(1)), rejected, "short digest");
  equalSequence(event(1, 11, [...digest, 0]), rejected, "oversize digest");
  equalSequence(event(1, 11, digest), [2, ...digest], "valid digest event");
  equalSequence(event(2, 10), rejected, "stale cancel");
  equalSequence(event(3, 11, [0]), rejected, "malformed failure event");
  equalSequence(step(Uint8Array.of(...ready, 1, 11, ...digest)), rejected, "completion without pending request");
}

export async function checkDigestApplication(readBytes, scheduler, authority, exchange) {
  const { compileBrowserModule, instantiateBrowserExports } = await import("../../async-app/abi.mjs");
  const schema = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(await readBytes("async-app/abi.json")));
  const module = await compileBrowserModule(await readBytes("async-app/module.wasm"));
  equal(WebAssembly.Module.imports(module).length, 0, "digest application imports");
  const library = instantiateBrowserExports(schema, module);
  const step = library.exports.step_digest;
  const tasks = new Set();
  let closed = false;
  let events = 0;

  function prepareCommand(context, message) {
    const request = Uint8Array.of(...ready, 0, context, 1, ...message);
    const command = step(request);
    equalSequence(command, [1, context, ...message], "checked digest command");
    return command;
  }

  function start(provider, context, message) {
    const command = prepareCommand(context, message);
    const pending = Uint8Array.of(1, command[1]);
    const task = scheduler.start(provider.digestPublic("SHA-256", command.subarray(2)));
    tasks.add(task);
    command.fill(0);
    const deliver = async () => {
      try {
        const result = await scheduler.join(task);
        if (closed) return { state: "lost" };
        events += 1;
        if (result.state === "completed") {
          return { state: result.state, bytes: step(Uint8Array.of(...pending, 1, context, ...result.value)) };
        }
        requireCondition(result.state === "cancelled" || result.state === "failed", "unexpected digest task state");
        const tag = result.state === "cancelled" ? 2 : 3;
        return { state: result.state, bytes: step(Uint8Array.of(...pending, tag, context)) };
      } finally {
        tasks.delete(task);
        scheduler.closeTask(task);
      }
    };
    return { task, result: deliver() };
  }

  function close() {
    closed = true;
    for (const task of tasks) scheduler.closeTask(task);
    library.close();
  }

  try {
    checkApplicationPolicy(step);
    const provider = createPublicCryptoProvider({ authority });
    const input = exchange === undefined ? sample : await exchange(prepareCommand(11, sample).subarray(2));
    const digest = await start(provider, 11, input).result;
    equal(digest.state, "completed", "digest task outcome");
    equal(digest.bytes[0], 2, "digest application reply");
    equal(digest.bytes.length, 33, "digest application reply size");

    const delayed = holdDigest(authority);
    const cancelled = start(delayed.provider, 12, sample);
    await delayed.started;
    equal(scheduler.cancel(cancelled.task), true, "digest cancellation");
    equalSequence((await cancelled.result).bytes, [3], "cancelled application reply");
    delayed.release();
    await delayed.finished;

    const failing = holdDigest(authority);
    const failed = start(failing.provider, 13, sample);
    await failing.started;
    failing.release(true);
    equalSequence((await failed.result).bytes, [4], "failed application reply");
    equal(events, 3, "event deliveries before close");

    const held = holdDigest(authority);
    const interrupted = start(held.provider, 14, sample);
    await held.started;
    close();
    equal((await interrupted.result).state, "lost", "closed application task");
    held.release();
    await held.finished;
    await new Promise((resolve) => setTimeout(resolve, 0));
    equal(events, 3, "event deliveries after close");
    return digest.bytes.slice(1);
  } finally {
    close();
  }
}
