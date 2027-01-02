import os
import unittest
from unittest.mock import patch
from fastapi import HTTPException
import tasia_guard as guard


class Visibility(unittest.IsolatedAsyncioTestCase):
    async def test_roles_and_catalog(self):
        key="tasia_economy.MAIN.fixture"
        row={"id":key,"pipe":{"type":"pipe"}}
        models=[row,{"id":"native"},{"id":key},dict(row,owner_id="user"),
                dict(row,preset=True),dict(row,id="tasia_economy.MAIN.disabled")]
        with patch.dict(os.environ,TASIA_RESIDENT_ROLLOUT="1"), \
             patch.object(guard,"managed_ids",return_value={key}):
            for role in ("user","pending","unknown"):
                user={"role":role,"email":"other@example.invalid"}
                self.assertEqual(await guard.visible_models(models,user),[row])
                for bad in ("native",None,"tasia_economy.MAIN.disabled"):
                    with self.assertRaises(HTTPException):
                        await guard.guard(user,bad)
                await guard.guard(user,key)
            admin={"role":"admin"}
            self.assertIs(await guard.visible_models(models,admin),models)
            await guard.guard(admin,"native")
            self.assertEqual(len(models),6)

    async def test_disabled_rollout_preserves_native(self):
        with patch.dict(os.environ,TASIA_RESIDENT_ROLLOUT="0"):
            await guard.guard({"role":"user"},"native")
