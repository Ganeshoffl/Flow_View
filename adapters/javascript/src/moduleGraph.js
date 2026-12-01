/* A bounded, in-memory ESM linker for explicitly supplied MODULES files.
 * This is a module loader, not a security sandbox: the existing Node process permissions and
 * server-side resource limits still define what a program can do. No import specifier reads disk.
 */

import { lstatSync, readFileSync, readdirSync } from "node:fs";
import { isBuiltin } from "node:module";
import { dirname, join, posix, resolve } from "node:path";
import vm from "node:vm";

import { RUNTIME, instrument } from "./instrument.js";

const { createContext, SourceTextModule, SyntheticModule } = vm;

const SEGMENT = /^[A-Za-z_][A-Za-z0-9_]*$/;
const MAX_FILES = 32;
const MAX_FILE_BYTES = 256 * 1024;
const MAX_TOTAL_BYTES = 1024 * 1024;

/** Read only the runner's prevalidated, adjacent MODULES tree (also safe for direct CLI invocations). */
export function loadModuleSources(entry, requestedDir) {
  const root = resolve(dirname(entry));
  const directory = resolve(requestedDir);
  if (directory !== join(root, "MODULES") || lstatSync(directory).isSymbolicLink()) {
    throw new Error("--modules-dir must be the MODULES directory beside the entry source");
  }
  const files = {};
  const seen = new Set();
  let total = 0;
  const visit = (folder, parts) => {
    for (const item of readdirSync(folder, { withFileTypes: true })) {
      if (item.isSymbolicLink()) throw new Error("MODULES cannot contain symlinks");
      const current = [...parts, item.name];
      const full = join(folder, item.name);
      if (item.isDirectory()) {
        if (!SEGMENT.test(item.name) || current.length > 3) {
          throw new Error(`Invalid MODULES directory: ${current.join("/")}`);
        }
        visit(full, current);
        continue;
      }
      if (!item.isFile() || !item.name.endsWith(".js") || !SEGMENT.test(item.name.slice(0, -3))) {
        throw new Error(`Unsupported MODULES source file: ${current.join("/")}`);
      }
      const path = `MODULES/${current.join("/")}`;
      if (Buffer.byteLength(path) > 160 || seen.has(path.toLowerCase()) || seen.size >= MAX_FILES) {
        throw new Error(`Duplicate, overlong or excessive MODULES source file: ${path}`);
      }
      seen.add(path.toLowerCase());
      const bytes = readFileSync(full);
      if (bytes.length > MAX_FILE_BYTES || (total += bytes.length) > MAX_TOTAL_BYTES) {
        throw new Error(`MODULES source exceeds its size limit: ${path}`);
      }
      files[path] = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
    }
  };
  visit(directory, []);
  return files;
}

/** Same global iteration identifiers across files, even when modules have loops of their own. */
export function prepareModuleGraph(entry, source, modules) {
  const sources = [[entry, source], ...Object.entries(modules).sort(([a], [b]) => a.localeCompare(b))];
  const prepared = new Map();
  let regionStart = 0;
  for (const [path, text] of sources) {
    let result;
    try {
      result = instrument(text, { path, regionStart });
    } catch (error) {
      throw new Error(`${path}: ${error.message}`);
    }
    regionStart = result.nextRegion;
    // A lexical per-file facade makes exported functions retain their file when called later.
    const facade = `const ${RUNTIME}=globalThis.${RUNTIME}.forFile(${JSON.stringify(path)});`;
    const enter = path === entry ? "" : `${RUNTIME}.enter("<module>",1,{});`;
    const leave = path === entry ? "" : `\n${RUNTIME}.leave();`;
    // A shebang is only valid at byte zero; the per-file facade occupies that position now.
    // Convert it to an equivalent comment without adding a line or changing the recorded source hash.
    const code = result.code.startsWith("#!") ? `//${result.code.slice(2)}` : result.code;
    prepared.set(path, `${facade}${enter}${code}${leave}`);
  }
  return { prepared };
}

const PROBES = ["line", "after", "jump", "returned", "branch", "loopEnter", "loopIter",
  "loopExit", "caught", "enter", "leave", "threw"];

/** Link only declared source files and Node built-ins; no package or network fallback. */
export async function evaluateModuleGraph(entry, prepared, tracer) {
  const facades = new Map();
  const runtime = {
    forFile(path) {
      if (!facades.has(path)) {
        facades.set(path, Object.fromEntries(PROBES.map((probe) => [probe, (...args) => {
          tracer.path = path;
          return tracer[probe](...args);
        }])));
      }
      return facades.get(path);
    },
  };
  const context = createContext({ console, prompt: globalThis.prompt, [RUNTIME]: runtime });
  const builtins = new Map();
  const modules = new Map([...prepared].map(([path, code]) => [path, new SourceTextModule(code, {
    context, identifier: path,
    importModuleDynamically() { throw new Error("Dynamic MODULES imports are not supported"); },
  })]));
  const main = modules.get(entry);
  await main.link(async (specifier, parent) => {
    if (isBuiltin(specifier)) {
      const name = specifier.startsWith("node:") ? specifier : `node:${specifier}`;
      if (!builtins.has(name)) {
        const namespace = await import(name);
        const names = Object.keys(namespace);
        builtins.set(name, new SyntheticModule(names, function () {
          for (const key of names) this.setExport(key, namespace[key]);
        }, { context, identifier: name }));
      }
      return builtins.get(name);
    }
    if (!specifier.startsWith("./") && !specifier.startsWith("../")) {
      throw new Error(`Only relative MODULES or Node built-in imports are supported: ${specifier} in ${parent.identifier}`);
    }
    const path = posix.normalize(posix.join(posix.dirname(parent.identifier), specifier));
    const linked = modules.get(path);
    if (!linked) throw new Error(`Cannot resolve ${specifier} from ${parent.identifier}`);
    return linked;
  });
  await main.evaluate();
}
