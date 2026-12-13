"""Tests for the server.

The server's job is narrow — run a program, carry stdin, report what this machine can do — so these
tests are about the seams: that a trace arrives intact over a socket, that a stopped run cannot
outlive its session, and that capabilities tell the truth about missing toolchains rather than
claiming support and failing later.
"""

from __future__ import annotations

import hashlib
import platform
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "server"))
sys.path.insert(0, str(ROOT / "packages" / "trace-schema" / "python"))

from fastapi.testclient import TestClient  # noqa: E402

from flow_view_schema import check_trace_invariants, validate_trace  # noqa: E402
from flow_view_server.app import create_app  # noqa: E402


@pytest.fixture
def client() -> Any:
    with TestClient(create_app()) as test_client:
        yield test_client


def collect(socket: Any, *, timeout_messages: int = 4000) -> dict[str, Any]:
    """Drain a session socket until the run completes."""
    header: dict[str, Any] = {}
    events: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for _ in range(timeout_messages):
        message = socket.receive_json()
        kind = message.get("type")
        if kind == "session":
            header = message
        elif kind == "events":
            events.extend(message["events"])
        elif kind == "error":
            errors.append(message)
            break
        elif kind == "complete":
            break

    return {"header": header, "events": events, "errors": errors}


def run_program(client: Any, source: str, language: str = "python", **extra: Any) -> dict[str, Any]:
    session = client.post("/api/session").json()
    with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
        socket.send_json({"type": "run", "language": language, "source": source, **extra})
        return collect(socket)


def node_is_absent() -> bool:
    """Whether this machine can run the JavaScript adapter at all.

    Used to skip rather than fail, because a machine without Node is a machine where JavaScript being
    unavailable is the correct behaviour — and there is a test for that case too.
    """
    import shutil

    return shutil.which("node") is None


needs_node = pytest.mark.skipif(node_is_absent(), reason="Node is not installed on this machine")


