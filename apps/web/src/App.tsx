/**
 * flow_view.
 *
 * Two modes over one set of views. **Run** traces a program you paste, through the local server.
 * **Examples** replays the fixture corpus with no server at all.
 *
 * Every pane below is identical in both modes, because none of them knows where a trace came from.
 * That is the trace format doing its job: when the JavaScript adapter lands, or Pyodide in a worker,
 * nothing here changes.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { FIXTURES, getFixture } from "@flow-view/trace-fixtures";
import {
  CodePane,
  HeapPane,
  MetricsPane,
  NarrationPane,
  OutputPane,
  PlaybackBar,
  StackPane,
  TimelinePane,
  VariablesPane,
  useTraceVersion,
} from "@flow-view/renderers";
import { TraceStore } from "@flow-view/trace-store";
import { STEPPABLE_EVENT_TYPES, type EventType, type Language, type Trace, type TraceEvent } from "@flow-view/trace-schema";

import { Editor } from "./Editor.js";
import { rerunExpanded } from "./expandRun.js";
import type { FoldSelection } from "./expandTrace.js";
import { RunControls } from "./RunControls.js";
import { parseSavedSession, serializeSession, sessionFileLimit } from "./traceFiles.js";
import { useLiveRun } from "./useLiveRun.js";
import { WorkspacePanel } from "./WorkspacePanel.js";
import { ENTRY_NAMES, MAX_MODULE_BYTES, MAX_WORKSPACE_FILE_BYTES, parseWorkspace,
  serializeWorkspace, validateModules, type SourceWorkspace } from "./workspace.js";

type Mode = "run" | "examples";
type FoldEvent = Extract<TraceEvent, { t: "collapse" }>;

/**
 * The program each language opens with.
 *
 * The same program in every language, deliberately: recursion, a loop, a list being built. Switching
 * language should show you the same idea in a different spelling rather than a different example, so the
 * thing you are comparing is the language and not the program.
 */
const STARTERS: Partial<Record<Language, string>> = {
  python: `def fact(n):
    if n <= 1:
        return 1
    return n * fact(n - 1)

values = []
for i in range(1, 6):
    values.append(fact(i))

print(values)
`,
  javascript: `function fact(n) {
  if (n <= 1) {
    return 1;
  }
  return n * fact(n - 1);
}

const values = [];
for (let i = 1; i < 6; i++) {
  values.push(fact(i));
}

console.log(values);
`,
};

const FALLBACK_STARTER = "";

export function App() {
  const [mode, setMode] = useState<Mode>("run");
  const [highlighted, setHighlighted] = useState<number | undefined>(undefined);

  return (
    <div className={`fv-app ${mode === "run" ? "is-run" : "is-examples"}`}>
      <header className="fv-header">
        <div className="fv-logo">
          flow<span>_</span>view
        </div>
        <span className="fv-tagline">See what your code does while it runs.</span>
        <div className="fv-header-spacer" />
        <div className="fv-modes" role="tablist" aria-label="Mode">
          <button
            type="button"
            role="tab"
            aria-selected={mode === "run"}
            className={mode === "run" ? "is-primary" : ""}
            onClick={() => setMode("run")}
          >
            Run your code
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "examples"}
            className={mode === "examples" ? "is-primary" : ""}
            onClick={() => setMode("examples")}
          >
            Examples
          </button>
        </div>
      </header>

      {mode === "run" ? (
        <LiveMode highlighted={highlighted} onHighlight={setHighlighted} />
      ) : (
        <ExampleMode highlighted={highlighted} onHighlight={setHighlighted} />
      )}
    </div>
  );
}

interface ModeProps {
  readonly highlighted: number | undefined;
  readonly onHighlight: (obj: number | undefined) => void;
}

