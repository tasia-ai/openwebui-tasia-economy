"""Run only inside a fresh, offline, network-disabled disposable WebUI container."""
import os
import secrets
from pathlib import Path

if (os.getenv("TASIA_DISPOSABLE") != "yes" or os.getenv("DATABASE_URL")
        or Path("/app/backend/data/webui.db").exists()
        or os.getenv("TASIA_ALLOW_LIVE") != "NO"):
    raise SystemExit("Requires a clean disposable WebUI container without a database mount")

from fastapi.testclient import TestClient
from open_webui.main import app

ADMIN = "/api/v1/tasia/"
PORTAL = "/api/v1/tasia-wallet/"
origin = os.environ["TASIA_ADMIN_ORIGIN"]
headers = {"Origin":origin,"X-Manager":"same-origin"}
identity = {"name":"Fixture","email":"fixture@example.com","password":"Ax9!"+secrets.token_urlsafe(24)}
with TestClient(app,base_url=origin,headers=headers) as client:
    def ok(response):
        assert response.status_code == 200,(response.request.url.path,response.status_code)
        return response.json()

    assert client.get(ADMIN).status_code==401
    ok(client.post("/api/v1/auths/signup",json=identity))
    assert client.get(ADMIN).status_code==200
    assert client.get(ADMIN+"ui.js").status_code==200
    print("OK admin cookie + static assets")
    content = Path("tasia_economy.py").read_text().replace("requirements: pymysql, psycopg[binary]\n","")
    ok(client.post("/api/v1/functions/create",json={
        "id":"tasia_economy","name":"Tasia Economy","content":content,"meta":{}}))
    ok(client.post("/api/v1/functions/id/tasia_economy/valves/update",json={
        "mode":"simulate","models_json":"[]","engine":"grid","domain":"example.test"}))
    ok(client.post("/api/v1/functions/id/tasia_economy/toggle"))
    def post(path,**data):
        return client.post(ADMIN+path,json=data)
    assert post("load").status_code==200
    settings=ok(post("settings"))["settings"]
    assert post("configure",before=settings,settings=settings|{"mode":"live"}).status_code!=200
    row={"id":"fixture","provider":"MAIN","input":"1.75","output":"2","enabled":False}
    raw=ok(post("save",before="[]",rows=[row]))["raw"]
    assert "1.75" in ok(post("load"))["raw"]
    assert post("save",before="[]",rows=[]).status_code==409
    assert ok(post("restore",before=raw))["raw"]=="[]"
    print("OK Function install, activation, saved prices, stale edit, restore, live lock")
    identity.update(email="resident@example.com",role="user")
    ok(client.post("/api/v1/auths/add",json=identity))
    client.cookies.clear()
    ok(client.post("/api/v1/auths/signin",json=identity))
    assert client.get(ADMIN).status_code in (401,403)
    assert post("save",before="[]",rows=[row]).status_code in (401,403)
    assert client.get(PORTAL).status_code==200
    assert client.post(PORTAL+"overview",json={}).status_code==403
    print("OK non-admin denied, wallet inaccessible without linked UUID")
