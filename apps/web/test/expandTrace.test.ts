import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";
import type { Trace } from "@flow-view/trace-schema";
import { checkTraceInvariants, validateTrace } from "@flow-view/trace-schema/validate";

import { verifyExpansion } from "../src/expandTrace.js";

const ROOT = resolve(fileURLToPath(new URL("../../..", import.meta.url)));

function run(language: "python" | "javascript", sourceFile: string, select?: {
  region: number; from_iter: number; to_iter: number;
}): Trace {
  const dir = mkdtempSync(join(tmpdir(), "flow-view-expand-test-"));
  try {
    const source = readFileSync(join(ROOT, "conformance", "cases", "016-loop-collapsed", sourceFile), "utf8");
    const path = join(dir, sourceFile);
    writeFileSync(path, source);
    const args = language === "python"
      ? ["-I", join(ROOT, "adapters/python/flow_view_tracer/cli.py")]
      : [join(ROOT, "adapters/javascript/src/cli.js")];
    args.push("--source", path);
    if (select) args.push("--expand-region", String(select.region),
      "--expand-from-iter", String(select.from_iter), "--expand-to-iter", String(select.to_iter));
    const result = spawnSync(language === "python" ? "python3" : process.execPath, args,
      { cwd: dir, encoding: "utf8", timeout: 60000, maxBuffer: 8 * 1024 * 1024 });
    expect(result.error).toBeUndefined();
    expect(result.status, result.stderr).toBe(0);
    const [header, ...events] = result.stdout.trim().split("\n").map((line) => JSON.parse(line));
    const trace = { ...header, events } as Trace;
    expect(validateTrace(trace).valid).toBe(true);
    expect(checkTraceInvariants(trace).valid).toBe(true);
    return trace;
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

describe.each([
  ["python", "main.py"], ["javascript", "main.js"],
] as const)("selective %s expansion", (language, sourceFile) => {
  it("preserves the final trace while showing only the requested window", () => {
    const original = run(language, sourceFile);
    const fold = original.events.find((event) => event.t === "collapse");
    expect(fold?.t).toBe("collapse");
    if (fold?.t !== "collapse") return;
    const select = { region: fold.region, from_iter: fold.from_iter! + 10,
      to_iter: fold.from_iter! + 13 };
    const expanded = run(language, sourceFile, select);
    const first = verifyExpansion(original, expanded, select);
    expect(expanded.events[first]?.t).toBe("loop_iter");
    const tampered: Trace = { ...expanded, events: expanded.events.map((event) =>
      event.t === "stdout" ? { ...event, text: "wrong\n" } : event) };
    expect(() => verifyExpansion(original, tampered, select)).toThrow(/final state|output/);
    const changedLimit: Trace = { ...expanded, events: expanded.events.map((event) =>
      event.t === "run_end" ? { ...event, status: "step_limit" as const } : event) };
    expect(() => verifyExpansion(original, changedLimit, select)).toThrow(/final state|resource-limit/);
    const missingIteration: Trace = { ...expanded, events: expanded.events.filter((event) =>
      !(event.t === "loop_iter" && event.region === select.region && event.i === select.from_iter)) };
    expect(() => verifyExpansion(original, missingIteration, select)).toThrow(/not recorded exactly once/);
    const module = { path: "MODULES/helper.py", sha256: "a".repeat(64), line_count: 1 };
    const withModule: Trace = { ...original, session: { ...original.session,
      source_files: [...original.session.source_files, module],
    } };
    expect(() => verifyExpansion(withModule, expanded, select)).toThrow(/every recorded source/);
    const changedModule: Trace = { ...expanded, session: { ...expanded.session,
      source_files: [...expanded.session.source_files, { ...module, sha256: "b".repeat(64) }],
    } };
    expect(() => verifyExpansion(withModule, changedModule, select)).toThrow(/every recorded source/);
    expect(original.events.find((event) => event.t === "collapse")).toEqual(fold);
  });
});
