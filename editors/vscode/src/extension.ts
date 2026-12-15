import { type ExtensionContext, type LogOutputChannel, commands, window, workspace } from "vscode";
import {
	LanguageClient,
	type LanguageClientOptions,
	type ServerOptions,
} from "vscode-languageclient/node";
import { type TrustedLaunch, trustedLaunch } from "./launch_policy";
import { isHole, synthesisChoices } from "./synthesis";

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

async function fillSelectedHole(): Promise<void> {
	const editor = window.activeTextEditor;
	if (editor?.document.languageId !== "ouro" || editor.document.uri.scheme !== "file") {
		window.showInformationMessage("Open an Ouro file to fill a hole.");
		return;
	}
	const { document, selection } = editor;
	const text = document.getText(selection);
	if (editor.selections.length !== 1 || !isHole(text)) {
		window.showInformationMessage("Select one hole (_ or ?name) in an Ouro definition.");
		return;
	}
	const server = client;
	if (!workspace.isTrusted || server === undefined || deactivating) {
		window.showWarningMessage("Start the Ouro language server in a trusted workspace to fill a hole.");
		return;
	}
	const { start, end } = selection;
	const request = {
		textDocument: { uri: document.uri.toString(), version: document.version },
		range: {
			start: { line: start.line, character: start.character },
			end: { line: end.line, character: end.character },
		},
	};
	const current = (): boolean => client === server && !deactivating && workspace.isTrusted
		&& window.activeTextEditor === editor && editor.document === document && !document.isClosed
		&& document.uri.toString() === request.textDocument.uri && document.version === request.textDocument.version
		&& editor.selections.length === 1 && editor.selection.isEqual(selection) && document.getText(selection) === text;
	try {
		const reply = await server.sendRequest<unknown>("ouro/synthesize", request);
		if (!current()) {
			return;
		}
		const choices = synthesisChoices(reply, request);
		if (typeof choices === "string") {
			window.showInformationMessage(choices);
			return;
		}
		const choice = await window.showQuickPick(choices, { title: "Fill Selected Hole", placeHolder: "Choose an expression" });
		if (choice === undefined || !choices.includes(choice) || !current()) {
			return;
		}
		if (!(await editor.edit((edit) => edit.replace(selection, choice)))) {
			window.showWarningMessage("Ouro could not apply the selected expression.");
		}
	} catch (error) {
		window.showErrorMessage(`Ouro synthesis failed. ${error}`);
	}
}

export async function activate(context: ExtensionContext): Promise<void> {
	deactivating = false;
	channel = window.createOutputChannel("Ouro", { log: true });
	context.subscriptions.push(channel);
	context.subscriptions.push(
		commands.registerCommand("ouro.synthesize", fillSelectedHole),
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
