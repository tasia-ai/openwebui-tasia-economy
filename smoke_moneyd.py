"""Optional: python -I -B smoke_moneyd.py ABSOLUTE_TRUSTED_MONEYD_SOURCE_DIR

Only tasia_moneyd.py is loaded from that directory. All settings, accounts,
sessions, database containers and the loopback XML-RPC region are disposable.
"""
import argparse
import os
import socketserver
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from xmlrpc.server import SimpleXMLRPCServer

sys.path.insert(0, str(Path(__file__).resolve().parent))
from grid_ledger import Ledger, UNIT
from grid_native import Native
from smoke_grid import FixtureNative, IMAGES, disposable, new_id


class Region(SimpleXMLRPCServer):
    # Avoid HTTPServer's hostname lookup; this server needs only the bound port.
    server_bind = socketserver.TCPServer.server_bind


def adapter(source, args):
    with tempfile.TemporaryDirectory() as tmp:
        ini = Path(tmp) / "fixture.ini"
        ini.write_text(
            "[MySql]\nhostname=127.0.0.1\nport={port}\nusername={user}\n"
            "password={password}\ndatabase={database}\n[MoneyServer]\n"
            "DefaultBalance=0\n".format(**args), encoding="utf-8-sig")
        with patch.dict(os.environ, {"TASIA_MONEYD_CONFIRM_SECRET": new_id()}, clear=True):
            native = Native(str(source), str(ini), ["127.0.0.1"])
    cfg = native._cfg
    if (cfg.mysql_host != "127.0.0.1" or cfg.mysql_port != args["port"]
            or cfg.mysql_database != args["database"] or cfg.mysql_user != args["user"]
            or cfg.mysql_password != args["password"]):
        raise RuntimeError("Not the disposable database")
    # MoneyD hardcodes the Robust database name. Use the same isolated schema
    # for both roles, leaving its actual presence and region queries intact.
    cfg.robust_database = args["database"]
    return native


def exercise(source, args, server):
    check = unittest.TestCase()
    native = adapter(source, args)
    fixture = FixtureNative(args)  # schema and SQL helpers only
    fixture.install()
    sql = fixture.sql
    sql("""CREATE TABLE Presence (UserID CHAR(36) PRIMARY KEY, SessionID CHAR(36),
           SecureSessionID CHAR(36), RegionID CHAR(36), LastSeen INT)""")
    sql("CREATE TABLE regions (uuid CHAR(36) PRIMARY KEY, serverURI VARCHAR(255))")
    region = new_id()
    sql("INSERT INTO regions VALUES (%s,%s)",
        (region, f"http://127.0.0.1:{server.server_address[1]}/"))
    user, escrow, bank, rid = (new_id() for _ in range(4))
    sessions = {}
    for uid, amount in ((user, 10), (escrow, 0), (bank, 2)):
        sessions[uid] = new_id(), new_id()
        sql("INSERT INTO balances VALUES (%s,%s)", (uid, amount))
        sql("INSERT INTO Presence VALUES (%s,%s,%s,%s,1)", (uid, *sessions[uid], region))

    pushes = []

    def update(payload):
        uid = payload["clientUUID"]
        valid = (payload["clientSessionID"], payload["clientSecureSessionID"]) == sessions[uid]
        pushes.append((uid, payload["Balance"], payload["Message"], valid))
        return {"success": valid}

    server.register_function(update, "UpdateBalance")

    def verify(expected, notified, receipt=""):
        check.assertEqual({r["user"]: r["balance"] for r in sql("SELECT * FROM balances")},
                          expected)
        check.assertCountEqual(pushes, [(uid, expected[uid], receipt if uid==user else "", True) for uid in notified])
        check.assertFalse(sql("SELECT avatar FROM tasia_sync"))
        pushes.clear()

    ledger = Ledger(native, dict(live=True, simulation_only=False, escrow=escrow, treasury=bank))
    request = dict(avatar=user, request_id=rid, treasury=bank, model="fixture",
                   prompt_tokens=4, completion_tokens=2, input_rate=UNIT, output_rate=UNIT,
                   discount=0, consent=True, minimum_balance=0, daily_tokens=0,
                   monthly_tokens=0, daily_limit=0, monthly_limit=0)
    check.assertEqual(ledger.reserve(request), {"held": 6, "balance": 4})
    verify({user: 4, escrow: 6, bank: 2}, [user, escrow])
    paid = ledger.finish(user, rid, (1, 2))
    check.assertEqual((paid["state"], paid["charged"], paid["micros"]), ("paid", 3, 3 * UNIT))
    verify({user: 7, escrow: 0, bank: 5}, [user, escrow, bank], "Tasia AI: paid 3 Doritos.")
    check.assertEqual(ledger.finish(user, rid)["state"], "paid")
    verify({user: 7, escrow: 0, bank: 5}, [])

    rows = sql("SELECT * FROM transactions")
    check.assertCountEqual([
        (r["description"], r["sender"], r["receiver"], r["amount"],
         r["senderBalance"], r["receiverBalance"]) for r in rows
    ], [
        ("Tasia hold " + rid, user, escrow, 6, 4, 6),
        ("Tasia refund " + rid, escrow, user, 3, 3, 7),
        ("Tasia charge " + rid, escrow, bank, 3, 0, 5),
    ])
    zero = str(uuid.UUID(int=0))
    for row in rows:
        check.assertEqual((row["type"], row["status"], row["commonName"], row["objectUUID"],
                           row["objectName"], row["regionHandle"], row["regionUUID"]),
                          (5011, 0, "MoneyD", zero, "", 0, zero))
        check.assertGreater(row["time"], 0)
        for field in ("UUID", "secure"):
            check.assertEqual(uuid.UUID(row[field]).version, 4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("moneyd_dir", type=Path)
    source = parser.parse_args().moneyd_dir
    if not source.is_absolute() or not (source / "tasia_moneyd.py").is_file():
        parser.error("Supply an absolute directory containing trusted tasia_moneyd.py")
    for image in IMAGES:
        with disposable(image) as args, Region(("127.0.0.1", 0), logRequests=False) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                exercise(source, args, server)
            finally:
                server.shutdown()
                worker.join()
        print(image, "PASS: native journal, partial settlement, replay, five XML-RPC pushes")


if __name__ == "__main__":
    main()
