"""Run .venv\\Scripts\\python -B smoke_grid.py with local Docker images.

No external database targets, MoneyD settings or viewer connections. Each suite
gets a new container. The fake DB implements Native.journal's MoneyD interface.
"""
import os
import asyncio
import tempfile
from types import SimpleNamespace
import secrets
import subprocess
import sys
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

import pymysql

from grid_ledger import Ledger, UNIT, HOLD_TTL, CHAT_PLAN
from grid_native import Native

ROOT = Path(__file__).resolve().parent
IMAGES = ("mariadb:11.4", "mysql:8.0")


def new_id():
    return str(uuid.uuid4())


@contextmanager
def disposable(image):
    name = "tasia-grid-smoke-" + uuid.uuid4().hex
    password = secrets.token_hex(24)
    env = dict(os.environ, MYSQL_PASSWORD=password,
               MYSQL_ROOT_PASSWORD=secrets.token_hex(24))
    cid = subprocess.check_output([
        "docker", "run", "--detach", "--pull=never", "--name", name,
        "--tmpfs", "/var/lib/mysql:rw,size=1g", "--publish", "127.0.0.1::3306",
        "-e", "MYSQL_ROOT_PASSWORD", "-e", "MYSQL_PASSWORD",
        "-e", "MYSQL_USER=fixture", "-e", "MYSQL_DATABASE=tasia_disposable",
        image,
    ], env=env, text=True).strip()
    try:
        binding = subprocess.check_output(
            ["docker", "port", cid, "3306/tcp"], text=True).strip()
        host, port = binding.split(":")
        if host != "127.0.0.1":
            raise RuntimeError("Unexpected Docker binding")
        args = dict(host=host, port=int(port), user="fixture", password=password,
                    database="tasia_disposable", cursorclass=pymysql.cursors.DictCursor,
                    autocommit=False, connect_timeout=3, read_timeout=10, write_timeout=10)
        deadline = time.monotonic() + 100
        while True:
            try:
                with closing(pymysql.connect(**args)) as db:
                    print(image, db.get_server_info(), flush=True)
                break
            except pymysql.OperationalError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Disposable database did not start") from None
                time.sleep(0.5)
        yield args
    finally:
        subprocess.run(["docker", "rm", "-fv", cid], check=True, stdout=subprocess.DEVNULL)


class FixtureNative:
    # Exercise the adapter's real argument mapping without loading MoneyD.
    journal = Native.journal
    _zero = str(uuid.UUID(int=0))
    _success = 0

    def __init__(self, args):
        self.args = args
        self._db = self
        self.online = True
        self.fail_kind = None
        self.pushes = []
        self.receipts = []

    def connect(self):
        return pymysql.connect(**self.args)

    def notify(self, avatar, charged=0):
        self.pushes.append(avatar)
        if charged:
            self.receipts.append((avatar,charged))
        if self.online is None:
            raise TimeoutError("synthetic notification timeout")
        return self.online

    def _insert_transaction(self, cur, **row):
        cur.execute("""INSERT INTO transactions
          (UUID,sender,receiver,amount,senderBalance,receiverBalance,objectUUID,
           objectName,regionHandle,regionUUID,type,time,secure,status,commonName,description)
          VALUES (%(txn_uuid)s,%(sender)s,%(receiver)s,%(amount)s,%(sender_balance)s,
                  %(receiver_balance)s,%(object_uuid)s,%(object_name)s,%(region_handle)s,
                  %(region_uuid)s,%(txn_type)s,UNIX_TIMESTAMP(),%(secure)s,%(status)s,
                  %(common_name)s,%(description)s)""", row)
        if row["description"].split()[1] == self.fail_kind:
            raise RuntimeError("synthetic journal failure")

    def sql(self, query, values=()):
        with closing(self.connect()) as db, db.cursor() as cur:
            cur.execute(query, values)
            result = list(cur.fetchall())
            db.commit()
            return result

    def install(self):
        self.sql("""CREATE TABLE balances (
            `user` CHAR(36) PRIMARY KEY, balance INT NOT NULL
        ) ENGINE=InnoDB""")
        self.sql("""CREATE TABLE transactions (
            UUID CHAR(36) PRIMARY KEY, sender CHAR(36), receiver CHAR(36),
            amount INT, senderBalance INT, receiverBalance INT, objectUUID CHAR(36),
            objectName VARCHAR(255), regionHandle BIGINT UNSIGNED, regionUUID CHAR(36),
            type INT, time INT, secure CHAR(36), status INT, commonName VARCHAR(255),
            description VARCHAR(255)
        ) ENGINE=InnoDB""")
        for statement in (ROOT / "grid_schema.sql").read_text().split(";"):
            if statement.strip():
                self.sql(statement)


class GridTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        FixtureNative(cls.args).install()

    def setUp(self):
        self.native = FixtureNative(self.args)
        self.sql = self.native.sql
        self.uid, self.esc, self.bank = new_id(), new_id(), new_id()
        self.config = dict(live=True, simulation_only=False, escrow=self.esc, treasury=self.bank)
        self.ledger = Ledger(self.native, self.config)
        for table in ("transactions", "balances", "tasia_sync", "tasia_holds"):
            self.sql("DELETE FROM " + table)
        self.sql("INSERT INTO balances VALUES (%s,10),(%s,0),(%s,2)",
                 (self.uid, self.esc, self.bank))

    def request(self, **overrides):
        return dict(avatar=self.uid, request_id=new_id(), treasury=self.bank,
                    model="fixture", prompt_tokens=4, completion_tokens=2,
                    input_rate=UNIT, output_rate=UNIT, discount=0, consent=True,
                    minimum_balance=0, daily_tokens=0, monthly_tokens=0,
                    daily_limit=0, monthly_limit=0) | overrides

    def check(self, user, escrow, bank, journal_count):
        balances = {r["user"]: r["balance"] for r in self.sql("SELECT * FROM balances")}
        self.assertEqual(balances, {self.uid: user, self.esc: escrow, self.bank: bank})
        self.assertEqual(user + escrow + bank, 12)
        self.assertEqual(len(self.sql("SELECT UUID FROM transactions")), journal_count)
        held = self.sql("SELECT COALESCE(SUM(held),0) AS h FROM tasia_holds WHERE state='held'")
        self.assertEqual(held[0]["h"], escrow)

    def test_tool_to_ledger(self):
        import grid_client as grid
        import tasia_media as media
        from tasia_economy import Pipe
        from grid_worker import dispatch
        self.config.update(chat_plan=CHAT_PLAN,media_rate=750)
        self.sql("UPDATE balances SET balance=500 WHERE `user`=%s",(self.uid,))
        v=Pipe.Valves(engine="grid",mode="live",treasury=self.bank,require_uuid_subject=True)
        async def local(config,action,**kw):
            return dispatch(self.ledger,dict(action=action,**kw))
        async def song():
            return "🎵 Song 'fixture' generated successfully!\n\n**Download:** [fixture](file)"
        @media.image_outputs
        async def images(request,form_data,metadata,user):
            return [{"id":"generated-fixture"}]
        async def exercise():
            await images(None,SimpleNamespace(n=2),{"message_id":"batch"},{})
            tool=media.song_tool(song,{},{"message_id":"music"})
            await tool()
            with self.assertRaises(ValueError):
                await tool()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,TASIA_PRIVATE_DIR=tmp,
                TASIA_CHAT_PLAN=CHAT_PLAN,TASIA_MEDIA_RATE="750",TASIA_ALLOW_LIVE="YES",TASIA_RESIDENT_ROLLOUT="1"), \
                patch.object(media,"actor",return_value=media.Billing(v,self.uid,{})), \
                patch.object(grid,"membership",return_value=("regular",v.benefits["regular"],set())), \
                patch.object(grid,"gateway",side_effect=local):
            grid.preferences(self.uid,("",0,0,grid.revision(v,"regular")))
            asyncio.run(exercise())
        self.assertEqual(self.ledger.stats()["summary"],dict(tokens=300000,charged=225,calls=2))
        self.assertEqual(self.ledger.overview(self.uid)["balance"],275)
        self.assertEqual(self.ledger.overview(self.bank)["balance"],227)
        self.assertEqual(self.ledger.overview(self.esc)["balance"],0)

    def test_media_partial_batch_consent_and_chat_isolation(self):
        self.config.update(chat_plan=CHAT_PLAN,media_rate=750)
        self.sql("UPDATE balances SET balance=500 WHERE `user`=%s",(self.uid,))
        q=self.request(chat_plan=CHAT_PLAN,model="@image",prompt_tokens=0,completion_tokens=300000,
                       input_rate=0,output_rate=750)
        for invalid in [dict(consent=False),dict(daily_limit=224),dict(output_rate=1),
                        dict(completion_tokens=1),dict(model="@song")]:
            with self.assertRaises(ValueError):
                self.ledger.reserve(q|invalid)
        reservation=self.ledger.reserve(q)
        self.assertEqual(reservation["held"],225)
        self.assertFalse(reservation["free_chat"])
        self.assertEqual(self.ledger.overview(self.uid)["pending_today"],0)
        with self.assertRaises(ValueError):
            self.ledger.finish(self.uid,q["request_id"],(0,123))
        image=self.ledger.finish(self.uid,q["request_id"],(0,150000))
        self.assertEqual((image["charged"],image["balance"]),(112,388))
        song=q|dict(model="@song",completion_tokens=150000,request_id=new_id())
        self.assertEqual(self.ledger.reserve(song)["held"],113)
        paid=self.ledger.finish(self.uid,song["request_id"],(0,150000))
        self.assertEqual((paid["charged"],paid["balance"]),(113,275))
        self.ledger.finish(self.uid,song["request_id"],(0,150000))
        failed=song|dict(request_id=new_id())
        self.ledger.reserve(failed)
        self.assertEqual(self.ledger.finish(self.uid,failed["request_id"])["balance"],275)
        self.assertEqual(self.ledger.overview(self.uid)["completed_today"],0)
        self.assertTrue(self.ledger.reserve(self.request(chat_plan=CHAT_PLAN,consent=False))["free_chat"])
        self.assertEqual(self.ledger.stats()["summary"],dict(tokens=300000,charged=225,calls=2))

    def test_twenty_free_then_paid(self):
        self.config["chat_plan"]=CHAT_PLAN
        with self.assertRaises(ValueError):
            self.ledger.reserve(self.request())
        def request(**opts):
            return self.request(chat_plan=CHAT_PLAN,**opts)
        for i in range(19):
            q=request(consent=False,daily_tokens=100)
            self.assertTrue(self.ledger.reserve(q)["free_chat"])
            self.assertTrue(self.ledger.reserve(q)["duplicate"])
            self.assertEqual(self.ledger.finish(self.uid,q["request_id"],(2,1))["micros"],0)
        def race(q):
            try:
                return self.ledger.reserve(q)["free_chat"]
            except ValueError:
                return False
        candidates=[request() for _ in range(4)]
        with ThreadPoolExecutor(4) as pool:
            results=list(pool.map(race,candidates))
        self.assertEqual(results.count(True),1)
        self.ledger.finish(self.uid,candidates[results.index(True)]["request_id"])
        q=request(consent=False)
        self.assertTrue(self.ledger.reserve(q)["free_chat"])
        self.ledger.finish(self.uid,q["request_id"],(2,1))
        overview=self.ledger.overview(self.uid)
        self.assertEqual((overview["completed_today"],overview["pending_today"],overview["d"]),(20,0,0))
        with self.assertRaises(PermissionError):
            self.ledger.reserve(request(consent=False))
        with self.assertRaises(ValueError):
            self.ledger.reserve(request(daily_limit=1))
        self.check(10,0,2,0)
        q=request()
        self.assertFalse(self.ledger.reserve(q)["free_chat"])
        self.check(4,6,2,1)
        self.ledger.finish(self.uid,q["request_id"],(1,2))
        self.check(7,0,5,3)
        self.sql("UPDATE tasia_holds SET created=created-86400")
        self.assertTrue(self.ledger.reserve(request(consent=False))["free_chat"])

    def test_full_capture_receipt_and_silent_retry(self):
        q=self.request()
        self.ledger.reserve(q)
        self.assertEqual(self.native.receipts,[])
        self.native.online=False
        self.ledger.finish(self.uid,q["request_id"],(4,2))
        self.native.online=True
        self.ledger.sync()
        self.ledger.finish(self.uid,q["request_id"],(4,2))
        self.assertEqual(self.native.receipts,[(self.uid,6)])
        self.check(4,0,8,2)

    def test_journal_and_idempotent_finish(self):
        q = self.request()
        rid = q["request_id"]
        self.assertEqual(self.ledger.reserve(q), {"held": 6, "balance": 4})
        self.check(4, 6, 2, 1)
        paid = self.ledger.finish(self.uid, rid, (1, 2))
        self.assertEqual((paid["charged"], paid["micros"]), (3, 3 * UNIT))
        self.assertEqual(self.ledger.finish(self.uid, rid)["state"], "paid")
        self.check(7, 0, 5, 3)
        rows = self.sql("SELECT * FROM transactions")
        self.assertEqual({r["description"]: (r["sender"], r["receiver"], r["amount"],
                                            r["senderBalance"], r["receiverBalance"])
                          for r in rows}, {
            "Tasia hold " + rid: (self.uid, self.esc, 6, 4, 6),
            "Tasia refund " + rid: (self.esc, self.uid, 3, 3, 7),
            "Tasia charge " + rid: (self.esc, self.bank, 3, 0, 5),
        })
        self.assertTrue(all(r["type"] == 5011 and r["status"] == 0 for r in rows))
        self.assertEqual(self.ledger.stats()["summary"], {"calls": 1, "charged": 3, "tokens": 3})
        self.assertEqual(self.ledger.overview(self.uid)["balance"], 7)
        self.assertEqual(set(self.native.pushes), {self.uid, self.esc, self.bank})

    def test_concurrent_duplicate_and_distinct_reservations(self):
        def attempt(q):
            try:
                return self.ledger.reserve(q)
            except (ValueError, pymysql.IntegrityError) as exc:
                return type(exc).__name__

        with ThreadPoolExecutor(5) as pool:
            requests = [self.request() for _ in range(5)]
            results = list(pool.map(attempt, requests))
            self.assertEqual(results.count("ValueError"), 4)
            winner = next(q for q, r in zip(requests, results) if isinstance(r, dict))
            self.check(4, 6, 2, 1)
            rid = winner["request_id"]
            settled = list(pool.map(lambda _: self.ledger.finish(self.uid, rid, (1, 1)), range(5)))
            self.assertTrue(all(r["charged"] == 2 for r in settled))
            self.check(8, 0, 4, 3)
            q = self.request(prompt_tokens=1, completion_tokens=0)
            results = list(pool.map(attempt, [q] * 5))
            self.assertTrue(any(isinstance(r, dict) for r in results))
            self.check(7, 1, 4, 4)
            self.assertEqual(len(self.sql("SELECT * FROM tasia_holds")), 2)
            self.assertEqual(sum(r.get("duplicate",False) for r in results),4)
            self.assertNotIsInstance(attempt(q | {"input_rate": 2 * UNIT}), dict)
            self.ledger.finish(self.uid, q["request_id"])
            self.check(8, 0, 4, 5)

    def test_journal_failure_rolls_back_both_legs(self):
        q = self.request()
        self.native.fail_kind = "hold"
        with self.assertRaises(RuntimeError):
            self.ledger.reserve(q)
        self.check(10, 0, 2, 0)
        self.assertFalse(self.sql("SELECT * FROM tasia_holds"))
        self.assertFalse(self.sql("SELECT * FROM tasia_sync"))
        self.native.fail_kind = "charge"
        self.ledger.reserve(q)
        with self.assertRaises(RuntimeError):
            self.ledger.finish(self.uid, q["request_id"], (2, 1))
        self.check(4, 6, 2, 1)
        self.assertFalse(self.sql("SELECT * FROM tasia_sync"))
        self.native.fail_kind = None
        self.ledger.finish(self.uid, q["request_id"], (2, 1))
        self.check(7, 0, 5, 3)

    def test_offline_restart_and_recovery_race(self):
        self.native.online = None
        old = self.request()
        self.ledger.reserve(old)
        self.assertEqual(len(self.sql("SELECT * FROM tasia_sync")), 2)
        self.native.online = False
        fresh = self.request(prompt_tokens=1, completion_tokens=0)
        self.ledger.reserve(fresh)
        self.assertEqual(self.ledger.recover()["processed"], 0)
        with self.assertRaises(ValueError):
            self.ledger.finish(self.uid, fresh["request_id"], abandoned=True)
        self.sql("UPDATE tasia_holds SET created=created-%s WHERE request_id=%s",
                 (HOLD_TTL + 5, old["request_id"]))
        restarted = Ledger(self.native, self.config)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: restarted.recover(), range(4)))
        self.check(9, 1, 2, 3)
        self.assertEqual(restarted.finish(self.uid, old["request_id"], (1, 1))["state"], "void")
        self.assertEqual(restarted.recover()["processed"], 0)
        self.assertEqual(len(self.sql("SELECT * FROM tasia_sync")), 2)
        self.native.online = True
        restarted.sync()
        self.assertFalse(self.sql("SELECT * FROM tasia_sync"))
        restarted.finish(self.uid, fresh["request_id"])
        self.check(10, 0, 2, 4)

    def test_sync_revision_and_offline_backlog(self):
        avatars = [new_id() for _ in range(21)]
        for avatar in avatars:
            self.sql("INSERT INTO tasia_sync(avatar,revision) VALUES (%s,%s)", (avatar, new_id()))
        self.native.online = False
        self.ledger.sync()
        missed = set(avatars) - set(self.native.pushes)
        with patch.object(self.native, "notify", side_effect=lambda uid: uid in missed):
            for _ in range(3):
                self.ledger.sync()
        pending = {r["avatar"] for r in self.sql("SELECT avatar FROM tasia_sync")}
        self.assertFalse(missed & pending)
        self.sql("DELETE FROM tasia_sync")
        self.sql("INSERT INTO tasia_sync(avatar,revision) VALUES (%s,%s)", (self.uid, new_id()))
        revision = new_id()

        def concurrent_update(uid):
            self.sql("UPDATE tasia_sync SET revision=%s WHERE avatar=%s", (revision, uid))
            return True

        with patch.object(self.native, "notify", side_effect=concurrent_update):
            self.ledger.sync()
        self.assertEqual(self.sql("SELECT revision FROM tasia_sync"), [{"revision": revision}])

    def test_limits_and_consent(self):
        with self.assertRaises(PermissionError):
            self.ledger.reserve(self.request(consent=False))
        for options in (dict(minimum_balance=5), dict(daily_limit=5), dict(monthly_limit=5),
                        dict(treasury=new_id()), dict(avatar=self.bank), dict(discount=101)):
            with self.assertRaises(ValueError):
                self.ledger.reserve(self.request(**options))
        self.check(10, 0, 2, 0)
        q = self.request()
        self.ledger.reserve(q)
        for cap in ("daily_limit", "monthly_limit"):
            with self.assertRaisesRegex(ValueError, "Spending limit"):
                self.ledger.reserve(self.request(prompt_tokens=1, completion_tokens=0, **{cap: 6}))
        with self.assertRaises(ValueError):
            self.ledger.finish(self.uid, q["request_id"], (5, 0))
        self.check(4, 6, 2, 1)
        self.ledger.finish(self.uid, q["request_id"], (2, 0))
        for cap in ("daily_limit", "monthly_limit"):
            with self.assertRaisesRegex(ValueError, "Spending limit"):
                self.ledger.reserve(self.request(**{cap: 7}))

    def test_free_tokens_discount_and_fractional_carry(self):
        q = self.request(daily_tokens=2, monthly_tokens=1, discount=50, output_rate=2 * UNIT)
        self.assertEqual(self.ledger.reserve(q)["held"], 3)
        result = self.ledger.finish(self.uid, q["request_id"], (4, 2))
        self.assertEqual((result["free"], result["micros"], result["charged"]), (3, 2500000, 2))
        self.check(8, 0, 4, 3)
        again = q | dict(request_id=new_id(), prompt_tokens=1, completion_tokens=0)
        self.assertEqual(self.ledger.reserve(again)["held"], 1)
        result = self.ledger.finish(self.uid, again["request_id"], (1, 0))
        self.assertEqual((result["free"], result["micros"], result["charged"]), (0, 500000, 1))
        free = self.request(consent=False, daily_tokens=8)
        self.assertEqual(self.ledger.reserve(free)["held"], 0)
        self.ledger.finish(self.uid, free["request_id"], (1, 1))
        usage = self.ledger.overview(self.uid)
        self.assertEqual((usage["d"], usage["m"]), (4, 1))
        self.check(7, 0, 5, 5)

    def test_simulation_conflicts(self):
        q = self.request()
        self.ledger.reserve(q)
        for options, flag in (({}, "1"), ({"live": False}, "0"), ({"simulation_only": True}, "0")):
            ledger = Ledger(self.native, self.config | options)
            with patch.dict(os.environ, TASIA_SIMULATION_ONLY=flag):
                self.assertEqual(ledger.overview(self.uid)["balance"], 4)
                for fn, args in ((ledger.reserve, (self.request(),)),
                                 (ledger.finish, (self.uid, q["request_id"])),
                                 (ledger.recover, ()), (ledger.sync, ())):
                    with self.assertRaises(PermissionError):
                        fn(*args)
        self.check(4, 6, 2, 1)


def main():
    if not __debug__:
        raise RuntimeError("Do not disable assertions")
    success = True
    for image in IMAGES:
        with disposable(image) as args, patch.dict(os.environ, TASIA_SIMULATION_ONLY="0"):
            GridTests.args = args
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(GridTests)
            success &= unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()
        with disposable(image) as args:
            env = dict(os.environ, TEST_DRIVER=image.split(":")[0], TEST_HOST=args["host"],
                       TEST_PORT=str(args["port"]), TEST_USER=args["user"],
                       TASIA_DB_PASSWORD=args["password"], TASIA_SIMULATION_ONLY="0")
            result = subprocess.run([sys.executable, "-B", "smoke_sql.py"], cwd=ROOT, env=env)
            success &= result.returncode == 0
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
