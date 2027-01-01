"""Guard native generation paths at dispatch, including internal bypass calls."""
import os
from fastapi import HTTPException


async def guard(user, model=None):
    if os.getenv("TASIA_RESIDENT_ROLLOUT") != "1":
        return
    from open_webui.models.functions import Functions
    settings = await Functions.get_function_valves_by_id("tasia_economy")
    if not settings or not settings.get("domain"):
        raise HTTPException(503, "Billing configuration unavailable")
    data = user if isinstance(user,dict) else user.model_dump()
    email = data.get("email") or ""
    provider = settings.get("oauth_provider","oidc")
    linked = (data.get("oauth") or {}).get(provider)
    if email and not linked and email.rpartition("@")[2].lower() != settings["domain"].lower():
        return
    if data.get("role") == "admin" and settings.get("admin_exempt") is True:
        return
    if isinstance(model, str) and model.startswith("tasia_economy.") and email:
        return
    raise HTTPException(403, "Use a managed Tasia model")
