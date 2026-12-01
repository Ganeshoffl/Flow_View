import { mkdtempSync, mkdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { loadModuleSources, prepareModuleGraph } from "../src/moduleGraph.js";

function withWorkspace(run) {
  const dir = mkdtempSync(join(tmpdir(), "flow-view-js-modules-"));
  try {
    mkdirSync(join(dir, "MODULES"));
    writeFileSync(join(dir, "main.js"), "console.log(1);\n");
    return run(dir);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

describe("Node MODULES loader", () => {
  it("reads only declared, bounded source files beside the entry", () => withWorkspace((dir) => {
    writeFileSync(join(dir, "MODULES", "calcs.js"), "export const n = 25;\n");
    const files = loadModuleSources(join(dir, "main.js"), join(dir, "MODULES"));
    expect(files).toEqual({ "MODULES/calcs.js": "export const n = 25;\n" });
    const graph = prepareModuleGraph("main.js", readFileSync(join(dir, "main.js"), "utf8"), files);
    expect([...graph.prepared.keys()]).toEqual(["main.js", "MODULES/calcs.js"]);
    expect(graph.prepared.get("MODULES/calcs.js")).toContain('forFile("MODULES/calcs.js")');
  }));

  it("refuses non-source files, oversized files and locations outside the workspace", () => withWorkspace((dir) => {
    const modules = join(dir, "MODULES");
    expect(() => loadModuleSources(join(dir, "main.js"), dir)).toThrow(/MODULES directory/);
    writeFileSync(join(modules, "bad.txt"), "not JavaScript");
    expect(() => loadModuleSources(join(dir, "main.js"), modules)).toThrow(/Unsupported/);
    rmSync(join(modules, "bad.txt"));
    writeFileSync(join(modules, "too_big.js"), "x".repeat(256 * 1024 + 1));
    expect(() => loadModuleSources(join(dir, "main.js"), modules)).toThrow(/size limit/);
  }));

  it("rejects a symlink before reading anything outside the temporary workspace", () => withWorkspace((dir) => {
    try {
      symlinkSync(join(dir, "main.js"), join(dir, "MODULES", "linked.js"));
    } catch {
      return; // Windows without symlink privileges; Linux CI runs this check.
    }
    expect(() => loadModuleSources(join(dir, "main.js"), join(dir, "MODULES")))
      .toThrow(/symlinks/);
  }));
});
