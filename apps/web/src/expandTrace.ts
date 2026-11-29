/** Validation for an explicitly re-run, selectively expanded loop trace. */

import type { Trace } from "@flow-view/trace-schema";
import { TraceStore } from "@flow-view/trace-store";

export interface FoldSelection {
  readonly region: number;
  readonly from_iter: number;
  readonly to_iter: number;
}

function terminal(trace: Trace): string {
  const store = new TraceStore();
  store.load(trace);
  store.fastForward();
  const state = store.state;
  const ordered = <K, V>(map: ReadonlyMap<K, V>) =>
    [...map.entries()].sort(([a], [b]) => String(a).localeCompare(String(b)));
  const roots = [...state.frames.values()].filter((frame) => frame.caller === undefined)
    .map((frame) => ({ func: frame.func, bindings: ordered(frame.bindings),
      returnValue: frame.returnValue, active: frame.active }));
  const objects = ordered(state.objects).map(([id, obj]) => ({ id, kind: obj.kind,
    type: obj.typeName, slots: ordered(obj.slots), order: obj.order,
    length: obj.length, freed: obj.freed }));
  const output = state.output.reduce<{ stream: string; text: string }[]>((chunks, item) => {
    const last = chunks[chunks.length - 1];
    if (last?.stream === item.stream) last.text += item.text;
    else chunks.push({ stream: item.stream, text: item.text });
    return chunks;
  }, []);
  return JSON.stringify({ status: state.status, exitCode: state.exitCode, roots, objects,
    loops: ordered(state.loops).map(([id, loop]) => ({ id, iteration: loop.iteration,
      active: loop.active, iterations: loop.iterations })), metrics: ordered(state.metrics), output,
    exceptions: state.exceptions.map(({ type, message, caught }) => ({ type, message, caught })),
    notes: state.notes.map(({ level, text }) => ({ level, text })) });
}

/** Returns the first selected loop event's index only when re-execution preserved the run. */
export function verifyExpansion(original: Trace, expanded: Trace, selected: FoldSelection): number {
  const sources = (trace: Trace) => JSON.stringify(trace.session.source_files
    .map(({ path, sha256 }) => ({ path, sha256 }))
    .sort((a, b) => a.path.localeCompare(b.path)));
  if (original.schema !== expanded.schema || original.session.language !== expanded.session.language ||
      sources(original) !== sources(expanded)) {
    throw new Error("The expanded run does not match every recorded source file or its language.");
  }
  const seen = new Map<number, number>();
  let first = -1;
  expanded.events.forEach((event, index) => {
    if (event.t === "loop_iter" && event.region === selected.region &&
        event.i >= selected.from_iter && event.i <= selected.to_iter) {
      seen.set(event.i, (seen.get(event.i) ?? 0) + 1);
      if (first < 0) first = index;
    }
    if (event.t === "collapse" && event.region === selected.region &&
        event.from_iter !== undefined && event.to_iter !== undefined &&
        event.from_iter <= selected.to_iter && event.to_iter >= selected.from_iter) {
      throw new Error("The requested iterations were still folded on re-execution.");
    }
  });
  for (let iteration = selected.from_iter; iteration <= selected.to_iter; iteration++) {
    if (seen.get(iteration) !== 1) {
      throw new Error(`Iteration ${iteration} was not recorded exactly once.`);
    }
  }
  if (terminal(original) !== terminal(expanded)) {
    throw new Error("Re-execution changed the final state, output or resource-limit result; the original trace is unchanged.");
  }
  return first;
}
