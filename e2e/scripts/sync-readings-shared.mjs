// Dev-only. Run from a source checkout, never from an extension build.
import fs from "node:fs";
import path from "node:path";
import { parseArgs } from "node:util";
import {
	assertReadingsMirror,
	formatReadingsManifest,
	MANIFEST_FIXTURE,
	pairedSides,
	parseReadingsManifest,
	ReadingsManifestError,
	readingsFiles,
	readingsMirrorProblems,
} from "../src/harness/readings-manifest.ts";

const { values } = parseArgs({
	options: {
		check: { type: "boolean" },
		from: { type: "string" },
		ppmx: { type: "string" },
		pck: { type: "string" },
		manifest: { type: "string" },
	},
});
if (values.check ? values.from !== undefined : !["ppmx", "pck"].includes(values.from)) {
	throw Error("Use --check or --from ppmx|pck, optionally with --ppmx <dir> --pck <dir> [--manifest <file>]");
}
if (values.manifest !== undefined && !values.check) {
	throw Error("--manifest can only be used with --check");
}

const parent = path.resolve(import.meta.dirname, "../../..");
const ppmx = path.resolve(values.ppmx ?? path.join(parent, "pi-provimux"));
const pck = path.resolve(values.pck ?? path.join(parent, "pi-cache-keeper"));
const manifestFile = values.manifest ? path.resolve(values.manifest) : MANIFEST_FIXTURE;
const sides = pairedSides(ppmx, pck);
const manifests = [
	path.join(ppmx, "test/readings-shared.sha256"),
	path.join(pck, "tests/readings-shared.sha256"),
	manifestFile,
];

if (values.from) {
	const source = sides[values.from === "pck" ? 1 : 0];
	const files = readingsFiles(source.dir).filter((file) => !source.own.includes(file));
	const text = formatReadingsManifest(source.dir, files);
	const manifest = parseReadingsManifest(text);
	const target = sides.find((side) => side !== source);
	for (const file of files) fs.copyFileSync(path.join(source.dir, file), path.join(target.dir, file));
	assertReadingsMirror(manifest, sides);
	for (const file of manifests) fs.writeFileSync(file, text);
	console.log(`${files.length} shared readings files and ${manifests.length} manifests agree`);
} else {
	if (!fs.existsSync(manifestFile)) throw Error(`Missing manifest: ${manifestFile}`);
	const text = fs.readFileSync(manifestFile, "utf8");
	const manifest = parseReadingsManifest(text);
	const extras = [];
	for (const side of sides) {
		if (!fs.existsSync(side.dir)) continue;
		for (const file of readingsFiles(side.dir)) {
			if (!manifest.has(file) && !side.own.includes(file)) {
				extras.push(`${side.label}: extra file ${path.join(side.dir, file)} is neither listed in the manifest nor its own`);
			}
		}
	}
	const mirrorProblems = readingsMirrorProblems(manifest, sides).filter(
		(problem) => !/^[^:]+: extra file readings\/.+ is neither listed in the manifest nor its own$/.test(problem),
	);
	const manifestProblems = [];
	for (const file of manifests) {
		if (!fs.existsSync(file)) manifestProblems.push(`missing manifest: ${file}`);
		else if (fs.readFileSync(file, "utf8") !== text) manifestProblems.push(`outdated manifest: ${file}`);
	}
	const problems = [...extras, ...mirrorProblems, ...manifestProblems];
	if (problems.length > 0) {
		throw new ReadingsManifestError("readings/ sync check failed", problems);
	}
	console.log(`${manifest.size} shared readings files and ${manifests.length} manifests agree`);
}
