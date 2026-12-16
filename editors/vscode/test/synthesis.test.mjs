// biome-ignore lint/correctness/noNodejsModules: This test uses Node assertions.
import assert from "node:assert/strict";
// biome-ignore lint/correctness/noNodejsModules: This test uses the built-in Node test runner.
import { test } from "node:test";
import { synthesisChoices } from "../out/synthesis.js";
import { deferred, fixture } from "./extension-host.mjs";

function holeEditor(text = "_") {
	const from = "😀 ".length;
	const selection = {
		start: { line: 1, character: from },
		end: { line: 1, character: from + text.length },
		isEqual(other) {
			return other.start.line === 1 && other.start.character === from
				&& other.end.line === 1 && other.end.character === from + text.length;
		},
	};
	const edits = [];
	return {
		document: {
			uri: { scheme: "file", toString: () => "file:///test.ouro" }, languageId: "ouro", version: 3,
			getText: () => text,
		},
		selection, selections: [selection], edits,
		edit(build) {
			build({ replace: (range, value) => edits.push([range, value]) });
			return Promise.resolve(true);
		},
	};
}

const uniqueReply = (_method, request) => ({ ...request, status: "unique", candidates: ["x"] });
const invalidCandidates = /Invalid candidates/u;

function offers(candidates) {
	const request = {
		textDocument: { uri: "file:///test.ouro", version: 3 },
		range: { start: { line: 1, character: 3 }, end: { line: 1, character: 4 } },
	};
	let status = "ambiguous";
	if (candidates.length === 1) {
		status = "unique";
	}
	return synthesisChoices({ ...request, status, candidates }, request);
}

test("synthesis accepts bounded applications of functions and constructors", () => {
	const candidates = ["x'", "f _x2", "Wrap x", "Refl A x", "h (g x)", "Pair (f a b) (g c d)", "for static TypeName"];
	assert.deepEqual(offers(candidates), candidates);
});

test("grouped applications can replace a hole in argument position", () => {
	const candidates = ["(f x)", "(f (g x))", "(Pair (f a b) (g c d))"];
	assert.deepEqual(offers(candidates), candidates);
});

test("a candidate must be a complete application in canonical form", () => {
	const invalid = [
		"", " f x", "f x ", "f\tx", "f\nx", "f x\n", "f  x", "f\u00a0x", "f π", "f 1", "f ?x", "f _",
		"f (x)", "(x)", "((f x))", "f(x)", "f ()", "f (g x", "f (g x))", "f (g (h x))", "f a b c", "f (g a b c)",
		"(f x) y", "(f x y z)", "(f (g (h x)))", "(f x", "(f x))", "(f x )",
		"x; def injected", "f x -- comment", "f (x := y)", "f \"x\"", "f (g x)\u0000", "x -> y", "f $1",
	];
	for (const candidate of invalid) {
		assert.throws(() => offers(["valid", candidate]), invalidCandidates, candidate);
	}
});

test("candidate names exclude keywords, the hole and universe literals in any position", () => {
	const reserved = [
		"_", "open", "def", "axiom", "inductive", "fun", "match", "with", "end", "let", "in", "fix", "import",
		"effect", "where", "do", "perform", "handle", "record", "intrinsic", "extern", "representation", "private",
		"if", "then", "else", "Type", "Type0", "Type0123",
	];
	for (const word of reserved) {
		assert.throws(() => offers([word]), invalidCandidates, word);
		assert.throws(() => offers([`f (g ${word})`]), invalidCandidates, word);
		assert.throws(() => offers([`(f ${word})`]), invalidCandidates, word);
	}
});

test("synthesis limits the entire expression to 256 ASCII bytes and the list to eight choices", () => {
	const byteLimit = 256;
	const prefix = "f ";
	const longest = prefix + "x".repeat(byteLimit - prefix.length);
	const full = [longest, "a", "b", "c", "d", "e", "f", "g"];
	assert.deepEqual(offers(full), full);
	assert.throws(() => offers([`${longest}x`]), invalidCandidates);
	const grouped = `(${longest.slice(0, -2)})`;
	assert.deepEqual(offers([grouped]), [grouped]);
	assert.throws(() => offers([`(${longest.slice(0, -1)})`]), invalidCandidates);
	assert.throws(() => offers([...full, "h"]), invalidCandidates);
});

test("every offered entry must contain text", () => {
	const missing = [];
	missing.length = 1;
	for (const candidates of [missing, [null], [false], ["x", { label: "y" }]]) {
		assert.throws(() => offers(candidates), invalidCandidates);
	}
});

