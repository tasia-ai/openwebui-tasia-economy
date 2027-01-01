"""Same-origin editor for Open WebUI. No shared administrator token."""
import asyncio
import json
import os
import logging
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select

from open_webui.internal.db import get_async_db_context
from open_webui.models.functions import Function, Functions
from open_webui.models.models import Model
from open_webui.utils.auth import get_admin_user, get_verified_user
from open_webui.models.groups import Groups
import grid_client as grid
import tasia_units as units
import tasia_context as context
from manager import discover
from tasia_economy import catalog, connection, Pipe, Policy, Wallet, avatar

router = APIRouter(prefix="/api/v1/tasia", dependencies=[Depends(get_admin_user)])
resident = APIRouter(prefix="/api/v1/tasia-wallet", dependencies=[Depends(get_verified_user)])
FID = "tasia_economy"
FILES = {"": ("manager.html", "text/html"), "ui.css": ("ui.css", "text/css"),
         "ui.js": ("ui.js", "text/javascript")}


def serve(files, asset):
    if asset == "usage.js":
        files = {asset:("usage.js","text/javascript")}
    if asset not in files:
        raise HTTPException(404)
    name, mime = files[asset]
    return Response(Path(__file__).with_name(name).read_bytes(), media_type=mime, headers={
        "Cache-Control": "private, no-store",
        "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        "X-Content-Type-Options": "nosniff",
    })


@router.get("/")
@router.get("/{asset}")
async def page(asset: str = ""):
    return serve(FILES, asset)


@resident.get("/")
@resident.get("/{asset}")
async def portal(asset: str = ""):
    return serve({"":("resident.html","text/html"), "resident.js":("resident.js","text/javascript"),
                  "resident.css":("resident.css","text/css")},asset)


def check_origin(request):
    if (request.headers.get("origin") != os.environ["TASIA_ADMIN_ORIGIN"]
            or request.headers.get("x-manager") != "same-origin"):
        raise HTTPException(403)


async def current(db=None):
    valves = await Functions.get_function_valves_by_id(FID,db=db)
    if not valves:
        raise HTTPException(503,"Economy is not configured")
    return Pipe.Valves(**valves)


def settings(v):
    return v.model_dump(mode="json",exclude={"models_json","previous_json"})


def validated(raw, aliases):
    rows = catalog(raw)
    if any(m.provider not in aliases for m in rows.values()):
        raise HTTPException(400,"Unknown provider alias")
    return json.dumps([m.model_dump(mode="json") for m in rows.values()])


def named_catalog(raw, names):
    if not names:
        return raw
    rows=json.loads(raw)
    for row in rows:
        key=Policy(**row).key
        if key in names:
            row["display_name"]=names[key]
    return json.dumps(rows)


async def display_names():
    async with get_async_db_context() as db:
        meta=await db.scalar(select(Function.meta).where(Function.id==FID))
        return (meta or {}).get("display_names",{})


async def named_models(models):
    names=await display_names()
    if not names:
        return models
    overrides={FID+"."+key:name for key,name in names.items()}
    result=[]
    for model in models:
        name=overrides.get(model.get("id"))
        if name and model.get("pipe"):
            model=dict(model,name=name)
            if isinstance(model.get("info"),dict):
                model["info"]=dict(model["info"],name=name)
        result.append(model)
    return result


async def sync_model_names(db, previous, names):
    """Keep published base overrides consistent with the pipe without touching presets."""
    targets={}
    for key in previous.keys() | names.keys():
        provider,mid=key.split(".",1)
        targets[FID+"."+key]=names.get(key) or f"Tasia · {mid} [{provider}]"
    if not targets:
        return
    records=await db.scalars(select(Model).where(Model.id.in_(targets.keys()),
                                                Model.base_model_id.is_(None)).with_for_update())
    for record in records:
        if record.name!=targets[record.id]:
            record.name=targets[record.id]
            record.updated_at=int(time.time())


async def persist(db, v):
    await Functions.update_function_valves_by_id(FID,v.model_dump(mode="json"),db=db)


