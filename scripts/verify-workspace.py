"""End-to-end Python MODULES browser gate against a running local API and UI.

Usage: python scripts/verify-workspace.py [http://127.0.0.1:5173]
Playwright and Edge are optional test dependencies; no source is uploaded to an external service.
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
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: posts.append(request.url)
                if request.method == "POST" and request.url.endswith("/api/session") else None)
        page.goto(base, wait_until="domcontentloaded")

        page.once("dialog", lambda dialog: dialog.accept("calculations.py"))
        page.get_by_role("button", name="Create module file").click()
        page.locator(".fv-editor-area").fill("def square(n):\n    return n * n\n")
        page.locator(".fv-workspace-tree > button").click()
        page.locator(".fv-editor-area").fill(
            "from MODULES.calculations import square\nprint(square(5))\n"
        )
        with page.expect_download() as download:
            page.get_by_role("button", name="Save workspace").click()
        workspace = Path(download.value.path())
        assert json.loads(workspace.read_text(encoding="utf-8"))["modules"]["MODULES/calculations.py"]

        page.locator(".fv-run").click()
        page.locator(".fv-status.is-complete").wait_for(timeout=60000)
        assert page.locator(".fv-output").inner_text().strip() == "25"
        with page.expect_download() as download:
            page.get_by_role("button", name="Save session").click()
        session = Path(download.value.path())
        trace = json.loads(session.read_text(encoding="utf-8"))["trace"]
        module_step = next(event["step"] for event in trace["events"]
                           if event["t"] == "step_line" and event["path"] == "MODULES/calculations.py")
        page.get_by_label("Position in the trace").fill(str(module_step))
        assert "MODULES/CALCULATIONS.PY" in page.locator(".fv-code .fv-pane-title").inner_text()
        assert "return n * n" in page.locator(".fv-code-body").inner_text()
        assert page.evaluate("document.querySelector('.fv-main').scrollTop === 0"), (
            "source navigation must not scroll the entire pane grid past its toolbar"
        )
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("button", name="Step", exact=False).click()
        assert "MODULES/CALCULATIONS.PY" in page.locator(".fv-code .fv-pane-title").inner_text()
        assert not page.get_by_role("alert").count()
        page.set_viewport_size({"width": 1366, "height": 768})
        page.get_by_role("button", name="Jump to the end").click()
        page.get_by_label("Position in the trace").fill(str(module_step))
        assert page.evaluate("document.querySelector('.fv-main').scrollTop === 0"), (
            "module navigation scrolled the whole desktop grid instead of its code/narration panes"
        )
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        shot = Path(tempfile.gettempdir()) / "flow-view-workspace-phone.png"
        page.screenshot(path=str(shot), full_page=True)
        print(f"Python module tracing at 390px: correct source, reverse playback, no overflow; {shot}")

        page.reload()
        page.get_by_label("Select a Flow_View session").set_input_files(str(session))
        page.get_by_role("button", name="calculations.py").first.wait_for(timeout=15000)
        page.get_by_label("Position in the trace").fill(str(module_step))
        assert "return n * n" in page.locator(".fv-code-body").inner_text()
        assert len(posts) == 1, "opening a saved trace re-executed the program"

        page.reload()
        page.get_by_label("Select a Flow_View workspace").set_input_files(str(workspace))
        page.get_by_role("button", name="calculations.py").first.wait_for(timeout=15000)
        page.locator(".fv-run").click()
        page.locator(".fv-status.is-complete").wait_for(timeout=60000)
        assert page.locator(".fv-output").inner_text().strip() == "25"
        assert len(posts) == 2, "reopening the editable workspace did not run normally"

        page.get_by_role("button", name="Edit code").click()
        page.get_by_role("button", name="Rename MODULES/calculations.py").wait_for()
        page.once("dialog", lambda dialog: dialog.accept("utils.py"))
        page.get_by_role("button", name="Rename MODULES/calculations.py").click()
        page.get_by_role("button", name="utils.py").first.click()
        assert "return n * n" in page.locator(".fv-editor-area").inner_text()
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="Delete MODULES/utils.py").click()
        assert not page.get_by_role("button", name="utils.py").count()

        page.get_by_label("Upload module files").set_input_files({
            "name": "new_module.py", "mimeType": "text/plain", "buffer": b"answer = 42\n",
        })
        page.get_by_role("button", name="new_module.py").first.wait_for()
        page.once("dialog", lambda dialog: dialog.accept("../outside.py"))
        page.get_by_role("button", name="Create module file").click()
        assert "MODULES" in page.get_by_role("alert").inner_text()
        assert not errors, errors
        browser.close()
        print("Python MODULES browser gate passed: create/edit/upload/rename/delete, save/reopen, import and security")


if __name__ == "__main__":
    main()
