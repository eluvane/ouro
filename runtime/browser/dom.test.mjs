import assert from "node:assert/strict";
import test from "node:test";
import { runInNewContext } from "node:vm";

import { bindTextForm } from "./dom.mjs";

const htmlNamespace = "http://www.w3.org/1999/xhtml";
const errorText = "Submission failed";

function fixture() {
  const ownerDocument = { nodeType: 9 };
  const element = (localName) => ({ nodeType: 1, localName, namespaceURI: htmlNamespace, ownerDocument });
  const form = Object.assign(new EventTarget(), element("form"));
  const output = { ...element("output"), form, textContent: "Ready",
    set innerHTML(_) { assert.fail("submission must render as text"); },
  };
  const button = { ...element("button"), form, type: "submit", disabled: false };
  const input = { ...element("input"), form, type: "text", name: "payload", value: "initial" };
  return { form, output, button, inputs: [input], errorText };
}

function submit(form) {
  const event = new Event("submit", { cancelable: true });
  form.dispatchEvent(event);
  return event.defaultPrevented;
}

function deferred() {
  let resolve;
  const promise = new Promise((finish) => { resolve = finish; });
  return { promise, resolve };
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

test("renders literal output and passes independent immutable string snapshots", () => {
  const controls = fixture();
  const marker = "<b>literal</b>";
  const input = controls.inputs[0];
  controls.inputs.push({ ...input, name: "__proto__", value: "own field" });
  const captured = [];
  const dispose = bindTextForm({
    ...controls,
    onSubmit(values) {
      assert.equal(controls.button.disabled, true);
      captured.push(values);
      return marker;
    },
  });
  assert.equal(submit(controls.form), true);
  input.value = "edited";
  assert.equal(submit(controls.form), true);
  assert.equal(controls.output.textContent, marker);
  assert.equal(controls.button.disabled, false);
  assert.equal(Object.getPrototypeOf(captured[0]), null);
  assert.equal(Object.isFrozen(captured[0]), true);
  assert.deepEqual(Object.entries(captured[0]), [["payload", "initial"], ["__proto__", "own field"]]);
  assert.equal(captured[1].payload, "edited");
  assert.notEqual(captured[0], captured[1]);
  dispose();
});

test("accepts one asynchronous submission while its button is disabled", async () => {
  const controls = fixture();
  const completion = deferred();
  const captured = [];
  const dispose = bindTextForm({
    ...controls,
    onSubmit(values) { captured.push(values); return completion.promise; },
  });
  assert.equal(submit(controls.form), true);
  assert.equal(controls.button.disabled, true);
  controls.inputs[0].value = "edited while pending";
  assert.equal(submit(controls.form), true);
  assert.equal(captured.length, 1);
  assert.equal(captured[0].payload, "initial");
  assert.equal(controls.output.textContent, "Ready");
  completion.resolve("Complete");
  await flush();
  assert.equal(controls.output.textContent, "Complete");
  assert.equal(controls.button.disabled, false);
  dispose();
});

test("uses the static failure text for thrown, rejected and non-string results", async () => {
  let coercions = 0;
  const thenable = {
    get then() { coercions += 1; return (resolve) => resolve("unexpected"); },
    toString() { coercions += 1; return "unexpected"; },
  };
  for (const onSubmit of [
    () => { throw new Error("private detail"); },
    () => Promise.reject(new Error("private detail")),
    () => Promise.resolve(17),
    () => thenable,
  ]) {
    const controls = fixture();
    const dispose = bindTextForm({ ...controls, onSubmit });
    assert.equal(submit(controls.form), true);
    await flush();
    assert.equal(controls.output.textContent, errorText);
    assert.equal(controls.button.disabled, false);
    dispose();
  }
  assert.equal(coercions, 0);
});

test("accepts a native promise from another realm", async () => {
  const controls = fixture();
  const dispose = bindTextForm({ ...controls, onSubmit: () => runInNewContext('Promise.resolve("Other realm")') });
  assert.equal(submit(controls.form), true);
  await flush();
  assert.equal(controls.output.textContent, "Other realm");
  assert.equal(controls.button.disabled, false);
  dispose();
});

test("rejects unrelated elements, namespaces and ambiguous input names", () => {
  const controls = fixture();
  const other = fixture();
  const [input] = controls.inputs;
  const options = { ...controls, onSubmit: () => "Unused" };
  for (const invalid of [
    { form: { ...controls.form, localName: "div" } },
    { output: { ...controls.output, localName: "div" } },
    { output: { ...controls.output, namespaceURI: "http://www.w3.org/2000/svg" } },
    { output: { ...controls.output, ownerDocument: other.form.ownerDocument } },
    { output: other.output },
    { button: { ...controls.button, type: "button" } },
    { button: other.button },
    { inputs: [] },
    { inputs: [other.inputs[0]] },
    { inputs: [{ ...input, type: "password" }] },
    { inputs: [{ ...input, name: "" }] },
    { inputs: [input, { ...input }] },
    { errorText: 0 },
  ]) assert.throws(() => bindTextForm({ ...options, ...invalid }), TypeError);
  assert.equal(submit(controls.form), false);
});

test("preserves an author-disabled button and rejects a second live binding", () => {
  const controls = fixture();
  controls.button.disabled = true;
  let calls = 0;
  const options = { ...controls, onSubmit: () => { calls += 1; return "Unused"; } };
  const dispose = bindTextForm(options);
  assert.throws(() => bindTextForm(options), TypeError);
  assert.equal(submit(controls.form), true);
  assert.equal(calls, 0);
  dispose();
  assert.equal(controls.button.disabled, true);
  assert.equal(submit(controls.form), false);
});

test("disposal removes its listener and leaves a rebound form untouched by an old result", async () => {
  const controls = fixture();
  const originalRemove = controls.form.removeEventListener.bind(controls.form);
  let removed = 0;
  controls.form.removeEventListener = (type, listener) => {
    assert.equal(type, "submit");
    removed += 1;
    originalRemove(type, listener);
  };
  const earlier = deferred();
  const disposeEarlier = bindTextForm({ ...controls, onSubmit: () => earlier.promise });
  assert.equal(submit(controls.form), true);
  assert.equal(controls.button.disabled, true);
  disposeEarlier();
  disposeEarlier();
  assert.equal(removed, 1);
  assert.equal(controls.button.disabled, false);
  assert.equal(submit(controls.form), false);

  const later = deferred();
  const disposeLater = bindTextForm({ ...controls, onSubmit: () => later.promise });
  assert.equal(submit(controls.form), true);
  earlier.resolve("Stale");
  await flush();
  assert.equal(controls.output.textContent, "Ready");
  assert.equal(controls.button.disabled, true);
  later.resolve("Current");
  await flush();
  assert.equal(controls.output.textContent, "Current");
  assert.equal(controls.button.disabled, false);
  disposeLater();
  assert.equal(removed, 2);
});
