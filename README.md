# flow_view

**See what your code does while it runs.**

Paste a program, press run, and watch execution happen: the line currently executing, the call stack,
every variable as it changes, the objects on the heap and how they point at each other, and a
plain-English account of each step. Step forward, step *backward*, or play it like a video.

Supports **Python, JavaScript, C, C++ and Java**.

> **Status: work in progress.** Python, JavaScript, C, C++ and Java tracing work locally; JavaScript
> needs Node 20+, C/C++ need GCC/G++ and GDB, and Java needs JDK 11+. Built wheels include these
> adapters. Browser-only Lite is not implemented. See
> [the verified audit](PROJECT_AUDIT.md) and [task tracker](TASK_TRACKER.md).

---

## Why it exists

Most people learn what code *means* by reading it, and then have to guess what it *does*. A pointer
into freed memory, a loop that ends one iteration early, two variables that turn out to be the same
object — these are invisible in source text and obvious the moment you can see them.

flow_view makes them visible.

## Principles

- **Runs on your machine.** A local tool, not a service. Binds to localhost.
- **Works offline.** Fully functional with the network off, including air-gapped.
- **No API keys, no external calls, no LLM.** The narration is generated from the execution trace
  itself, deterministically. Nothing to sign up for, nothing to pay for.
- **Honest.** If a value cannot be read, it says so. If a guess about a data structure is uncertain,
  it says so, shows its evidence, and lets you correct it.

## Install and run it today

```sh
pip install 'flow-view[server]'
flow-view
```

That serves the interface and API from `127.0.0.1:7474` and opens a browser. Flow_View itself
makes no external requests after installation; code you choose to execute can still have its own
side effects, including network access where the platform cannot restrict it.

### Save and reopen a run

After a run finishes, choose **Save session** to download a `.fvtrace.json` file containing the
Universal Trace and the exact source code. Choose **Open session** to load it later: the file's trace,
structural invariants and every recorded source digest are checked before it is shown. Stepping or rewinding the saved
trace never runs the program again, and recorded stdin answers replay without prompts. Session files
stay on your machine; there is no account or upload service. The current browser import/export limit is
64 MB per file; larger sessions display an explicit warning. Treat imported source as untrusted and
never execute it unless you deliberately press **Run again**. A large file can pause the tab while
its trace is validated and indexed (a 19 MB, 100k-step import took ~4.5 s in headless Edge on Windows).

### Edit Python, JavaScript, C, C++ and Java MODULES files

The Run view has a **WORKSPACE / MODULES** explorer. Create or upload `.py`, `.js`, `.c`,
`.cpp`, `.cc`, `.h`, `.hpp` and `.java` source files, edit them in tabs, and use them from the main program.
Python example:

```python
# MODULES/calculations.py: def square(n): return n * n
from MODULES.calculations import square
print(square(5))
```

JavaScript example (include `.js` in relative import specifiers, as Node ESM does):

```javascript
// MODULES/calculations.js: export function square(n) { return n * n; }
import { square } from './MODULES/calculations.js';
console.log(square(5));
```

C compiles and links every supplied `.c` file; headers are resolved locally and may define functions:

```c
// MODULES/calculations.h: int square(int n);
// MODULES/calculations.c: #include "calculations.h"
//                        int square(int n) { return n*n; }
#include <stdio.h>
#include "MODULES/calculations.h"
int main(void) { printf("%d", square(5)); return 0; }
```

C++ compiles all supplied `.cpp` and `.cc` translation units with `-g -O0 -std=c++17`.
The main file includes `"MODULES/math.hpp"`; a module source in the same directory can include
`"math.hpp"`. Templates and inline class methods may live in the header, while non-inline methods
are linked from the module source. GDB steps and reports them under their own file paths.

Java compiles each supplied `.java` file alongside `Main.java`. For example, put
`package MODULES; public class Calculations { public static int square(int n) { return n*n; } }`
in `MODULES/Calculations.java`, then use `import MODULES.Calculations;` from `Main.java`.
Nested package directories work as well; JDI attributes module calls and steps to their source files.

