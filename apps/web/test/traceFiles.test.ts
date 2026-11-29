import { readFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import type { Trace } from "@flow-view/trace-schema";
import { TraceStore } from "@flow-view/trace-store";

import { parseSavedSession, serializeSession, sessionFileLimit } from "../src/traceFiles.js";

const tracePath = new URL("../../../conformance/.traces/013-stdin.python.json", import.meta.url);
const sourcePath = new URL("../../../conformance/cases/013-stdin/main.py", import.meta.url);
const trace = JSON.parse(readFileSync(fileURLToPath(tracePath), "utf8")) as Trace;
const source = readFileSync(fileURLToPath(sourcePath), "utf8").replace(/\r\n/g, "\n");

describe("saved sessions", () => {
  it("restores a real input trace without executing its source", async () => {
    const loaded = await parseSavedSession(serializeSession(trace, source));
    expect(loaded.source).toBe(source);
    const store = new TraceStore();
    store.load(loaded.trace);
    store.fastForward();
    const output = store.state.output.map((entry) => entry.text).join("");
    expect(output).toBe("Ada 36\n");
    store.rewind();
    expect(store.state.output).toHaveLength(0);
    store.fastForward();
    expect(store.state.output.map((entry) => entry.text).join("")).toBe(output);
  });

  it("rejects invalid JSON and wrong formats", async () => {
    await expect(parseSavedSession("not json")).rejects.toThrow("valid JSON");
    await expect(parseSavedSession(JSON.stringify({ format: "other", source, trace }))).rejects.toThrow(
      "Unsupported",
    );
  });

  it("checks every recorded module digest before reopening a multi-file trace", async () => {
    const path = "MODULES/helper.py";
    const text = "def helper(): return 25\n";
    const multi: Trace = { ...trace, session: { ...trace.session,
      source_files: [...trace.session.source_files, {
        path, sha256: createHash("sha256").update(text).digest("hex"), line_count: 1,
      }],
    } };
    const saved = serializeSession(multi, source, { [path]: text });
    expect((await parseSavedSession(saved)).modules).toEqual({ [path]: text });
    await expect(parseSavedSession(serializeSession(multi, source, { [path]: "tampered" })))
      .rejects.toThrow(path);
    await expect(parseSavedSession(serializeSession(multi, source))).rejects.toThrow("every recorded source");
    await expect(parseSavedSession(serializeSession(trace, source, { [path]: text })))
      .rejects.toThrow("absent from the recorded trace");
    const duplicate: Trace = { ...multi, session: { ...multi.session,
      source_files: [...multi.session.source_files, multi.session.source_files[1]!],
    } };
    await expect(parseSavedSession(serializeSession(duplicate, source, { [path]: text })))
      .rejects.toThrow("Duplicate recorded source file");
    await expect(parseSavedSession(serializeSession(multi, source, { "MODULES/other.py": text })))
      .rejects.toThrow(path);
  });

  it("accepts legacy single-file sessions without MODULES metadata", async () => {
    const legacy = JSON.parse(serializeSession(trace, source));
    delete legacy.modules;
    expect((await parseSavedSession(JSON.stringify(legacy))).source).toBe(source);
  });

  it("rejects oversized session files and invalid MODULES paths", async () => {
    await expect(parseSavedSession("x".repeat(sessionFileLimit() + 1))).rejects.toThrow("64 MB");
    const invalid = JSON.parse(serializeSession(trace, source));
    invalid.modules = { "MODULES/../escape.py": "unsafe" };
    await expect(parseSavedSession(JSON.stringify(invalid))).rejects.toThrow(/MODULES/);
  });

  it("refuses a modified source or a corrupted trace", async () => {
    await expect(parseSavedSession(serializeSession(trace, source + "\n"))).rejects.toThrow(
      "does not match",
    );
    const corrupt = JSON.parse(serializeSession(trace, source));
    corrupt.trace.events[0].seq = "invalid";
    await expect(parseSavedSession(JSON.stringify(corrupt))).rejects.toThrow("Invalid trace");
  });
});
