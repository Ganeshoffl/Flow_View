"""Actual JDI execution and Universal Trace validation for Java programs."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]

sys.path.insert(0, str(ROOT / "packages/trace-schema/python"))
from flow_view_schema import check_trace_invariants, validate_trace  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def jdk() -> None:
    if not shutil.which("java") or not shutil.which("javac"):
        pytest.skip("JDK required for JDI tracing")


def trace_java(
    tmp_path: Path,
    source: str,
    *,
    stdin: str = "",
    max_steps: int = 200000,
    memory_mb: int = 512,
    output_bytes: int = 1048576,
    wall_ms: int = 30000,
    modules: dict[str, str] | None = None,
) -> list[dict]:
    program = tmp_path / "Main.java"
    program.write_text(source, encoding="utf-8")
    if modules:
        for relative, text in modules.items():
            path = tmp_path / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
    args = [
            "java",
            "--add-modules",
            "jdk.jdi",
            "--source",
            "11",
            str(ROOT / "adapters/java/FlowViewJdi.java"),
            "--source",
            str(program),
            "--max-steps",
            str(max_steps),
            "--memory-mb",
            str(memory_mb),
            "--output-bytes",
            str(output_bytes),
            "--wall-ms",
            str(wall_ms),
        ]
    if modules:
        args.extend(["--modules-dir", str(tmp_path / "MODULES")])
    result = subprocess.run(
        args,
        input=stdin,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert not result.stderr, result.stderr[-1000:]
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert records and records[0]["session"]["language"] == "java"
    trace = {**records[0], "events": records[1:]}
    assert validate_trace(trace).valid, validate_trace(trace).describe()
    assert check_trace_invariants(trace).valid, check_trace_invariants(trace).describe()
    return records[1:]


def test_java_workspace_package_import_traces_both_files(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "import MODULES.Calculations;\npublic class Main {\n"
        "public static void main(String[] args) {\n"
        "System.out.println(Calculations.square(5));\n}\n}\n",
        modules={
            "MODULES/Calculations.java": "package MODULES;\npublic class Calculations {\n"
            "public static int square(int n) {\nint result=n*n;\nreturn result;\n}\n}\n",
        },
    )
    assert events[-1]["status"] == "ok"
    assert "".join(e["text"] for e in events if e["t"] == "stdout") == "25\n"
    assert any(
        e["t"] == "frame_push" and e["func"] == "square" and e["path"] == "MODULES/Calculations.java"
        for e in events
    )
    assert any(
        e["t"] == "step_line" and e["path"] == "MODULES/Calculations.java" for e in events
    )


def test_java_workspace_rejects_symlink_direct_invocation(tmp_path: Path) -> None:
    """The adapter enforces its own filesystem boundary, even without the server."""
    program = tmp_path / "Main.java"
    program.write_text("public class Main { public static void main(String[] a) {} }", encoding="utf-8")
    module_dir = tmp_path / "MODULES"
    module_dir.mkdir()
    outside = tmp_path / "outside.java"
    outside.write_text("class Outside {}", encoding="utf-8")
    try:
        (module_dir / "Outside.java").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Creating symlinks requires OS permission")
    result = subprocess.run(
        ["java", "--add-modules", "jdk.jdi", "--source", "11",
         str(ROOT / "adapters/java/FlowViewJdi.java"), "--source", str(program),
         "--modules-dir", str(module_dir)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert "MODULES cannot contain symlinks or escaped files" in result.stderr
    assert not result.stdout


def test_java_workspace_rejects_unlisted_source_direct_invocation(tmp_path: Path) -> None:
    program = tmp_path / "Main.java"
    program.write_text("public class Main { public static void main(String[] a) {} }", encoding="utf-8")
    module_dir = tmp_path / "MODULES"
    module_dir.mkdir()
    (module_dir / "notes.txt").write_text("not Java", encoding="utf-8")
    result = subprocess.run(
        ["java", "--add-modules", "jdk.jdi", "--source", "11",
         str(ROOT / "adapters/java/FlowViewJdi.java"), "--source", str(program),
         "--modules-dir", str(module_dir)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert "Invalid or duplicate MODULES source" in result.stderr
    assert not result.stdout


def test_java_package_main_uses_declared_class_name(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "package demo;\npublic class Main {\n"
        "public static void main(String[] args){\nint n=2;\n"
        "System.out.println(n);\n}\n}\n",
    )
    assert events[-1]["status"] == "ok"
    assert "".join(e["text"] for e in events if e["t"] == "stdout") == "2\n"


def test_java_stack_args_and_return_values(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "public class Main {\nstatic int fact(int n){\nif(n<2)return 1;\n"
        "return n*fact(n-1);\n}\npublic static void main(String[] args){\n"
        "int result=fact(4);\nSystem.out.println(result);\n}\n}\n",
    )
    calls = [e for e in events if e["t"] == "frame_push" and e["func"] == "fact"]
    assert len(calls) == 4
    assert calls[0]["args"] == [{"name": "n", "value": {"prim": 4}}]
    assert any(
        e["t"] == "var_set" and e["name"] == "result" and e["value"] == {"prim": 24} for e in events
    )
    assert "".join(e["text"] for e in events if e["t"] == "stdout") == "24\n"
    assert events[-1]["status"] == "ok"
    main_frame = next(e["frame"] for e in events if e["t"] == "frame_push" and e["func"] == "main")
    assert all(
        "return_value" not in e
        for e in events
        if e["t"] == "frame_pop" and e["frame"] == main_frame
    )


def test_java_arraylist_and_hashmap_entries(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "import java.util.*;\npublic class Main {\n"
        "public static void main(String[] args){\n"
        "ArrayList<Integer> values=new ArrayList<>();\n"
        "values.add(1); values.add(3);\nvalues.set(0,2);\n"
        "HashMap<String,Integer> map=new HashMap<>();\n"
        'map.put("a",7); map.put("b",9);\n'
        'System.out.println(values.get(0)+" "+map.get("b"));\n}\n}\n',
    )
    assert any(e["t"] == "obj_new" and e["kind"] == "list" for e in events)
    assert any(e["t"] == "obj_new" and e["kind"] == "map" for e in events)
    assert any(
        e["t"] == "obj_set"
        and e["key"] == "0"
        and e["op"] == "append"
        and e["value"] == {"prim": 1}
        for e in events
    )
    assert any(
        e["t"] == "obj_set" and e["key"] == "0" and e["value"] == {"prim": 2} for e in events
    )
    assert any(
        e["t"] == "obj_set" and e["key"] == "b" and e["value"] == {"prim": 9} for e in events
    )
    assert "".join(e["text"] for e in events if e["t"] == "stdout") == "2 9\n"


def test_java_static_and_instance_fields(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "public class Main {\nstatic int count=0;\n"
        "static class Box { int value; Box(int n){value=n;} }\n"
        "public static void main(String[] args){\nBox box=new Box(7);\n"
        "count=box.value;\nSystem.out.println(count);\n}\n}\n",
    )
    assert any(
        e["t"] == "var_set"
        and e["name"] == "count"
        and e["scope"] == "static"
        and e["value"] == {"prim": 7}
        for e in events
    )
    assert any(
        e["t"] == "obj_set" and e["key"] == "value" and e["value"] == {"prim": 7} for e in events
    )


def test_java_bst_links_and_mutations(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "public class Main {\nstatic class Node {\nint value; Node left,right;\n"
        "Node(int n){value=n;}\n}\n"
        "static void insert(Node root,int n){\n"
        "if(n<root.value){ if(root.left==null)root.left=new Node(n); "
        "else insert(root.left,n); }\n"
        "else { if(root.right==null)root.right=new Node(n); "
        "else insert(root.right,n); }\n}\n"
        "public static void main(String[] args){\nNode root=new Node(5);\n"
        "insert(root,3);\ninsert(root,7);\n"
        "System.out.println(root.left.value+root.right.value);\n}\n}\n",
    )
    objects = [e for e in events if e["t"] == "obj_new" and e["type_name"].endswith("Node")]
    assert len(objects) == 3
    assert (
        len(
            [
                e
                for e in events
                if e["t"] == "obj_set" and e["key"] in {"left", "right"} and "ref" in e["value"]
            ]
        )
        >= 2
    )
    assert any(e["t"] == "frame_push" and e["func"] == "insert" for e in events)
    assert "".join(e["text"] for e in events if e["t"] == "stdout") == "10\n"


def test_java_array_alias_and_mutation(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "public class Main {\npublic static void main(String[] args){\n"
        "int[] first={1,2};\nint[] second=first;\nfirst[1]=3;\n"
        "System.out.println(second[1]);\n}\n}\n",
    )
    vars_ = [e for e in events if e["t"] == "var_set"]
    first = [e["value"] for e in vars_ if e["name"] == "first"][-1]
    second = [e["value"] for e in vars_ if e["name"] == "second"][-1]
    assert first == second and "ref" in first
    assert any(
        e["t"] == "obj_set" and e["key"] == "1" and e["value"] == {"prim": 3} for e in events
    )
    assert "".join(e["text"] for e in events if e["t"] == "stdout") == "3\n"


def test_java_buffered_reader_input(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "import java.io.*;\npublic class Main {\n"
        "public static void main(String[] args) throws Exception {\n"
        "BufferedReader reader=new BufferedReader(new InputStreamReader(System.in));\n"
        "String value=reader.readLine();\nSystem.out.println(value);\n}\n}\n",
        stdin="Ada\n",
    )
    assert len([e for e in events if e["t"] == "stdin_request"]) == 1
    assert [e["text"] for e in events if e["t"] == "stdin_response"] == ["Ada"]


def test_java_numeric_scanner_requests_one_answer(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "import java.util.Scanner;\npublic class Main {\n"
        "public static void main(String[] args){\n"
        "Scanner input=new Scanner(System.in);\nint n=input.nextInt();\n"
        "System.out.println(n);\n}\n}\n",
        stdin="36\n",
    )
    assert len([e for e in events if e["t"] == "stdin_request"]) == 1
    assert [e["text"] for e in events if e["t"] == "stdin_response"] == ["36"]
    assert "".join(e["text"] for e in events if e["t"] == "stdout") == "36\n"


def test_java_two_stdin_questions(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "import java.util.Scanner;\npublic class Main {\n"
        "public static void main(String[] args){\nScanner input=new Scanner(System.in);\n"
        "String name=input.nextLine();\nint age=Integer.parseInt(input.nextLine());\n"
        'System.out.println(name+" "+age);\n}\n}\n',
        stdin="Ada\n36\n",
    )
    assert [e["text"] for e in events if e["t"] == "stdin_response"] == ["Ada", "36"]
    assert "".join(e["text"] for e in events if e["t"] == "stdout") == "Ada 36\n"


def test_java_output_cap_reports_truncation(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "public class Main {\npublic static void main(String[] args){\n"
        'System.out.print("123456");\n}\n}\n',
        output_bytes=4,
    )
    assert "".join(e["text"] for e in events if e["t"] == "stdout") == "1234"
    assert any(e["t"] == "note" and "truncated" in e["text"] for e in events)
    assert events[-1]["status"] == "ok"


def test_java_wall_timeout_reaps_sleeping_program(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "public class Main {\npublic static void main(String[] args) throws Exception {\n"
        'System.out.println("started");\nThread.sleep(10000);\n}\n}\n',
        wall_ms=5000,
    )
    assert "".join(e["text"] for e in events if e["t"] == "stdout") == "started\n"
    assert events[-1]["status"] == "timeout"


def test_java_memory_limit_retains_partial_trace(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "public class Main {\npublic static void main(String[] args){\n"
        "int before=1;\nbyte[] huge=new byte[128*1024*1024];\n"
        "System.out.println(huge.length);\n}\n}\n",
        memory_mb=64,
    )
    assert any(e["t"] == "var_set" and e["name"] == "before" for e in events)
    assert any(
        e["t"] == "exception_uncaught" and e["type"] == "java.lang.OutOfMemoryError" for e in events
    )
    assert events[-1]["status"] == "memory_limit"


def test_java_exception_unwinds_user_frames(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "public class Main {\nstatic void crash(){\n"
        'throw new IllegalStateException("boom");\n}\n'
        "public static void main(String[] args){\ntry { crash(); }\n"
        "catch(IllegalStateException error) { int recovered=2; "
        "System.out.println(recovered); }\n}\n}\n",
    )
    crashes = [e for e in events if e["t"] == "frame_push" and e["func"] == "crash"]
    assert len(crashes) == 1
    assert any(
        e["t"] == "frame_pop" and e["frame"] == crashes[0]["frame"] and e["reason"] == "exception"
        for e in events
    )
    assert "".join(e["text"] for e in events if e["t"] == "stdout") == "2\n"


def test_java_caught_arithmetic_error(tmp_path: Path) -> None:
    events = trace_java(
        tmp_path,
        "public class Main {\npublic static void main(String[] args){\n"
        "try { int x=1/0; } catch(ArithmeticException error) {\n"
        'System.out.println("caught");\n}\n}\n}\n',
    )
    assert any(e["t"] == "exception_raise" for e in events)
    assert any(e["t"] == "exception_catch" for e in events)
    assert events[-1]["status"] == "ok"
