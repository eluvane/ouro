interface Point {
	line: number;
	character: number;
}

interface SynthesisRequest {
	textDocument: { uri: string; version: number };
	range: { start: Point; end: Point };
}

const nameTokens = /[A-Za-z_][A-Za-z0-9_']*/gu;
const name: string = nameTokens.source;
const identifier = new RegExp(`^${name}$`, "u");
// Match the canonical call syntax in tools/lsp_synthesis_request.ouro.
const nestedCall = `\\(${name}(?: ${name}){1,2}\\)`;
const application = `${name}(?: (?:${name}|${nestedCall})){1,2}`;
const candidateForm = new RegExp(`^(?:${name}|${application}|\\(${application}\\))$`, "u");
const reservedNames = new Set([
	"_", "axiom", "def", "do", "effect", "else", "end", "extern", "fix", "fun", "handle", "if", "import",
	"in", "inductive", "intrinsic", "let", "match", "open", "perform", "private", "record", "representation",
	"then", "where", "with",
]);
const universe = /^Type[0-9]*$/u;
const maxCandidateBytes = 256;
const maxCandidates = 8;

function isRecord(value: unknown): value is Record<string, unknown> {
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

function samePoint(value: unknown, point: Point): boolean {
	return isRecord(value) && value.line === point.line && value.character === point.character;
}

function isCandidate(value: unknown): value is string {
	if (typeof value !== "string" || value.length > maxCandidateBytes || !candidateForm.test(value)) {
		return false;
	}
	return value.match(nameTokens)?.every((word) => !(reservedNames.has(word) || universe.test(word))) === true;
}

function diagnosticNumber(value: unknown): value is number {
	return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function synthesisMessage(reply: Record<string, unknown>): string {
	switch (reply.status) {
		case "noSolution": return "The search found no expression that fits this hole.";
		case "budget": return "Synthesis reached its search limit.";
		case "stale": return "The document changed. Select the hole again.";
		case "unsupported":
			return "Use a definition with an explicit result type. Select a hole that fills its body or occurs in a let, match branch, or named call argument.";
		case "rejected":
			if (diagnosticNumber(reply.code) && diagnosticNumber(reply.detail)) {
				return `The compiler rejected this request (code ${reply.code}, detail ${reply.detail}).`;
			}
			break;
		default: break;
	}
	throw new Error("Invalid synthesis outcome from the Ouro language server.");
}

export function isHole(text: string): boolean {
	return text === "_" || (text.startsWith("?") && identifier.test(text.slice(1)));
}

export function synthesisChoices(reply: unknown, request: SynthesisRequest): string[] | string {
	if (!(isRecord(reply) && isRecord(reply.textDocument) && isRecord(reply.range)
		&& reply.textDocument.uri === request.textDocument.uri
		&& reply.textDocument.version === request.textDocument.version
		&& samePoint(reply.range.start, request.range.start) && samePoint(reply.range.end, request.range.end))) {
		throw new Error("The synthesis response does not match the requested document and range.");
	}
	const { candidates } = reply;
	if (!Array.isArray(candidates) || candidates.length > maxCandidates
		|| !Array.from(candidates).every(isCandidate) || new Set(candidates).size !== candidates.length) {
		throw new Error("Invalid candidates from the Ouro language server.");
	}
	if (candidates.length === 0) {
		return synthesisMessage(reply);
	}
	if ((reply.status === "unique" && candidates.length === 1) || (reply.status === "ambiguous" && candidates.length > 1)) {
		return candidates;
	}
	throw new Error("The number of candidates differs from the synthesis outcome.");
}
