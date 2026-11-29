import type { Language } from "@flow-view/trace-schema";

/** The server repeats these checks: browser-side validation is for immediate feedback only. */
export const MAX_MODULE_FILES = 32;
export const MAX_MODULE_BYTES = 256 * 1024;
export const MAX_MODULE_TOTAL = 1024 * 1024;
export const MAX_WORKSPACE_FILE_BYTES = 16 * MAX_MODULE_TOTAL;
const FORMAT = "flow_view/workspace@1";
const EXTENSIONS: Record<Language, readonly string[]> = {
  python: [".py"], javascript: [".js"], c: [".c", ".h"],
  cpp: [".cpp", ".cc", ".h", ".hpp"], java: [".java"],
};
const SEGMENT = /^[A-Za-z_][A-Za-z0-9_]*$/;
const bytes = (text: string) => new TextEncoder().encode(text).byteLength;

export const ENTRY_NAMES: Record<Language, string> = {
  python: "main.py", javascript: "main.js", c: "main.c", cpp: "main.cpp", java: "Main.java",
};

export interface SourceWorkspace {
  readonly language: Language;
  readonly source: string;
  readonly modules: Readonly<Record<string, string>>;
}

export function validateModulePath(language: Language, path: string): void {
  const parts = path.split("/");
  if (bytes(path) > 160 || path.includes("\\") || path.includes(":") ||
      parts.length < 2 || parts.length > 5 || parts[0] !== "MODULES" ||
      !parts.slice(1, -1).every((part) => SEGMENT.test(part))) {
    throw new Error(`Files must have a safe relative MODULES/ path: ${path}`);
  }
  const file = parts.at(-1)!;
  const dot = file.lastIndexOf(".");
  if (dot < 1 || !SEGMENT.test(file.slice(0, dot)) ||
      !EXTENSIONS[language].includes(file.slice(dot))) {
    throw new Error(`Unsupported MODULES source file for ${language}: ${path}`);
  }
}

export function validateModules(language: Language, input: unknown): Record<string, string> {
  if (!input || typeof input !== "object" || Array.isArray(input)) {
    throw new Error("MODULES must be a collection of source files.");
  }
  const entries = Object.entries(input as Record<string, unknown>);
  if (entries.length > MAX_MODULE_FILES) throw new Error(`MODULES allows at most ${MAX_MODULE_FILES} files.`);
  const result: Record<string, string> = {};
  const seen = new Set<string>();
  let total = 0;
  for (const [path, text] of entries) {
    validateModulePath(language, path);
    if (typeof text !== "string") throw new Error(`MODULES file is not text: ${path}`);
    const lower = path.toLowerCase();
    if (seen.has(lower)) throw new Error(`Duplicate MODULES file: ${path}`);
    seen.add(lower);
    const size = bytes(text);
    if (size > MAX_MODULE_BYTES) throw new Error(`MODULES file exceeds 256 KB: ${path}`);
    total += size;
    if (total > MAX_MODULE_TOTAL) throw new Error("MODULES exceeds 1 MB in total.");
    result[path] = text;
  }
  return result;
}

export function serializeWorkspace(workspace: SourceWorkspace): string {
  if (bytes(workspace.source) > MAX_MODULE_TOTAL) throw new Error("Main source exceeds 1 MB.");
  const modules = validateModules(workspace.language, workspace.modules);
  return JSON.stringify({ format: FORMAT, language: workspace.language, source: workspace.source, modules });
}

export function parseWorkspace(text: string): SourceWorkspace {
  if (bytes(text) > MAX_WORKSPACE_FILE_BYTES) throw new Error("The workspace file exceeds 16 MB.");
  let data: unknown;
  try { data = JSON.parse(text); } catch { throw new Error("The workspace is not valid JSON."); }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new Error("This is not a Flow_View workspace.");
  }
  const file = data as Record<string, unknown>;
  if (file.format !== FORMAT || typeof file.language !== "string" ||
      !Object.prototype.hasOwnProperty.call(EXTENSIONS, file.language) ||
      typeof file.source !== "string" || bytes(file.source) > MAX_MODULE_TOTAL) {
    throw new Error("Unsupported workspace format, language or main source.");
  }
  const language = file.language as Language;
  return { language, source: file.source, modules: validateModules(language, file.modules) };
}
