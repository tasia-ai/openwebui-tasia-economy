import asyncio
import concurrent.futures
import json
import os
import sqlite3
import tempfile
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
import manager
from tasia_economy import Pipe, Wallet, avatar, catalog, UNIT

UID = str(uuid.uuid4())
USER = {"email": UID + "@grid.example", "oauth": {"oidc": {"sub": UID}}}
MODEL = {"id": "chat", "enabled": True, "input": 1, "output": 2}
BODY = {
    "model": "tasia_economy.MAIN.chat",
    "messages": [{"role": "user", "content": "Hi"}],
}
RESULT = {
    "choices": [{"message": {"content": "Hello"}}],
    "usage": {"prompt_tokens": 250, "completion_tokens": 125},
}


class Package(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = tmp.name + "/grid.db"
        env = patch.dict(
            os.environ,
            TASIA_DEMO_FILE=self.path,
            TASIA_ALLOW_LIVE="YES",
            TASIA_MAIN_URL="https://test.invalid/v1",
            OWUI_URL="https://example.invalid",
            OWUI_ADMIN_TOKEN="test",
        )
        env.start()
        self.addCleanup(env.stop)
        db = sqlite3.connect(self.path)
        db.executescript(Path("ledger.sql").read_text())
        db.execute("CREATE TABLE balances(userUUID TEXT PRIMARY KEY, balance INTEGER)")
        db.execute("INSERT INTO balances VALUES (?,10)", (UID,))
        db.commit()
        db.close()
        self.pipe = Pipe()
        self.v = self.pipe.Valves(
            engine="demo", mode="live", models_json=json.dumps([MODEL])
        )
        self.pipe.valves = self.v

    def query(self, sql="SELECT balance FROM balances"):
        db = sqlite3.connect(self.path)
        try:
            return db.execute(sql).fetchone()[0]
        finally:
            db.close()

    def chat(self, result=RESULT, user=USER):
        response = httpx.Response(
            200, json=result, request=httpx.Request("POST", "https://example.invalid")
        )
        with patch.object(httpx.AsyncClient, "post", return_value=response):
            return asyncio.run(self.pipe.pipe(BODY, user))

    def test_fractional(self):
        self.assertEqual(self.chat(), "Hello")
        self.assertEqual(self.query(), 10)
        self.chat()
        self.assertEqual(self.query(), 9)

    def test_group_membership(self):
        async def groups(uid):
            return [types.SimpleNamespace(id="pilot")] if uid == "member" else []

        module = types.SimpleNamespace(Groups=types.SimpleNamespace(get_groups_by_member_id=groups))
        self.v.models_json = json.dumps([MODEL | {"group": "pilot"}])
        with patch.dict("sys.modules", {"open_webui.models.groups": module}):
            with self.assertRaisesRegex(ValueError, "access denied"):
                self.chat(user=USER | {"id": "outsider"})
            self.assertEqual(self.chat(user=USER | {"id": "member"}), "Hello")

    def test_staged_lock(self):
        with patch.dict(os.environ, TASIA_SIMULATION_ONLY="1", TASIA_RESIDENT_ROLLOUT="0"):
            with self.assertRaisesRegex(ValueError, "Strict simulation"):
                self.chat()
            self.v.mode = "simulate"
            with self.assertRaisesRegex(ValueError, "rollout"):
                self.chat()
            with self.assertRaisesRegex(ValueError, "locked"):
                Wallet(self.v).finish(UID, "ignored")

    def test_https_check(self):
        self.v.https_check = True
        self.v.minimum_balance = 3
        with patch.object(Wallet, "connect", side_effect=AssertionError("SQL fallback")), \
             patch.object(Wallet, "check_https", return_value="verified") as check:
            with self.assertRaisesRegex(ValueError, "only support simulation"):
                self.chat()
            check.assert_not_called()
            self.v.mode = "simulate"
            self.assertEqual(self.chat(), "Hello")
            check.assert_called_once_with(UID, 10)
            check.side_effect = ValueError("unavailable")
            with self.assertRaisesRegex(ValueError, "Check SSO"):
                self.chat()

    def test_identification(self):
        for u in [
            {},
            USER | {"email": UID + "@elsewhere"},
            USER | {"oauth": {}},
            USER | {"oauth": {"oidc": {"sub": "different"}}},
        ]:
            with self.assertRaises(ValueError):
                self.chat(user=u)
        self.assertEqual(self.query("SELECT COUNT(*) FROM tasia_ledger"), 0)

    def test_disabled(self):
        self.v.models_json = json.dumps([MODEL | {"enabled": False}])
        self.assertEqual(asyncio.run(self.pipe.pipes()), [])
        with self.assertRaises(ValueError):
            self.chat()

    def test_simulation(self):
        self.v.mode = "simulate"
        self.chat()
        self.assertEqual(self.query("SELECT COUNT(*) FROM tasia_ledger"), 0)
        self.assertEqual(self.query(), 10)

    def test_no_wallet(self):
        self.v.mode = "off"
        del os.environ["TASIA_DEMO_FILE"]
        self.assertEqual(self.chat(user={}), "Hello")

    def test_bad_usage_refunds(self):
        for usage in [
            {},
            {"prompt_tokens": 100000, "completion_tokens": 1},
            {"prompt_tokens": 50, "completion_tokens": -1},
        ]:
            with self.assertRaises(ValueError):
                self.chat(RESULT | {"usage": usage})
            self.assertEqual(self.query(), 10)
        self.assertEqual(
            self.query("SELECT COUNT(*) FROM tasia_ledger WHERE state='void'"), 3
        )

    def test_reservations(self):
        w = Wallet(self.v)

        def reserve(i):
            try:
                w.reserve(UID, str(i), "m", 7)
                return str(i)
            except ValueError:
                return None

        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            wins = list(filter(bool, pool.map(reserve, range(5))))
        self.assertEqual(len(wins), 1)
        self.assertEqual(self.query(), 3)
        w.finish(UID, wins[0], UNIT)
        w.finish(UID, wins[0])
        self.assertEqual(self.query(), 9)

    def test_limits(self):
        self.v.daily_limit = 6
        with self.assertRaises(ValueError):
            self.chat()
        self.v.daily_limit = 0
        del os.environ["TASIA_ALLOW_LIVE"]
        with self.assertRaises(ValueError):
            self.chat()
        self.assertEqual(self.query(), 10)

    def test_invalid_settings(self):
        self.v.wallet_table = "balances; DELETE"
        with self.assertRaises(ValueError):
            Wallet(self.v)
        for entries in [
            [MODEL, MODEL],
            [MODEL | {"output": -1}],
            [MODEL | {"input": 0.0001}],
        ]:
            with self.assertRaises(ValueError):
                catalog(json.dumps(entries))

    def test_manager(self):
        with patch.object(
            manager, "request", return_value={"data": [{"id": "chat"}, {"id": "x"}]}
        ):
            rows = manager.discover(
                "MAIN", [{"pattern": "ch*", "enabled": True, "input": 1, "output": 2}]
            )
            self.assertEqual([r["enabled"] for r in rows], [True, False])
        with patch.object(manager, "request", return_value={"models_json": "[]"}):
            with self.assertRaises(ValueError):
                manager.handle("/save", {"before": "changed", "rows": []})


if __name__ == "__main__":
    unittest.main()