function LiveMode({ highlighted, onHighlight }: ModeProps) {
  const live = useLiveRun();
  const [language, setLanguage] = useState<Language>("python");
  const [source, setSource] = useState(STARTERS.python ?? FALLBACK_STARTER);
  const [stdin, setStdin] = useState("");
  const [recordedSource, setRecordedSource] = useState("");
  const [recordedModules, setRecordedModules] = useState<Record<string, string>>({});
  const [workspaceFiles, setWorkspaceFiles] = useState<Partial<Record<Language, Record<string, string>>>>({});
  const currentModules = workspaceFiles[language] ?? {};
  const [activeFile, setActiveFile] = useState(ENTRY_NAMES.python);
  const [tabs, setTabs] = useState<string[]>([ENTRY_NAMES.python]);
  const [savedWorkspace, setSavedWorkspace] = useState<SourceWorkspace | undefined>({
    language: "python", source: STARTERS.python ?? FALLBACK_STARTER, modules: {},
  });
  const [sessionError, setSessionError] = useState<string | undefined>();
  const fileInput = useRef<HTMLInputElement>(null);
  const workspaceInput = useRef<HTMLInputElement>(null);
  const moduleRevision = useRef(0);
  const [originalTrace, setOriginalTrace] = useState<Trace | undefined>();
  const [originalStep, setOriginalStep] = useState(0);
  const [expanding, setExpanding] = useState(false);
  const expansionAbort = useRef<AbortController | null>(null);

  useEffect(() => () => {
    const pending = expansionAbort.current;
    expansionAbort.current = null;
    pending?.abort();
  }, []);
  const cancelExpansion = useCallback(() => {
    expansionAbort.current?.abort();
    expansionAbort.current = null;
    setExpanding(false);
  }, []);

  // The language of the trace being *shown*, which is not necessarily the one selected: switching the
  // selector while a JavaScript run is on screen must not relabel it as Python and re-highlight it with the
  // wrong grammar. The trace says what it is.
  const tracedLanguage = (live.store.getSession()?.language as Language | undefined) ?? language;

  /**
   * Switching language replaces the program, but only when it has not been touched.
   *
   * Discarding someone's work because they browsed the dropdown would be unforgivable; leaving Python source
   * in the box after choosing JavaScript is merely unhelpful. So the starter is swapped when the editor still
   * holds a starter, and left alone otherwise.
   */
  const chooseLanguage = useCallback(
    (next: Language) => {
      moduleRevision.current++;
      setLanguage(next);
      setActiveFile(ENTRY_NAMES[next]);
      setTabs([ENTRY_NAMES[next]]);
      const starters = Object.values(STARTERS);
      if (starters.includes(source)) {
        setSource(STARTERS[next] ?? FALLBACK_STARTER);
      }
    },
    [source],
  );

  // Which of the editor and the traced code occupies the left pane.
  //
  // Running used to replace the editor permanently, so after one run the only way to change the
  // program was to reload the page. Editing what you just watched is the whole loop.
  const [editing, setEditing] = useState(true);

  const selectFile = useCallback((path: string) => {
    if (path !== ENTRY_NAMES[language] && !Object.prototype.hasOwnProperty.call(currentModules, path)) return;
    setActiveFile(path);
    setTabs((previous) => previous.includes(path) ? previous : [...previous, path]);
    setEditing(true);
  }, [language, currentModules]);

  const changeFile = useCallback((text: string) => {
    if (activeFile === ENTRY_NAMES[language]) setSource(text);
    else {
      moduleRevision.current++;
      setWorkspaceFiles((previous) => ({ ...previous,
        [language]: { ...previous[language], [activeFile]: text },
      }));
    }
  }, [activeFile, language]);

  const createFile = useCallback((path: string) => {
    try {
      if (Object.keys(currentModules).some((existing) => existing.toLowerCase() === path.toLowerCase())) {
        throw new Error(`MODULES already contains ${path}.`);
      }
      const modules = validateModules(language, { ...currentModules, [path]: "" });
      moduleRevision.current++;
      setWorkspaceFiles((previous) => ({ ...previous, [language]: modules }));
      setActiveFile(path);
      setEditing(true);
      setTabs((previous) => previous.includes(path) ? previous : [...previous, path]);
      setSessionError(undefined);
    } catch (error) {
      setSessionError(error instanceof Error ? error.message : "Could not create the module.");
    }
  }, [currentModules, language]);

  const renameFile = useCallback((oldPath: string, newPath: string) => {
    try {
      if (!Object.prototype.hasOwnProperty.call(currentModules, oldPath)) return;
      if (Object.keys(currentModules).some((path) => path !== oldPath &&
          path.toLowerCase() === newPath.toLowerCase())) throw new Error(`${newPath} already exists.`);
      const next = { ...currentModules };
      const content = next[oldPath]!;
      delete next[oldPath];
      next[newPath] = content;
      const modules = validateModules(language, next);
      moduleRevision.current++;
      setWorkspaceFiles((previous) => ({ ...previous, [language]: modules }));
      setActiveFile((path) => path === oldPath ? newPath : path);
      setTabs((previous) => previous.map((path) => path === oldPath ? newPath : path));
      setSessionError(undefined);
    } catch (error) {
      setSessionError(error instanceof Error ? error.message : "Could not rename the module.");
    }
  }, [currentModules, language]);

  const deleteFile = useCallback((path: string) => {
    const next = { ...currentModules };
    delete next[path];
    moduleRevision.current++;
    setWorkspaceFiles((previous) => ({ ...previous, [language]: next }));
    setTabs((previous) => previous.filter((item) => item !== path));
    if (activeFile === path) setActiveFile(ENTRY_NAMES[language]);
    setSessionError(undefined);
  }, [activeFile, currentModules, language]);

  const uploadFiles = useCallback(async (files: FileList) => {
    const revision = moduleRevision.current;
    try {
      const next = { ...currentModules };
      for (const file of Array.from(files)) {
        const path = `MODULES/${file.name}`;
        if (file.size > MAX_MODULE_BYTES) throw new Error(`${file.name} exceeds the 256 KB source limit.`);
        if (Object.keys(next).some((existing) => existing.toLowerCase() === path.toLowerCase())) {
          throw new Error(`MODULES already contains ${path}.`);
        }
        next[path] = await file.text();
      }
      const modules = validateModules(language, next);
      if (moduleRevision.current !== revision) {
        throw new Error("MODULES changed during upload; retry to preserve your edits.");
      }
      moduleRevision.current++;
      setWorkspaceFiles((previous) => ({ ...previous, [language]: modules }));
      setSessionError(undefined);
    } catch (error) {
      setSessionError(error instanceof Error ? error.message : "Could not upload the module files.");
    }
  }, [currentModules, language]);

  const dirtyFiles = new Set<string>();
  const savedModules = savedWorkspace?.language === language ? savedWorkspace.modules : {};
  if (savedWorkspace?.language !== language || savedWorkspace.source !== source) {
    dirtyFiles.add(ENTRY_NAMES[language]);
  }
  for (const [path, text] of Object.entries(currentModules)) {
    if (savedModules[path] !== text) dirtyFiles.add(path);
  }
  const workspaceDirty = dirtyFiles.size > 0 ||
    Object.keys(savedModules).some((path) => !Object.prototype.hasOwnProperty.call(currentModules, path));

  const saveWorkspace = useCallback(() => {
    try {
      const workspace: SourceWorkspace = { language, source, modules: { ...currentModules } };
      const blob = new Blob([serializeWorkspace(workspace)], { type: "application/json" });
      if (blob.size > MAX_WORKSPACE_FILE_BYTES) throw new Error("The workspace exceeds 16 MB.");
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `flow-view-${language}.fvworkspace.json`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
      setSavedWorkspace(workspace);
      setSessionError(undefined);
    } catch (error) {
      setSessionError(error instanceof Error ? error.message : "Could not save the workspace.");
    }
  }, [language, source, currentModules]);

  const openWorkspace = useCallback(async (file: File) => {
    cancelExpansion();
    try {
      if (file.size > MAX_WORKSPACE_FILE_BYTES) throw new Error("The workspace exceeds 16 MB.");
      const workspace = parseWorkspace(await file.text());
      cancelExpansion();
      setLanguage(workspace.language);
      setSource(workspace.source);
      moduleRevision.current++;
      setWorkspaceFiles((previous) => ({ ...previous, [workspace.language]: { ...workspace.modules } }));
      setSavedWorkspace(workspace);
      setActiveFile(ENTRY_NAMES[workspace.language]);
      setTabs([ENTRY_NAMES[workspace.language]]);
      setEditing(true);
      setSessionError(undefined);
    } catch (error) {
      setSessionError(error instanceof Error ? error.message : "Could not open the workspace.");
    }
  }, [cancelExpansion]);

  const run = useCallback(() => {
    let modules: Record<string, string>;
    try {
      modules = validateModules(language, currentModules);
      if (Object.keys(modules).length && !["python", "javascript", "c", "cpp", "java"].includes(language)) {
        throw new Error(`${language} MODULES execution is not available yet; the files remain editable.`);
      }
    } catch (error) {
      setSessionError(error instanceof Error ? error.message : "Invalid MODULES files.");
      return;
    }
    cancelExpansion();
    setOriginalTrace(undefined);
    setEditing(false);
    setRecordedSource(source);
    setRecordedModules(modules);
    setSessionError(undefined);
    live.run({
      source,
      modules,
      language,
      stdin: stdin.trim() ? stdin : undefined,
    });
  }, [cancelExpansion, live, source, language, stdin, currentModules]);

  const saveSession = useCallback(() => {
    const trace = live.exportTrace();
    if (!trace) return;
    const blob = new Blob([serializeSession(trace, recordedSource, recordedModules)], { type: "application/json" });
    if (blob.size > sessionFileLimit()) {
      setSessionError("This session is too large to save as a 64 MB portable file.");
      return;
    }
    setSessionError(undefined);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `flow-view-${trace.session.id}.fvtrace.json`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
  }, [live, recordedSource, recordedModules]);

  const openSession = useCallback(async (file: File) => {
    // An in-flight rerun must not import its result while the chosen file is being parsed.
    cancelExpansion();
    try {
      if (file.size > sessionFileLimit()) throw new Error("The session exceeds the 64 MB import limit.");
      const saved = await parseSavedSession(await file.text());
      cancelExpansion();
      setOriginalTrace(undefined);
      live.importTrace(saved.trace);
      setSource(saved.source);
      setRecordedSource(saved.source);
      const modules = { ...saved.modules };
      const nextLanguage = saved.trace.session.language as Language;
      setRecordedModules(modules);
      moduleRevision.current++;
      setWorkspaceFiles((previous) => ({ ...previous, [nextLanguage]: modules }));
      setSavedWorkspace({ language: nextLanguage, source: saved.source, modules });
      setLanguage(nextLanguage);
      setActiveFile(ENTRY_NAMES[nextLanguage]);
      setTabs([ENTRY_NAMES[nextLanguage]]);
      setEditing(false);
      setSessionError(undefined);
      onHighlight(undefined);
    } catch (error) {
      setSessionError(error instanceof Error ? error.message : "Could not open this session.");
    }
  }, [cancelExpansion, live, onHighlight]);

  const expandFold = useCallback(async (fold: FoldEvent) => {
    if (expansionAbort.current || fold.from_iter === undefined || fold.to_iter === undefined) return;
    const base = originalTrace ?? live.exportTrace();
    if (!base || !recordedSource || !live.store.isComplete) {
      setSessionError("A completed run with its source is needed to expand a fold.");
      return;
    }
    if (!window.confirm("Expansion reruns the entire program. File and network side effects may repeat. Continue?")) {
      return;
    }
    const selection: FoldSelection = {
      region: fold.region,
      from_iter: fold.from_iter,
      to_iter: Math.min(fold.to_iter, fold.from_iter + 31),
    };
    const answers = base.events.filter((event) => event.t === "stdin_response")
      .map((event) => event.text);
    const abort = new AbortController();
    expansionAbort.current = abort;
    setExpanding(true);
    setSessionError(undefined);
    try {
      const { trace, first } = await rerunExpanded(base, {
        source: recordedSource,
        modules: recordedModules,
        language: base.session.language,
        stdin: answers.length ? `${answers.join("\n")}\n` : undefined,
        limits: base.session.limits,
      }, selection, abort.signal);
      if (abort.signal.aborted) return;
      if (!originalTrace) {
        setOriginalTrace(base);
        setOriginalStep(fold.step ?? 0);
      }
      live.importTrace(trace);
      const next = trace.events.slice(first + 1).find((event) => event.step !== undefined);
      if (next?.step !== undefined) live.store.seekStep(next.step);
      onHighlight(undefined);
    } catch (error) {
      if (!abort.signal.aborted) {
        setSessionError(error instanceof Error ? error.message : "Could not expand the selected iterations.");
      }
    } finally {
      if (expansionAbort.current === abort) {
        expansionAbort.current = null;
        setExpanding(false);
      }
    }
  }, [originalTrace, live, recordedSource, recordedModules, onHighlight]);

  const collapseDetail = useCallback(() => {
    if (!originalTrace) return;
    cancelExpansion();
    live.importTrace(originalTrace);
    live.store.seekStep(originalStep);
    setOriginalTrace(undefined);
    setSessionError(undefined);
    onHighlight(undefined);
  }, [cancelExpansion, live, onHighlight, originalStep, originalTrace]);

  // The code pane shows the source the *running* trace belongs to, not whatever has been typed
  // since. Highlighting line 4 of a program the user has edited underneath would point at the wrong
  // code entirely.
  const tracedSource = useMemo(() => {
    if (!live.session) return source.split("\n");
    return live.store.getSession()
      ? sourceOfRun(live.store, recordedSource)
      : source.split("\n");
  }, [live.session, live.store, recordedSource, source]);
  const tracedSources = useMemo(() => {
    const session = live.store.getSession();
    if (!session) return undefined;
    const contents: Record<string, string> = { [session.entry.path]: recordedSource, ...recordedModules };
    return Object.fromEntries(session.source_files.flatMap((item) => {
      const text = contents[item.path];
      if (text === undefined) return [];
      const lines = text.split("\n");
      return [[item.path, item.line_count > 0 ? lines.slice(0, item.line_count) : lines]];
    })) as Record<string, string[]>;
  }, [live.session, live.store, recordedSource, recordedModules]);

  const started = live.status !== "idle" && live.session !== undefined;
  const showingCode = started && !editing;

  return (
    <>
      <RunControls
        live={live}
        onRun={run}
        language={language}
        onLanguageChange={chooseLanguage}
        stdin={stdin}
        onStdinChange={setStdin}
        editing={editing}
        canToggleEditing={started}
        onToggleEditing={() => setEditing((value) => !value)}
      />
      <div className="fv-picker" aria-label="Session files">
        <button type="button" onClick={saveSession} disabled={!live.store.isComplete}>
          Save session
        </button>
        <button
          type="button"
          onClick={() => fileInput.current?.click()}
          disabled={live.status === "running" || live.status === "starting" || live.status === "awaiting-input"}
        >
          Open session
        </button>
        <input
          ref={fileInput}
          type="file"
          hidden
          accept=".json,.fvtrace"
          aria-label="Select a Flow_View session"
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file) void openSession(file);
          }}
        />
        <button type="button" onClick={saveWorkspace}>Save workspace</button>
        <button type="button" onClick={() => workspaceInput.current?.click()}
          disabled={live.status === "running" || live.status === "starting" || live.status === "awaiting-input"}>
          Open workspace
        </button>
        <input ref={workspaceInput} type="file" hidden accept=".json,.fvworkspace"
          aria-label="Select a Flow_View workspace"
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file) void openWorkspace(file);
          }} />
        {started ? (
          <FoldControls
            store={live.store}
            language={tracedLanguage}
            expanded={originalTrace !== undefined}
            busy={expanding}
            onExpand={expandFold}
            onCollapse={collapseDetail}
          />
        ) : null}
        {sessionError ? <span role="alert" className="fv-note is-warn">{sessionError}</span> : null}
      </div>

      <main className="fv-main">
        <div className="fv-area is-code">
          <WorkspacePanel language={language} modules={currentModules} active={activeFile} tabs={tabs}
            dirty={workspaceDirty} dirtyFiles={dirtyFiles} editing={!showingCode}
            onSelect={selectFile}
            onCloseTab={(path) => {
              setTabs((previous) => previous.filter((item) => item !== path));
              if (activeFile === path) setActiveFile(ENTRY_NAMES[language]);
            }}
            onCreate={createFile} onRename={renameFile} onDelete={deleteFile}
            onUpload={(files) => { void uploadFiles(files); }}>
            {showingCode ? (
              <CodePane store={live.store} source={tracedSource} sources={tracedSources}
                language={tracedLanguage} />
            ) : (
              <Editor
                key={`${language}:${activeFile}`}
                value={activeFile === ENTRY_NAMES[language] ? source : currentModules[activeFile] ?? ""}
                language={language}
                onChange={changeFile}
                onRun={run}
                disabled={live.status === "running"}
              />
            )}
          </WorkspacePanel>
        </div>
        <div className="fv-area is-stack">
          <StackPane store={live.store} language={tracedLanguage} />
        </div>
        <div className="fv-area is-vars">
          <VariablesPane
            store={live.store}
            language={tracedLanguage}
            highlightedObject={highlighted}
            onHighlightObject={onHighlight}
          />
        </div>
        <div className="fv-area is-heap">
          <HeapPane
            store={live.store}
            language={tracedLanguage}
            highlightedObject={highlighted}
            onHighlightObject={onHighlight}
          />
        </div>
        <div className="fv-area is-narration">
          <NarrationPane store={live.store} language={tracedLanguage} />
        </div>
        <div className="fv-area is-side">
          <OutputPane store={live.store} />
          <MetricsPane store={live.store} />
        </div>
        <div className="fv-area is-timeline">
          <TimelinePane store={live.store} language={tracedLanguage} />
        </div>
      </main>
    </>
  );
}