Each run writes the files into a fresh temporary workspace and traces calls, lines, locals and
exceptions under their own source paths. Python supports nested packages, imports between modules
and ordinary standard-library imports without uploading standard-library files. JavaScript modules
support relative imports, named/default exports, re-exports, circular imports and Node built-ins
under the existing Node process permissions. The in-memory linker does **not** resolve bare
third-party packages or dynamic `import()`; no packages are installed automatically. Files must have
safe relative `MODULES/` paths: at most 32 files, 256 KB each, 1 MB total. Missing/invalid imports
are reported in the run. **Save workspace / Open workspace** use an editable `.fvworkspace.json` file;
they are distinct from **Save session / Open session**, which preserve a recorded, non-executing trace
and verify the SHA-256 of every bundled source before replay. The browser does not autosave unsaved
edits; use Save workspace before closing the tab. Java workspaces compile multiple `.java` files
with packages/imports, and JDI traces module calls, lines, variables, exceptions and input under
their recorded source paths. Compilation uses the installed JDK; source-file Java execution still
works without a workspace.

### Inspect a folded loop

For a completed **Python or JavaScript** run, move the playhead to a collapsed loop step and select
**Rerun to expand iterations**. After confirming, the local adapter reruns the **entire** program,
retaining at most 32 selected iterations in detail while folding the rest. This is not ordinary
playback: file and network side effects can happen again. Recorded input answers are reused; if the
new run requests different input, changes its output/final state/limit result, or omits an iteration,
its detail is rejected and the original trace remains untouched. **Collapse expanded detail** restores
the original playback. C, C++ and Java folds do not yet support on-demand expansion.

## Development checks

Install pnpm 10 and Python 3.10+, then build the web UI and bundled JavaScript adapter **before**
building a wheel (the wheel includes both assets):

```sh
pnpm install --frozen-lockfile
pnpm --filter @flow-view/web build
pnpm build:js
python -m pip install -e '.[server,dev]'
pnpm schema:check
python -m pytest packages/trace-schema/python/tests adapters/python/tests apps/server/tests conformance/tests
python conformance/runner.py
pnpm test
```

For the optional real-browser responsive gate, start `flow-view --no-browser` and run
`python scripts/verify-layout.py http://127.0.0.1:7474` with Python Playwright and Edge available.
It exercises all five adapters at five viewport sizes, deep stacks, input, fold expansion, saved
sessions and the Examples view. Pane scrolling is intentional on short desktop screens. With the same
local server running, `python scripts/verify-workspace.py http://127.0.0.1:7474` checks Python
MODULES editing, imports, source navigation, reverse replay, save/reopen and invalid paths in Edge.
`python scripts/verify-javascript-workspace.py http://127.0.0.1:7474` exercises relative imports,
file-aware playback, saved sessions and fold expansion in the same browser.
`python scripts/verify-c-workspace.py http://127.0.0.1:7474` exercises C compilation, header
resolution, module-frame navigation and saved-session replay.
`python scripts/verify-cpp-workspace.py http://127.0.0.1:7474` checks C++ template/header
traces, honest function-entry arguments, reversible playback and saved-session integrity.
`python scripts/verify-java-workspace.py http://127.0.0.1:7474` checks packaged imports,
module-to-module calls, source-aware JDI playback and both saved file formats on a phone viewport.

The development extra includes the HTTP client needed by recent Starlette TestClient releases. See
`PROJECT_AUDIT.md` for measured gates.

The `[server]` extra is not optional in practice — it carries FastAPI, uvicorn and a WebSocket
implementation, and every run streams over a WebSocket. The core package stays dependency-free so the
tracer can run unchanged inside Pyodide when the Lite profile lands.

The C/C++ adapters ship in the wheel but require GCC/G++ and GDB on PATH at runtime. Native memory
inspection is bounded; values GDB cannot read are marked unavailable rather than guessed. C++
`std::map` reports its observed size but currently marks entries unavailable. The Java JDI adapter
ships as source in the wheel and requires JDK 11+ to compile user programs and launch JDWP locally.
For Java, `memory_mb` caps the target JVM heap; Windows allows at least 512 MB separately for the
JDI debugger/compiler process, not a whole-process-tree quota.

