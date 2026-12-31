"""Same-origin editor for Open WebUI. No shared administrator token."""
import asyncio
import json
import os
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select

from open_webui.internal.db import get_async_db_context
from open_webui.models.functions import Function, Functions
from open_webui.utils.auth import get_admin_user
from manager import discover
from tasia_economy import catalog, connection

router = APIRouter(prefix="/api/v1/tasia", dependencies=[Depends(get_admin_user)])
FID = "tasia_economy"
FILES = {"": ("manager.html", "text/html"), "ui.css": ("ui.css", "text/css"),
         "ui.js": ("ui.js", "text/javascript")}


@router.get("/")
@router.get("/{asset}")
async def page(asset: str = ""):
    if asset not in FILES:
        raise HTTPException(404)
    name, mime = FILES[asset]
    return Response(Path(__file__).with_name(name).read_bytes(), media_type=mime, headers={
        "Cache-Control": "private, no-store",
        "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        "X-Content-Type-Options": "nosniff",
    })


@router.post("/{action}")
async def edit(action: str, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if (request.headers.get("origin") != os.environ["TASIA_ADMIN_ORIGIN"]
            or request.headers.get("x-manager") != "same-origin"):
        raise HTTPException(403)
    try:
        data = await request.body()
        if len(data) > 4_000_000:
            raise HTTPException(413)
        body = json.loads(data)
        if action == "discover":
            alias = body["provider"]
            return await asyncio.to_thread(discover, alias, body["rules"], await connection(alias))
        if action not in ("load", "save"):
            raise HTTPException(404)
        async with get_async_db_context() as db:
            if action == "save":
                await db.execute(select(Function.id).where(Function.id == FID).with_for_update())
            valves = await Functions.get_function_valves_by_id(FID, db=db)
            if not valves or valves.get("mode") != "simulate":
                raise HTTPException(409, "Simulation configuration required")
            raw = valves["models_json"]
            if action == "save":
                if body["before"] != raw:
                    raise HTTPException(409, "Catalog changed. Reload first.")
                rows = catalog(json.dumps(body["rows"]))
                aliases = json.loads(os.environ["TASIA_CONNECTIONS"])
                if any(m.provider not in aliases for m in rows.values()):
                    raise HTTPException(400, "Unknown provider alias")
                raw = json.dumps([m.model_dump(mode="json") for m in rows.values()])
                await Functions.update_function_valves_by_id(FID, {**valves, "models_json": raw}, db=db)
            return {"raw": raw}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, "Check provider, prices and IDs.") from None
