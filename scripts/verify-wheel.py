"""Smoke-test installed adapters and MODULES workspaces outside the checkout."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

if len(sys.argv) != 2:
    raise SystemExit("usage: verify-wheel.py <installed-wheel-site-directory>")

site = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(site))

from fastapi.testclient import TestClient  # noqa: E402
from flow_view_schema import check_trace_invariants, validate_trace  # noqa: E402
from flow_view_server.app import create_app  # noqa: E402
from flow_view_server.runner import c_adapter_cli, java_adapter_source, javascript_adapter_root  # noqa: E402

root = javascript_adapter_root()
assert root == site / "flow_view_server" / "js", root

with TestClient(create_app()) as client:
    session = client.post("/api/session").json()
    with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
        socket.send_json({
            "type": "run",
            "language": "javascript",
            "source": "const x = prompt('Name?');\nconst y = prompt('Age?');\nconsole.log(x, y);\n",
            "stdin": "Ada\r\n36\r\n",
        })
        header = None
        events = []
        for _ in range(4000):
            message = socket.receive_json()
            if message["type"] == "session":
                header = message
            elif message["type"] == "events":
                events.extend(message["events"])
            elif message["type"] == "error":
                raise AssertionError(message)
            elif message["type"] == "complete":
                break
        else:
            raise AssertionError("JavaScript run never completed")

assert header is not None
trace = {"schema": header["schema"], "session": header["session"], "events": events}
assert validate_trace(trace).valid
assert check_trace_invariants(trace).valid
assert [event["text"] for event in events if event["t"] == "stdin_response"] == ["Ada", "36"]
assert "".join(event["text"] for event in events if event["t"] == "stdout") == "Ada 36\n"
assert events[-1]["t"] == "run_end" and events[-1]["status"] == "ok"
print("Installed wheel: JavaScript tracing, CRLF stdin, and trace invariants passed")

# Exercise the installed (not checkout) Python and bundled Node CLIs with a selected folded window.
# A wheel can contain an older CLI even when source-tree expansion tests all pass.
with TestClient(create_app()) as client:
    for language, source in (
        ("python", "total = 0\nfor i in range(120):\n    total += i\nprint(total)\n"),
        ("javascript", "let total = 0; for (let i = 0; i < 120; i++) { total += i; }\n"
         "console.log(total);\n"),
    ):
        def trace_run(expand=None):
            session = client.post("/api/session").json()
            with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
                socket.send_json({"type": "run", "language": language, "source": source, "expand": expand})
                header, recorded = None, []
                for _ in range(4000):
                    message = socket.receive_json()
                    if message["type"] == "session":
                        header = message
                    elif message["type"] == "events":
                        recorded.extend(message["events"])
                    elif message["type"] == "error":
                        raise AssertionError(message)
                    elif message["type"] == "complete":
                        break
                else:
                    raise AssertionError(f"{language} expansion run never completed")
            assert header is not None
            trace = {"schema": header["schema"], "session": header["session"], "events": recorded}
            assert validate_trace(trace).valid and check_trace_invariants(trace).valid
            return recorded

        original = trace_run()
        fold = next(event for event in original if event["t"] == "collapse")
        first = fold["from_iter"] + 5
        selected = {"region": fold["region"], "from_iter": first, "to_iter": first + 3}
        expanded = trace_run(selected)
        assert [event["i"] for event in expanded if event["t"] == "loop_iter"
                and event["region"] == fold["region"] and first <= event["i"] <= first + 3] == list(range(first, first + 4))
        assert "".join(event["text"] for event in original if event["t"] == "stdout") == "7140\n"
        assert "".join(event["text"] for event in expanded if event["t"] == "stdout") == "7140\n"
        print(f"Installed wheel: {language} selective expansion passed")

with TestClient(create_app()) as client:
    session = client.post("/api/session").json()
    with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
        socket.send_json({
            "type": "run", "language": "python",
            "source": "from MODULES.calculations import square\nprint(square(5))\n",
            "modules": {"MODULES/calculations.py": "def square(n):\n    return n * n\n"},
        })
        header, events = None, []
        for _ in range(4000):
            message = socket.receive_json()
            if message["type"] == "session":
                header = message
            elif message["type"] == "events":
                events.extend(message["events"])
            elif message["type"] == "error":
                raise AssertionError(message)
            elif message["type"] == "complete":
                break
        else:
            raise AssertionError("Python MODULES run never completed")
    assert header is not None
    trace = {"schema": header["schema"], "session": header["session"], "events": events}
    assert validate_trace(trace).valid and check_trace_invariants(trace).valid
    assert {item["path"] for item in header["session"]["source_files"]} == {
        "main.py", "MODULES/calculations.py"
    }
    assert any(event["t"] == "step_line" and event["path"] == "MODULES/calculations.py"
               for event in events)
    assert "".join(event["text"] for event in events if event["t"] == "stdout") == "25\n"
    print("Installed wheel: Python MODULES import and source-aware tracing passed")

with TestClient(create_app()) as client:
    session = client.post("/api/session").json()
    with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
        socket.send_json({
            "type": "run", "language": "javascript",
            "source": "import {square} from './MODULES/helpers.js';\nconsole.log(square(5));\n",
            "modules": {
                "MODULES/helpers.js": "export {square} from './nested/calculations.js';\n",
                "MODULES/nested/calculations.js": "export function square(n) { return n * n; }\n",
            },
        })
        header, events = None, []
        for _ in range(4000):
            message = socket.receive_json()
            if message["type"] == "session":
                header = message
            elif message["type"] == "events":
                events.extend(message["events"])
            elif message["type"] == "error":
                raise AssertionError(message)
            elif message["type"] == "complete":
                break
        else:
            raise AssertionError("JavaScript MODULES run never completed")
    assert header is not None
    trace = {"schema": header["schema"], "session": header["session"], "events": events}
    assert validate_trace(trace).valid and check_trace_invariants(trace).valid
    assert {item["path"] for item in header["session"]["source_files"]} == {
        "main.js", "MODULES/helpers.js", "MODULES/nested/calculations.js"
    }
    assert any(event["t"] == "frame_push" and event.get("path") == "MODULES/nested/calculations.js"
               and event["func"] == "square" for event in events)
    assert "".join(event["text"] for event in events if event["t"] == "stdout") == "25\n"
    print("Installed wheel: JavaScript MODULES relative imports and traced module frames passed")

assert c_adapter_cli() == site / "flow_view_native" / "cli.py"
if shutil.which("gcc") and shutil.which("gdb"):
    with TestClient(create_app()) as client:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({"type": "run", "language": "c", "stdin": "21\n", "source":
                              '#include <stdio.h>\nint main(void){\nint n=0;\n'
                              'scanf("%d",&n);\nprintf("%d",n*2);\nreturn 0;\n}\n'})
            header = None
            events = []
            for _ in range(4000):
                message = socket.receive_json()
                if message["type"] == "session":
                    header = message
                elif message["type"] == "events":
                    events.extend(message["events"])
                elif message["type"] == "error":
                    raise AssertionError(message)
                elif message["type"] == "complete":
                    break
            else:
                raise AssertionError("C run never completed")
    assert header is not None
    trace = {"schema": header["schema"], "session": header["session"], "events": events}
    assert validate_trace(trace).valid
    assert check_trace_invariants(trace).valid
    assert [event["text"] for event in events if event["t"] == "stdin_response"] == ["21"]
    assert "".join(event["text"] for event in events if event["t"] == "stdout") == "42"
    assert events[-1]["t"] == "run_end" and events[-1]["status"] == "ok"
    print("Installed wheel: C tracing, stdin, and trace invariants passed")

    with TestClient(create_app()) as client:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({"type": "run", "language": "c",
                              "source": ('#include <stdio.h>\n#include "MODULES/square.h"\n'
                                         'int main(void) { printf("%d",square(5)); return 0; }\n'),
                              "modules": {
                                  "MODULES/square.h": "int square(int n);\n",
                                  "MODULES/square.c": ('#include "square.h"\nint square(int n) {\n'
                                                       ' int result=n*n;\n return result;\n}\n'),
                              }})
            header, events = None, []
            for _ in range(4000):
                message = socket.receive_json()
                if message["type"] == "session":
                    header = message
                elif message["type"] == "events":
                    events.extend(message["events"])
                elif message["type"] == "error":
                    raise AssertionError(message)
                elif message["type"] == "complete":
                    break
            else:
                raise AssertionError("C MODULES run never completed")
        assert header is not None
        trace = {"schema": header["schema"], "session": header["session"], "events": events}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid
        assert {item["path"] for item in header["session"]["source_files"]} == {
            "main.c", "MODULES/square.c", "MODULES/square.h"
        }
        assert any(event["t"] == "frame_push" and event.get("path") == "MODULES/square.c"
                   and event["func"] == "square" for event in events)
        assert "".join(event["text"] for event in events if event["t"] == "stdout") == "25"
        print("Installed wheel: C MODULES compile/link and source-aware debugger frames passed")

if shutil.which("g++") and shutil.which("gdb"):
    with TestClient(create_app()) as client:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({"type": "run", "language": "cpp", "stdin": "21\n", "source":
                              '#include <iostream>\nint main(){\nint n=0;\n'
                              'std::cin>>n;\nstd::cout<<n*2;\nreturn 0;\n}\n'})
            header = None
            events = []
            for _ in range(4000):
                message = socket.receive_json()
                if message["type"] == "session":
                    header = message
                elif message["type"] == "events":
                    events.extend(message["events"])
                elif message["type"] == "error":
                    raise AssertionError(message)
                elif message["type"] == "complete":
                    break
            else:
                raise AssertionError("C++ run never completed")
    assert header is not None and header["session"]["language"] == "cpp"
    trace = {"schema": header["schema"], "session": header["session"], "events": events}
    assert validate_trace(trace).valid and check_trace_invariants(trace).valid
    assert [event["text"] for event in events if event["t"] == "stdin_response"] == ["21"]
    assert "".join(event["text"] for event in events if event["t"] == "stdout") == "42"
    assert events[-1]["t"] == "run_end" and events[-1]["status"] == "ok"
    print("Installed wheel: C++ tracing, cin, and trace invariants passed")

    with TestClient(create_app()) as client:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({"type": "run", "language": "cpp",
                              "source": ('#include <iostream>\n#include "MODULES/math.hpp"\n'
                                         '#include "MODULES/extra.h"\n'
                                         'int main(){std::cout<<square(5)+offset(5)+extra();return 0;}\n'),
                              "modules": {
                                  "MODULES/math.hpp": ('template<class T> T square(T n){return n*n;}\n'
                                                       'int offset(int n);\n'),
                                  "MODULES/math.cpp": ('#include "math.hpp"\n'
                                                       'int offset(int n){return n+1;}\n'),
                                  "MODULES/extra.h": "int extra();\n",
                                  "MODULES/extra.cc": '#include "extra.h"\nint extra(){return 2;}\n',
                              }})
            header, events = None, []
            for _ in range(4000):
                message = socket.receive_json()
                if message["type"] == "session":
                    header = message
                elif message["type"] == "events":
                    events.extend(message["events"])
                elif message["type"] == "error":
                    raise AssertionError(message)
                elif message["type"] == "complete":
                    break
            else:
                raise AssertionError("C++ MODULES run never completed")
        assert header is not None
        trace = {"schema": header["schema"], "session": header["session"], "events": events}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid
        assert {f["path"] for f in header["session"]["source_files"]} == {
            "main.cpp", "MODULES/math.hpp", "MODULES/math.cpp", "MODULES/extra.h", "MODULES/extra.cc"
        }
        for function, path in (("square", "MODULES/math.hpp"),
                               ("offset", "MODULES/math.cpp"), ("extra", "MODULES/extra.cc")):
            assert any(e["t"] == "frame_push" and function in e["func"] and e["path"] == path
                       for e in events), (function, path)
        assert "".join(e["text"] for e in events if e["t"] == "stdout") == "33"
        print("Installed wheel: C++ MODULES cpp/cc, headers and template frames passed")

assert java_adapter_source() == site / "flow_view_server" / "java" / "FlowViewJdi.java"
if shutil.which("java") and shutil.which("javac"):
    with TestClient(create_app()) as client:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({"type": "run", "language": "java", "stdin": "Ada\n", "source":
                              'import java.util.Scanner;\npublic class Main {\n'
                              'public static void main(String[] args){\n'
                              'Scanner input=new Scanner(System.in);\n'
                              'String name=input.nextLine();\nSystem.out.println(name);\n}\n}\n'})
            header = None
            events = []
            for _ in range(4000):
                message = socket.receive_json()
                if message["type"] == "session":
                    header = message
                elif message["type"] == "events":
                    events.extend(message["events"])
                elif message["type"] == "error":
                    raise AssertionError(message)
                elif message["type"] == "complete":
                    break
            else:
                raise AssertionError("Java run never completed")
    assert header is not None and header["session"]["language"] == "java"
    trace = {"schema": header["schema"], "session": header["session"], "events": events}
    assert validate_trace(trace).valid and check_trace_invariants(trace).valid
    assert [event["text"] for event in events if event["t"] == "stdin_response"] == ["Ada"]
    assert "".join(event["text"] for event in events if event["t"] == "stdout") == "Ada\n"
    assert events[-1]["t"] == "run_end" and events[-1]["status"] == "ok"
    print("Installed wheel: Java JDI tracing, stdin, and trace invariants passed")

    with TestClient(create_app()) as client:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({
                "type": "run", "language": "java",
                "source": ('package demo;\nimport MODULES.nested.Calculations;\n'
                           'public class Main {\n public static void main(String[] args) {\n'
                           '  System.out.println(Calculations.square(5));\n }\n}\n'),
                "modules": {
                    "MODULES/nested/Calculations.java": (
                        'package MODULES.nested;\npublic class Calculations {\n'
                        ' public static int square(int n) {\n'
                        '  int result=n*n;\n  return result;\n }\n}\n'),
                },
            })
            header, events = None, []
            for _ in range(4000):
                message = socket.receive_json()
                if message["type"] == "session":
                    header = message
                elif message["type"] == "events":
                    events.extend(message["events"])
                elif message["type"] == "error":
                    raise AssertionError(message)
                elif message["type"] == "complete":
                    break
            else:
                raise AssertionError("Java MODULES run never completed")
        assert header is not None
        trace = {"schema": header["schema"], "session": header["session"], "events": events}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid
        assert {item["path"] for item in header["session"]["source_files"]} == {
            "Main.java", "MODULES/nested/Calculations.java"
        }
        assert any(e["t"] == "frame_push" and e.get("path") == "MODULES/nested/Calculations.java"
                   and e["func"] == "square" for e in events)
        assert any(e["t"] == "step_line" and e.get("path") == "MODULES/nested/Calculations.java"
                   for e in events)
        assert "".join(e["text"] for e in events if e["t"] == "stdout") == "25\n"
        assert events[-1]["status"] == "ok"
        print("Installed wheel: Java MODULES packaged import and source-aware JDI frames passed")