function FoldControls({ store, language, expanded, busy, onExpand, onCollapse }: {
  readonly store: TraceStore;
  readonly language: Language;
  readonly expanded: boolean;
  readonly busy: boolean;
  readonly onExpand: (fold: FoldEvent) => void;
  readonly onCollapse: () => void;
}) {
  useTraceVersion(store);
  let fold: FoldEvent | undefined;
  for (let index = store.position - 1; index >= 0; index--) {
    const event = store.eventAt(index);
    if (!event) break;
    if (STEPPABLE_EVENT_TYPES.has(event.t as EventType)) {
      if (event.t === "collapse") fold = event;
      break;
    }
  }
  const selectable = fold?.from_iter !== undefined && fold.to_iter !== undefined;
  const supported = language === "python" || language === "javascript";
  return (
    <>
      {expanded ? <button type="button" onClick={onCollapse} disabled={busy}>Collapse expanded detail</button> : null}
      {selectable && supported && fold ? (
        <button type="button" disabled={busy || !store.isComplete} onClick={() => onExpand(fold!)}
          title="Rerun the program to inspect up to 32 recorded iterations; side effects may repeat">
          {busy ? "Re-running detail…" : "Rerun to expand iterations"}
        </button>
      ) : selectable && !supported ? (
        <span className="fv-muted">Expansion is not available for this native adapter.</span>
      ) : null}
      {busy && !selectable ? <span className="fv-muted" aria-live="polite">Re-running detail…</span> : null}
    </>
  );
}