test("filling a named hole requests UTF-16 coordinates and waits for an explicit choice", async () => {
	const editor = holeEditor("?result");
	const picking = deferred();
	const selection = deferred();
	const host = fixture({
		editor,
		sendRequest(method, request) {
			assert.equal(method, "ouro/synthesize");
			assert.deepEqual(request.textDocument, { uri: "file:///test.ouro", version: 3 });
			assert.deepEqual(request.range, { start: { line: 1, character: 3 }, end: { line: 1, character: 10 } });
			return uniqueReply(method, request);
		},
		choose(names) {
			assert.deepEqual(names, ["x"]);
			picking.resolve();
			return selection.promise;
		},
	});
	await host.activate();
	const pending = host.synthesize();
	await picking.promise;
	assert.deepEqual(editor.edits, []);
	selection.resolve("x");
	await pending;
	assert.deepEqual(host.errors, []);
	assert.deepEqual(editor.edits, [[editor.selection, "x"]]);
});

test("cancel and edits while the picker is open leave the selection untouched", async () => {
	const changes = ["cancel", "text", "version", "selection", "editor", "document", "uri", "unknown choice"];
	await Promise.all(changes.map(async (change) => {
		const editor = holeEditor();
		const host = fixture({
			editor, sendRequest: uniqueReply,
			choose() {
				switch (change) {
					case "cancel": return;
					case "text": editor.document.getText = () => "replacement"; break;
					case "version": editor.document.version += 1; break;
					case "selection": editor.selection = holeEditor("?other").selection; break;
					case "editor": host.window.activeTextEditor = holeEditor(); break;
					case "document": editor.document = { ...editor.document }; break;
					case "uri": editor.document.uri = { scheme: "file", toString: () => "file:///other.ouro" }; break;
					case "unknown choice": return "unoffered";
					default: throw new Error(change);
				}
				return "x";
			},
		});
		await host.activate();
		await host.synthesize();
		assert.deepEqual(editor.edits, [], change);
		assert.deepEqual(host.errors, [], change);
	}));
});

test("a server error or a malformed synthesis reply cannot offer an edit", async () => {
	const replies = [
		() => { throw new Error("worker unavailable"); },
		(_method, request) => ({ ...uniqueReply("", request), textDocument: { ...request.textDocument, version: 4 } }),
		(_method, request) => ({ ...uniqueReply("", request), range: { ...request.range, end: request.range.start } }),
		(_method, request) => ({ ...request, status: "unique", candidates: ["x", "y"] }),
		(_method, request) => ({ ...request, status: "ambiguous", candidates: ["x", "x"] }),
		(_method, request) => ({ ...request, status: "unique", candidates: ["x; def changed"] }),
	];
	await Promise.all(replies.map(async (sendRequest) => {
		const editor = holeEditor();
		let picks = 0;
		const host = fixture({ editor, sendRequest, choose() { picks += 1; return "x"; } });
		await host.activate();
		await host.synthesize();
		assert.equal(picks, 0);
		assert.equal(host.errors.length, 1);
		assert.deepEqual(editor.edits, []);
	}));
});

test("an ambiguous response offers each expression and applies only the chosen one", async () => {
	const editor = holeEditor();
	const candidates = ["y", "Pair (wrap x') (wrap y)"];
	const host = fixture({
		editor, sendRequest: (_method, request) => ({ ...request, status: "ambiguous", candidates }),
		choose(choices) { assert.deepEqual(choices, candidates); return choices[1]; },
	});
	await host.activate();
	await host.synthesize();
	assert.deepEqual(editor.edits, [[editor.selection, candidates[1]]]);
});

test("the compiler's negative verdict is visible and leaves the document intact", async () => {
	const editor = holeEditor();
	const host = fixture({
		editor,
		sendRequest: (_method, request) => ({ ...request, status: "rejected", code: 41, detail: 0, candidates: [] }),
	});
	await host.activate();
	await host.synthesize();
	assert.deepEqual(host.messages, ["The compiler rejected this request (code 41, detail 0)."]);
	assert.deepEqual(editor.edits, []);
});

test("only one selected Ouro hole starts a synthesis request", async () => {
	const multiple = holeEditor();
	multiple.selections.push(multiple.selection);
	const editors = [multiple, holeEditor(""), holeEditor("?"), holeEditor("x"), holeEditor("?name;")];
	await Promise.all(editors.map(async (editor) => {
		const host = fixture({ editor });
		await host.activate();
		await host.synthesize();
		assert.equal(host.messages.length, 1);
		assert.deepEqual(host.errors, []);
		assert.deepEqual(editor.edits, []);
	}));
});