@resident.post("/{action}")
async def wallet(action: str, request: Request, response: Response, user=Depends(get_verified_user)):
    response.headers["Cache-Control"] = "no-store"
    check_origin(request)
    v = await current()
    if not v.require_uuid_subject or v.engine != "grid":
        raise HTTPException(409,"Grid wallet not configured")
    identity = user.model_dump()
    try:
        uid = avatar(v,identity)
    except Exception:
        raise HTTPException(403,"Verified I-Grid account required") from None
    tier,benefit,groups = await grid.membership(v,identity)
    revision = grid.revision(v,tier)
    if action == "preferences":
        data = await request.json()
        if data.get("revision") != revision or type(data.get("consent")) != bool:
            raise HTTPException(409,"Refresh current pricing")
        daily,monthly = data.get("daily_limit"),data.get("monthly_limit")
        if not all(type(x) is int and 0<=x<=2147483647 for x in (daily,monthly)):
            raise HTTPException(400,"Invalid spending limit")
        optin = revision if grid.media_rate(v) and data.get("media_consent") is True else ""
        text_policy=revision+(context.LONG_POLICY if data.get("long_context") is True else "")
        await asyncio.to_thread(grid.preferences,uid,(text_policy if data["consent"] else "",daily,monthly,optin))
        return {"saved":True}
    if action != "overview":
        raise HTTPException(404)
    policy,daily,monthly = await asyncio.to_thread(grid.preferences,uid)
    plan = grid.chat_plan(v)
    preview = grid.preview_limit(v)
    remaining = await asyncio.to_thread(grid.preview_remaining,uid,preview) if preview else None
    try:
        snapshot = await grid.gateway(v,"overview",avatar=uid)
    except Exception:
        if not preview:
            raise HTTPException(503,"Wallet lookup unavailable") from None
        snapshot = dict(balance=None,d=0,m=0,transactions=[])
    if plan and snapshot.get("chat_plan")!=plan:
        raise HTTPException(503,"Chat plan mismatch")
    rate=grid.media_rate(v)
    if rate and snapshot.get("media_rate")!=rate:
        raise HTTPException(503,"Media price mismatch")
    media_policy,_,_=await asyncio.to_thread(grid.preferences,uid,media=True)
    names=await display_names()
    return dict(mode=v.mode,currency=grid.currency_label(v.currency),balance=snapshot["balance"],low_balance=v.low_balance,
                denominations=await asyncio.to_thread(units.catalog) if grid.currency_label(v.currency)=="Doritos" else [],
                media_micros=grid.MEDIA_TOKENS*rate,media_consent=bool(rate and media_policy==revision),
                free_chats=grid.FREE_CHATS if plan else 0,
                chats_remaining=max(0,grid.FREE_CHATS-snapshot["completed_today"]-snapshot["pending_today"]) if plan else 0,
                preview_limit=preview,preview_remaining=remaining,
                daily_remaining=max(0,benefit.daily_tokens-snapshot["d"]),
                monthly_remaining=max(0,benefit.monthly_tokens-snapshot["m"]),
                unlimited=benefit.unlimited,discount=benefit.discount,member=tier,
                models=[dict(m.model_dump(mode="json",include={"provider","id","input","output"}),display_name=names.get(m.key,""))
                        for m in catalog(v.models_json).values() if grid.allowed(m,benefit,groups)],
                simulation=await asyncio.to_thread(grid.usage_report,uid) if v.mode=="simulate" else None,
                transactions=snapshot["transactions"],consent=policy in (revision,revision+context.LONG_POLICY),
                long_context=policy==revision+context.LONG_POLICY,
                long_context_limit=context.INPUT if plan else 0,
                default_context_limit=context.DEFAULT_INPUT if plan else 0,
                daily_limit=daily,monthly_limit=monthly,revision=revision)


