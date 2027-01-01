"""Optional end-to-end console check with fake provider and Open WebUI endpoints."""

import json
import os
import shutil
import threading
from http.server import HTTPServer
from pathlib import Path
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


def integrated_test(page, base):
    settings = {
        "mode": "simulate", "engine": "mysql", "connector_url": "",
        "credentials_profile": "default", "admin_exempt": False,
        "treasury": "", "rules": [], "discovery_minutes": 0,
        "benefits": {
            tier: dict(group="", models=[], discount=0, unlimited=False,
                       daily_tokens=0, monthly_tokens=0, daily_limit=0, monthly_limit=0)
            for tier in ("admin", "lifetime", "paid_sim", "grant", "regular")
        },
    }
    catalog = {"raw": state["models_json"]}
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def handle(route):
        req = route.request
        path = req.url.rsplit("/", 1)[-1]
        if req.method == "GET":
            assert path in ("", "ui.js", "ui.css", "usage.js")
            return route.fulfill(path=Path(__file__).with_name(path or "manager.html"))
        assert req.headers["x-manager"] == "same-origin"
        body = req.post_data_json
        if path == "settings":
            from tasia_units import DEFAULTS
            result = dict(settings=settings, previous=True, providers=["MAIN", "OTHER"],
                          denominations=DEFAULTS,
                          groups=[dict(id="pilot", name="Pilot")])
        elif path == "denominations":
            assert body["before"][2]["value"]==10000 and body["units"][2]["value"]==1000
            result = dict(units=body["units"])
        elif path == "configure":
            assert body["before"] == settings
            settings.update(body["settings"])
            result = {}
        elif path == "stats":
            sample = dict(source="provider",currency="I$",calls=1,created=1700000000,avatar="fixture",
                          model="test-a",prompt_tokens=12,completion_tokens=3,free_tokens=0,micros=2500)
            result = dict(summary={"total_charged": 9}, transactions=[
                dict(avatar="<b>avatar</b>", model="test-a", state="charged", charged=9,
                     created="2027-01-01", prompt_tokens=200, completion_tokens=100)])
            result["simulation"] = dict(totals=[sample],recent=[sample])
        elif path == "restore":
            assert body["before"] == catalog["raw"]
            catalog["raw"] = "[]"
            result = {}
        elif path == "save":
            assert body["before"] == catalog["raw"]
            catalog["raw"] = json.dumps(body["rows"])
            result = catalog
        else:
            assert path == "load"
            result = catalog
        route.fulfill(json=result)

    page.route(base + "**", handle)
    page.goto(base)
    page.get_by_text("Loaded 2 models").wait_for()
    page.locator("#rows .displayName").first.fill("Tasia Local")
    page.locator("#rows .displayName").first.blur()
    page.fill("#query","tasia local")
    assert page.locator("#rows tr").count()==1
    page.fill("#query","")
    page.select_option("#groupFilter", label="Pilot")
    page.click("#selectAll")
    page.select_option("#action", label="Change %")
    page.fill("#a", "-50")
    page.click("#apply")
    page.click("#preview")
    assert page.inner_text("#diff").count("0.75/1.5") == 2
    assert "Tasia Local" in page.inner_text("#diff")
    page.click("#save")
    page.get_by_text("Saved.", exact=False).wait_for()
    page.click("[data-panel=discovery]")
    page.fill("#discovery_minutes", "15")
    page.click("#addRule")
    page.fill("#rules [name=pattern]", "*-preview")
    page.click("[data-panel=benefits]")
    page.select_option("#paid_sim_group", "pilot")
    page.fill("#paid_sim_discount", "30")
    page.fill("#paid_sim_models", "test-*, mini")
    page.click("[data-panel=billing]")
    page.locator("#unitFields [name=value]").nth(2).fill("1000")
    page.once("dialog",lambda dialog:dialog.accept())
    page.click("#saveUnits")
    page.get_by_text("Denominations saved.").wait_for()
    page.select_option("#engine", "grid")
    page.fill("#connector_url", "http://example.invalid")
    page.click("#configure")
    assert "HTTPS" in page.inner_text("#info")
    page.fill("#connector_url", "https://example.invalid")
    page.click("#configure")
    page.click("#save")
    page.get_by_text("Settings saved.", exact=False).wait_for()
    assert settings["rules"][0]["pattern"] == "*-preview"
    assert settings["benefits"]["paid_sim"]["models"] == ["test-*", "mini"]
    assert settings["benefits"]["paid_sim"]["discount"] == 30
    assert settings["discovery_minutes"] == 15
    page.click("[data-panel=activity]")
    page.get_by_text("<b>avatar</b>").wait_for()
    assert page.inner_text("#summary").endswith("9")
    assert "15 tokens" in page.inner_text("#simulation")
    assert "Provider reported" in page.inner_text("#simulation tbody")
    assert "0.002500" in page.inner_text("#simulation tbody")
    page.click("[data-panel=models]")
    page.click("#restore")
    page.click("#save")
    page.get_by_text("Previous catalog restored").wait_for()
    assert page.locator("#rows tr").count() == 0
    assert not errors, errors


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
        page.select_option("#sort","id")
        page.click("#direction")
        assert page.locator("#rows tr").first.locator("td").nth(1).inner_text()=="test-b"
        page.select_option("#aliasFilter","MAIN")
        for action,count in (("providerOff",0),("providerOn",2)):
            page.once("dialog",lambda dialog:dialog.accept())
            page.click("#"+action)
            assert page.locator('#rows input[aria-label^="enabled "]:checked').count()==count
        page.fill("#query", "test-a")
        page.click("#select")
        page.select_option("#action", label="Disable")
        page.click("#apply")
        page.click("#preview")
        page.click("#save")
        page.get_by_text("Saved.", exact=False).wait_for()
        assert state["models_json"].count('"enabled": true') == 1
        assert state["models_json"].count('"input": "1.5"') == 2
        integrated_test(page, "http://" + app.host + "/api/v1/tasia/")
        browser.close()
        app.shutdown()
        print("Browser smoke test passed")
