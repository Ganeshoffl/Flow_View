"""Live Java MODULES browser gate. Start the local API and UI first.

Usage: python scripts/verify-java-workspace.py [http://127.0.0.1:5173]
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright


def main() -> None:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5173"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 390, "height": 844}, accept_downloads=True)
        errors: list[str] = []
        posts: list[str] = []
        names = ["nested/Calculations.java", "nested/Helper.java"]
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: posts.append(request.url)
                if request.method == "POST" and request.url.endswith("/api/session") else None)
        page.on("dialog", lambda dialog: dialog.accept(names.pop(0)) if dialog.type == "prompt"
                else dialog.accept())
        page.goto(base, wait_until="domcontentloaded")
        page.get_by_label("Language").select_option("java")
        page.get_by_role("button", name="Create module file").click()
        page.locator(".fv-editor-area").fill(
            "package MODULES.nested;\npublic class Calculations {\n"
            " public static int square(int n) {\n"
            "  int result=Helper.twice(n)*n/2;\n  return result;\n }\n}\n"
        )
        page.get_by_role("button", name="Create module file").click()
        page.locator(".fv-editor-area").fill(
            "package MODULES.nested;\npublic class Helper {\n"
            " public static int twice(int n) {\n  int result=n+n;\n  return result;\n }\n}\n"
        )
        page.locator(".fv-workspace-tree > button").click()
        page.locator(".fv-editor-area").fill(
            "package demo;\nimport MODULES.nested.Calculations;\n"
            "public class Main {\n public static void main(String[] args) {\n"
            "  System.out.println(Calculations.square(5));\n }\n}\n"
        )
        with page.expect_download() as download:
            page.get_by_role("button", name="Save workspace").click()
        workspace = Path(download.value.path())
        files = json.loads(workspace.read_text(encoding="utf-8"))["modules"]
        assert set(files) == {"MODULES/nested/Calculations.java", "MODULES/nested/Helper.java"}
        page.locator(".fv-run").click()
        page.locator(".fv-status.is-complete").wait_for(timeout=90000)
        assert page.locator(".fv-output").inner_text().strip() == "25"
        with page.expect_download() as download:
            page.get_by_role("button", name="Save session").click()
        session = Path(download.value.path())
        trace = json.loads(session.read_text(encoding="utf-8"))["trace"]
        assert {f["path"] for f in trace["session"]["source_files"]} == {"Main.java", *files}
        for function, path in (("square", "MODULES/nested/Calculations.java"),
                               ("twice", "MODULES/nested/Helper.java")):
            assert any(e["t"] == "frame_push" and e["func"] == function and e["path"] == path
                       for e in trace["events"]), (function, path)
        step = next(event["step"] for event in trace["events"] if event["t"] == "step_line"
                    and event["path"] == "MODULES/nested/Helper.java")
        page.get_by_label("Position in the trace").fill(str(step))
        assert "MODULES/NESTED/HELPER.JAVA" in page.locator(".fv-code .fv-pane-title").inner_text()
        assert "return result" in page.locator(".fv-code-body").inner_text()
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("button", name="Step", exact=False).click()
        assert "MODULES/NESTED/HELPER.JAVA" in page.locator(".fv-code .fv-pane-title").inner_text()
        page.set_viewport_size({"width": 1366, "height": 768})
        page.get_by_role("button", name="Jump to the end").click()
        page.get_by_label("Position in the trace").fill(str(step))
        assert page.evaluate("document.querySelector('.fv-main').scrollTop === 0")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        screenshot = Path(tempfile.gettempdir()) / "flow-view-java-workspace-phone.png"
        page.screenshot(path=str(screenshot), full_page=True)
        print(f"Java cross-file trace and inverse playback at phone width: {screenshot}")

        page.reload()
        page.get_by_label("Select a Flow_View session").set_input_files(str(session))
        page.get_by_role("button", name="Calculations.java").first.wait_for(timeout=15000)
        page.get_by_label("Position in the trace").fill(str(step))
        assert "return result" in page.locator(".fv-code-body").inner_text()
        assert len(posts) == 1, "opening a saved Java trace recompiled the program"

        page.reload()
        page.get_by_label("Select a Flow_View workspace").set_input_files(str(workspace))
        page.get_by_role("button", name="Calculations.java").first.wait_for(timeout=15000)
        page.locator(".fv-run").click()
        page.locator(".fv-status.is-complete").wait_for(timeout=90000)
        assert page.locator(".fv-output").inner_text().strip() == "25"
        assert len(posts) == 2 and not errors and not page.get_by_role("alert").count(), (posts, errors)
        browser.close()
        print("Java MODULES browser gate passed: packages, paths, persistence and reverse playback")


if __name__ == "__main__":
    main()
