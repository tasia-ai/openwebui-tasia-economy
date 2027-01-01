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
    units=ok(post("settings"))["denominations"]
    assert [u["value"] for u in units]==[1,100,10000,1000000]
    changed=[*units[:2],units[2]|{"value":1000},units[3]]
    assert ok(post("denominations",before=units,units=changed))["units"]==changed
    assert post("denominations",before=units,units=units).status_code==400
    assert ok(post("denominations",before=changed,units=units))["units"]==units
    assert ok(post("settings"))["settings"]==settings
    assert post("configure",before=settings,settings=settings|{"mode":"live"}).status_code!=200
    row={"id":"fixture","provider":"MAIN","input":"1.75","output":"2","enabled":False}
    raw=ok(post("save",before="[]",rows=[row]))["raw"]
    assert "1.75" in ok(post("load"))["raw"]
    assert post("save",before="[]",rows=[]).status_code==409
    assert ok(post("restore",before=raw))["raw"]=="[]"
    row.update(id="qwen3-7-plus",enabled=True)
    original=ok(post("save",before="[]",rows=[row]))["raw"]
    import sqlite3
    from contextlib import closing
    fixture_id="tasia_economy.MAIN.qwen3-7-plus"
    with closing(sqlite3.connect("data/webui.db")) as db, db:
        db.execute("INSERT INTO model(id,user_id,name,params,meta,is_active,created_at,updated_at) VALUES (?,?,?,'{}','{}',1,1,1)",
                   (fixture_id,ok(client.get("/api/v1/auths/"))["id"],"Old name"))
    def published():
        with closing(sqlite3.connect("data/webui.db")) as db:
            return db.execute("SELECT name FROM model WHERE id=?",(fixture_id,)).fetchone()[0]
    named=ok(post("save",before=original,rows=[row|{"display_name":"Tasia Local"}]))["raw"]
    assert published()=="Tasia Local"
    assert "Tasia Local" in named and ok(post("load"))["raw"]==named
    assert ok(client.get("/api/v1/functions/id/tasia_economy/valves"))["models_json"]==original
    assert post("save",before=original,rows=[row]).status_code==409
    assert ok(post("restore",before=named))["raw"]==original
    assert published()=="Tasia · qwen3-7-plus [MAIN]"
    assert ok(post("restore",before=original))["raw"]==named
    assert published()=="Tasia Local"
    print("OK display names, unchanged billing catalog, stale name rejection and restore")
    print("OK Function install, activation, saved prices, stale edit, restore, live lock")
    identity.update(email="resident@example.test",role="user")
    ok(client.post("/api/v1/auths/add",json=identity))
    client.cookies.clear()
    ok(client.post("/api/v1/auths/signin",json=identity))
    assert client.get(ADMIN).status_code in (401,403)
    assert post("save",before="[]",rows=[row]).status_code in (401,403)
    assert post("denominations",before=units,units=changed).status_code in (401,403)
    assert client.get(PORTAL).status_code==200
    assert client.post(PORTAL+"overview",json={}).status_code==403
    print("OK non-admin denied, wallet inaccessible without linked UUID")

    import uuid,threading
    from unittest.mock import patch
    import open_webui.main as main
    from open_webui.socket import main as socket
    from tasia_economy import Pipe
    import tasia_admin
    who=ok(client.get("/api/v1/auths/"))
    live=Pipe.Valves(mode="live",engine="grid",domain="example.test")
    seen=threading.Event()
    async def emit(event,data,*args,**kwargs):
        payload=data.get("data",{}) if isinstance(data,dict) else {}
        if payload.get("type")=="chat:completion" and "112.50" in str(payload):
            seen.set()
    with patch.dict(os.environ,TASIA_RESIDENT_ROLLOUT="1",TASIA_MEDIA_RATE="750",TASIA_CHAT_PLAN="text20-cl100k-v1"), \
         patch.object(tasia_admin,"current",return_value=live), patch.object(socket.sio,"emit",side_effect=emit), \
         patch.object(main,"chat_completion_handler",side_effect=AssertionError("provider called")) as provider:
        for model in ("tasia","tasia_economy.MAIN.qwen3-7-plus","tasia_economy.SECONDARY.gemma"):
            app.state.MODELS={model:dict(id=model,name=model,owned_by="openai",owner_id=who["id"])}
            def payload():
                return {"model":model,"stream":True,"messages":[],"parent_id":None,
                        "id":str(uuid.uuid4()),"user_message":{"role":"user","id":str(uuid.uuid4()),
                        "content":"How much does an image cost?","parentId":None,"childrenIds":[]},
                        "background_tasks":{"title_generation":True,"follow_up_generation":True}}
            seen.clear()
            result=ok(client.post("/api/chat/completions",json={**payload(),"session_id":"fixture"}))
            assert result.get("status") and seen.wait(8),model
            result=ok(client.post("/api/chat/completions",json=payload()))
            assert "112.50" in result["choices"][0]["message"]["content"]
            provider.assert_not_called()
        assert client.post("/api/chat/completions",json={"model":"tasia","messages":[
            {"role":"user","content":"Write a poem"}]}).status_code==403
        managed="tasia_economy.MAIN.qwen3-7-plus"
        def entry(key):
            return dict(id=key,name=key,owned_by="openai",info={"id":key,"user_id":who["id"]},
                        **({"pipe":{"type":"pipe"}} if key==managed else {}))
        with patch.object(main,"get_all_models",return_value=[entry("native"),entry(managed)]), \
             patch("tasia_guard.managed_ids",return_value={managed}):
            for path in ("/api/models","/api/v1/models"):
                assert [(m["id"],m["name"],m["info"]["name"]) for m in ok(client.get(path))["data"]]==[(managed,"Tasia Local","Tasia Local")]
            assert ok(client.get("/api/v1/models/list"))["total"]==0
            assert client.get("/api/v1/models/model?id=native").status_code==404
            assert ok(client.get("/openai/models"))["data"]==[]
            assert ok(client.get("/ollama/api/tags"))["models"]==[]
            assert client.get("/api/config").status_code==200
            print("OK managed-only picker, workspace search, native catalogs and metadata")
    print("OK regular and managed browser turns with and without a session; native generation still blocked")
