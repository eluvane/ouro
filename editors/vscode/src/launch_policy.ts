export interface LaunchInput {
	trusted: boolean;
	root: string | undefined;
	command: string;
	args: readonly string[];
}

export interface TrustedLaunch {
	root: string;
	command: string;
	args: string[];
}

/**
 * The caller supplies command and args from machine-scoped settings.
 * Return launch options only for a trusted workspace with a root and a nonblank command.
 */
export function trustedLaunch(input: LaunchInput): TrustedLaunch | undefined {
	const command = input.command.trim();
	if (!input.trusted || input.root === undefined || command.length === 0) {
		return undefined;
	}
	return { root: input.root, command, args: [...input.args] };
}
