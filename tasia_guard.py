"""Guard native generation paths at dispatch, including internal bypass calls."""
import os
from fastapi import HTTPException


def guard(user, model=None):
    if os.getenv("TASIA_RESIDENT_ROLLOUT") != "1":
        return
    if getattr(user, "role", None) == "admin":
        return
    if isinstance(model, str) and model.startswith("tasia_economy."):
        return
    raise HTTPException(403, "Use a managed Tasia model")
