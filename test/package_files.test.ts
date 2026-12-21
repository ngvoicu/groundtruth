// The packed probe carries the Python helper its Google spend cap runs (src/spendcap.ts calls harness/spend_cap.py
// next to dist/ and src/) and nothing else from harness/. Offline: npm pack --dry-run, scripts off, no log file.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

const ROOT = join(import.meta.dirname, "..");
const HELPER = "harness/spend_cap.py";

function packedFiles(): string[] {
  const r = spawnSync("npm", ["pack", "--dry-run", "--json", "--ignore-scripts", "--offline", "--logs-max=0"], { cwd: ROOT, encoding: "utf8" });
  assert.equal(r.status, 0, r.stderr);
  return (JSON.parse(r.stdout)[0].files as { path: string }[]).map((f) => f.path).sort();
}

test("npm pack ships the spend-cap helper and no other harness, test or private file", () => {
  const files = packedFiles();
  assert.ok(files.includes(HELPER), `${HELPER} is not in the package`);
  assert.ok(files.includes("src/spendcap.ts"));
  assert.deepEqual(files.filter((f) => f.startsWith("harness/")), [HELPER]);
  assert.deepEqual(files.filter((f) => !/^(LICENSE|README\.md|package\.json|harness\/spend_cap\.py|(dist|src)\/[^/]+\.(js|ts))$/.test(f)), []);
  assert.deepEqual(files.filter((f) => /(^|\/)(auth\.json|keys\.env|\.env|__pycache__|results|plan|test)(\/|$)|\.(pyc|jsonl|db)$/.test(f)), []);
});

test("the helper is where the probe looks for it and needs nothing beyond Python's standard library", () => {
  assert.match(readFileSync(join(ROOT, "src", "spendcap.ts"), "utf8"), /resolve\(import\.meta\.dirname, "\.\.\/harness\/spend_cap\.py"\)/);
  // Another harness module imported here would have to be packed too. Every import (top-level name) must resolve,
  // with no site-packages, user site, PYTHONPATH or working folder (-I -S), to a built-in, frozen or standard-library
  // module of the python3 the probe runs (3.9 has no sys.stdlib_module_names). Relative or unresolved: an error.
  const list = [
    "import ast, importlib.util, json, os, sys, sysconfig",
    "roots = {os.path.realpath(sysconfig.get_path(k)) + os.sep for k in ('stdlib', 'platstdlib')}",
    "tree = ast.parse(open(sys.argv[1], encoding='utf-8').read())",
    "names, bad = set(), set()",
    "for n in ast.walk(tree):",
    "    if isinstance(n, ast.Import): names.update(a.name.split('.')[0] for a in n.names)",
    "    elif isinstance(n, ast.ImportFrom):",
    "        if n.level or not n.module: bad.add('.' * n.level + (n.module or ''))",
    "        else: names.add(n.module.split('.')[0])",
    "for m in names:",
    "    try: spec = importlib.util.find_spec(m)",
    "    except (ImportError, ValueError): spec = None",
    "    origin = spec.origin if spec else None",
    "    if origin in ('built-in', 'frozen'): continue",
    "    if not origin or not any(os.path.realpath(origin).startswith(r) for r in roots): bad.add(m)",
    "print(json.dumps({'names': sorted(names), 'bad': sorted(bad)}))",
  ].join("\n");
  const r = spawnSync("python3", ["-I", "-S", "-c", list, join(ROOT, HELPER)], { encoding: "utf8" });
  assert.equal(r.status, 0, r.stderr);
  const { names, bad } = JSON.parse(r.stdout) as { names: string[]; bad: string[] };
  assert.ok(names.includes("fcntl") && names.includes("json"), `imports read: ${names.join(", ")}`);
  assert.deepEqual(bad, []);
});