**Do not bind it to a public interface.** flow_view runs the code you paste. `--host` exists for
running it on a machine you reach over a trusted network, and its best-effort guards (filesystem and
process restrictions where supported, plus POSIX resource limits) catch accidents, not attackers.
Node's permission model does **not** restrict JavaScript network access. On Windows a Job Object gives
the child a best-effort committed-memory limit and reaps descendants when the session closes;
assignment occurs after process creation, so this is
**not** a hostile-code sandbox. POSIX CPU/file/address-space rlimits are unavailable on Windows, and
the capabilities report what is supported, and each run header states which guards actually applied. Exposed publicly it is remote
code execution with a friendly interface.

### What actually works right now

| | |
|---|---|
| Python | local tracing, interactive stdin and reversible playback verified on Windows |
| JavaScript | local tracing, CRLF stdin and installed-wheel execution verified; requires Node 20+ |
| C | GCC/GDB tracing, pointers, arrays, structs, stdin and reversible playback verified on Windows; other OS pending |
| C++ | G++/GDB classes, constructors/destructors, pointers/references, vector/map visibility, exceptions, cin and replay verified on Windows; other OS pending |
| Java | JDK/JDI frames, arrays, objects, collections, exceptions, Scanner input, BST playback and wheel execution verified on Windows; Linux CI passed, macOS pending |
| Lite profile (no install, in-browser) | not yet — needs Pyodide and JavaScript workers |

The table below is the plan, not the present.

## Two ways to run it, eventually

|  | **Lite** | **Full** |
|---|---|---|
| Install | none — open it in a browser | `pip install 'flow-view[server]'` |
| Languages | Python, JavaScript | Python, JavaScript, C, C++, Java |
| Backend | none | local server on `127.0.0.1` |
| Offline | yes (PWA) | yes |
| For | learning, quick checks | everything, classrooms, real memory semantics |

Same interface, same visualizations. Only the execution engine differs.

C, C++ and Java need real debuggers (`gdb`, JDWP), so they require the Full profile.

## What you see

| View | Shows |
|---|---|
| **Code** | current line, lines already executed, which way each branch went and why |
| **Stack** | every frame with arguments and locals; recursion depth |
| **Variables** | current values, types, and what just changed |
| **Heap** | objects and references, drawn as what they actually are — arrays as cells, linked lists as chains, trees as trees, graphs as graphs |
| **Timeline** | the call tree over time; click to jump anywhere |
| **Narration** | *"`i < 5` was false, so the loop ended"* — one sentence per step |
| **Metrics** | comparisons, swaps, allocations, iterations; an O(n²) curve looks like one |

Data structures are **recognized automatically** from your code and from the live object graph — write
a class with a `next` field and it draws a linked list, without being told. When the guess is wrong,
you can override it, and a raw object view is always one click away.

## How it works

One idea carries the whole design: every language produces the same **Universal Trace** — a
language-agnostic stream of events describing what happened. Adapters produce it; visualizations
consume it. Neither knows the other exists.

```
Python · JavaScript · C/C++ · Java
                │
      Universal Trace (events)
                │
   Code · Stack · Variables · Heap · Timeline · Narration · Metrics
```

So a new language is one adapter and zero UI changes, and a new visualization is one renderer and zero
adapter changes.

Because every state change in the trace records what it overwrote, **stepping backward replays
recorded history rather than re-running your program** — which is what makes it instant, and safe for
programs with side effects.

## Documentation

- [Requirements](.kiro/specs/flow-view/requirements.md) — what it does and what it deliberately does not
- [Design](.kiro/specs/flow-view/design.md) — architecture, adapters, sandboxing, renderers
- [Trace schema](.kiro/specs/flow-view/trace-schema.md) — the contract everything depends on
- [Implementation plan](.kiro/specs/flow-view/tasks.md) — phases, each with a verification gate

## Not what it is

Not a debugger (no breakpoints, no editing state mid-run), not a profiler, not an online judge, not a
code editor. It does one thing: make a running program visible.

## License

MIT