class TestCapabilities:
    def test_python_is_available(self, client: Any) -> None:
        payload = client.get("/api/capabilities").json()
        python = next(item for item in payload["languages"] if item["language"] == "python")
        assert python["available"] is True
        assert python["version"]

    def test_all_languages_have_capability_entries(self, client: Any) -> None:
        payload = client.get("/api/capabilities").json()
        assert {item["language"] for item in payload["languages"]} == {
            "python", "javascript", "c", "cpp", "java"
        }

    @needs_node
    def test_javascript_is_available(self, client: Any) -> None:
        payload = client.get("/api/capabilities").json()
        js = next(item for item in payload["languages"] if item["language"] == "javascript")
        assert js["available"] is True
        assert js["version"], "an available language must report the version that will run the code"
        # Nothing left to promise or to apologise for.
        assert not js["reason"]
        assert not js["planned"]

    def test_javascript_without_node_blames_node_rather_than_the_adapter(
        self, client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The two reasons JavaScript might not work are different, and so are their remedies.

        The first version reported "the adapter is not built yet" even on a machine with no Node at all,
        which is advice that cannot be acted on: there is nothing to wait for, something to install.
        """
        import shutil as shutil_module

        # Fetched from sys.modules rather than imported by name. `flow_view_server/__init__.py` does
        # `from .capabilities import capabilities`, which rebinds the attribute `flow_view_server
        # .capabilities` from the submodule to the function — so every spelling of the import, including
        # `import flow_view_server.capabilities as x`, hands back the function instead of the module.
        import importlib

        capabilities_module = importlib.import_module("flow_view_server.capabilities")

        real_which = shutil_module.which
        monkeypatch.setattr(
            capabilities_module.shutil,
            "which",
            lambda name, *args, **kwargs: None if name == "node" else real_which(name, *args, **kwargs),
        )
        capabilities_module.language_support.cache_clear()
        try:
            entry = next(
                item
                for item in capabilities_module.language_support()
                if item.language == "javascript"
            )
            assert entry.available is False
            assert "Node" in (entry.reason or "")
            assert entry.remedy, "a missing tool must come with the way to get it"
            assert "Install Node" in entry.remedy
        finally:
            # The probe is cached for the life of the process, so a lie left here would follow every
            # later test.
            capabilities_module.language_support.cache_clear()

    @pytest.mark.parametrize(
        ("compiler", "gdb", "cli_present", "missing"),
        [
            ("gcc", "gdb", False, "adapter CLI"),
            (None, "gdb", True, "C compiler"),
            ("gcc", None, True, "GDB"),
            (None, None, False, "adapter CLI"),
        ],
    )
    def test_c_requires_cli_compiler_and_gdb(
        self,
        monkeypatch: pytest.MonkeyPatch,
        compiler: str | None,
        gdb: str | None,
        cli_present: bool,
        missing: str,
    ) -> None:
        import importlib

        cap = importlib.import_module("flow_view_server.capabilities")
        runner = importlib.import_module("flow_view_server.runner")
        monkeypatch.setattr(
            runner, "c_adapter_cli", lambda: Path("/native/cli.py") if cli_present else None
        )
        monkeypatch.setattr(
            cap.shutil,
            "which",
            lambda name: compiler if name == "gcc" else gdb if name == "gdb" else None,
        )
        monkeypatch.setattr(cap, "_tool_version", lambda _command: "gcc 13.2")

        result = cap._c_support()
        assert result.available is False
        assert missing in (result.reason or "")
        assert result.remedy
        assert result.planned == ("phase 8" if not cli_present else None)
        if compiler is None:
            assert "GCC" in result.remedy
        if gdb is None:
            assert "GDB" in result.remedy

    def test_c_available_only_with_compiled_debug_cli_and_toolchain(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import importlib

        cap = importlib.import_module("flow_view_server.capabilities")
        runner = importlib.import_module("flow_view_server.runner")
        cli = Path("/native/cli.py")
        monkeypatch.setattr(runner, "c_adapter_cli", lambda: cli)
        monkeypatch.setattr(
            cap.shutil,
            "which",
            lambda name: "gcc" if name == "gcc" else "gdb" if name == "gdb" else None,
        )
        monkeypatch.setattr(cap, "_tool_version", lambda _command: "gcc 13.2")

        cap.language_support.cache_clear()
        try:
            entry = next(item for item in cap.language_support() if item.language == "c")
            assert entry.available is True
            assert entry.version == "gcc 13.2"
            assert entry.reason is None and entry.remedy is None and entry.planned is None
            adapter = runner.adapter_for("c", "/tmp", runner.RunLimits())
            assert adapter.script == cli
            assert adapter.source_name == "main.c"
            assert adapter.launcher == [sys.executable, "-I"]
            assert adapter.accepts == frozenset(
                {"--session-id", "--max-steps", "--wall-ms", "--memory-mb", "--output-bytes",
                 "--modules-dir"}
            )
        finally:
            cap.language_support.cache_clear()

    def test_c_cli_is_discovered_in_installed_package(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        import importlib
        from types import SimpleNamespace

        runner = importlib.import_module("flow_view_server.runner")
        native_package = tmp_path / "flow_view_native"
        native_package.mkdir()
        cli = native_package / "cli.py"
        cli.write_text("# test CLI path\n", encoding="utf-8")
        monkeypatch.setattr(runner, "_NATIVE_ROOT", tmp_path / "checkout_not_present")
        monkeypatch.setattr(
            runner.importlib.util,
            "find_spec",
            lambda name: SimpleNamespace(submodule_search_locations=[str(native_package)])
            if name == "flow_view_native" else None,
        )
        assert runner.c_adapter_cli() == cli

    def test_cpp_requires_gpp_even_if_c_is_installed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import importlib

        cap = importlib.import_module("flow_view_server.capabilities")
        runner = importlib.import_module("flow_view_server.runner")
        monkeypatch.setattr(runner, "c_adapter_cli", lambda: Path("/native/cli.py"))
        monkeypatch.setattr(cap.shutil, "which", lambda name: None if name == "g++" else name)
        entry = cap._cpp_support()
        assert entry.available is False
        assert "C++ compiler" in (entry.reason or "")
        assert "g++" in (entry.remedy or "")

    def test_cpp_available_with_gpp_and_gdb(self, client: Any) -> None:
        import shutil

        item = next(i for i in client.get("/api/capabilities").json()["languages"]
                    if i["language"] == "cpp")
        if shutil.which("g++") and shutil.which("gdb"):
            assert item["available"] and item["version"] and not item["planned"]
        else:
            assert not item["available"] and item["remedy"]

    def test_a_missing_toolchain_offers_a_remedy(self, client: Any) -> None:
        import shutil

        payload = client.get("/api/capabilities").json()
        if shutil.which("gdb") is None:
            c = next(i for i in payload["languages"] if i["language"] == "c")
            assert "gdb" in (c["reason"] or "")
            assert c["remedy"], "a missing tool must come with the command that installs it"

    def test_inactive_guards_are_listed_rather_than_implied(self, client: Any) -> None:
        payload = client.get("/api/capabilities").json()
        assert "guards" in payload
        assert isinstance(payload["inactive_guards"], list)
        for name in payload["inactive_guards"]:
            assert payload["guards"][name] is False


class TestSessions:
    def test_a_session_can_be_created_and_closed(self, client: Any) -> None:
        session = client.post("/api/session").json()
        assert session["id"]
        assert client.delete(f"/api/session/{session['id']}").json()["closed"] is True

    def test_connecting_to_an_unknown_session_is_explained(self, client: Any) -> None:
        with client.websocket_connect("/api/session/does-not-exist/ws") as socket:
            message = socket.receive_json()
        assert message["type"] == "error"
        assert "no longer exists" in message["message"]

    def test_an_unknown_message_type_is_reported(self, client: Any) -> None:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({"type": "nonsense"})
            message = socket.receive_json()
        assert message["type"] == "error"

    def test_ping_is_answered(self, client: Any) -> None:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({"type": "ping"})
            assert socket.receive_json()["type"] == "pong"


class TestRunning:
    def test_a_trace_survives_the_round_trip_intact(self, client: Any) -> None:
        result = run_program(client, "x = 1\ny = x + 2\nprint(y)\n")
        assert not result["errors"]
        document = {
            "schema": result["header"]["schema"],
            "session": result["header"]["session"],
            "events": result["events"],
        }
        shape = validate_trace(document)
        assert shape.valid, shape.describe()
        coherence = check_trace_invariants(document)
        assert coherence.valid, coherence.describe()

    def test_the_header_arrives_before_any_event(self, client: Any) -> None:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({"type": "run", "language": "python", "source": "x = 1\n"})
            first = socket.receive_json()
        assert first["type"] == "session", "the UI needs the header before it can place anything"
        assert first["session"]["language"] == "python"

    def test_program_output_is_relayed(self, client: Any) -> None:
        result = run_program(client, "for i in range(3):\n    print(i)\n")
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert printed == "0\n1\n2\n"

    def test_the_header_reports_which_guards_are_in_force(self, client: Any) -> None:
        result = run_program(client, "x = 1\n")
        guards = result["header"]["session"].get("guards_active")
        assert guards, "a run must state what was protecting it"

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object guard")
    def test_windows_job_guards_are_reported_after_assignment(self, client: Any) -> None:
        result = run_program(client, "x = 1\n")
        active = " ".join(result["header"]["session"].get("guards_active", []))
        assert "Windows Job Object reaps child processes" in active
        assert "Windows per-process committed-memory limit" in active

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object guard")
    def test_windows_failed_job_assignment_is_not_reported_as_active(
        self, client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from flow_view_server import runner as runner_module

        monkeypatch.setattr(runner_module.WindowsJob, "attach", lambda *_args: None)
        result = run_program(client, "x = 1\n")
        active = " ".join(result["header"]["session"].get("guards_active", []))
        assert "Windows Job Object" not in active
        assert "Windows per-process committed-memory limit" not in active

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object memory limit")
    def test_windows_memory_limit_retains_a_valid_partial_trace(self, client: Any) -> None:
        result = run_program(
            client,
            "print('before')\nvalue = bytearray(128 * 1024 * 1024)\nprint('after')\n",
            limits={"memory_mb": 64},
        )
        output = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert "before" in output and "after" not in output
        end = [e for e in result["events"] if e["t"] == "run_end"]
        assert end, "a memory ceiling should still leave a replayable partial trace"
        document = {
            "schema": result["header"]["schema"],
            "session": result["header"]["session"],
            "events": result["events"],
        }
        assert validate_trace(document).valid
        assert check_trace_invariants(document).valid

    def test_an_infinite_loop_is_stopped_and_still_yields_a_usable_trace(self, client: Any) -> None:
        result = run_program(
            client,
            "n = 0\nwhile True:\n    n += 1\n",
            limits={"max_steps": 400},
        )
        end = [e for e in result["events"] if e["t"] == "run_end"]
        assert end and end[0]["status"] == "step_limit"
        document = {
            "schema": result["header"]["schema"],
            "session": result["header"]["session"],
            "events": result["events"],
        }
        assert check_trace_invariants(document).valid

    def test_a_failing_program_is_a_result_not_an_error(self, client: Any) -> None:
        result = run_program(client, "v = [1]\nprint(v[9])\n")
        assert not result["errors"], "a program that raises is not a server error"
        end = [e for e in result["events"] if e["t"] == "run_end"]
        assert end[0]["status"] == "error"
        assert [e for e in result["events"] if e["t"] == "exception_uncaught"]

    def test_a_syntax_error_is_reported_on_the_offending_program(self, client: Any) -> None:
        result = run_program(client, "def broken(\n")
        notes = [e["text"] for e in result["events"] if e["t"] == "note"]
        assert any("parse" in note.lower() for note in notes)

    def test_prefilled_stdin_produces_a_run_with_no_human_involved(self, client: Any) -> None:
        result = run_program(
            client,
            "name = input()\nage = int(input())\nprint(name, age)\n",
            stdin="Ada\n36\n",
        )
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert "Ada 36" in printed
        responses = [e for e in result["events"] if e["t"] == "stdin_response"]
        assert len(responses) == 2, "the answers must be recorded so a replay needs no human"

    def test_three_prefilled_questions_are_recorded_in_order(self, client: Any) -> None:
        result = run_program(
            client,
            'a = input("first? ")\nb = input("second? ")\nc = input("third? ")\n'
            'print(a, b, c)\n',
            stdin="Ada\nGrace\nLin",
        )
        assert not result["errors"]
        requests = [e for e in result["events"] if e["t"] == "stdin_request"]
        responses = [e for e in result["events"] if e["t"] == "stdin_response"]
        assert [e["prompt"] for e in requests] == ["first? ", "second? ", "third? "]
        assert [e["text"] for e in responses] == ["Ada", "Grace", "Lin"]
        assert [e["source"] for e in responses] == ["prefilled"] * 3
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == (
            "Ada Grace Lin\n"
        )
        document = {
            "schema": result["header"]["schema"],
            "session": result["header"]["session"],
            "events": result["events"],
        }
        assert validate_trace(document).valid
        assert check_trace_invariants(document).valid

    def test_java_without_jdk_is_refused_clearly(
        self, client: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import importlib
        import shutil

        cap = importlib.import_module("flow_view_server.capabilities")
        original = shutil.which
        monkeypatch.setattr(
            cap.shutil, "which",
            lambda name, *args, **kwargs: None if name in {"java", "javac"}
            else original(name, *args, **kwargs),
        )
        cap.language_support.cache_clear()
        try:
            result = run_program(client, "class Main {}", language="java")
            assert result["errors"]
            assert "java" in result["errors"][0]["message"].lower()
        finally:
            cap.language_support.cache_clear()

    def test_a_language_nobody_has_heard_of_is_refused_rather_than_attempted(
        self, client: Any
    ) -> None:
        result = run_program(client, "puts 1", language="ruby")
        assert result["errors"]
        assert "not available yet" in result["errors"][0]["message"]


@pytest.mark.skipif(
    not __import__("shutil").which("gdb") or not __import__("shutil").which("gcc"),
    reason="C tracing requires GCC and GDB",
)
class TestRunningC:
    def test_stack_heap_stdin_and_replayable_trace(self, client: Any) -> None:
        result = run_program(
            client,
            "#include <stdio.h>\n#include <stdlib.h>\n"
            "int twice(int x) { return x*2; }\n"
            "int main(void) {\n int input=0;\n scanf(\"%d\", &input);\n"
            " int *p=malloc(sizeof(int));\n *p=twice(input);\n"
            " printf(\"%d\", *p);\n free(p);\n return 0;\n}\n",
            language="c",
            stdin="21\n",
        )
        assert not result["errors"], result["errors"]
        events = result["events"]
        assert "".join(e["text"] for e in events if e["t"] == "stdout") == "42"
        assert [e["text"] for e in events if e["t"] == "stdin_response"] == ["21"]
        assert [e["source"] for e in events if e["t"] == "stdin_response"] == ["prefilled"]
        assert any(e["t"] == "frame_push" and e["func"] == "twice" for e in events)
        assert any(e["t"] == "obj_set" and e["value"] == {"prim": 42} for e in events)
        assert len([e for e in events if e["t"] == "mem_alloc"]) == 1
        assert len([e for e in events if e["t"] == "mem_free"]) == 1
        assert events[-1]["t"] == "run_end" and events[-1]["status"] == "ok"
        document = {"schema": result["header"]["schema"],
                    "session": result["header"]["session"], "events": events}
        assert validate_trace(document).valid
        assert check_trace_invariants(document).valid

    def test_c_interactive_input_unblocks_a_paused_run(self, client: Any) -> None:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({"type": "run", "language": "c", "source":
                              '#include <stdio.h>\nint main(void){\nint n=0;\n'
                              'scanf("%d",&n);\nprintf("%d",n*2);\nreturn 0;\n}\n'})
            events: list[dict[str, Any]] = []
            for _ in range(400):
                message = socket.receive_json()
                if message["type"] == "events":
                    for event in message["events"]:
                        events.append(event)
                        if event["t"] == "stdin_request":
                            socket.send_json({"type": "stdin", "text": "21"})
                elif message["type"] in ("complete", "error"):
                    assert message["type"] == "complete", message
                    break
            else:
                pytest.fail("C input run did not complete")
        assert [e["text"] for e in events if e["t"] == "stdin_response"] == ["21"]
        assert [e["source"] for e in events if e["t"] == "stdin_response"] == ["interactive"]
        assert "".join(e["text"] for e in events if e["t"] == "stdout") == "42"
        assert events[-1]["status"] == "ok"


@pytest.mark.skipif(
    not __import__("shutil").which("g++") or not __import__("shutil").which("gdb"),
    reason="C++ tracing requires G++ and GDB",
)
class TestRunningCpp:
    def test_class_vector_and_input_over_websocket(self, client: Any) -> None:
        result = run_program(
            client,
            "#include <iostream>\n#include <vector>\n"
            "struct Node { int value; Node(int n):value(n){} ~Node(){} };\n"
            "int main(){\n int n=0;\n std::cin>>n;\n Node *p=new Node(n);\n"
            " std::vector<int> v={p->value,2};\n v.push_back(3);\n"
            " std::cout<<v[0]+v[2];\n delete p;\n return 0;\n}\n",
            language="cpp",
            stdin="21\n",
        )
        assert not result["errors"], result["errors"]
        events = result["events"]
        assert result["header"]["session"]["language"] == "cpp"
        assert [e["text"] for e in events if e["t"] == "stdin_response"] == ["21"]
        assert [e["source"] for e in events if e["t"] == "stdin_response"] == ["prefilled"]
        assert "".join(e["text"] for e in events if e["t"] == "stdout") == "24"
        assert any(e["t"] == "frame_push" and e["kind"] == "constructor" for e in events)
        assert any(e["t"] == "obj_new" and e["type_name"] == "Node" for e in events)
        assert any(e["t"] == "obj_new" and e["kind"] == "array" for e in events)
        assert any(e["t"] == "mem_free" and e["via"] == "delete" for e in events)
        assert events[-1]["t"] == "run_end" and events[-1]["status"] == "ok"
        document = {"schema": result["header"]["schema"],
                    "session": result["header"]["session"], "events": events}
        assert validate_trace(document).valid
        assert check_trace_invariants(document).valid


@pytest.mark.skipif(
    not __import__("shutil").which("java") or not __import__("shutil").which("javac"),
    reason="Java tracing requires a JDK",
)
class TestRunningJava:
    def test_heap_and_output_over_websocket(self, client: Any) -> None:
        result = run_program(
            client,
            "public class Main {\npublic static void main(String[] args){\n"
            "int[] values={1,2};\nvalues[1]=3;\nSystem.out.println(values[1]);\n}\n}\n",
            language="java",
        )
        assert not result["errors"], result["errors"]
        events = result["events"]
        assert result["header"]["session"]["language"] == "java"
        assert any(e["t"] == "obj_new" and e["kind"] == "array" for e in events)
        assert any(e["t"] == "obj_set" and e["key"] == "1"
                   and e["value"] == {"prim": 3} for e in events)
        assert "".join(e["text"] for e in events if e["t"] == "stdout") == "3\n"
        assert events[-1]["status"] == "ok"
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": events}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_small_java_heap_limit_preserves_a_partial_trace(self, client: Any) -> None:
        result = run_program(
            client,
            "public class Main {\npublic static void main(String[] args){\n"
            "int before=1;\nbyte[] huge=new byte[128*1024*1024];\n}\n}\n",
            language="java",
            limits={"memory_mb": 64},
        )
        assert not result["errors"], result["errors"]
        assert result["header"]["session"]["limits"]["memory_mb"] == 64
        if sys.platform == "win32":
            assert "Windows per-process committed-memory limit (512 MB)" in (
                result["header"]["session"]["guards_active"]
            )
        assert any(e["t"] == "var_set" and e["name"] == "before" for e in result["events"])
        assert any(e["t"] == "exception_uncaught" and e["type"] == "java.lang.OutOfMemoryError"
                   for e in result["events"])
        assert result["events"][-1]["status"] == "memory_limit"
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_two_interactive_scanner_questions(self, client: Any) -> None:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({"type": "run", "language": "java", "source":
                'import java.util.Scanner;\npublic class Main {\n'
                'public static void main(String[] args){\n'
                'Scanner input=new Scanner(System.in);\n'
                'String first=input.nextLine();\nString second=input.nextLine();\n'
                'System.out.println(first+" "+second);\n}\n}\n'})
            events: list[dict[str, Any]] = []
            answers = iter(("Ada", "Grace"))
            for _ in range(400):
                message = socket.receive_json()
                if message["type"] == "events":
                    for event in message["events"]:
                        events.append(event)
                        if event["t"] == "stdin_request":
                            socket.send_json({"type": "stdin", "text": next(answers)})
                elif message["type"] in ("complete", "error"):
                    assert message["type"] == "complete", message
                    break
            else:
                pytest.fail("Java input run did not complete")
        assert [e["text"] for e in events if e["t"] == "stdin_response"] == ["Ada", "Grace"]
        assert [e["source"] for e in events if e["t"] == "stdin_response"] == ["interactive"] * 2
        assert "".join(e["text"] for e in events if e["t"] == "stdout") == "Ada Grace\n"
        assert events[-1]["status"] == "ok"


@pytest.mark.skipif(
    not __import__("shutil").which("gdb") or not __import__("shutil").which("gcc"),
    reason="C MODULES requires GCC and GDB",
)
class TestCWorkspace:
    def test_links_sources_and_traces_module_frames(self, client: Any) -> None:
        source = ('#include <stdio.h>\n#include "MODULES/calculations.h"\n'
                  'int main(void) {\n int answer=square(5);\n printf("%d\\n",answer);\n return 0;\n}\n')
        modules = {
            "MODULES/calculations.h": "int square(int n);\n",
            "MODULES/calculations.c": ('#include "calculations.h"\nint square(int n){\n'
                                       ' int result=n*n;\n return result;\n}\n'),
        }
        result = run_program(client, source, language="c", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25\n"
        header = result["header"]["session"]
        assert {f["path"] for f in header["source_files"]} == {"main.c", *modules}
        for file in header["source_files"]:
            text = source if file["path"] == "main.c" else modules[file["path"]]
            assert file["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
        assert any(e["t"] == "frame_push" and e["func"] == "square"
                   and e["path"] == "MODULES/calculations.c" for e in result["events"])
        assert any(e["t"] == "step_line" and e["path"] == "MODULES/calculations.c"
                   and e["line"] == 3 for e in result["events"])
        assert any(e["t"] == "var_set" and e["name"] == "result"
                   and e["value"] == {"prim": 25} for e in result["events"])
        trace = {"schema": result["header"]["schema"], "session": header, "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid
    def test_crlf_sources_keep_exact_digest(self, client: Any) -> None:
        source = ('#include <stdio.h>\r\n#include "MODULES/square.h"\r\n'
                  'int main(void) { printf("%d",square(5)); return 0; }\r\n')
        modules = {
            "MODULES/square.h": "int square(int n);\r\n",
            "MODULES/square.c": ('#include "square.h"\r\nint square(int n) {\r\n'
                                  ' return n*n;\r\n}\r\n'),
        }
        result = run_program(client, source, language="c", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25"
        for item in result["header"]["session"]["source_files"]:
            text = source if item["path"] == "main.c" else modules[item["path"]]
            assert item["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()

    def test_static_header_function_has_its_own_source_and_lines(self, client: Any) -> None:
        source = ('#include <stdio.h>\n#include "MODULES/calculations.h"\n'
                  'int main(void) {\n printf("%d\\n",compute(5));\n return 0;\n}\n')
        modules = {
            "MODULES/calculations.h": "int compute(int n);\n",
            "MODULES/helpers.h": "static int twice(int n) {\n int doubled=n*2;\n return doubled;\n}\n",
            "MODULES/calculations.c": ('#include "calculations.h"\n#include "helpers.h"\n'
                                       'int compute(int n) { return twice(n)+n; }\n'),
        }
        result = run_program(client, source, language="c", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "15\n"
        assert any(e["t"] == "frame_push" and e["func"] == "twice"
                   and e["path"] == "MODULES/helpers.h" for e in result["events"])
        assert any(e["t"] == "step_line" and e["path"] == "MODULES/helpers.h"
                   and e["line"] == 2 for e in result["events"])
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid
    def test_branch_in_module_reports_its_own_line(self, client: Any) -> None:
        source = ('#include <stdio.h>\n#include "MODULES/choose.h"\n'
                  'int main(void){ printf("%d",choose(2)); return 0; }\n')
        modules = {
            "MODULES/choose.h": "int choose(int n);\n",
            "MODULES/choose.c": ('#include "choose.h"\nint choose(int n) {\n'
                                 ' if(n>0) {\n  return n+1;\n }\n return 0;\n}\n'),
        }
        result = run_program(client, source, language="c", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "3"
        assert any(e["t"] == "branch" and e["path"] == "MODULES/choose.c"
                   and e["line"] == 3 and e["outcome"] == "taken" for e in result["events"])

    def test_module_loop_folds_without_losing_output_or_state(self, client: Any) -> None:
        source = ('#include <stdio.h>\n#include "MODULES/sum.h"\n'
                  'int main(void) {\n printf("%d\\n",sum());\n return 0;\n}\n')
        modules = {
            "MODULES/sum.h": "int sum(void);\n",
            "MODULES/sum.c": ('#include "sum.h"\nint sum(void) {\n int i=0;\n int total=0;\n'
                              ' for(;i<300;i++){\n  total += i;\n }\n return total;\n}\n'),
        }
        result = run_program(client, source, language="c", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "44850\n"
        assert any(e["t"] == "step_line" and e["path"] == "MODULES/sum.c"
                   for e in result["events"])
        assert any(e["t"] == "collapse" and e["iterations"] >= 100 for e in result["events"])
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid
    def test_module_input_preserves_prompt_and_source_path(self, client: Any) -> None:
        source = ('#include <stdio.h>\n#include "MODULES/read.h"\n'
                  'int main(void) {\n printf("%d\\n",read_number());\n return 0;\n}\n')
        modules = {
            "MODULES/read.h": "int read_number(void);\n",
            "MODULES/read.c": ('#include <stdio.h>\n#include "read.h"\nint read_number(void) {\n'
                               ' int answer=0;\n scanf("%d",&answer);\n return answer;\n}\n'),
        }
        result = run_program(client, source, language="c", modules=modules, stdin="25\n")
        assert not result["errors"], result["errors"]
        assert [e["text"] for e in result["events"] if e["t"] == "stdin_response"] == ["25"]
        assert any(e["t"] == "stdin_request" and e["path"] == "MODULES/read.c"
                   for e in result["events"])
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25\n"

    def test_module_fault_reports_module_stack_and_valid_partial_trace(self, client: Any) -> None:
        source = ('#include "MODULES/fault.h"\nint main(void) {\n return fault();\n}\n')
        modules = {
            "MODULES/fault.h": "int fault(void);\n",
            "MODULES/fault.c": ('#include "fault.h"\nint fault(void) {\n'
                                ' int *missing=0;\n return *missing;\n}\n'),
        }
        result = run_program(client, source, language="c", modules=modules)
        assert not result["errors"], result["errors"]
        uncaught = next(e for e in result["events"] if e["t"] == "exception_uncaught")
        assert any(frame["path"] == "MODULES/fault.c" for frame in uncaught["stack"])
        assert result["events"][-1]["status"] == "error"
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_heap_links_cross_a_module_function_boundary(self, client: Any) -> None:
        source = ('#include <stdio.h>\n#include "MODULES/list.h"\n'
                  'int main(void) {\n struct Node *head=build(5);\n'
                  ' printf("%d",head->next->value);\n release(head);\n return 0;\n}\n')
        modules = {
            "MODULES/list.h": ('struct Node { int value; struct Node *next; };\n'
                               'struct Node *build(int n);\nvoid release(struct Node *p);\n'),
            "MODULES/list.c": ('#include <stdlib.h>\n#include "list.h"\n'
                               'struct Node *build(int n) {\n'
                               ' struct Node *a=malloc(sizeof(*a));\n'
                               ' struct Node *b=malloc(sizeof(*b));\n'
                               ' a->value=n; b->value=n+1;\n'
                               ' a->next=b; b->next=0;\n return a;\n}\n'
                               'void release(struct Node *p) { free(p->next); free(p); }\n'),
        }
        result = run_program(client, source, language="c", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "6"
        assert any(e["t"] == "frame_push" and e["path"] == "MODULES/list.c"
                   and e["func"] == "build" for e in result["events"])
        assert len([e for e in result["events"] if e["t"] == "mem_alloc"]) == 2
        assert any(e["t"] == "obj_set" and e["value"].get("ref")
                   for e in result["events"])
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_missing_local_header_reports_compile_failure(self, client: Any) -> None:
        result = run_program(client, '#include "MODULES/missing.h"\nint main(void){return 0;}\n',
                             language="c", modules={"MODULES/other.c": "int unrelated(void){return 1;}\n"})
        assert not result["errors"], result["errors"]
        assert any(e["t"] == "note" and "missing.h" in e["text"] for e in result["events"])
        assert result["events"][-1]["status"] == "error"
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_invalid_workspace_is_rejected_without_tracing(self, client: Any) -> None:
        result = run_program(client, "int main(void){return 0;}\n", language="c",
                             modules={"MODULES/../../outside.c": "int x=1;"})
        assert result["errors"] and "MODULES" in result["errors"][0]["message"]
        assert not result["events"] and not result["header"]


@pytest.mark.skipif(
    not __import__("shutil").which("g++") or not __import__("shutil").which("gdb"),
    reason="C++ MODULES requires G++ and GDB",
)
class TestCppWorkspace:
    def test_links_cpp_cc_and_traces_template_header(self, client: Any) -> None:
        source = ('#include <iostream>\n#include "MODULES/calculations.hpp"\n'
                  '#include "MODULES/helpers.h"\nint main() {\n'
                  ' int answer=math::square(3)+math::offset(3)+helper();\n'
                  ' std::cout<<answer;\n return 0;\n}\n')
        modules = {
            "MODULES/calculations.hpp": ("namespace math {\n"
                                         "template<class T> T square(T n) { return n*n; }\n"
                                         "int offset(int n);\n}\n"),
            "MODULES/calculations.cpp": ('#include "calculations.hpp"\n'
                                         'namespace math { int offset(int n) {\n'
                                         ' int result=n+1;\n return result;\n} }\n'),
            "MODULES/helpers.h": "int helper();\n",
            "MODULES/helpers.cc": '#include "helpers.h"\nint helper() {\n return 2;\n}\n',
        }
        result = run_program(client, source, language="cpp", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "15"
        header = result["header"]["session"]
        assert {f["path"] for f in header["source_files"]} == {"main.cpp", *modules}
        for item in header["source_files"]:
            text = source if item["path"] == "main.cpp" else modules[item["path"]]
            assert item["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
        assert any(e["t"] == "frame_push" and e["func"].startswith("math::square")
                   and e["path"] == "MODULES/calculations.hpp" for e in result["events"])
        assert any(e["t"] == "frame_push" and e["func"] == "math::offset"
                   and e["path"] == "MODULES/calculations.cpp" for e in result["events"])
        assert any(e["t"] == "frame_push" and e["func"] == "helper"
                   and e["path"] == "MODULES/helpers.cc" for e in result["events"])
        assert any(e["t"] == "var_set" and e["name"] == "result"
                   and e["value"] == {"prim": 4} for e in result["events"])
        trace = {"schema": result["header"]["schema"], "session": header,
                 "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid
    def test_crlf_cpp_and_header_hashes_preserve_exact_bytes(self, client: Any) -> None:
        source = ('#include <iostream>\r\n#include "MODULES/square.hpp"\r\n'
                  'int main(){std::cout<<square(5);return 0;}\r\n')
        modules = {
            "MODULES/square.hpp": "int square(int n);\r\n",
            "MODULES/square.cc": ('#include "square.hpp"\r\n'
                                  'int square(int n){return n*n;}\r\n'),
        }
        result = run_program(client, source, language="cpp", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25"
        for item in result["header"]["session"]["source_files"]:
            text = source if item["path"] == "main.cpp" else modules[item["path"]]
            assert item["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()

    def test_function_entry_does_not_fabricate_unspilled_argument(self, client: Any) -> None:
        source = ('#include <iostream>\n#include "MODULES/calc.hpp"\n'
                  'int main(){std::cout<<calculate(3);return 0;}\n')
        modules = {
            "MODULES/calc.hpp": "int calculate(int n);\n",
            "MODULES/calc.cpp": ('#include "calc.hpp"\nint calculate(int n){\n'
                                 ' int result=n*n;\n return result;\n}\n'),
        }
        result = run_program(client, source, language="cpp", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "9"
        frame = next(e for e in result["events"] if e["t"] == "frame_push"
                     and e["func"] == "calculate")
        observed = frame["args"][0]["value"]
        assert observed == {"prim": 3} or "unavailable" in observed, observed
        values = [e["value"] for e in result["events"] if e["t"] == "var_set"
                  and e["frame"] == frame["frame"] and e["name"] == "n"]
        assert values and all(value == {"prim": 3} or "unavailable" in value for value in values)
        assert {"prim": 3} in values, "the real argument must become visible after the prologue"
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_direct_initialized_objects_wait_for_their_declaration(self, client: Any) -> None:
        source = ('#include <iostream>\n#include "MODULES/node.hpp"\n'
                  'int main() { std::cout<<calculate(3); return 0; }\n')
        modules = {
            "MODULES/node.hpp": ('template<class T> T square(T n) { return n*n; }\n'
                                 'struct Node { int value; Node *next;\n'
                                 ' Node(int n):value(n),next(nullptr){}\n'
                                 ' int sum() const { return value+(next?next->value:0); }\n};\n'
                                 'int calculate(int n);\n'),
            "MODULES/node.cpp": ('#include "node.hpp"\nint calculate(int n) {\n'
                                 ' Node a(n); Node b(square(n));\n'
                                 ' a.next=&b;\n return a.sum();\n}\n'),
        }
        result = run_program(client, source, language="cpp", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "12"
        frame = next(e["frame"] for e in result["events"] if e["t"] == "frame_push"
                     and e["func"] == "calculate")
        declared = next(e["seq"] for e in result["events"] if e["t"] == "step_line"
                        and e.get("frame") == frame and e.get("line") == 4)
        assert all(e["seq"] > declared for e in result["events"] if e["t"] == "var_set"
                   and e["frame"] == frame and e["name"] in {"a", "b"})
        assert any(e["t"] == "var_set" and e["name"] == "b" and e["frame"] == frame
                   for e in result["events"])
        if sys.platform == "win32" and platform.machine().lower() in {"amd64", "x86_64"}:
            constructors = [e for e in result["events"] if e["t"] == "frame_push"
                            and e["func"] == "Node::Node"]
            assert [next(arg["value"] for arg in e["args"] if arg["name"] == "n")
                    for e in constructors] == [{"prim": 3}, {"prim": 9}]

    def test_class_heap_links_and_vector_survive_module_boundary(self, client: Any) -> None:
        source = ('#include <iostream>\n#include "MODULES/node.hpp"\n'
                  'int main() { std::cout<<build_value(2); return 0; }\n')
        modules = {
            "MODULES/node.hpp": ('struct Node {\n int value; Node *next;\n'
                                 ' Node(int n):value(n),next(nullptr){}\n'
                                 ' int sum() const { return value+(next?next->value:0); }\n};\n'
                                 'int build_value(int n);\n'),
            "MODULES/node.cpp": ('#include <vector>\n#include "node.hpp"\n'
                                 'int build_value(int n) {\n Node *a=new Node(n);\n'
                                 ' Node *b=new Node(n+1);\n a->next=b;\n'
                                 ' std::vector<int> values={a->value,b->value};\n'
                                 ' int result=a->sum()+values[0];\n'
                                 ' delete b; delete a;\n return result;\n}\n'),
        }
        result = run_program(client, source, language="cpp", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "7"
        assert any(e["t"] == "frame_push" and e["func"] == "build_value"
                   and e["path"] == "MODULES/node.cpp" for e in result["events"])
        assert any(e["t"] == "frame_push" and e["func"].startswith("Node::sum")
                   and e["path"] == "MODULES/node.hpp" for e in result["events"])
        assert len([e for e in result["events"] if e["t"] == "mem_alloc"]) == 2
        assert any(e["t"] == "obj_set" and e["value"].get("ref") for e in result["events"])
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid
    def test_exceptions_point_to_the_module_and_catching_source(self, client: Any) -> None:
        modules = {
            "MODULES/errors.hpp": "int fail();\n",
            "MODULES/errors.cpp": ('#include <stdexcept>\n#include "errors.hpp"\n'
                                   'int fail() { throw std::runtime_error("module failure"); }\n'),
        }
        source = ('#include <iostream>\n#include <stdexcept>\n#include "MODULES/errors.hpp"\n'
                  'int main() { try { fail(); } catch(const std::runtime_error&) '
                  '{ std::cout<<"caught"; } return 0; }\n')
        result = run_program(client, source, language="cpp", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "caught"
        assert any(e["t"] == "exception_raise" and e["path"] == "MODULES/errors.cpp"
                   for e in result["events"])
        assert any(e["t"] == "exception_catch" and e["path"] == "main.cpp"
                   for e in result["events"])
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_uncaught_module_exception_retains_file_aware_stack(self, client: Any) -> None:
        modules = {
            "MODULES/errors.hpp": "int fail();\n",
            "MODULES/errors.cpp": ('#include <stdexcept>\n#include "errors.hpp"\n'
                                   'int fail() { throw std::runtime_error("module failure"); }\n'),
        }
        source = '#include "MODULES/errors.hpp"\nint main() { return fail(); }\n'
        result = run_program(client, source, language="cpp", modules=modules)
        assert not result["errors"], result["errors"]
        uncaught = next(e for e in result["events"] if e["t"] == "exception_uncaught")
        assert any(frame["path"] == "MODULES/errors.cpp" for frame in uncaught["stack"])
        assert result["events"][-1]["status"] == "error"
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid
    def test_module_step_limit_keeps_valid_partial_trace(self, client: Any) -> None:
        modules = {
            "MODULES/loop.hpp": "int run();\n",
            "MODULES/loop.cpp": ('#include "loop.hpp"\nint run() {\n int n=0;\n'
                                 ' while(true) {\n  n+=1;\n }\n}\n'),
        }
        result = run_program(client, '#include "MODULES/loop.hpp"\nint main(){return run();}\n',
                             language="cpp", modules=modules, limits={"max_steps": 100})
        assert not result["errors"], result["errors"]
        assert any(e["t"] == "step_line" and e["path"] == "MODULES/loop.cpp"
                   for e in result["events"])
        assert result["events"][-1]["status"] == "step_limit"
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_module_cin_keeps_input_and_file_attribution(self, client: Any) -> None:
        modules = {
            "MODULES/read.hpp": "int read_number();\n",
            "MODULES/read.cc": ('#include <iostream>\n#include "read.hpp"\n'
                                'int read_number() { int n=0; std::cin>>n; return n; }\n'),
        }
        source = ('#include <iostream>\n#include "MODULES/read.hpp"\n'
                  'int main() { std::cout<<read_number()*2; return 0; }\n')
        result = run_program(client, source, language="cpp", modules=modules, stdin="21\n")
        assert not result["errors"], result["errors"]
        assert [e["text"] for e in result["events"] if e["t"] == "stdin_response"] == ["21"]
        assert any(e["t"] == "stdin_request" and e["path"] == "MODULES/read.cc"
                   for e in result["events"])
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "42"

    def test_invalid_or_missing_module_is_reported_before_execution(self, client: Any) -> None:
        rejected = run_program(client, "int main(){return 0;}\n", language="cpp",
                               modules={"MODULES/../outside.cpp": "int x=1;"})
        assert rejected["errors"] and "MODULES" in rejected["errors"][0]["message"]
        assert not rejected["header"] and not rejected["events"]
        missing = run_program(client, '#include "MODULES/missing.hpp"\nint main(){return 0;}\n',
                              language="cpp", modules={"MODULES/other.cc": "int other(){return 1;}\n"})
        assert not missing["errors"]
        assert any(e["t"] == "note" and "missing.hpp" in e["text"]
                   for e in missing["events"])
        assert missing["events"][-1]["status"] == "error"


@pytest.mark.skipif(
    not __import__("shutil").which("java") or not __import__("shutil").which("javac"),
    reason="Java MODULES requires a JDK",
)
class TestJavaWorkspace:
    def test_default_package_module_maps_unique_basename(self, client: Any) -> None:
        source = ('public class Main {\n'
                  ' public static void main(String[] args) { System.out.println(Helper.square(5)); }\n}\n')
        modules = {"MODULES/Helper.java": (
            'public class Helper {\n public static int square(int n) { return n*n; }\n}\n'
        )}
        result = run_program(client, source, language="java", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25\n"
        assert any(e["t"] == "frame_push" and e["func"] == "square"
                   and e["path"] == "MODULES/Helper.java" for e in result["events"])

    def test_step_limit_in_module_yields_valid_partial_trace(self, client: Any) -> None:
        source = ('import MODULES.Loops;\npublic class Main {\n'
                  ' public static void main(String[] args) { Loops.run(); }\n}\n')
        modules = {"MODULES/Loops.java": (
            'package MODULES;\npublic class Loops {\n'
            ' public static void run() {\n  int n=0;\n'
            '  while(true) { n++; }\n }\n}\n'
        )}
        result = run_program(client, source, language="java", modules=modules,
                             limits={"max_steps": 100})
        assert not result["errors"], result["errors"]
        assert result["events"][-1]["status"] == "step_limit"
        assert any(e["t"] == "step_line" and e["path"] == "MODULES/Loops.java"
                   for e in result["events"])
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_invalid_path_and_missing_class_report_clear_errors(self, client: Any) -> None:
        rejected = run_program(client, 'public class Main {}\n', language="java",
                               modules={"MODULES/../../Evil.java": "class Evil {}"})
        assert rejected["errors"] and "MODULES" in rejected["errors"][0]["message"]
        assert not rejected["header"] and not rejected["events"]
        missing = run_program(client, ('import MODULES.Missing;\npublic class Main {\n'
                                       ' public static void main(String[] args) {}\n}\n'),
                              language="java", modules={"MODULES/Other.java":
                                                        'package MODULES;\npublic class Other {}\n'})
        assert not missing["errors"], missing["errors"]
        assert any(e["t"] == "note" and "MODULES.Missing" in e["text"]
                   for e in missing["events"])
        assert missing["events"][-1]["status"] == "error"

    def test_objects_arrays_and_collections_are_observed_in_module(self, client: Any) -> None:
        source = ('import MODULES.Structures;\npublic class Main {\n'
                  ' public static void main(String[] args) {\n'
                  '  System.out.println(Structures.run());\n }\n}\n')
        modules = {"MODULES/Structures.java": (
            'package MODULES;\nimport java.util.*;\npublic class Structures {\n'
            ' static class Node { int value; Node next; Node(int n) { value=n; } }\n'
            ' public static int run() {\n'
            '  Node a=new Node(1), b=new Node(2); a.next=b;\n'
            '  int[] numbers={1,2};\n'
            '  ArrayList<Integer> list=new ArrayList<>(); list.add(3);\n'
            '  HashMap<String,Integer> map=new HashMap<>(); map.put("x",4);\n'
            '  return a.next.value+numbers[1]+list.get(0)+map.get("x");\n }\n}\n'
        )}
        result = run_program(client, source, language="java", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "11\n"
        assert any(e["t"] == "frame_push" and e["func"] == "run"
                   and e["path"] == "MODULES/Structures.java" for e in result["events"])
        assert any(e["t"] == "obj_new" and e["kind"] == "array" for e in result["events"])
        assert any(e["t"] == "obj_set" and e["key"] == "next"
                   and e["value"].get("ref") for e in result["events"])
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    @pytest.mark.parametrize("reader", ["Scanner", "BufferedReader"])
    def test_module_input_is_attributed_to_calling_file(self, client: Any, reader: str) -> None:
        source = ('import MODULES.Reader;\npublic class Main {\n'
                  ' public static void main(String[] args) throws Exception {\n'
                  '  System.out.println(Reader.read());\n }\n}\n')
        snippet = ('import java.util.Scanner;\n'
                   'Scanner input=new Scanner(System.in);\nreturn input.nextLine();'
                   if reader == "Scanner" else
                   'import java.io.*;\n'
                   'BufferedReader input=new BufferedReader(new InputStreamReader(System.in));\n'
                   'return input.readLine();')
        imports, body = snippet.split("\n", 1)
        modules = {"MODULES/Reader.java": (
            'package MODULES;\n' + imports + '\npublic class Reader {\n'
            ' public static String read() throws Exception {\n  ' + body + '\n }\n}\n'
        )}
        result = run_program(client, source, language="java", modules=modules, stdin="Ada\n")
        assert not result["errors"], result["errors"]
        assert [e["text"] for e in result["events"] if e["t"] == "stdin_response"] == ["Ada"]
        assert any(e["t"] == "stdin_request" and e["path"] == "MODULES/Reader.java"
                   for e in result["events"])
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "Ada\n"

    def test_module_exception_raise_and_main_catch_paths(self, client: Any) -> None:
        source = ('import MODULES.Failure;\npublic class Main {\n'
                  ' public static void main(String[] args) {\n'
                  '  try { Failure.fail(); } catch(IllegalArgumentException error) '
                  '{ System.out.print("caught"); }\n }\n}\n')
        modules = {"MODULES/Failure.java": (
            'package MODULES;\npublic class Failure {\n'
            ' public static void fail() {\n'
            '  throw new IllegalArgumentException("module failure");\n }\n}\n'
        )}
        result = run_program(client, source, language="java", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "caught"
        assert any(e["t"] == "exception_raise" and e["path"] == "MODULES/Failure.java"
                   for e in result["events"])
        assert any(e["t"] == "exception_catch" and e["path"] == "Main.java"
                   for e in result["events"])
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_uncaught_module_exception_keeps_file_aware_stack(self, client: Any) -> None:
        source = ('import MODULES.Failure;\npublic class Main {\n'
                  ' public static void main(String[] args) { Failure.fail(); }\n}\n')
        modules = {"MODULES/Failure.java": (
            'package MODULES;\npublic class Failure {\n'
            ' public static void fail() {\n'
            '  throw new IllegalArgumentException("module failure");\n }\n}\n'
        )}
        result = run_program(client, source, language="java", modules=modules)
        assert not result["errors"], result["errors"]
        uncaught = next(e for e in result["events"] if e["t"] == "exception_uncaught")
        assert any(frame["path"] == "MODULES/Failure.java" for frame in uncaught["stack"])
        assert result["events"][-1]["status"] == "error"
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_branch_and_counted_loop_are_attributed_to_module(self, client: Any) -> None:
        source = ('import MODULES.Calculations;\npublic class Main {\n'
                  ' public static void main(String[] args) {\n'
                  '  System.out.println(Calculations.sum(300));\n }\n}\n')
        modules = {"MODULES/Calculations.java": (
            'package MODULES;\npublic class Calculations {\n'
            ' public static int sum(int n) {\n'
            '  if (n > 0) {\n   int i=0;\n   int total=0;\n'
            '   for (; i<300; i++) {\n    total += i;\n   }\n'
            '   return total;\n  }\n  return 0;\n }\n}\n'
        )}
        result = run_program(client, source, language="java", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "44850\n"
        assert any(e["t"] == "branch" and e["path"] == "MODULES/Calculations.java"
                   and e["line"] == 4 and e["outcome"] == "taken" for e in result["events"])
        assert any(e["t"] == "collapse" and e["iterations"] >= 100 for e in result["events"])
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_module_static_field_and_class_method_are_visible(self, client: Any) -> None:
        source = ('import MODULES.State;\npublic class Main {\n'
                  ' public static void main(String[] args) {\n'
                  '  System.out.println(State.add(3));\n }\n}\n')
        modules = {"MODULES/State.java": (
            'package MODULES;\npublic class State {\n public static int count=0;\n'
            ' public static int add(int n) {\n  count+=n;\n  return count;\n }\n}\n'
        )}
        result = run_program(client, source, language="java", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "3\n"
        assert any(e["t"] == "frame_push" and e["func"] == "add"
                   and e["path"] == "MODULES/State.java" for e in result["events"])
        assert any(e["t"] == "var_set" and e["name"] == "count" and e["scope"] == "static"
                   and e["value"] == {"prim": 3} for e in result["events"])

    def test_packaged_main_and_crlf_module_hashes_are_exact(self, client: Any) -> None:
        source = ('package demo;\r\nimport MODULES.Calculations;\r\npublic class Main {\r\n'
                  ' public static void main(String[] args) {\r\n'
                  '  System.out.println(Calculations.square(5));\r\n }\r\n}\r\n')
        modules = {"MODULES/Calculations.java": (
            'package MODULES;\r\npublic class Calculations {\r\n'
            ' public static int square(int n) { return n*n; }\r\n}\r\n'
        )}
        result = run_program(client, source, language="java", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25\n"
        assert any(e["t"] == "frame_push" and e["func"] == "main" and e["path"] == "Main.java"
                   for e in result["events"])
        assert any(e["t"] == "frame_push" and e["func"] == "square"
                   and e["path"] == "MODULES/Calculations.java" for e in result["events"])
        for item in result["header"]["session"]["source_files"]:
            text = source if item["path"] == "Main.java" else modules[item["path"]]
            assert item["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()

    def test_same_filename_in_distinct_packages_keeps_source_identity(self, client: Any) -> None:
        source = ('import MODULES.left.Helper;\npublic class Main {\n'
                  ' public static void main(String[] args) {\n'
                  '  System.out.println(Helper.value()+MODULES.right.Helper.value());\n }\n}\n')
        modules = {
            "MODULES/left/Helper.java": ('package MODULES.left;\npublic class Helper {\n'
                                         ' public static int value() { return 10; }\n}\n'),
            "MODULES/right/Helper.java": ('package MODULES.right;\npublic class Helper {\n'
                                          ' public static int value() { return 20; }\n}\n'),
        }
        result = run_program(client, source, language="java", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "30\n"
        helpers = [e for e in result["events"] if e["t"] == "frame_push" and e["func"] == "value"]
        assert {e["path"] for e in helpers} == set(modules)
        assert {e["path"] for e in result["events"] if e["t"] == "step_line"
                and e["path"] in modules} == set(modules)
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_compiles_imports_and_traces_a_module(self, client: Any) -> None:
        source = ('import MODULES.Calculations;\npublic class Main {\n'
                  ' public static void main(String[] args) {\n'
                  '  System.out.println(Calculations.square(5));\n }\n}\n')
        modules = {"MODULES/Calculations.java": (
            'package MODULES;\npublic class Calculations {\n'
            ' public static int square(int n) {\n  int result=n*n;\n  return result;\n }\n}\n'
        )}
        result = run_program(client, source, language="java", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25\n"
        header = result["header"]["session"]
        assert {f["path"] for f in header["source_files"]} == {"Main.java", *modules}
        for item in header["source_files"]:
            text = source if item["path"] == "Main.java" else modules[item["path"]]
            assert item["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
        assert any(e["t"] == "frame_push" and e["func"] == "square"
                   and e["path"] == "MODULES/Calculations.java" for e in result["events"])
        assert any(e["t"] == "step_line" and e["path"] == "MODULES/Calculations.java"
                   and e["line"] == 4 for e in result["events"])
        assert any(e["t"] == "var_set" and e["name"] == "result"
                   and e["value"] == {"prim": 25} for e in result["events"])
        trace = {"schema": result["header"]["schema"], "session": header,
                 "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid


class TestPythonWorkspace:
    def test_imports_user_modules_and_reports_their_source(self, client: Any) -> None:
        modules = {
            "MODULES/calculations.py": "def square(n):\n    return n * n\n",
            "MODULES/helpers.py": "from MODULES.calculations import square\n\n"
                                  "def answer(n):\n    return square(n)\n",
        }
        source = "from MODULES.helpers import answer\nprint(answer(5))\n"
        result = run_program(client, source, modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25\n"
        header = result["header"]["session"]
        assert {f["path"] for f in header["source_files"]} == {"main.py", *modules}
        paths = {e["path"] for e in result["events"] if e["t"] == "step_line"}
        assert {"main.py", *modules} <= paths
        assert any(e["t"] == "frame_push" and e.get("path") == "MODULES/calculations.py"
                   and e["func"] == "square" for e in result["events"])
        document = {"schema": result["header"]["schema"], "session": header, "events": result["events"]}
        assert validate_trace(document).valid and check_trace_invariants(document).valid

    def test_package_relative_imports_and_standard_library_still_work(self, client: Any) -> None:
        modules = {
            "MODULES/nested/__init__.py": "",
            "MODULES/nested/calculations.py": "def square(n): return n * n\n",
            "MODULES/nested/helpers.py": "from .calculations import square\n"
                                         "def result(): return square(5)\n",
        }
        source = ("from collections import Counter\n"
                  "from MODULES.nested.helpers import result\n"
                  "print(result(), Counter([1, 2, 2])[2])\n")
        run = run_program(client, source, modules=modules)
        assert not run["errors"]
        assert "".join(e["text"] for e in run["events"] if e["t"] == "stdout") == "25 2\n"
        assert any(e["t"] == "step_line" and e["path"] == "MODULES/nested/calculations.py"
                   for e in run["events"])

    def test_exception_points_at_the_user_module(self, client: Any) -> None:
        result = run_program(client, "from MODULES.helpers import broken\nbroken()\n", modules={
            "MODULES/helpers.py": "def broken():\n    raise ValueError('module failure')\n"
        })
        assert not result["errors"], result["errors"]
        raised = [e for e in result["events"] if e["t"] == "exception_raise"]
        assert any(e["path"] == "MODULES/helpers.py" and e["line"] == 2 for e in raised)
        uncaught = next(e for e in result["events"] if e["t"] == "exception_uncaught")
        assert any(entry["path"] == "MODULES/helpers.py" for entry in uncaught["stack"])

    def test_missing_module_does_not_inherit_another_session(self, client: Any) -> None:
        source = "from MODULES.calculations import square\nprint(square(5))\n"
        first = run_program(client, source, modules={
            "MODULES/calculations.py": "def square(n): return n * n\n"
        })
        assert not first["errors"] and first["events"][-1]["status"] == "ok"
        second = run_program(client, source)
        assert not second["errors"] and second["events"][-1]["status"] == "error"
        assert any(e["t"] == "exception_uncaught" and e["type"] == "ModuleNotFoundError"
                   for e in second["events"])

    def test_expands_a_fold_inside_a_user_module(self, client: Any) -> None:
        modules = {"MODULES/calculations.py": (
            "def total(n):\n    value = 0\n    for i in range(n):\n        value += i\n    return value\n"
        )}
        source = "from MODULES.calculations import total\nprint(total(300))\n"
        original = run_program(client, source, modules=modules)
        assert not original["errors"]
        fold = next(e for e in original["events"] if e["t"] == "collapse")
        first = fold["from_iter"] + 4
        selected = {"region": fold["region"], "from_iter": first, "to_iter": first + 3}
        replay = run_program(client, source, modules=modules, expand=selected)
        assert not replay["errors"]
        assert {e["i"] for e in replay["events"] if e["t"] == "loop_iter"
                and e["region"] == fold["region"]} >= set(range(first, first + 4))
        assert [e["sha256"] for e in replay["header"]["session"]["source_files"]] == [
            e["sha256"] for e in original["header"]["session"]["source_files"]
        ]
        assert "".join(e["text"] for e in replay["events"] if e["t"] == "stdout") == "44850\n"
        trace = {"schema": replay["header"]["schema"],
                 "session": replay["header"]["session"], "events": replay["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_rejects_unsafe_workspace_paths_before_launch(self, client: Any) -> None:
        result = run_program(client, "print(1)\n", modules={"MODULES/../../outside.py": "x = 1"})
        assert result["errors"] and "MODULES" in result["errors"][0]["message"]
        assert not result["header"] and not result["events"]


@pytest.mark.parametrize("language,source,module", [
    ("python", "from MODULES.helper import square\r\nprint(square(5))\r\n",
     "def square(n):\r\n    return n * n\r\n"),
    ("javascript", "import {square} from './MODULES/helper.js';\r\n"
                   "console.log(square(5));\r\n",
     "export function square(n) {\r\n  return n * n;\r\n}\r\n"),
])
def test_workspace_digests_preserve_original_line_endings(client: Any, language: str,
                                                          source: str, module: str) -> None:
    if language == "javascript" and node_is_absent():
        pytest.skip("Node is not installed")
    extension = "py" if language == "python" else "js"
    result = run_program(client, source, language=language,
                         modules={f"MODULES/helper.{extension}": module})
    assert not result["errors"], result["errors"]
    assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25\n"
    files = result["header"]["session"]["source_files"]
    assert files[0]["sha256"] == hashlib.sha256(source.encode("utf-8")).hexdigest()
    assert files[1]["sha256"] == hashlib.sha256(module.encode("utf-8")).hexdigest()
    bom_source, bom_module = chr(0xfeff) + source, chr(0xfeff) + module
    bom = run_program(client, bom_source, language=language,
                      modules={f"MODULES/helper.{extension}": bom_module})
    assert not bom["errors"] and bom["events"][-1]["status"] == "ok"
    assert "".join(e["text"] for e in bom["events"] if e["t"] == "stdout") == "25\n"
    assert [f["sha256"] for f in bom["header"]["session"]["source_files"]] == [
        hashlib.sha256(text.encode("utf-8")).hexdigest() for text in (bom_source, bom_module)
    ]


@needs_node
class TestJavaScriptWorkspace:
    def test_relative_imports_trace_each_module_and_keep_heap_objects(self, client: Any) -> None:
        source = "import {answer} from './MODULES/helpers.js';\nconsole.log(answer(5));\n"
        modules = {
            "MODULES/helpers.js": "import {square} from './nested/calculations.js';\n"
                                  "export function answer(n) { const result = { value: square(n) }; "
                                  "return result.value; }\n",
            "MODULES/nested/calculations.js": "export function square(n) { return n * n; }\n",
        }
        result = run_program(client, source, language="javascript", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25\n"
        header = result["header"]["session"]
        assert {e["path"] for e in header["source_files"]} == {"main.js", *modules}
        assert {"main.js", *modules} <= {e["path"] for e in result["events"] if e["t"] == "step_line"}
        assert any(e["t"] == "step_line" and e["path"] == "MODULES/helpers.js"
                   and e["line"] == 2 for e in result["events"])
        assert any(e["t"] == "frame_push" and e.get("path") == "MODULES/nested/calculations.js"
                   and e["func"] == "square" for e in result["events"])
        assert any(e["t"] == "obj_new" for e in result["events"])
        assert any(e["t"] == "var_set" and e["name"] == "result" for e in result["events"])
        trace = {"schema": result["header"]["schema"], "session": header, "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_exception_in_module_reports_file_and_message(self, client: Any) -> None:
        result = run_program(client, "import {fail} from './MODULES/fail.js';\nfail();\n",
                             language="javascript", modules={
            "MODULES/fail.js": ("export function fail() {\n"
                                "  const message = 'module failure';\n"
                                "  throw new Error(message);\n}\n")
        })
        assert not result["errors"], result["errors"]
        raised = [e for e in result["events"] if e["t"] == "exception_raise"]
        assert any(e["path"] == "MODULES/fail.js" and e["line"] == 3
                   and e["message"] == "module failure" for e in raised)
        uncaught = next(e for e in result["events"] if e["t"] == "exception_uncaught")
        assert uncaught["message"] == "module failure"
        assert any(frame["path"] == "MODULES/fail.js" for frame in uncaught["stack"])
        trace = {"schema": result["header"]["schema"],
                 "session": result["header"]["session"], "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid


    def test_default_export_reexport_and_circular_relative_imports(self, client: Any) -> None:
        modules = {
            "MODULES/calc.js": "export default function square(n) { return n * n; }\n",
            "MODULES/bridge.js": "export { default as square } from './calc.js';\n",
            "MODULES/a.js": "import {b} from './b.js'; export function a() { return b() + 1; }\n",
            "MODULES/b.js": "import {a} from './a.js'; export function b() { return 24; }\n",
            "MODULES/double.js": "export default n => n * 2;\n",
        }
        source = ("import {square} from './MODULES/bridge.js';\n"
                  "import {a} from './MODULES/a.js';\n"
                  "import double from './MODULES/double.js';\n"
                  "import {basename} from 'node:path';\n"
                  "console.log(square(5), a(), double(5), basename('/tmp/helper.js'));\n")
        result = run_program(client, source, language="javascript", modules=modules)
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25 25 10 helper.js\n"
        assert any(e["t"] == "frame_push" and e.get("path") == "MODULES/double.js"
                   and e["func"] == "default" for e in result["events"])
        assert any(e["t"] == "frame_push" and e.get("path") == "MODULES/calc.js"
                   and e["func"] == "square" for e in result["events"])
        trace = {"schema": result["header"]["schema"], "session": result["header"]["session"],
                 "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_missing_or_nonworkspace_import_is_a_clear_program_error(self, client: Any) -> None:
        modules = {"MODULES/present.js": "export const value = 1;\n"}
        for specifier, expected in (("./MODULES/missing.js", "Cannot resolve"),
                                    ("left-pad", "Only relative MODULES or Node built-in"),
                                    ("../../outside.js", "Cannot resolve")):
            source = f"import {{value}} from '{specifier}';\nconsole.log(value);\n"
            result = run_program(client, source, language="javascript", modules=modules)
            assert not result["errors"], result["errors"]
            end = result["events"][-1]
            assert end["t"] == "run_end" and end["status"] == "error"
            assert any(e["t"] == "exception_uncaught" and expected in e["message"]
                       for e in result["events"])

    def test_module_prompt_and_bounded_loop_remain_replayable(self, client: Any) -> None:
        source = "import {accumulate} from './MODULES/math.js';\nconsole.log(accumulate(300));\n"
        modules = {"MODULES/math.js": (
            "export function accumulate(n) { const who = prompt('Name?'); "
            "let sum = 0; for (let i=0; i<n; i++) { sum += i; } "
            "console.log(who); return sum; }\n"
        )}
        original = run_program(client, source, language="javascript", modules=modules, stdin="Ada\n")
        assert not original["errors"], original["errors"]
        fold = next(e for e in original["events"] if e["t"] == "collapse")
        first = fold["from_iter"] + 4
        selected = {"region": fold["region"], "from_iter": first, "to_iter": first + 3}
        expanded = run_program(client, source, language="javascript", modules=modules,
                               stdin="Ada\n", expand=selected)
        assert not expanded["errors"], expanded["errors"]
        for result in (original, expanded):
            assert [e["text"] for e in result["events"] if e["t"] == "stdin_response"] == ["Ada"]
            assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "Ada\n44850\n"
            trace = {"schema": result["header"]["schema"], "session": result["header"]["session"],
                     "events": result["events"]}
            assert validate_trace(trace).valid and check_trace_invariants(trace).valid
        assert {e["i"] for e in expanded["events"] if e["t"] == "loop_iter"
                and e["region"] == fold["region"]} >= set(range(first, first + 4))
    def test_shebang_sources_keep_original_digest_and_lines(self, client: Any) -> None:
        source = "#!/usr/bin/env node\nimport {square} from './MODULES/calcs.js';\nconsole.log(square(5));\n"
        module = "#!/usr/bin/env node\nexport function square(n) { return n*n; }\n"
        result = run_program(client, source, language="javascript", modules={"MODULES/calcs.js": module})
        assert not result["errors"], result["errors"]
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "25\n"
        files = result["header"]["session"]["source_files"]
        assert files[0]["sha256"] == hashlib.sha256(source.encode()).hexdigest()
        assert files[1]["sha256"] == hashlib.sha256(module.encode()).hexdigest()
        assert any(e["t"] == "step_line" and e["path"] == "MODULES/calcs.js"
                   and e["line"] == 2 for e in result["events"])

    def test_invalid_module_source_keeps_valid_partial_trace(self, client: Any) -> None:
        result = run_program(client, "import {x} from './MODULES/broken.js';\n",
                             language="javascript", modules={"MODULES/broken.js": "export const x = ;\n"})
        assert not result["errors"], result["errors"]
        assert {e["path"] for e in result["header"]["session"]["source_files"]} == {
            "main.js", "MODULES/broken.js"
        }
        assert any(e["t"] == "note" and "MODULES/broken.js" in e["text"]
                   for e in result["events"])
        assert result["events"][-1]["status"] == "error"
        trace = {"schema": result["header"]["schema"], "session": result["header"]["session"],
                 "events": result["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid

    def test_module_loop_regions_are_unique_and_budgets_remain_valid(self, client: Any) -> None:
        source = ("import {sum} from './MODULES/loop.js';\n"
                  "let offset = 0; for (let i=0; i<2; i++) { offset += i; }\n"
                  "console.log(sum(300) + offset);\n")
        modules = {"MODULES/loop.js": (
            "export function sum(n) { let total = 0; "
            "for (let i=0; i<n; i++) { total += i; } return total; }\n"
        )}
        result = run_program(client, source, language="javascript", modules=modules)
        assert not result["errors"], result["errors"]
        regions = [e["region"] for e in result["events"] if e["t"] == "loop_enter"]
        assert len(regions) == len(set(regions)) == 2
        assert "".join(e["text"] for e in result["events"] if e["t"] == "stdout") == "44851\n"
        limited = run_program(client, "import {run} from './MODULES/loop.js'; run();",
                              language="javascript", modules={
            "MODULES/loop.js": "export function run(){ let x=0; while(true) { x += 1; } }"
        }, limits={"max_steps": 100})
        assert not limited["errors"], limited["errors"]
        assert limited["events"][-1]["status"] == "step_limit"
        trace = {"schema": limited["header"]["schema"],
                 "session": limited["header"]["session"], "events": limited["events"]}
        assert validate_trace(trace).valid and check_trace_invariants(trace).valid


class TestLoopExpansion:
    @pytest.mark.parametrize("language", ["python", "javascript"])
    def test_rerun_exposes_only_selected_iterations(self, client: Any, language: str) -> None:
        if language == "javascript" and node_is_absent():
            pytest.skip("Node is not installed")
        source = (
            "total=0\nfor i in range(300):\n    total+=i\nprint(total)\n"
            if language == "python" else
            "let total=0;\nfor(let i=0;i<300;i++){\n  total+=i;\n}\nconsole.log(total);\n"
        )
        original = run_program(client, source, language=language)
        assert not original["errors"]
        fold = next(e for e in original["events"] if e["t"] == "collapse")
        first = fold["from_iter"] + 10
        replay = run_program(client, source, language=language, expand={
            "region": fold["region"], "from_iter": first, "to_iter": first + 3
        })
        assert not replay["errors"], replay["errors"]
        detailed = {e["i"] for e in replay["events"]
                    if e["t"] == "loop_iter" and e["region"] == fold["region"]}
        assert set(range(first, first + 4)) <= detailed
        assert "".join(e["text"] for e in original["events"] if e["t"] == "stdout") == (
            "".join(e["text"] for e in replay["events"] if e["t"] == "stdout")
        )
        document = {"schema": replay["header"]["schema"],
                    "session": replay["header"]["session"], "events": replay["events"]}
        assert validate_trace(document).valid and check_trace_invariants(document).valid

    def test_nested_region_expansion_preserves_other_loops(self, client: Any) -> None:
        source = ("total=0\nfor outer in range(2):\n"
                  "    for inner in range(250):\n        total+=inner\nprint(total)\n")
        original = run_program(client, source)
        assert not original["errors"]
        folds = [e for e in original["events"] if e["t"] == "collapse"]
        assert len({e["region"] for e in folds}) >= 2
        selected = folds[-1]
        first = selected["from_iter"] + 5
        replay = run_program(client, source, expand={
            "region": selected["region"], "from_iter": first, "to_iter": first + 7
        })
        assert not replay["errors"]
        assert {e["i"] for e in replay["events"] if e["t"] == "loop_iter"
                and e["region"] == selected["region"]} >= set(range(first, first + 8))
        assert "".join(e["text"] for e in replay["events"] if e["t"] == "stdout") == "62250\n"
        assert any(e["t"] == "collapse" and e["region"] != selected["region"]
                   for e in replay["events"])
        document = {"schema": replay["header"]["schema"],
                    "session": replay["header"]["session"], "events": replay["events"]}
        assert validate_trace(document).valid and check_trace_invariants(document).valid

    def test_output_inside_a_loop_is_never_swallowed_by_expansion(self, client: Any) -> None:
        source = ("total=0\nfor i in range(300):\n    total+=i\n"
                  "    if i==150:\n        print('middle')\nprint(total)\n")
        original = run_program(client, source)
        assert not original["errors"]
        fold = next(e for e in original["events"] if e["t"] == "collapse")
        assert fold["to_iter"] < 150
        replay = run_program(client, source, expand={
            "region": fold["region"], "from_iter": fold["from_iter"] + 4,
            "to_iter": fold["from_iter"] + 7
        })
        assert not replay["errors"]
        replay_output = "".join(e["text"] for e in replay["events"] if e["t"] == "stdout")
        original_output = "".join(e["text"] for e in original["events"] if e["t"] == "stdout")
        assert replay_output == original_output == "middle\n44850\n"
        assert [e["status"] for e in replay["events"] if e["t"] == "run_end"] == ["ok"]

    def test_large_loop_keeps_expansion_detail_bounded(self, client: Any) -> None:
        source = "total=0\nfor i in range(5000):\n    total+=i\nprint(total)\n"
        original = run_program(client, source)
        assert not original["errors"]
        folds = [e for e in original["events"] if e["t"] == "collapse"]
        selected = folds[len(folds) // 2]
        first = selected["from_iter"] + 10
        replay = run_program(client, source, expand={
            "region": selected["region"], "from_iter": first, "to_iter": first + 31
        })
        assert not replay["errors"]
        raw_before = {e["i"] for e in original["events"] if e["t"] == "loop_iter"}
        raw_after = {e["i"] for e in replay["events"] if e["t"] == "loop_iter"}
        newly_visible = raw_after - raw_before
        assert set(range(first, first + 32)) <= newly_visible
        # The three buffered tail iterations plus the current iteration preceding the
        # selected window may also become visible when the earlier fold is flushed.
        assert 32 <= len(newly_visible) <= 36
        assert len(raw_after) + sum(e["iterations"] for e in replay["events"]
                                    if e["t"] == "collapse") == 5000
        assert len(replay["events"]) < 1000, "detail must stay bounded instead of replaying all 5000 iterations"
        assert "".join(e["text"] for e in replay["events"] if e["t"] == "stdout") == "12497500\n"

    def test_rejects_out_of_range_or_native_expansion(self, client: Any) -> None:
        for language, selection in (("python", {"region": 1, "from_iter": 0, "to_iter": 64}),
                                    ("java", {"region": 1, "from_iter": 0, "to_iter": 1})):
            result = run_program(client, "print(1)", language=language, expand=selection)
            assert result["errors"] and "expan" in result["errors"][0]["message"].lower()


@needs_node
class TestRunningJavaScript:
    """The same seams as `TestRunning`, through the other adapter.

    These are not duplicates for the sake of symmetry. Everything from the spawn onwards is shared code
    reading a subprocess's stdout, and the *only* way to find out whether it is genuinely language-agnostic
    or merely Python-shaped is to put a second language through it. The first attempt at this failed at
    startup, because Node cannot boot under the address-space rlimit the server applied to every child.
    """

    def test_a_trace_survives_the_round_trip_intact(self, client: Any) -> None:
        result = run_program(
            client, "let x = 1;\nlet y = x + 2;\nconsole.log(y);\n", language="javascript"
        )
        assert not result["errors"], result["errors"]
        document = {
            "schema": result["header"]["schema"],
            "session": result["header"]["session"],
            "events": result["events"],
        }
        shape = validate_trace(document)
        assert shape.valid, shape.describe()
        coherence = check_trace_invariants(document)
        assert coherence.valid, coherence.describe()

    def test_the_header_says_which_language_ran(self, client: Any) -> None:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({"type": "run", "language": "javascript", "source": "let x = 1;\n"})
            first = socket.receive_json()
        assert first["type"] == "session"
        assert first["session"]["language"] == "javascript"
        assert first["session"]["language_version"].startswith("v"), "Node reports versions as vX.Y.Z"

    def test_program_output_is_relayed(self, client: Any) -> None:
        result = run_program(
            client, "for (let i = 0; i < 3; i++) {\n  console.log(i);\n}\n", language="javascript"
        )
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert printed == "0\n1\n2\n"

    def test_the_header_reports_the_guards_that_are_really_in_force(self, client: Any) -> None:
        result = run_program(client, "let x = 1;\n", language="javascript")
        guards = result["header"]["session"].get("guards_active")
        assert guards, "a run must state what was protecting it"
        joined = " ".join(guards).lower()
        # The permission model has to be on, or the run is unguarded and the UI would have to say so.
        assert "permission model" in joined
        assert "no sandbox" not in joined
        # And it must not claim the one thing node cannot do.
        assert "network not restricted" in joined

    def test_a_variable_declared_in_a_block_does_not_break_the_program(self, client: Any) -> None:
        """The instrumenter observes variables by naming them, so it has to know what is still in scope.

        Worth a server test and not only a unit test: this is the shape of almost every real JavaScript
        program, and when it was wrong the failure was a ReferenceError *in the user's program* rather than
        anything that looked like a flow_view bug.
        """
        result = run_program(
            client,
            "let x = 1;\nif (x > 0) {\n  let y = 2;\n  x = x + y;\n}\nconsole.log(x);\n",
            language="javascript",
        )
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert printed == "3\n"
        assert not [e for e in result["events"] if e["t"] == "exception_uncaught"]

    def test_an_infinite_loop_is_stopped_and_still_yields_a_usable_trace(self, client: Any) -> None:
        result = run_program(
            client,
            "let n = 0;\nwhile (true) {\n  n += 1;\n}\n",
            language="javascript",
            limits={"max_steps": 400},
        )
        end = [e for e in result["events"] if e["t"] == "run_end"]
        assert end and end[0]["status"] == "step_limit"
        document = {
            "schema": result["header"]["schema"],
            "session": result["header"]["session"],
            "events": result["events"],
        }
        # Balanced frames matter most here: a truncated run still has to close what it opened.
        assert check_trace_invariants(document).valid

    def test_a_failing_program_is_a_result_not_an_error(self, client: Any) -> None:
        result = run_program(
            client, "const v = [1];\nconsole.log(v[9].length);\n", language="javascript"
        )
        assert not result["errors"], "a program that throws is not a server error"
        end = [e for e in result["events"] if e["t"] == "run_end"]
        assert end[0]["status"] == "error"
        uncaught = [e for e in result["events"] if e["t"] == "exception_uncaught"]
        assert uncaught and uncaught[0]["type"] == "TypeError"
        assert uncaught[0]["stack"], "an uncaught exception must report where it happened"

    def test_a_syntax_error_is_reported_on_the_offending_program(self, client: Any) -> None:
        result = run_program(client, "function broken(\n", language="javascript")
        notes = [e["text"] for e in result["events"] if e["t"] == "note"]
        assert any("parse" in note.lower() for note in notes)

    def test_prefilled_stdin_produces_a_run_with_no_human_involved(self, client: Any) -> None:
        result = run_program(
            client,
            "const name = prompt('Name: ');\n"
            "const age = Number(prompt('Age: '));\n"
            "console.log(name, age);\n",
            language="javascript",
            stdin="Ada\n36\n",
        )
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert "Ada 36" in printed
        responses = [e for e in result["events"] if e["t"] == "stdin_response"]
        assert len(responses) == 2, "the answers must be recorded so a replay needs no human"
        # Labelled by the end that supplied them, not guessed at from how fast the read returned.
        assert [r["source"] for r in responses] == ["prefilled", "prefilled"]

    def test_a_long_loop_arrives_folded_and_still_reports_the_right_answer(
        self, client: Any
    ) -> None:
        """Collapsing, through the server, with the JavaScript collapser rather than the Python one."""
        result = run_program(
            client,
            "let total = 0;\nfor (let i = 0; i < 20000; i++) {\n  total += i;\n}\nconsole.log(total);\n",
            language="javascript",
        )
        assert not result["errors"], result["errors"]
        folds = [e for e in result["events"] if e["t"] == "collapse"]
        assert folds, "a twenty-thousand iteration loop must not arrive one step at a time"

        folded = sum(f["iterations"] for f in folds)
        verbatim = len([e for e in result["events"] if e["t"] == "loop_iter"])
        assert folded + verbatim == 20000, "every iteration must be accounted for exactly once"

        # The whole point of folding: the summary is shorter, and the answer is still exact.
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert printed.strip() == str(sum(range(20000)))

    def test_events_arrive_batched_rather_than_one_per_frame(self, client: Any) -> None:
        # One socket frame per event would spend more time framing than working.
        #
        # The program deliberately has no loop long enough to be folded. It used to be
        # `for i in range(120)`, which stopped producing enough events to say anything about batching
        # once loop collapsing arrived - the test was failing because a different feature had started
        # working, which is not a useful thing for a test to tell you.
        session = client.post("/api/session").json()
        batches = 0
        total = 0
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json(
                {
                    "type": "run",
                    "language": "python",
                    "source": (
                        "def work(n):\n"
                        "    total = 0\n"
                        "    for i in range(15):\n"
                        "        total += i * n\n"
                        "    return total\n"
                        "\n"
                        "out = []\n"
                        "for k in range(19):\n"
                        "    out.append(work(k))\n"
                    ),
                }
            )
            while True:
                message = socket.receive_json()
                if message.get("type") == "events":
                    batches += 1
                    total += len(message["events"])
                elif message.get("type") in ("complete", "error"):
                    break
        assert total > 300
        assert batches < total, "events must be grouped, not sent individually"

    def test_python_long_loop_arrives_folded_and_still_reports_the_right_answer(
        self, client: Any
    ) -> None:
        """Loop collapsing, through the whole server path rather than in-process.

        Twenty thousand iterations is already more than a browser should be asked to hold one event at
        a time. What matters is that shortening the trace did not cost the answer: the sum is exact,
        and every iteration is still accounted for between the folds and the ones kept verbatim.
        """
        result = run_program(
            client,
            "total = 0\nfor i in range(20000):\n    total += i\nprint(total)\n",
        )
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert printed.strip() == str(sum(range(20000)))

        folds = [e for e in result["events"] if e["t"] == "collapse"]
        assert folds, "a 20000-iteration loop arrived unfolded"

        folded = sum(f["iterations"] for f in folds)
        verbatim = len([e for e in result["events"] if e["t"] == "loop_iter"])
        assert folded + verbatim == 20000, (
            f"{folded} folded plus {verbatim} kept is not 20000 - iterations went missing"
        )
        assert len(result["events"]) < 2000, (
            f"{len(result['events'])} events for 20000 iterations is not folded enough to help"
        )
        # The work is reported even though the steps are not.
        iterations = sum(
            int((f.get("metrics") or {}).get("iteration", 0)) for f in folds
        ) + sum(e["delta"] for e in result["events"] if e["t"] == "metric" and e["name"] == "iteration")
        assert iterations == 20000, f"the trace claims {iterations} iterations, not 20000"


class TestGuards:
    @pytest.mark.parametrize(
        ("label", "source"),
        [
            ("network", "import socket\ns = socket.socket()\n"),
            ("subprocess", "import os\nos.system('echo hi')\n"),
            ("write outside the run directory", "open('/tmp/fv_escape.txt', 'w').write('x')\n"),
        ],
    )
    def test_accidents_are_refused_with_an_explanation(
        self, client: Any, label: str, source: str
    ) -> None:
        result = run_program(client, source)
        uncaught = [e for e in result["events"] if e["t"] == "exception_uncaught"]
        assert uncaught, f"{label} should have been refused"
        assert "flow_view" in uncaught[0]["message"], "the refusal must say who refused and why"

    def test_writing_inside_the_run_directory_is_allowed(self, client: Any) -> None:
        # Reads and local writes are ordinary program behaviour; only escaping the directory is not.
        result = run_program(client, "open('out.txt', 'w').write('x')\nprint('wrote')\n")
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert "wrote" in printed



#: Execution budget for the tests below, in milliseconds.
#:
#: The runner gives up on a silent child after the budget plus five seconds. That is what guarantees
#: the server always eventually says something, which is what lets these tests wait on the socket
#: without a timeout of their own.
DEADLOCK_BUDGET_MS = 3000

#: How long these tests will let an unanswered question stand before the runner ends the run.
#:
#: The real value is fifteen minutes, because the alternative is interrupting somebody mid-thought.
#: A test cannot wait that long, so it shortens it.
TEST_UNANSWERED_DEADLINE = 20


def await_event(socket: Any, kind: str, *, limit: int = 400) -> dict[str, Any] | None:
    """Wait for one event of `kind`, or return None once the run is over without producing one.

    The `or return None` is the whole point, and it is why none of this needs a timeout.

    A loop that only looks for the event it wants will sit on `receive_json()` forever after the run has
    finished and the server has stopped talking. That is a hang, not a failure: it reports nothing and
    takes forever doing it. An earlier version of these tests wrapped the whole conversation in a
    thread with a deadline, which failed the test correctly and then wedged the socket, so the fixture
    teardown hung instead. Bounding the wait by *the run ending* rather than by elapsed time removes
    the need for the thread, because the runner's own deadline guarantees the run does end.
    """
    for _ in range(limit):
        message = socket.receive_json()
        kind_in = message.get("type")
        if kind_in == "events":
            for event in message["events"]:
                if event["t"] == kind:
                    return event
        elif kind_in in ("complete", "error", "stopped"):
            return None
    return None


@pytest.fixture
def impatient(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten the wait for an answer nobody gives, so a broken stdin path fails in seconds."""
    from flow_view_server import runner as runner_module

    monkeypatch.setattr(runner_module, "UNANSWERED_DEADLINE", TEST_UNANSWERED_DEADLINE)


class TestAProgramThatStopsToAskAQuestion:
    """Interactive input, which needs events to reach the browser *before* the program can continue.

    Three separate buffers used to swallow the question, and all three had to be fixed for any of
    this to work:

      - the tracer block-buffered its stdout, so the `stdin_request` sat in an 8 KB buffer;
      - this server batched events and only ever decided to flush when the *next* event arrived,
        which for a blocked program is never;
      - and prefilled input was written without the newline that `input()` needs to return.

    Each one on its own is enough to hang the run with the UI showing "running", so each one gets a
    test that fails rather than hangs.
    """

    def test_three_interactive_questions_complete_in_order(self, client: Any, impatient: None) -> None:
        session = client.post("/api/session").json()
        with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
            socket.send_json({
                "type": "run", "language": "python",
                "source": 'a = input("first? ")\nb = input("second? ")\n'
                          'c = input("third? ")\nprint(a, b, c)\n',
                "limits": {"wall_ms": DEADLOCK_BUDGET_MS},
            })
            events: list[dict[str, Any]] = []
            prompts: list[str] = []
            answers = iter(["Ada", "Grace", "Lin"])
            for _ in range(400):
                message = socket.receive_json()
                if message["type"] == "events":
                    for event in message["events"]:
                        events.append(event)
                        if event["t"] == "stdin_request":
                            prompts.append(event["prompt"])
                            socket.send_json({"type": "stdin", "text": next(answers)})
                elif message["type"] in ("complete", "error"):
                    assert message["type"] == "complete", message
                    break
            else:
                pytest.fail("interactive program did not complete")
        assert prompts == ["first? ", "second? ", "third? "]
        responses = [e for e in events if e["t"] == "stdin_response"]
        assert [e["text"] for e in responses] == ["Ada", "Grace", "Lin"]
        assert [e["source"] for e in responses] == ["interactive"] * 3
        assert "".join(e["text"] for e in events if e["t"] == "stdout") == "Ada Grace Lin\n"
        assert any(e["t"] == "run_end" and e["status"] == "ok" for e in events)

    def test_the_question_reaches_the_browser_before_the_answer_is_given(self, client: Any, impatient: None) -> None:
        session = client.post("/api/session").json()

        def conversation() -> dict[str, Any]:
            with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
                socket.send_json(
                    {
                        "type": "run",
                        "language": "python",
                        "source": 'age = input("how old? ")\nprint("in ten years:", int(age) + 10)\n',
                        # A short budget so a regression ends the child in seconds. Waiting on a
                        # person is discounted, so this does not constrain the conversation itself.
                        "limits": {"wall_ms": DEADLOCK_BUDGET_MS},
                    }
                )
                # Nothing has been sent as stdin. The request must still arrive, or there is no way
                # for anyone to know an answer is wanted.
                asked = await_event(socket, "stdin_request")
                if asked is None:
                    return {"asked": None, "events": [], "errors": [], "header": {}}
                socket.send_json({"type": "stdin", "text": "32"})
                return {"asked": asked, **collect(socket)}

        result = conversation()
        assert result["asked"] is not None, (
            "the program's question never reached the browser, so nobody could have answered it"
        )
        assert result["asked"]["prompt"] == "how old? "
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert "in ten years: 42" in printed
        answered = [e for e in result["events"] if e["t"] == "stdin_response"]
        assert [e["text"] for e in answered] == ["32"]
        assert answered[0]["source"] == "interactive"

    def test_a_partial_batch_is_sent_while_the_program_is_quiet(self, client: Any, impatient: None) -> None:
        """The deadlock in miniature: too few events to fill a batch, then silence.

        Whatever has been collected has to go out on the timer, not on the arrival of an event that
        will never come.

        This asks for a specific event rather than "anything at all". Written the loose way it passed
        even with the flush removed, because the timeout note the runner eventually produces counted as
        an arrival — a test that was satisfied by the run failing.
        """
        session = client.post("/api/session").json()

        def wait_for_the_assignment() -> dict[str, Any] | None:
            with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
                socket.send_json(
                    {
                        "type": "run",
                        "language": "python",
                        "source": 'x = 1\ny = input("more? ")\n',
                        "limits": {"wall_ms": DEADLOCK_BUDGET_MS},
                    }
                )
                # `x = 1` happens before the program blocks, so this event exists and is stuck in a
                # partial batch behind an event that will never arrive.
                return await_event(socket, "var_set")

        landed = wait_for_the_assignment()
        assert landed is not None, "a partial batch was held until the run ended"
        assert landed["name"] == "x"

    def test_a_slow_answer_does_not_end_the_run_for_being_unresponsive(self, client: Any, impatient: None) -> None:
        """Silence while waiting for a person is not a program that has hung.

        The read deadline is the execution budget plus five seconds, and it used to apply even while
        the program sat on a question. Take longer than that to answer and the run was killed with
        "The program stopped responding", which blamed the program for the time you spent reading.
        """
        import time

        session = client.post("/api/session").json()
        budget_ms = 100  # so the old deadline would have been ~5.1s

        def slow_conversation() -> dict[str, Any]:
            with client.websocket_connect(f"/api/session/{session['id']}/ws") as socket:
                socket.send_json(
                    {
                        "type": "run",
                        "language": "python",
                        "source": 'n = input("n? ")\nprint("got", n)\n',
                        "limits": {"wall_ms": budget_ms},
                    }
                )
                if await_event(socket, "stdin_request") is None:
                    return {"asked": False, "events": [], "errors": [], "header": {}}
                # Longer than the old deadline, and far longer than the execution budget.
                time.sleep(7)
                socket.send_json({"type": "stdin", "text": "4"})
                return {"asked": True, **collect(socket)}

        result = slow_conversation()
        assert result["asked"], "the question never arrived, so this proves nothing about waiting"
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert "got 4" in printed
        complaints = [
            e["text"]
            for e in result["events"]
            if e["t"] == "note" and "stopped responding" in e.get("text", "")
        ]
        assert not complaints, f"the run was blamed for waiting: {complaints}"

    def test_prefilled_input_without_a_trailing_newline_still_completes(self, client: Any, impatient: None) -> None:
        # The input box is a textarea. A user who types one value and presses Run leaves no newline,
        # and `input()` reads a *line*, so the run used to hang forever on a read that could not
        # return.
        result = run_program(
            client,
            'name = input()\nprint("hello", name)\n',
            stdin="Ada",
            limits={"wall_ms": DEADLOCK_BUDGET_MS},
        )
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert "hello Ada" in printed

    def test_several_prefilled_values_without_a_final_newline_all_arrive(self, client: Any, impatient: None) -> None:
        result = run_program(
            client,
            "a = input()\nb = input()\nprint(int(a) + int(b))\n",
            stdin="20\n22",
            limits={"wall_ms": DEADLOCK_BUDGET_MS},
        )
        printed = "".join(e["text"] for e in result["events"] if e["t"] == "stdout")
        assert "42" in printed
