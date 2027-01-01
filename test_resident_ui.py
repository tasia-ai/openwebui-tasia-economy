"""Run directly with Python. All HTTP traffic is mocked in Chrome."""

from pathlib import Path


def main():
    from tasia_units import DEFAULTS
    from playwright.sync_api import sync_playwright, expect

    root = Path(__file__).parent
    origin = "https://resident.invalid/"
    hostile = "<img src=x onerror=alert(1)>"
    data = dict(
        mode="live", currency="Doritos", denominations=DEFAULTS, balance=125000, low_balance=150000,free_chats=20,chats_remaining=1,
        media_micros=112500000,media_consent=False,long_context_limit=20480,default_context_limit=16384,long_context=False,
        daily_remaining=50, monthly_remaining=130, unlimited=False,
        discount=10, member=hostile, consent=False, daily_limit=0,
        monthly_limit=100, revision="v1",
        models=[dict(provider="MAIN", id=hostile, input="0.5", output=2)],
        transactions=[dict(model=hostile, created=1700000000, state="settled",
                           charged=1, micros=500001, prompt_tokens=21, completion_tokens=42)],
    )
    sample = dict(source="estimated", currency="L$", calls=1, created=1700000000,
                  model="MAIN.example", prompt_tokens=13, completion_tokens=7, free_tokens=0, micros=1500)
    image = dict(kind="image",channel="WebUI images",created=1700000000,equivalents=150000)
    data["simulation"] = dict(totals=[sample], recent=[sample],outputs=[image],
                              media=[dict(kind="image",items=1,tokens=150000)])
    saves = []

    def respond(route):
        req = route.request
        path = req.url.removeprefix(origin)
        if path in ("resident.html", "resident.css", "resident.js", "usage.js"):
            return route.fulfill(path=root / path)
        if path not in ("preferences", "overview"):
            return route.abort()
        assert req.method == "POST"
        assert req.headers["x-manager"] == "same-origin"
        assert req.headers["content-type"] == "application/json"
        if path == "overview":
            assert req.post_data_json == {}
            return route.fulfill(json=data)
        saves.append(req.post_data_json)
        if len(saves) > 1:
            return route.fulfill(status=409, body="PRIVATE ERROR DETAILS")
        data.update(saves[-1])
        data.update(revision="v2", balance=None, unlimited=True, transactions=[])
        return route.fulfill(json={"ok": True})

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        )
        page = browser.new_page(locale="en-US", viewport={"width": 360, "height": 800})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", respond)
        page.goto(origin + "resident.html")
        loc = page.locator
        expect(loc("#notice")).to_contain_text("Low balance")
        expect(loc("#amount")).to_have_text("🐑 12.5 Sheepies")
        expect(loc("#equivalent")).to_have_text("125,000 Doritos")
        expect(loc("#unitList")).to_contain_text("1 Agi = 1,000,000 Doritos")
        expect(loc("#billing")).to_contain_text("1 of 20")
        expect(loc("#billing")).to_contain_text("require your consent")
        expect(loc("#history")).to_contain_text("0.500001")
        expect(loc("#mode")).to_contain_text("Live billing")
        expect(loc("#billing")).to_contain_text("deduct Doritos")
        expect(loc("#simulation")).to_be_hidden()
        expect(loc("body")).not_to_contain_text("No currency is deducted")
        expect(loc("#models")).to_contain_text(hostile)
        expect(loc("img")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for invalid in ("", "-1", "1.2", "1e2", "99999999999999999999"):
            loc("#daily").fill(invalid)
            loc("#save").click()
            assert not saves
        loc("#daily").fill("20")
        loc("#monthly").fill("0")
        expect(loc("#longContext")).to_be_disabled()
        loc("#consent").check()
        expect(loc("#longContext")).not_to_be_checked()
        loc("#longContext").check()
        expect(loc("#mediaTerms")).to_contain_text("112.50 Doritos")
        expect(loc("#mediaTerms")).to_contain_text("1.125 Bags")
        expect(loc("#mediaConsent")).not_to_be_checked()
        loc("#mediaConsent").check()
        loc("#save").click()
        expect(loc("#amount")).to_have_text("Unavailable")
        expect(loc("#equivalent")).to_be_empty()
        expect(loc("#day")).to_have_text("Unlimited")
        expect(loc("#history")).to_contain_text("No recent")
        assert saves == [dict(consent=True,media_consent=True,long_context=True, daily_limit=20, monthly_limit=0, revision="v1")]
        loc("#consent").uncheck()
        expect(loc("#longContext")).not_to_be_checked()
        loc("#save").click()
        expect(loc("#status")).to_contain_text("Could not confirm")
        assert saves[-1]["revision"] == "v2" and not saves[-1]["consent"]
        expect(loc("#dashboard")).to_be_hidden()
        expect(loc("#save")).to_be_disabled()
        expect(loc("body")).not_to_contain_text("PRIVATE ERROR DETAILS")
        data["revision"] = ""
        loc("#refresh").click()
        expect(loc("#status")).to_contain_text("Wallet unavailable")
        expect(loc("#save")).to_be_disabled()
        data.update(revision="v3", mode="simulate")
        loc("#refresh").click()
        expect(loc("#mode")).to_have_text("Simulation")
        expect(loc("#simulation")).to_contain_text("20 tokens")
        expect(loc("#simulation")).to_contain_text("Images · 1 completed")
        expect(loc("#simulation tbody").last).to_contain_text("Estimated locally")
        expect(loc("#simulation tbody").last).to_contain_text("0.001500 Doritos")
        data.update(preview_limit=20,preview_remaining=19,balance=0)
        loc("#refresh").click()
        expect(loc("#notice")).to_contain_text("19 of 20")
        expect(loc("#preferences")).to_be_hidden()
        expect(loc("#billing")).to_contain_text("No funds")
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    main()
