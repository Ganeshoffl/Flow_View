/**
 * Source with the executing line marked.
 *
 * Three signals, layered: the line running now, how many times each line has run, and — where a
 * branch was decided — the condition and which way control went. The last one is the difference
 * between watching a program and understanding it: "the loop ended" is an observation, "`i < 5` was
 * false, so the loop ended" is an explanation.
 *
 * Phase 1 replaces this with CodeMirror 6 for syntax highlighting. The structure here is what the
 * gate needs and what the real editor will slot into.
 */

import { useEffect, useMemo, useRef } from "react";

import type { Language } from "@flow-view/trace-schema";
import type { TraceStore } from "@flow-view/trace-store";
import { currentLocation } from "@flow-view/trace-store";

import { useTraceVersion } from "./useStore.js";
import { highlightLines } from "./highlight.js";

export interface CodePaneProps {
  readonly store: TraceStore;
  readonly source: readonly string[];
  /** Additional user files, keyed by the trace header's relative source path. */
  readonly sources?: Readonly<Record<string, readonly string[]>>;
  readonly language: Language;
  /** Called when a line is clicked, so a parent can seek. */
  readonly onSelectLine?: (line: number) => void;
}

export function CodePane({ store, source, sources, language, onSelectLine }: CodePaneProps) {
  const version = useTraceVersion(store);
  const location = currentLocation(store.state);
  const path = location?.path ?? store.getSession()?.entry.path ?? "";
  const displayedSource = sources ? (sources[path] ?? []) : source;
  const activeLine = location?.line;
  const activeRef = useRef<HTMLDivElement | null>(null);

  // Source-line history is indexed during trace ingestion, so rendering any playhead
  // touches only the lines in the source rather than every prior event.
  const lines = useMemo(() => store.lineHistoryAt(store.position, path), [store, version, path]);

  useEffect(() => {
    const line = activeRef.current;
    const scroller = line?.closest<HTMLElement>(".fv-code-body");
    if (!line || !scroller) return;
    const target = line.getBoundingClientRect();
    const viewport = scroller.getBoundingClientRect();
    // scrollIntoView also moves the parent grid on short screens, hiding the file explorer/title.
    if (target.top < viewport.top) scroller.scrollTop -= viewport.top - target.top;
    else if (target.bottom > viewport.bottom) scroller.scrollTop += target.bottom - viewport.bottom;
  }, [activeLine, path]);

  // Tokens per line. Depends only on the text and the language, not on the playhead, so stepping
  // through a program does not reparse it.
  const highlighted = useMemo(
    () => highlightLines(displayedSource.join("\n"), language),
    [displayedSource, language],
  );

  const maxVisits = Math.max(1, ...[...lines.values()].map((l) => l.visits));

  return (
    <div className="fv-pane fv-code">
      <div className="fv-pane-title">
        <span>{path || "source"}</span>
        <span className="fv-muted">{language}</span>
      </div>
      <div className="fv-code-body">
        {sources && displayedSource.length === 0 ?
          <p className="fv-empty">Source for {path} was not included in this session.</p> : null}
        {displayedSource.map((text, index) => {
          const line = index + 1;
          const info = lines.get(line);
          const isActive = line === activeLine;
          const heat = info ? Math.min(1, info.visits / maxVisits) : 0;
          return (
            <div
              key={line}
              ref={isActive ? activeRef : undefined}
              className={`fv-code-line${isActive ? " is-active" : ""}${info ? " is-visited" : ""}`}
              onClick={() => onSelectLine?.(line)}
              // Executed lines are tinted by visit count, so a hot loop body is visible at a glance.
              style={heat > 0 ? { ["--fv-heat" as string]: heat.toFixed(3) } : undefined}
            >
              <span className="fv-gutter" title={info ? `executed ${info.visits}×` : undefined}>
                {line}
              </span>
              <span className="fv-visits">{info && info.visits > 1 ? `${info.visits}×` : ""}</span>
              <code className="fv-code-text">
                {text
                  ? (highlighted[index] ?? [{ text, cls: "" }]).map((token, at) =>
                      token.cls ? (
                        <span key={at} className={token.cls}>
                          {token.text}
                        </span>
                      ) : (
                        token.text
                      ),
                    )
                  : " "}
              </code>
              {info?.branch ? (
                <span
                  className={`fv-branch is-${info.branch.outcome}`}
                  title={`${info.branch.expr} was ${
                    info.branch.outcome === "taken" ? "true, so this branch ran" : "false, so this branch was skipped"
                  }`}
                >
                  {info.branch.expr}
                  <span className="fv-branch-outcome">
                    {info.branch.outcome === "taken" ? "taken" : "skipped"}
                  </span>
                </span>
              ) : null}
            </div>
          );
        })}
      </div>
    </div>
  );
}