/** The source as the running trace recorded it, falling back to the editor's text. */
function sourceOfRun(store: TraceStore, fallback: string): string[] {
  const session = store.getSession();
  const lineCount = session?.source_files?.[0]?.line_count ?? 0;
  const lines = fallback.split("\n");
  // The header carries a line count and a digest rather than the text itself, so the editor's
  // content is the only copy available. Trimming to the recorded length keeps them aligned when the
  // user has since typed more.
  return lineCount > 0 ? lines.slice(0, Math.max(lineCount, 1)) : lines;
}

function ExampleMode({ highlighted, onHighlight }: ModeProps) {
  const [fixtureId, setFixtureId] = useState<string>(FIXTURES[0]?.id ?? "assignment");
  const fixture = getFixture(fixtureId);

  // A fresh store per fixture. Reusing one would carry the previous trace's undo journal across,
  // which is the sort of leak that produces a bug nobody can reproduce.
  const store = useMemo(() => {
    const created = new TraceStore();
    created.load(fixture.build());
    return created;
  }, [fixture]);

  const seekToLine = useCallback(
    (line: number) => {
      for (let i = 0; i < store.eventCount; i++) {
        const event = store.eventAt(i);
        if (event?.t === "step_line" && event.line === line) {
          store.seekEvent(i + 1);
          return;
        }
      }
    },
    [store],
  );

  return (
    <>
      <div>
        <div className="fv-picker">
          <label htmlFor="fixture">Example</label>
          <select
            id="fixture"
            value={fixtureId}
            onChange={(event) => {
              setFixtureId(event.target.value);
              onHighlight(undefined);
            }}
          >
            {FIXTURES.map((f) => (
              <option key={f.id} value={f.id}>
                {f.title} · {f.language}
              </option>
            ))}
          </select>
          <span className="fv-fixture-summary">{fixture.summary}</span>
        </div>
        <PlaybackBar store={store} />
      </div>

      <main className="fv-main">
        <div className="fv-area is-code">
          <CodePane
            store={store}
            source={fixture.source}
            language={fixture.language}
            onSelectLine={seekToLine}
          />
        </div>
        <div className="fv-area is-stack">
          <StackPane store={store} language={fixture.language} />
        </div>
        <div className="fv-area is-vars">
          <VariablesPane
            store={store}
            language={fixture.language}
            highlightedObject={highlighted}
            onHighlightObject={onHighlight}
          />
        </div>
        <div className="fv-area is-heap">
          <HeapPane
            store={store}
            language={fixture.language}
            highlightedObject={highlighted}
            onHighlightObject={onHighlight}
          />
        </div>
        <div className="fv-area is-narration">
          <NarrationPane store={store} language={fixture.language} />
        </div>
        <div className="fv-area is-side">
          <OutputPane store={store} />
          <MetricsPane store={store} />
        </div>
        <div className="fv-area is-timeline">
          <TimelinePane store={store} language={fixture.language} />
        </div>
      </main>
    </>
  );
}
