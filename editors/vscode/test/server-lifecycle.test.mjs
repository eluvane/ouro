// biome-ignore lint/correctness/noNodejsModules: This test uses Node assertions.
import assert from "node:assert/strict";
// biome-ignore lint/correctness/noNodejsModules: This test reads the compiled extension.
import { readFile } from "node:fs/promises";
// biome-ignore lint/correctness/noNodejsModules: This test supplies the extension host dependencies.
import { createRequire } from "node:module";
// biome-ignore lint/correctness/noNodejsModules: This test uses the built-in Node test runner.
import { test } from "node:test";
// biome-ignore lint/correctness/noNodejsModules: This test evaluates the extension with host mocks.
import { compileFunction } from "node:vm";

const extensionPath = new URL("../out/extension.js", import.meta.url);
const extensionRequire = createRequire(extensionPath);
const loadExtension = compileFunction(await readFile(extensionPath, "utf8"), ["exports", "require"]);

function deferred() {
	let resolve;
	const promise = new Promise((finish) => {
		resolve = finish;
	});
	return { promise, resolve };
}

function fixture({ start, stop } = {}) {
	const activeClients = new Set();
	const errors = [];
	let clientCount = 0;
	let restart;
	class LanguageClient {
		constructor() {
			clientCount += 1;
			this.id = clientCount;
		}

		async start() {
			await start?.(this.id);
			activeClients.add(this.id);
		}

		async stop() {
			await stop?.(this.id);
			activeClients.delete(this.id);
		}
	}
	const vscode = {
		commands: {
			registerCommand(name, callback) {
				if (name !== "ouro.restartServer") {
					throw new Error(`unexpected command: ${name}`);
				}
				restart = callback;
			},
		},
		window: {
			createOutputChannel: () => ({}),
			showErrorMessage: (error) => errors.push(error),
		},
		workspace: {
			isTrusted: true,
			getConfiguration: () => ({
				get: (key) => ({ root: "/checkout", "server.command": "ouro-lsp" })[key],
			}),
			createFileSystemWatcher: () => ({}),
		},
	};
	const modules = new Map([
		["vscode", vscode],
		["vscode-languageclient/node", Object.fromEntries([["LanguageClient", LanguageClient]])],
	]);
	const extension = {};
	loadExtension(extension, (name) => modules.get(name) ?? extensionRequire(name));
	return {
		activate: () => extension.activate({ subscriptions: [] }),
		restart: () => restart(),
		deactivate: extension.deactivate,
		activeClients,
		errors,
		clientCount: () => clientCount,
	};
}

test("overlapping restarts stop each client before starting its successor", async () => {
	const stopping = deferred();
	const allowStop = deferred();
	const host = fixture({
		stop(id) {
			if (id === 1) {
				stopping.resolve();
				return allowStop.promise;
			}
		},
	});
	await host.activate();
	const first = host.restart();
	await stopping.promise;
	const second = host.restart();
	allowStop.resolve();
	await Promise.all([first, second]);
	assert.equal(host.activeClients.size, 1);
	await host.deactivate();
	assert.equal(host.activeClients.size, 0);
});

test("deactivation prevents queued restarts from launching a new client", async () => {
	const stopping = deferred();
	const allowStop = deferred();
	const host = fixture({
		stop() {
			stopping.resolve();
			return allowStop.promise;
		},
	});
	await host.activate();
	const first = host.restart();
	await stopping.promise;
	const second = host.restart();
	const deactivation = host.deactivate();
	allowStop.resolve();
	await Promise.all([first, second, deactivation]);
	assert.equal(host.clientCount(), 1);
	assert.equal(host.activeClients.size, 0);
});

test("deactivation stops a client whose startup was already in progress", async () => {
	const starting = deferred();
	const allowStart = deferred();
	const host = fixture({
		start() {
			starting.resolve();
			return allowStart.promise;
		},
	});
	const activation = host.activate();
	await starting.promise;
	const deactivation = host.deactivate();
	allowStart.resolve();
	await Promise.all([activation, deactivation]);
	assert.equal(host.clientCount(), 1);
	assert.equal(host.activeClients.size, 0);
});

test("a failed start reports the error and a pending restart can recover", async () => {
	const starting = deferred();
	const allowStart = deferred();
	const host = fixture({
		async start(id) {
			if (id === 1) {
				starting.resolve();
				await allowStart.promise;
				throw new Error("could not initialize");
			}
		},
	});
	const activation = host.activate();
	await starting.promise;
	const restart = host.restart();
	allowStart.resolve();
	await Promise.all([activation, restart]);
	assert.deepEqual(host.errors, ["Ouro: language server failed to start: Error: could not initialize"]);
	assert.deepEqual([...host.activeClients], [2]);
	await host.deactivate();
	assert.equal(host.activeClients.size, 0);
});

test("deactivation can retry stopping a client after a restart fails to stop it", async () => {
	let stopCount = 0;
	const host = fixture({
		stop() {
			stopCount += 1;
			if (stopCount === 1) {
				throw new Error("could not stop");
			}
		},
	});
	await host.activate();
	await assert.rejects(host.restart(), { message: "could not stop" });
	assert.deepEqual([...host.activeClients], [1]);
	await host.deactivate();
	assert.equal(stopCount, 2);
	assert.equal(host.activeClients.size, 0);
});
