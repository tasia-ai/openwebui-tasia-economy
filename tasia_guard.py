"""Guard native generation paths at dispatch, including internal bypass calls."""
import os
from fastapi import HTTPException


def restricted(user):
    role=user.get("role") if isinstance(user,dict) else getattr(user,"role",None)
    return os.getenv("TASIA_RESIDENT_ROLLOUT")=="1" and role!="admin"


async def managed_ids(user):
    from open_webui.models.functions import Functions
    from tasia_economy import Pipe,catalog
    from grid_client import membership,allowed
    settings = await Functions.get_function_valves_by_id("tasia_economy")
    if not settings:
        return set()
    v=Pipe.Valves(**settings)
    _,benefit,groups=await membership(v,user if isinstance(user,dict) else user.model_dump())
    return {"tasia_economy."+m.key for m in catalog(v.models_json).values() if allowed(m,benefit,groups)}


async def visible_models(models,user):
    if not restricted(user):
        return models
    ids=await managed_ids(user)
    return [m for m in models if m.get("id") in ids and (m.get("pipe") or {}).get("type")=="pipe"
            and not m.get("owner_id") and not m.get("preset")]


async def guard(user, model=None):
    if not restricted(user):
        return
    if isinstance(model,str) and model.startswith("tasia_economy.") and model in await managed_ids(user):
        return
    raise HTTPException(403, "Use a managed Tasia model")
