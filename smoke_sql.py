"""Integration test for a new disposable database with no wallet tables."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import uuid
from tasia_economy import Pipe, Wallet, UNIT

if __name__ == "__main__":
    v = Pipe.Valves(
        engine=os.environ["TEST_DRIVER"],
        database="tasia_disposable",
        host=os.getenv("TEST_HOST", "127.0.0.1"),
        username=os.environ["TEST_USER"],
        port=int(os.environ["TEST_PORT"]),
        tls=False,
        mode="live",
    )
    assert v.engine != "demo"
    w = Wallet(v)
    uid = str(uuid.uuid4())
    with w.session() as run:
        run(
            f"CREATE TABLE {w.table} ({w.uid} VARCHAR(36) PRIMARY KEY, {w.bal} BIGINT NOT NULL)"
        )
        run(f"INSERT INTO {w.table} VALUES (?,10)", uid)
        for sql in Path("ledger.sql").read_text().split(";"):
            if sql.strip():
                run(sql)
    os.environ["TASIA_ALLOW_LIVE"] = "YES"

    def attempt(i):
        try:
            w.reserve(uid, str(i), "test", 6)
            return str(i)
        except ValueError as exc:
            if "Insufficient" not in str(exc):
                raise
            return None

    with ThreadPoolExecutor(5) as pool:
        wins = list(filter(bool, pool.map(attempt, range(5))))
    assert len(wins) == 1
    assert w.finish(uid, wins[0], UNIT // 2) == 10
    w.reserve(uid, "next", "test", 6)
    assert w.finish(uid, "next", UNIT // 2) == 9
    assert w.finish(uid, "next") == 9
    w.reserve(uid, "refund", "test", 6)
    with ThreadPoolExecutor(5) as pool:
        assert list(pool.map(lambda _: w.finish(uid, "refund"), range(5))) == [9] * 5
    sim = Wallet(v.model_copy(update={"mode": "simulate"}))
    assert sim.reserve(uid, "simulation", "test", 9) == 9
    with w.session() as run:
        assert w.balance(run, uid) == 9
        assert run(f"SELECT COUNT(*), SUM(charged) FROM {w.log}").fetchone() == (3, 1)
        assert run(f"SELECT state FROM {w.log} WHERE request_id=?", "refund").fetchone() == ("void",)
    print(v.engine, "OK")
