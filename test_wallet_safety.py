import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tasia_economy import Pipe, UNIT, Wallet


class WalletSafety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "wallet.db")
        env = patch.dict(os.environ, TASIA_DEMO_FILE=self.path,
                         TASIA_SIMULATION_ONLY="0", TASIA_ALLOW_LIVE="YES")
        env.start()
        self.addCleanup(env.stop)
        self.w = Wallet(Pipe.Valves(engine="demo", mode="live"))
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(Path(__file__).with_name("ledger.sql").read_text())
            db.executescript("""
                CREATE TABLE balances(userUUID TEXT PRIMARY KEY, balance INTEGER);
                INSERT INTO balances VALUES ('a',10), ('b',10);
            """)

    def sql(self, statement="SELECT balance FROM balances WHERE userUUID='a'"):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(statement).fetchall()

    def test_direct_locks(self):
        w = self.w
        w.reserve("a", "r", "m", 5)
        self.sql("UPDATE tasia_ledger SET created=1")
        for switches in (dict(TASIA_SIMULATION_ONLY="1"), dict(TASIA_ALLOW_LIVE="NO")):
            with patch.dict(os.environ, switches), patch.object(w, "connect", side_effect=AssertionError):
                for call, args in [(w.reserve, ("a", "new", "m", 1)),
                                   (w.finish, ("a", "r")), (w.recover_abandoned, ()),
                                   (w.adjust, (None, "a", 9))]:
                    with self.assertRaisesRegex(ValueError, "locked"):
                        call(*args)
        with w.session() as run, self.assertRaises(ValueError):
            w.adjust(run, "a", 100)
        self.assertEqual(self.sql(), [(5,)])
        self.assertEqual(self.sql("SELECT state FROM tasia_ledger"), [("held",)])

    def test_simulation_is_read_only(self):
        self.w.reserve("a", "r", "m", 2)
        self.sql("UPDATE tasia_ledger SET created=1")
        w = Wallet(Pipe.Valves(engine="demo", mode="simulate"))
        with patch.dict(os.environ, TASIA_SIMULATION_ONLY="1"):
            self.assertEqual(w.reserve("a", "new", "m", 1), 8)
            with self.assertRaises(sqlite3.OperationalError), w.session() as run:
                run("UPDATE balances SET balance=100")
            with self.assertRaises(ValueError):
                w.recover_abandoned()
        self.assertEqual(self.sql(), [(8,)])

    def test_duplicate_and_conflicting_replays(self):
        w = self.w
        w.v.daily_limit = 8
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: w.reserve("a", "r", "m", 8), range(6)))
        self.assertEqual(results, [10] * 6)
        self.assertEqual(self.sql(), [(2,)])
        for uid, model, amount in [("b", "m", 8), ("a", "n", 8), ("a", "m", 1)]:
            with self.assertRaises(ValueError):
                w.reserve(uid, "r", model, amount)
        self.assertEqual(w.finish("a", "r", UNIT), 9)
        self.assertEqual(w.finish("a", "r"), 9)
        with self.assertRaises(ValueError):
            w.reserve("a", "r", "m", 8)
        self.assertEqual(self.sql("SELECT state,charged FROM tasia_ledger"), [("paid", 1)])

    def test_amount_validation(self):
        w = self.w
        for amount in (True, 1.0, -1, 0, 1 << 64):
            with self.assertRaises(ValueError):
                w.reserve("a", "r", "m", amount)
        w.reserve("a", "r", "m", 2)
        for cost, tokens in [(False, 1), (0.5, 1), (-1, 1), (2 * UNIT + 1, 1),
                             (0, -1), (0, True)]:
            with self.assertRaises(ValueError):
                w.finish("a", "r", cost, tokens)
        self.assertEqual(self.sql(), [(8,)])
        self.assertEqual(self.sql("SELECT state FROM tasia_ledger"), [("held",)])

    def test_recovery_before_limits_and_funds(self):
        w = self.w
        w.v.daily_limit = 10
        with patch("tasia_economy.time.time", return_value=1000):
            w.reserve("a", "old", "m", 8)
            w.reserve("b", "other", "m", 5)
        with patch("tasia_economy.time.time", return_value=1899):
            w.reserve("a", "recent", "m", 2)
            self.assertEqual(w.recover_abandoned(), 0)
        with patch("tasia_economy.time.time", return_value=1900):
            self.assertEqual(w.reserve("a", "next", "m", 8), 8)
            self.assertEqual(w.recover_abandoned(request="old"), 0)
            self.assertEqual(w.recover_abandoned(), 1)
            self.assertEqual(w.recover_abandoned(), 0)
        self.assertEqual(self.sql("SELECT balance FROM balances ORDER BY userUUID"), [(0,), (10,)])
        self.assertEqual(self.sql("SELECT request_id FROM tasia_ledger WHERE state='held' ORDER BY 1"),
                         [("next",), ("recent",)])

    def test_recovery_races_settlement(self):
        w = self.w
        w.reserve("a", "r", "m", 7)
        self.sql("UPDATE tasia_ledger SET created=1")
        with ThreadPoolExecutor(5) as pool:
            jobs = [pool.submit(w.finish, "a", "r", UNIT)]
            jobs.extend(pool.submit(w.recover_abandoned) for _ in range(4))
            released = sum(job.result() for job in jobs[1:])
            jobs[0].result()
        self.assertIn(released, (0, 1))
        self.assertEqual(self.sql(), [(9 + released,)])
        self.assertEqual(self.sql("SELECT state FROM tasia_ledger"), [("void" if released else "paid",)])

    def test_atomic_rollback_on_ignored_wallet_update(self):
        w = self.w
        self.sql("""CREATE TRIGGER blocked BEFORE UPDATE ON balances
                    BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(ValueError):
            w.reserve("a", "r", "m", 4)
        self.assertEqual(self.sql("SELECT * FROM tasia_ledger"), [])
        self.sql("DROP TRIGGER blocked")
        w.reserve("a", "r", "m", 4)
        self.sql("UPDATE tasia_ledger SET created=1")
        self.sql("""CREATE TRIGGER blocked BEFORE UPDATE ON balances
                    BEGIN SELECT RAISE(IGNORE); END""")
        with self.assertRaises(ValueError):
            w.finish("a", "r", UNIT)
        with self.assertRaises(ValueError):
            w.recover_abandoned()
        self.assertEqual(self.sql(), [(6,)])
        self.assertEqual(self.sql("SELECT state FROM tasia_ledger"), [("held",)])
