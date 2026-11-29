"""Live browser layout gate. Start the API and Vite UI, then run this with Playwright installed.

Usage: python scripts/verify-layout.py [http://127.0.0.1:5173]
Screenshots go to the system temporary directory, never into the repository.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

SIZES = [(1920, 1080), (1366, 768), (1024, 768), (768, 1024), (390, 844)]
PROGRAMS = {
    "python": "def fact(n):\n    if n <= 1: return 1\n    return n * fact(n - 1)\nprint(fact(7))\n",
    "javascript": (
        "let total = 0; const values = [1, 2, 3];\n"
        "for (let i = 0; i < 120; i++) { total += i; }\n"
        "console.log(total, values.length);\n"
    ),
    "c": (
        "#include <stdio.h>\nstruct Node { int value; struct Node *next; };\n"
        "int main(void) { struct Node a = {1, 0}, b = {2, 0}; a.next = &b; "
        "printf(\"%d\\n\", a.next->value); return 0; }\n"
    ),
    "cpp": (
        "#include <iostream>\nstruct Node { int value; Node *next; };\n"
        "int main() { Node b{2, nullptr}; Node a{1, &b}; "
        "std::cout << a.next->value << std::endl; return 0; }\n"
    ),
    "java": (
        "class Node { int value; Node next; Node(int v) { value = v; } }\n"
        "public class Main { public static void main(String[] args) { "
        "Node a = new Node(1); a.next = new Node(2); "
        "System.out.println(a.next.value); } }\n"
    ),
}


def check_layout(page: Page, label: str) -> None:
    result = page.evaluate("""() => {
      const bounds = e => {const r=e.getBoundingClientRect(); return {
        left:r.left, right:r.right, top:r.top, bottom:r.bottom, height:r.height
      }};
      const areas=[...document.querySelectorAll('.fv-area')].map(e=>({name:e.className, ...bounds(e)}));
      const toolbar=document.querySelector('.fv-picker');
      const main=document.querySelector('.fv-main');
      const intersects=(a,b)=>Math.min(a.right,b.right)-Math.max(a.left,b.left) > 1 &&
        Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top) > 1;
      const overlaps=[];
      for (let i=0;i<areas.length;i++) for(let j=i+1;j<areas.length;j++)
        if(intersects(areas[i],areas[j])) overlaps.push([areas[i].name,areas[j].name]);
      return {width:innerWidth, documentWidth:document.documentElement.scrollWidth,
        toolbar:toolbar ? bounds(toolbar):null, main:bounds(main),
        areas, overlaps, toolbarOverlap:toolbar && intersects(bounds(toolbar),bounds(main)),
        scroll:main.scrollHeight > main.clientHeight};
    }""")
    assert result["documentWidth"] <= result["width"] + 1, (label, "page overflow", result)
    assert not result["overlaps"], (label, "panes overlap", result)
    assert not result["toolbarOverlap"], (label, "toolbar overlaps main grid", result)
    assert all(area["height"] >= 48 for area in result["areas"]), (label, "collapsed pane", result)
    if result["width"] > 860:
        assert result["toolbar"] is None or result["toolbar"]["height"] >= 30, (label, result)
        assert result["scroll"] or result["main"]["bottom"] <= page.viewport_size["height"] + 1, (label, result)
    for control in ("Save session", "Open session"):
        button = page.get_by_role("button", name=control)
        if button.count():
            assert button.is_visible(), (label, control)


def run_program(page: Page, language: str, source: str) -> None:
    selector = page.get_by_label("Language")
    selector.select_option(language)
    if not page.locator(".fv-editor-area").count():
        page.get_by_role("button", name="Edit code").click()
    page.locator(".fv-editor-area").fill(source)
    page.locator(".fv-run").click()
    page.locator(".fv-status.is-complete").wait_for(timeout=90000)
    assert not page.locator(".fv-note.is-warn").count(), language


def main() -> None:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5173"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto(base, wait_until="domcontentloaded")
        run_program(page, "python", PROGRAMS["python"])
        for width, height in SIZES:
            page.set_viewport_size({"width": width, "height": height})
            check_layout(page, f"Python {width}x{height}")
            path = Path(tempfile.gettempdir()) / f"flow-view-layout-{width}.png"
            page.screenshot(path=str(path), full_page=width <= 768)
            print(f"Python {width}x{height}: panes and toolbar accessible; {path}")

        with page.expect_download() as saved:
            page.get_by_role("button", name="Save session").click()
        page.get_by_label("Select a Flow_View session").set_input_files(saved.value.path())
        page.locator(".fv-status.is-complete").wait_for()
        check_layout(page, "reopened session on phone")

        page.get_by_role("tab", name="Examples").click()
        for width, height in SIZES:
            page.set_viewport_size({"width": width, "height": height})
            check_layout(page, f"Examples {width}x{height}")
        page.get_by_role("tab", name="Run your code").click()
        page.set_viewport_size({"width": 390, "height": 844})
        run_program(page, "python", "def f(n):\n    return 1 if n == 0 else f(n-1) + 1\nprint(f(35))\n")
        slider = page.get_by_label("Position in the trace")
        slider.fill(str(int(slider.get_attribute("max")) // 2))
        stack = page.locator(".fv-area.is-stack .fv-pane-body")
        assert stack.evaluate("e => e.scrollHeight > e.clientHeight && e.clientHeight <= 400")
        check_layout(page, "deep Python stack")

        long_prompt = "answer = input(\"" + "Q" * 300 + "\")\nprint(answer)\n"
        run = page.get_by_role("button", name="Edit code")
        run.click()
        page.locator(".fv-editor-area").fill(long_prompt)
        assert page.locator(".cm-scroller").evaluate("e => e.scrollWidth > e.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.locator(".fv-run").click()
        page.get_by_label("Answer the program's request for input").wait_for(timeout=60000)
        check_layout(page, "interactive long prompt")
        page.get_by_label("Answer the program's request for input").fill("Ada")
        page.get_by_role("button", name="Send").click()
        page.locator(".fv-status.is-complete").wait_for(timeout=60000)

        run_program(page, "javascript", PROGRAMS["javascript"])
        check_layout(page, "JavaScript objects")
        for _ in range(150):
            if page.get_by_role("button", name="Rerun to expand iterations").count():
                break
            page.get_by_role("button", name="Back", exact=True).click()
        else:
            raise AssertionError("fold control never appeared")
        page.get_by_role("button", name="Rerun to expand iterations").click()
        page.get_by_role("button", name="Collapse expanded detail").wait_for(timeout=60000)
        check_layout(page, "expanded loop")
        page.get_by_role("button", name="Collapse expanded detail").click()

        page.set_viewport_size({"width": 1366, "height": 768})
        for language in ("c", "cpp", "java"):
            run_program(page, language, PROGRAMS[language])
            check_layout(page, f"{language} objects")
            page.set_viewport_size({"width": 390, "height": 844})
            check_layout(page, f"{language} mobile")
            page.set_viewport_size({"width": 1366, "height": 768})
            print(f"{language}: source, stack, heap, timeline and controls remain accessible")
        assert not errors, errors
        browser.close()
        print("Browser layout regression: all viewports, examples and five live adapters passed")


if __name__ == "__main__":
    main()
