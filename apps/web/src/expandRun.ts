import { SCHEMA_ID, type Session, type Trace, type TraceEvent } from "@flow-view/trace-schema";
import type { RunOptions } from "./engine/types.js";
import { ServerEngine } from "./engine/serverEngine.js";
import { type FoldSelection, verifyExpansion } from "./expandTrace.js";

/** Re-run in a separate session; never mutate the recorded trace before verification succeeds. */
export function rerunExpanded(
  original: Trace,
  options: RunOptions,
  selection: FoldSelection,
  signal: AbortSignal,
): Promise<{ trace: Trace; first: number }> {
  if (signal.aborted) return Promise.reject(new Error("Expansion was cancelled."));
  const engine = new ServerEngine();
  let header: Session | undefined;
  const events: TraceEvent[] = [];
  let outstanding = 0;
  let inputTimer: ReturnType<typeof setTimeout> | undefined;
  return new Promise((resolve, reject) => {
    let settled = false;
    const cleanup = () => {
      if (inputTimer !== undefined) clearTimeout(inputTimer);
      signal.removeEventListener("abort", cancel);
      engine.dispose();
    };
    const fail = (message: string) => {
      if (settled) return;
      settled = true;
      cleanup();
      reject(new Error(message));
    };
    const cancel = () => fail("Expansion was cancelled.");
    signal.addEventListener("abort", cancel, { once: true });
    const complete = async () => {
      if (settled) return;
      try {
        if (!header) throw new Error("The expanded run sent no trace header.");
        const trace: Trace = { schema: SCHEMA_ID, session: header, events };
        const { validateTrace, checkTraceInvariants } = await import("@flow-view/trace-schema/validate");
        const shape = validateTrace(trace);
        if (!shape.valid) throw new Error(`Invalid expanded trace: ${shape.errors[0]?.message ?? "unknown error"}`);
        const invariants = checkTraceInvariants(trace);
        if (!invariants.valid) {
          throw new Error(`Inconsistent expanded trace: ${invariants.errors[0]?.message ?? "unknown error"}`);
        }
        const first = verifyExpansion(original, trace, selection);
        if (settled) return;
        settled = true;
        cleanup();
        resolve({ trace, first });
      } catch (error) {
        fail(error instanceof Error ? error.message : "Could not validate expanded detail.");
      }
    };
    void engine.run({ ...options, expand: selection }, {
      onSession(session, incomingSchema) {
        if (settled) return;
        if (incomingSchema !== SCHEMA_ID) fail("The expanded run uses an unsupported trace schema.");
        else header = session;
      },
      onEvents(batch) {
        if (settled) return;
        events.push(...batch);
        for (const event of batch) {
          if (event.t === "stdin_request") outstanding++;
          else if (event.t === "stdin_response") outstanding = Math.max(0, outstanding - 1);
        }
        if (outstanding > 0 && inputTimer === undefined) {
          inputTimer = setTimeout(() => fail("Recorded input did not satisfy the expanded run."), 5000);
        } else if (outstanding === 0 && inputTimer !== undefined) {
          clearTimeout(inputTimer);
          inputTimer = undefined;
        }
      },
      onStatus(status) { if (status === "complete") void complete(); },
      onError(message, detail) { fail([message, detail].filter(Boolean).join(" ")); },
    }).catch((error: unknown) => fail(error instanceof Error ? error.message : "Expansion failed."));
  });
}
