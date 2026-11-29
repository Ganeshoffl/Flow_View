import { describe, expect, it } from "vitest";

import { parseWorkspace, serializeWorkspace, validateModules } from "../src/workspace.js";

describe("editable MODULES workspaces", () => {
  it("round-trips the main source and independent module edits", () => {
    const original = { language: "python" as const, source: "from MODULES.calculations import square\n",
      modules: { "MODULES/calculations.py": "def square(n): return n*n\n" } };
    const saved = serializeWorkspace(original);
    expect(parseWorkspace(saved)).toEqual(original);
    expect(parseWorkspace(saved).modules).not.toBe(original.modules);
  });

  it.each([
    "../escaped.py", "MODULES/../escaped.py", "C:/MODULES/x.py", "MODULES\\x.py",
    "MODULES/x.txt", "MODULES//x.py", "MODULES/Ω.py", "MODULES/x.py/child.py",
  ])("rejects unsafe file %s", (path) => {
    expect(() => validateModules("python", { [path]: "source" })).toThrow();
  });

  it("rejects case-insensitive duplicates and overlarge files", () => {
    expect(() => validateModules("python", {
      "MODULES/Helpers.py": "a", "MODULES/helpers.py": "b",
    })).toThrow(/Duplicate/);
    expect(() => validateModules("python", { "MODULES/large.py": "é".repeat(131073) })).toThrow(/256 KB/);
  });

  it("rejects traces and unknown languages as workspace files", () => {
    expect(() => parseWorkspace('{"format":"flow_view/session@1"}')).toThrow(/workspace format/);
    expect(() => parseWorkspace('{"format":"flow_view/workspace@1","language":"toString","source":"","modules":{}}'))
      .toThrow(/workspace format/);
  });
});
