"""Optional end-to-end console check with fake provider and Open WebUI endpoints."""

import os
import shutil
import threading
from http.server import HTTPServer
from unittest.mock import patch

from playwright.sync_api import sync_playwright
import manager

state = {"mode": "simulate", "models_json": "[]"}


def fake(url, headers, data=None):
    if url.endswith("/models"):
        return {"data": [{"id": "test-a"}, {"id": "test-b"}]}
    if data:
        state.update(data)
    return state.copy()


with patch.dict(
    os.environ,
    OWUI_URL="https://test.invalid",
    OWUI_ADMIN_TOKEN="test",
    TASIA_MAIN_URL="https://provider.invalid",
), patch.object(manager, "request", fake):
    with HTTPServer(("127.0.0.1", 0), manager.Admin) as app, sync_playwright() as pw:
        app.host = "127.0.0.1:" + str(app.server_port)
        app.token = "demo"
        threading.Thread(target=app.serve_forever, daemon=True).start()
        browser = pw.chromium.launch(
            executable_path=os.getenv("CHROMIUM") or shutil.which("chromium")
        )
        page = browser.new_page()
        page.set_default_timeout(4000)
        page.goto("http://" + app.host + "/#demo")
        page.get_by_text("Loaded 0 models").wait_for()
        page.click("#discover")
        page.get_by_text("2 new models", exact=False).wait_for()
        page.click("#select")
        page.select_option("#action", label="Set prices")
        page.fill("#a", "1.5")
        page.fill("#b", "3")
        page.click("#apply")
        page.click("#select")
        page.select_option("#action", label="Set group")
        page.fill("#a", "pilot")
        page.click("#apply")
        page.click("#select")
        page.select_option("#action", label="Enable")
        page.click("#apply")
        page.click("#preview")
        page.click("#save")
        page.get_by_text("Saved.", exact=False).wait_for()
        assert state["mode"] == "simulate"
        assert state["models_json"].count('"enabled": true') == 2
        assert state["models_json"].count('"group": "pilot"') == 2
        page.reload()
        page.get_by_text("Loaded 2 models").wait_for()
        page.fill("#query", "test-a")
        page.click("#select")
        page.select_option("#action", label="Disable")
        page.click("#apply")
        page.click("#preview")
        page.click("#save")
        page.get_by_text("Saved.", exact=False).wait_for()
        assert state["models_json"].count('"enabled": true') == 1
        assert state["models_json"].count('"input": "1.5"') == 2
        browser.close()
        app.shutdown()
        print("Browser smoke test passed")