@router.post("/{action}")
async def edit(action: str, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    check_origin(request)
    try:
        data = await request.body()
        if len(data) > 4_000_000:
            raise HTTPException(413)
        body = json.loads(data)
        if action=="denominations":
            try:
                updated=await asyncio.to_thread(units.catalog,body["before"],body["units"])
                return {"units":updated}
            except ValueError as exc:
                raise HTTPException(400,str(exc)) from None
        if action == "discover":
            alias = body["provider"]
            return await asyncio.to_thread(discover, alias, body["rules"], await connection(alias))
        aliases = json.loads(os.environ["TASIA_CONNECTIONS"])
        if action == "settings":
            v = await current()
            return dict(settings=settings(v),providers=list(aliases),previous=bool(v.previous_json),
                        denominations=await asyncio.to_thread(units.catalog) if grid.currency_label(v.currency)=="Doritos" else [],
                        groups=[dict(id=g.id,name=g.name) for g in await Groups.get_groups({})])
        if action == "stats":
            v=await current()
            financial = await grid.gateway(v,"stats")
            return {**financial,"mode":v.mode,"currency":grid.currency_label(v.currency),
                    "denominations":await asyncio.to_thread(units.catalog) if grid.currency_label(v.currency)=="Doritos" else [],
                    "simulation":await asyncio.to_thread(grid.usage_report) if v.mode=="simulate" else None}
        if action not in ("load", "save", "configure", "restore"):
            raise HTTPException(404)
        async with get_async_db_context() as db:
            stmt=select(Function).where(Function.id==FID)
            fn=await db.scalar(stmt if action=="load" else stmt.with_for_update())
            v = await current(db)
            raw = v.models_json
            meta=fn.meta or {}
            names=meta.get("display_names",{})
            if action == "configure":
                if body["before"] != settings(v) or set(body["settings"]) != set(settings(v)):
                    raise HTTPException(409,"Settings changed. Reload first.")
                changed = Pipe.Valves(**body["settings"],models_json=raw,previous_json=v.previous_json)
                if not changed.require_uuid_subject or not changed.domain or not changed.oauth_provider:
                    raise HTTPException(400,"Strict SSO required")
                if changed.mode == "live":
                    grid.authorize(changed)
                    if not grid.profile(changed).get("live_key"):
                        raise HTTPException(409,"No approved signing key")
                if changed.engine == "grid":
                    if changed.https_check or grid.profile(changed)["url"] != changed.connector_url:
                        raise HTTPException(400,"Grid URL must match server profile. Disable legacy check.")
                for rule in changed.rules:
                    if not isinstance(rule["pattern"],str) or not rule["pattern"]:
                        raise ValueError()
                    if rule.get("enabled") and not {"input","output"} <= rule.keys():
                        raise ValueError()
                    Policy(id="validate",**({"input":0,"output":0}|{k:w for k,w in rule.items() if k!="pattern"}))
                await persist(db,changed)
                return {"saved":True}
            if action in ("save","restore"):
                if body["before"] != named_catalog(raw,names):
                    raise HTTPException(409, "Catalog changed. Reload first.")
                if action=="restore":
                    proposed=v.previous_json
                    updated=meta.get("previous_display_names",{})
                else:
                    updated={}
                    for row in body["rows"]:
                        name=row.pop("display_name","").strip()
                        if len(name)>100 or not name.isprintable() or "<" in name or ">" in name:
                            raise HTTPException(400,"Use a plain display name of up to 100 characters.")
                        if name:
                            updated[Policy(**row).key]=name
                    proposed=json.dumps(body["rows"])
                checked=validated(proposed,aliases)
                # Preserve the exact billing revision for name-only changes.
                if list(catalog(raw).values())!=list(catalog(checked).values()):
                    v.models_json=checked
                fn.meta={**meta,"previous_display_names":names,"display_names":updated}
                await sync_model_names(db,names,updated)
                v.previous_json = raw
                await persist(db,v)
                raw,names=v.models_json,updated
            return {"raw": named_catalog(raw,names)}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, "Check provider, prices and IDs.") from None


async def refresh(v):
    aliases = json.loads(os.environ["TASIA_CONNECTIONS"])
    additions = []
    for alias in aliases:
        try:
            additions.extend(await asyncio.to_thread(discover,alias,v.rules,await connection(alias)))
        except Exception:
            logging.warning("Tasia discovery failed for %s",alias)
    async with get_async_db_context() as db:
        await db.execute(select(Function.id).where(Function.id == FID).with_for_update())
        latest = await current(db)
        if settings(latest) != settings(v):
            return
        existing = catalog(latest.models_json)
        new = [r for r in additions if Policy(**r).key not in existing]
        if new:
            fn=await db.get(Function,FID)
            meta=fn.meta or {}
            fn.meta={**meta,"previous_display_names":meta.get("display_names",{})}
            latest.previous_json = latest.models_json
            latest.models_json = validated(json.dumps(json.loads(latest.models_json)+new),aliases)
            await persist(db,latest)


async def maintenance(request):
    next_scan = 0
    while True:
        try:
            v = await current()
            if v.mode == "live":
                if v.engine == "grid":
                    from tasia_media import reconcile
                    try:
                        await reconcile(request,v)
                    finally:
                        await grid.gateway(v,"recover")
                elif not os.getenv("TASIA_CONNECTIONS"):
                    await asyncio.to_thread(Wallet(v).recover_abandoned)
            elif v.mode == "simulate":
                from tasia_media import reconcile
                await reconcile(request)
            if v.discovery_minutes and time.monotonic() >= next_scan:
                await refresh(v)
                next_scan = time.monotonic()+60*v.discovery_minutes
        except Exception as exc:
            logging.warning("Tasia maintenance failed (%s)",type(exc).__name__)
        await asyncio.sleep(60)
