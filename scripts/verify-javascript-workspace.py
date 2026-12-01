"""Live JavaScript MODULES browser gate. Start the local API and UI first.

Usage: python scripts/verify-javascript-workspace.py [http://127.0.0.1:5173]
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
        names = ["nested/calcs.js", "helpers.js"]
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: posts.append(request.url)
                if request.method == "POST" and request.url.endswith("/api/session") else None)
        page.on("dialog", lambda dialog: dialog.accept(names.pop(0)) if dialog.type == "prompt"
                else dialog.accept())
        page.goto(base, wait_until="domcontentloaded")
        page.get_by_label("Language").select_option("javascript")
        page.get_by_role("button", name="Create module file").click()
        page.locator(".fv-editor-area").fill("export function square(n) { return n * n; }\n")
        page.get_by_role("button", name="Create module file").click()
        page.locator(".fv-editor-area").fill("export {square} from './nested/calcs.js';\n")
        page.locator(".fv-workspace-tree > button").click()
        page.locator(".fv-editor-area").fill(
            "import {square} from './MODULES/helpers.js';\nconsole.log(square(5));\n"
        )
        with page.expect_download() as download:
            page.get_by_role("button", name="Save workspace").click()
        workspace = Path(download.value.path())
        files = json.loads(workspace.read_text(encoding="utf-8"))["modules"]
        assert set(files) == {"MODULES/helpers.js", "MODULES/nested/calcs.js"}

        page.locator(".fv-run").click()
        page.locator(".fv-status.is-complete").wait_for(timeout=60000)
        assert page.locator(".fv-output").inner_text().strip() == "25"
        with page.expect_download() as download:
            page.get_by_role("button", name="Save session").click()
        session = Path(download.value.path())
        trace = json.loads(session.read_text(encoding="utf-8"))["trace"]
        assert {f["path"] for f in trace["session"]["source_files"]} == {"main.js", *files}
        step = next(event["step"] for event in trace["events"] if event["t"] == "step_line"
                    and event["path"] == "MODULES/nested/calcs.js")
        page.get_by_label("Position in the trace").fill(str(step))
        assert "MODULES/NESTED/CALCS.JS" in page.locator(".fv-code .fv-pane-title").inner_text()
        assert "return n * n" in page.locator(".fv-code-body").inner_text()
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("button", name="Step", exact=False).click()
        assert "MODULES/NESTED/CALCS.JS" in page.locator(".fv-code .fv-pane-title").inner_text()
        page.set_viewport_size({"width": 1366, "height": 768})
        page.get_by_role("button", name="Jump to the end").click()
        page.get_by_label("Position in the trace").fill(str(step))
        assert page.evaluate("document.querySelector('.fv-main').scrollTop === 0")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        screenshot = Path(tempfile.gettempdir()) / "flow-view-js-workspace-phone.png"
        page.screenshot(path=str(screenshot), full_page=True)
        print(f"JavaScript nested import, module frames and inverse playback at phone width: {screenshot}")

        page.reload()
        page.get_by_label("Select a Flow_View session").set_input_files(str(session))
        page.get_by_role("button", name="nested/calcs.js").first.wait_for(timeout=15000)
        page.get_by_label("Position in the trace").fill(str(step))
        assert "return n * n" in page.locator(".fv-code-body").inner_text()
        assert len(posts) == 1, "opening a saved trace reran JavaScript"

        page.reload()
        page.get_by_label("Select a Flow_View workspace").set_input_files(str(workspace))
        page.get_by_role("button", name="nested/calcs.js").first.wait_for(timeout=15000)
        page.locator(".fv-run").click()
        page.locator(".fv-status.is-complete").wait_for(timeout=60000)
        assert page.locator(".fv-output").inner_text().strip() == "25"
        assert len(posts) == 2

        page.get_by_role("button", name="Edit code").click()
        page.get_by_role("button", name="nested/calcs.js").first.click()
        page.locator(".fv-editor-area").fill(
            "export function sum(n) { let total = 0; "
            "for(let i=0;i<n;i++) { total+=i; } return total; }\n"
        )
        page.locator(".fv-workspace-tree > button").click()
        page.locator(".fv-editor-area").fill(
            "import {sum} from './MODULES/nested/calcs.js';\nconsole.log(sum(300));\n"
        )
        page.locator(".fv-run").click()
        page.locator(".fv-status.is-complete").wait_for(timeout=60000)
        assert page.locator(".fv-output").inner_text().strip() == "44850"
        for _ in range(150):
            if page.get_by_role("button", name="Rerun to expand iterations").count():
                break
            page.get_by_role("button", name="Back", exact=True).click()
        else:
            raise AssertionError("fold inside a JavaScript module was not selectable")
        page.get_by_role("button", name="Rerun to expand iterations").click()
        page.get_by_role("button", name="Collapse expanded detail").wait_for(timeout=60000)
        assert "MODULES/NESTED/CALCS.JS" in page.locator(".fv-code .fv-pane-title").inner_text()
        page.get_by_role("button", name="Collapse expanded detail").click()
        assert len(posts) == 4 and not errors and not page.get_by_role("alert").count(), (posts, errors)
        browser.close()
        print("JavaScript MODULES browser gate passed: persistence, imports, source navigation and loop expansion")


if __name__ == "__main__":
    main()
