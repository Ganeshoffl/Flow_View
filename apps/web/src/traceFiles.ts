/** Portable, offline session files. The source is kept outside the universal trace contract: the
 * header intentionally holds only a digest, and importing a trace must verify that the bundled source
 * really is what the adapter traced before it can be highlighted beside recorded steps. */
import { SCHEMA_ID, type Trace } from "@flow-view/trace-schema";
import { validateModules } from "./workspace.js";

const FORMAT = "flow_view/session@1";
const MAX_FILE_BYTES = 64 * 1024 * 1024;

export interface SavedSession {
  readonly format: typeof FORMAT;
  readonly source: string;
  readonly modules?: Readonly<Record<string, string>>;
  readonly trace: Trace;
}

async function sourceDigest(source: string): Promise<string> {
  if (!globalThis.crypto?.subtle) {
    throw new Error("Source verification needs a secure browser context (localhost or HTTPS).");
  }
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(source));
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** Check an untrusted file before it is passed to TraceStore or shown as source code. */
export async function parseSavedSession(text: string): Promise<SavedSession> {
  if (new TextEncoder().encode(text).byteLength > MAX_FILE_BYTES) {
    throw new Error("The session exceeds the 64 MB import limit.");
  }
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    throw new Error("The session is not valid JSON.");
  }
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    throw new Error("The file is not a Flow_View session.");
  }
  const file = raw as Record<string, unknown>;
  if (file.format !== FORMAT || typeof file.source !== "string") {
    throw new Error("Unsupported Flow_View session format or missing source code.");
  }
  if (typeof file.trace !== "object" || file.trace === null || Array.isArray(file.trace)) {
    throw new Error("The session has no execution trace.");
  }
  const trace = file.trace as Trace;
  if (trace.schema !== SCHEMA_ID) {
    throw new Error("This trace schema is not supported by this version of Flow_View.");
  }
  const { validateTrace, checkTraceInvariants } = await import("@flow-view/trace-schema/validate");
  const shape = validateTrace(trace);
  if (!shape.valid) throw new Error(`Invalid trace: ${shape.errors[0]?.message ?? "unknown error"}`);
  const coherence = checkTraceInvariants(trace);
  if (!coherence.valid) {
    throw new Error(`Inconsistent trace: ${coherence.errors[0]?.message ?? "unknown error"}`);
  }
  const modules = file.modules === undefined ? {} : validateModules(trace.session.language, file.modules);
  const sources = new Map<string, string>([[trace.session.entry.path, file.source], ...Object.entries(modules)]);
  if (sources.size !== Object.keys(modules).length + 1) {
    throw new Error("The entry source cannot also be a MODULES file.");
  }
  const recorded = new Set<string>();
  for (const sourceFile of trace.session.source_files) {
    if (!sources.has(sourceFile.path)) {
      throw new Error(`The session does not include every recorded source file: ${sourceFile.path}.`);
    }
    if (recorded.has(sourceFile.path)) {
      throw new Error(`Duplicate recorded source file: ${sourceFile.path}.`);
    }
    recorded.add(sourceFile.path);
    if ((await sourceDigest(sources.get(sourceFile.path)!)) !== sourceFile.sha256) {
      throw new Error(`The saved source does not match ${sourceFile.path} in the trace.`);
    }
  }
  if (!recorded.has(trace.session.entry.path)) {
    throw new Error("The trace does not list its entry source file.");
  }
  if (recorded.size !== sources.size) {
    throw new Error("The session contains module files absent from the recorded trace.");
  }
  return { format: FORMAT, source: file.source, modules, trace };
}

export function serializeSession(trace: Trace, source: string,
  modules: Readonly<Record<string, string>> = {}): string {
  const saved: SavedSession = { format: FORMAT, source,
    modules: validateModules(trace.session.language, modules), trace };
  return JSON.stringify(saved);
}

export function sessionFileLimit(): number {
  return MAX_FILE_BYTES;
}
