/**
 * The `readings/` mirror rule between pi-provimux and pi-cache-keeper, checked against a verified manifest.
 *
 * Both packages ship the same `readings/*.ts` files byte for byte, except a package's own: `identity.ts` (each names
 * its cache file) and `fallback.ts` (the Provimux readings mirror, pi-provimux's alone). The manifest lists every
 * shared file once, sorted, as `<sha256>  <file>` (the format of `shasum -a 256`), and names no package's own file.
 * Both packages keep the same list next to their tests (`pi-provimux/test/readings-shared.sha256`,
 * `pi-cache-keeper/tests/readings-shared.sha256`); `src/fixtures/readings-shared.sha256` is this suite's copy.
 *
 * The check fails, naming each problem, when a listed file is missing on either side, a `.ts` file outside the
 * manifest and the package's own appears, a shared file differs between the packages or from the manifest, or the
 * manifest's sum is stale while both packages agree. It holds between the `main` branches, and between packages built
 * from them; a released pair need not hold it (each package ships its own copy), which `09-readings-release-compat`
 * checks by behaviour instead.
 */
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

/** One manifest line: a lowercase SHA-256, two spaces, a file name under `readings/`. */
export const MANIFEST_LINE = /^([0-9a-f]{64}) {2}([A-Za-z0-9._-]+\.ts)$/;

/** The only files a package may keep of its own under `readings/`: never listed, never compared. */
export const PACKAGE_OWN = {
	"pi-provimux": ["fallback.ts", "identity.ts"],
	"pi-cache-keeper": ["identity.ts"],
} as const satisfies Record<string, readonly string[]>;
const ALLOW_LISTED: ReadonlySet<string> = new Set(Object.values(PACKAGE_OWN).flat());

/** This suite's copy of the manifest the packages keep on `main`. */
export const MANIFEST_FIXTURE = fileURLToPath(new URL("../fixtures/readings-shared.sha256", import.meta.url));

/** Shared file name to its SHA-256, in the manifest's (sorted) order. */
export type ReadingsManifest = ReadonlyMap<string, string>;

/** A package's `readings/` folder and the files it may keep of its own. */
export interface ReadingsSide {
	readonly label: string;
	readonly dir: string;
	readonly own: readonly string[];
}

export class ReadingsManifestError extends Error {
	readonly problems: readonly string[];
	constructor(what: string, problems: readonly string[]) {
		super(`${what}:\n${problems.map((problem) => `  - ${problem}`).join("\n")}`);
		this.name = "ReadingsManifestError";
		this.problems = problems;
	}
}

export const sha256Of = (file: string): string => createHash("sha256").update(fs.readFileSync(file)).digest("hex");
const short = (sum: string | undefined) => (sum ? sum.slice(0, 12) : "absent");

/** Parse a manifest, refusing a malformed, unsorted, repeated, empty or allow-listed line. */
export function parseReadingsManifest(text: string): ReadingsManifest {
	const problems: string[] = [];
	if (!text.endsWith("\n")) problems.push("the manifest does not end with a newline");
	const lines = text.endsWith("\n") ? text.slice(0, -1).split("\n") : text.split("\n");
	const entries = new Map<string, string>();
	let previous: string | undefined;
	for (const [index, line] of lines.entries()) {
		const match = MANIFEST_LINE.exec(line);
		if (!match) {
			problems.push(`line ${index + 1} is not \`<sha256>  <file>.ts\`: ${JSON.stringify(line)}`);
			continue;
		}
		const [, sum, file] = match as unknown as [string, string, string];
		if (ALLOW_LISTED.has(file)) problems.push(`line ${index + 1} lists ${file}, which is a package's own`);
		if (entries.has(file)) problems.push(`line ${index + 1} lists ${file} again`);
		else if (previous !== undefined && file < previous) problems.push(`line ${index + 1} (${file}) is out of order`);
		entries.set(file, sum);
		previous = file;
	}
	if (entries.size === 0 && problems.length === 0) problems.push("the manifest lists no file");
	if (problems.length > 0) throw new ReadingsManifestError("malformed readings manifest", problems);
	return entries;
}

