/**
 * Package trees taken straight from the pi-provimux and pi-cache-keeper git repositories, offline: `git archive` of a
 * tag or branch into a scratch folder, keeping what `npm pack` would (the `files` of the package.json at that ref).
 * No npm, no registry, no network. The repositories are the siblings of this checkout's root
 * (`../pi-provimux`, `../pi-cache-keeper`), or the folders `PI_PROVIMUX_REPO` / `PI_CACHE_KEEPER_REPO` name.
 */
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

/** The groundtruth checkout's root (`e2e/..`). */
const GROUNDTRUTH_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");

export const REPO_ENV = { "pi-provimux": "PI_PROVIMUX_REPO", "pi-cache-keeper": "PI_CACHE_KEEPER_REPO" } as const;
export type PackageRepo = keyof typeof REPO_ENV;

const git = (repo: string, args: readonly string[], input?: Buffer): Buffer =>
	execFileSync("git", ["-C", repo, ...args], {
		input,
		maxBuffer: 256 * 1024 * 1024,
		stdio: ["pipe", "pipe", "pipe"],
		env: { ...process.env, GIT_TERMINAL_PROMPT: "0" },
	});

/** The package's git repository, or `null` with the reason it is not here (as inside the E2E container). */
export function findPackageRepo(name: PackageRepo): { dir: string } | { dir: null; reason: string } {
	const named = process.env[REPO_ENV[name]];
	const dir = path.resolve(named ?? path.join(GROUNDTRUTH_ROOT, "..", name));
	if (!fs.existsSync(dir)) return { dir: null, reason: `no ${name} checkout at ${dir} (set ${REPO_ENV[name]})` };
	try {
		const top = git(dir, ["rev-parse", "--show-toplevel"]).toString().trim();
		if (fs.realpathSync(top) !== fs.realpathSync(dir)) {
			return { dir: null, reason: `${dir} is not the root of a ${name} git checkout` };
		}
	} catch {
		return { dir: null, reason: `${dir} is not a git checkout (set ${REPO_ENV[name]})` };
	}
	return { dir };
}

/** The commit `ref` names (a tag is peeled). Throws when the repository has no such ref. */
export const commitOf = (repo: string, ref: string): string =>
	git(repo, ["rev-parse", "--verify", "--quiet", `${ref}^{commit}`])
		.toString()
		.trim();

/** The highest `vX.Y.Z` tag; undefined in a clone that fetched no tags. */
export const newestRelease = (repo: string): string | undefined =>
	git(repo, ["tag", "--list", "--sort=-version:refname", "v*"])
		.toString()
		.split("\n")
		.find((tag) => /^v\d+\.\d+\.\d+$/.test(tag));

/** A file's bytes at `ref`. */
export const showAt = (repo: string, ref: string, file: string): Buffer => git(repo, ["show", `${ref}:${file}`]);

/** Every file path in the tree at `ref`. */
export const filesAt = (repo: string, ref: string): string[] =>
	git(repo, ["ls-tree", "-r", "--name-only", "-z", ref]).toString().split("\0").filter(Boolean);

/** Unpack `paths` (all of the tree when empty) at `ref` into `dest`, which must not exist yet or be empty. */
export function extractAt(repo: string, ref: string, dest: string, paths: readonly string[] = []): void {
	fs.mkdirSync(dest, { recursive: true, mode: 0o700 });
	// Through a file: tar stops at the archive's end marker, before the padding a pipe would still be writing.
	const tarFile = `${path.resolve(dest)}.tar`;
	git(repo, ["archive", "--format=tar", `--output=${tarFile}`, ref, "--", ...paths]);
	try {
		execFileSync("tar", ["-xf", tarFile, "-C", dest], { stdio: ["ignore", "ignore", "pipe"] });
	} finally {
		fs.rmSync(tarFile, { force: true });
	}
}

/** Whether `file` is one npm packs for a `files` entry: a file or folder name, or a glob where `*` stays in a folder. */
function packedBy(pattern: string, file: string): boolean {
	const clean = pattern.replace(/^\.\//, "").replace(/\/$/, "");
	if (!clean.includes("*")) return file === clean || file.startsWith(`${clean}/`);
	const source = clean
		.split("*")
		.map((part) => part.replace(/[.+?^${}()|[\]\\]/g, "\\$&"))
		.join("[^/]*");
	return new RegExp(`^${source}$`).test(file);
}

export interface PackageTree {
	readonly dir: string;
	readonly name: string;
	readonly version: string;
	readonly ref: string;
	readonly commit: string;
	readonly files: readonly string[];
}

/**
 * The package as `npm pack` lays it out at `ref`, unpacked into `dest`: the package.json and what its `files` keep
 * (README, LICENSE and CHANGELOG are named there by both packages). Tests, fixtures and docs stay out.
 */
export function extractPackage(repo: string, ref: string, dest: string): PackageTree {
	const commit = commitOf(repo, ref);
	const pkg = JSON.parse(showAt(repo, commit, "package.json").toString("utf8")) as {
		name: string;
		version: string;
		files?: string[];
	};
	if (!Array.isArray(pkg.files) || pkg.files.length === 0) throw new Error(`${pkg.name}@${ref} lists no files`);
	const files = filesAt(repo, commit).filter(
		(file) => file === "package.json" || pkg.files!.some((pattern) => packedBy(pattern, file)),
	);
	extractAt(repo, commit, dest, files);
	return { dir: path.resolve(dest), name: pkg.name, version: pkg.version, ref, commit, files };
}
