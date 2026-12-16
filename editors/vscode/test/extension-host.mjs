// biome-ignore lint/correctness/noNodejsModules: This test reads the compiled extension.
import { readFile } from "node:fs/promises";
// biome-ignore lint/correctness/noNodejsModules: This test supplies the extension host dependencies.
import { createRequire } from "node:module";
// biome-ignore lint/correctness/noNodejsModules: This test evaluates the extension with host mocks.
import { compileFunction } from "node:vm";

const extensionPath = new URL("../out/extension.js", import.meta.url);
const extensionRequire = createRequire(extensionPath);
const loadExtension = compileFunction(await readFile(extensionPath, "utf8"), ["exports", "require"]);

export function deferred() {
	let resolve;
	const promise = new Promise((finish) => {
		resolve = finish;
	});
	return { promise, resolve };
}

export function fixture({ start, stop, sendRequest, editor, choose } = {}) {
	const activeClients = new Set();
	const errors = [];
	const messages = [];
	const registered = new Map();
	let clientCount = 0;
	class LanguageClient {
		constructor() {
			clientCount += 1;
			this.id = clientCount;
			this.sendRequest = sendRequest;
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
				registered.set(name, callback);
			},
		},
		window: {
			activeTextEditor: editor,
			createOutputChannel: () => ({}),
			showErrorMessage: (error) => errors.push(error),
			showInformationMessage: (message) => messages.push(message),
			showQuickPick: choose,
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
		restart: () => registered.get("ouro.restartServer")(),
		synthesize: () => registered.get("ouro.synthesize")(),
		window: vscode.window,
		deactivate: extension.deactivate,
		activeClients,
		errors,
		messages,
		clientCount: () => clientCount,
	};
}