export const loadReadingsManifest = (file = MANIFEST_FIXTURE): ReadingsManifest =>
	parseReadingsManifest(fs.readFileSync(file, "utf8"));

/** The manifest's text for `files` under `dir` (the format `parseReadingsManifest` reads). */
export function formatReadingsManifest(dir: string, files: readonly string[]): string {
	return [...files]
		.sort()
		.map((file) => `${sha256Of(path.join(dir, file))}  ${file}\n`)
		.join("");
}

/** The `.ts` files directly under `dir`, sorted. */
export function readingsFiles(dir: string): string[] {
	return fs
		.readdirSync(dir, { withFileTypes: true })
		.filter((entry) => entry.isFile() && entry.name.endsWith(".ts"))
		.map((entry) => entry.name)
		.sort();
}

/** Every way `sides` break the manifest; empty when each side holds exactly the listed files at the listed sums. */
export function readingsMirrorProblems(manifest: ReadingsManifest, sides: readonly ReadingsSide[]): string[] {
	const problems: string[] = [];
	const sums = new Map<string, Map<string, string>>();
	for (const side of sides) {
		for (const own of side.own) {
			if (!ALLOW_LISTED.has(own)) problems.push(`${side.label}: ${own} is not an allow-listed own file`);
		}
		if (!fs.existsSync(side.dir)) {
			problems.push(`${side.label}: no readings/ folder at ${side.dir}`);
			continue;
		}
		const files = readingsFiles(side.dir);
		const present = new Set(files);
		const held = new Map<string, string>();
		for (const file of files) {
			if (manifest.has(file)) held.set(file, sha256Of(path.join(side.dir, file)));
			else if (!side.own.includes(file)) {
				problems.push(`${side.label}: extra file readings/${file} is neither listed in the manifest nor its own`);
			}
		}
		for (const file of manifest.keys()) {
			if (!present.has(file)) problems.push(`${side.label}: missing readings/${file}, which the manifest lists`);
		}
		for (const own of side.own) {
			if (!present.has(own)) problems.push(`${side.label}: missing its own readings/${own}`);
		}
		sums.set(side.label, held);
	}
	for (const [file, listed] of manifest) {
		const held = sides
			.map((side) => ({ label: side.label, sum: sums.get(side.label)?.get(file) }))
			.filter((side): side is { label: string; sum: string } => side.sum !== undefined);
		const off = held.filter((side) => side.sum !== listed);
		if (off.length === 0) continue;
		const agreed = new Set(held.map((side) => side.sum));
		if (held.length === sides.length && sides.length > 1 && agreed.size === 1) {
			problems.push(
				`stale manifest: readings/${file} is listed at ${short(listed)}, and every package holds ${short(held[0]?.sum)}`,
			);
			continue;
		}
		if (agreed.size > 1) {
			const each = held.map((side) => `${side.label} ${short(side.sum)}`).join(", ");
			problems.push(`content divergence: readings/${file} differs between packages (${each})`);
		}
		for (const side of off) {
			problems.push(
				`${side.label}: readings/${file} is ${short(side.sum)}, the manifest lists ${short(listed)} (changed file or stale manifest)`,
			);
		}
	}
	return problems;
}

/** Throws a `ReadingsManifestError` naming every problem `readingsMirrorProblems` finds. */
export function assertReadingsMirror(manifest: ReadingsManifest, sides: readonly ReadingsSide[]): void {
	const problems = readingsMirrorProblems(manifest, sides);
	if (problems.length > 0) {
		throw new ReadingsManifestError(
			`readings/ mirror broken between ${sides.map((side) => side.label).join(" and ")}`,
			problems,
		);
	}
}

/** The two installed packages' `readings/` folders, as the npm tarballs lay them out. */
export const pairedSides = (gatewayRoot: string, keeperRoot: string): ReadingsSide[] => [
	{ label: "pi-provimux", dir: path.join(gatewayRoot, "extensions", "readings"), own: PACKAGE_OWN["pi-provimux"] },
	{ label: "pi-cache-keeper", dir: path.join(keeperRoot, "readings"), own: PACKAGE_OWN["pi-cache-keeper"] },
];
