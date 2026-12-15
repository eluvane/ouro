// biome-ignore lint/correctness/noNodejsModules: This test uses Node assertions.
import assert from "node:assert/strict";
// biome-ignore lint/correctness/noNodejsModules: This test uses the built-in Node test runner.
import { test } from "node:test";
import { deferred, fixture } from "./extension-host.mjs";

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
