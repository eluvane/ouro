import { type ExtensionContext, type LogOutputChannel, commands, window, workspace } from "vscode";
import {
	LanguageClient,
	type LanguageClientOptions,
	type ServerOptions,
} from "vscode-languageclient/node";
import { type TrustedLaunch, trustedLaunch } from "./launch_policy";

let client: LanguageClient | undefined;
let channel: LogOutputChannel | undefined;
let serverOperation = Promise.resolve();
let deactivating = false;

// The server uses this checkout as its working directory and workspace root.
// Relative imports resolve from the owning document.
function ouroRoot(): string | undefined {
	const configuredRoot = workspace.getConfiguration("ouro").get<string>("root");
	if (configuredRoot && configuredRoot.length > 0) {
		return configuredRoot;
	}
	const folders = workspace.workspaceFolders;
	if (folders === undefined || folders.length === 0) {
		return undefined;
	}
	const [folder] = folders;
	return folder.uri.fsPath;
}

function configuredLaunch(): TrustedLaunch | undefined {
	const config = workspace.getConfiguration("ouro");
	return trustedLaunch({
		trusted: workspace.isTrusted,
		root: ouroRoot(),
		command: config.get<string>("server.command") ?? "",
		args: config.get<string[]>("server.args") ?? [],
	});
}

function languageServerEnv(root: string): NodeJS.ProcessEnv {
	// biome-ignore lint/style/noProcessEnv: the LSP child inherits the host environment
	// biome-ignore lint/correctness/noProcessGlobal: the VS Code extension host is Node
	const env = { ...process.env };
	env.OURO_ROOT = root;
	return env;
}

function serverOptions(launch: TrustedLaunch): ServerOptions {
	return {
		command: launch.command,
		args: launch.args,
		options: {
			cwd: launch.root,
			env: languageServerEnv(launch.root),
		},
	};
}

function clientOptions(root: string): LanguageClientOptions {
	return {
		documentSelector: [{ scheme: "file", language: "ouro" }],
		// Diagnostics come from a whole-cone typecheck, so an edit to an
		// imported module changes them even when it is not the open document.
		synchronize: {
			fileEvents: workspace.createFileSystemWatcher("**/*.ouro"),
		},
		outputChannel: channel,
		initializationOptions: { root },
	};
}

async function startLanguageServer(): Promise<void> {
	if (deactivating) {
		return;
	}
	if (!workspace.isTrusted) {
		window.showWarningMessage(
			"Ouro: the language server is disabled until this workspace is trusted.",
		);
		return;
	}
	const launch = configuredLaunch();
	if (launch === undefined) {
		window.showWarningMessage(
			"Ouro: set the machine-scoped ouro.server.command and open a folder (or set ouro.root) to start the language server.",
		);
		return;
	}
	client = new LanguageClient(
		"ouro",
		"Ouro Language Server",
		serverOptions(launch),
		clientOptions(launch.root),
	);
	try {
		await client.start();
	} catch (err) {
		client = undefined;
		window.showErrorMessage(`Ouro: language server failed to start: ${err}`);
	}
}

async function stopLanguageServer(): Promise<void> {
	if (client !== undefined) {
		await client.stop();
		client = undefined;
	}
}

function queueServerOperation(operation: () => Promise<void>): Promise<void> {
	// A failed operation can still leave a client for the next operation to stop.
	serverOperation = serverOperation.then(operation, operation);
	return serverOperation;
}

export async function activate(context: ExtensionContext): Promise<void> {
	deactivating = false;
	channel = window.createOutputChannel("Ouro", { log: true });
	context.subscriptions.push(channel);
	context.subscriptions.push(
		commands.registerCommand("ouro.restartServer", () =>
			queueServerOperation(async () => {
				if (deactivating) {
					return;
				}
				await stopLanguageServer();
				await startLanguageServer();
			}),
		),
	);
	await queueServerOperation(startLanguageServer);
}

export async function deactivate(): Promise<void> {
	deactivating = true;
	await queueServerOperation(stopLanguageServer);
}
