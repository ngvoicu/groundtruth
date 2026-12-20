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
	readingsFiles,
} from "../src/harness/readings-manifest.ts";

const { values } = parseArgs({
	options: { check: { type: "boolean" }, from: { type: "string" }, ppmx: { type: "string" }, pck: { type: "string" } },
});
if (values.check ? values.from !== undefined : !["ppmx", "pck"].includes(values.from)) {
	throw Error("Use --check or --from ppmx|pck, optionally with --ppmx <dir> --pck <dir>");
}

const parent = path.resolve(import.meta.dirname, "../../..");
const ppmx = values.ppmx ?? path.join(parent, "pi-provimux");
const pck = values.pck ?? path.join(parent, "pi-cache-keeper");
const sides = pairedSides(ppmx, pck);
const manifests = [
	path.join(ppmx, "test/readings-shared.sha256"),
	path.join(pck, "tests/readings-shared.sha256"),
	MANIFEST_FIXTURE,
];
const source = sides[values.from === "pck" ? 1 : 0];
const files = readingsFiles(source.dir).filter((file) => !source.own.includes(file));
const text = formatReadingsManifest(source.dir, files);
const manifest = parseReadingsManifest(text);
if (values.from) {
	const target = sides.find((side) => side !== source);
	for (const file of files) fs.copyFileSync(path.join(source.dir, file), path.join(target.dir, file));
	assertReadingsMirror(manifest, sides);
	for (const file of manifests) fs.writeFileSync(file, text);
} else {
	assertReadingsMirror(manifest, sides);
	for (const file of manifests) {
		if (fs.readFileSync(file, "utf8") !== text) throw Error(`Outdated manifest: ${file}`);
	}
}
console.log(`${files.length} shared readings files and ${manifests.length} manifests agree`);
