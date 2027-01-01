"""Offline tests: python -I -B test_native.py"""

import importlib.util
import tempfile
import unittest
import uuid
import xmlrpc.client
from pathlib import Path
from unittest.mock import MagicMock, patch


spec = importlib.util.spec_from_file_location("grid_native", Path(__file__).with_name("grid_native.py"))
grid = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grid)
UID, SID, SSID, TX = (str(uuid.uuid4()) for _ in range(4))
ZERO = str(uuid.UUID(int=0))

FAKE = '''
from dataclasses import dataclass
from pathlib import Path
UUID_ZERO = "00000000-0000-0000-0000-000000000000"
TXN_STATUS_SUCCESS = 0

@dataclass
class Config:
    mysql_host: str = "not-local.invalid"
    mysql_port: int = 3307
    mysql_user: str = "fixture"
    mysql_password: str = ""
    mysql_database: str = "money"
    robust_database: str = "presence"

def load_config(path):
    assert Path(path).read_text() == "fixture"
    return Config()

class DB:
    def __init__(self, cfg):
        assert cfg.mysql_host == "127.0.0.1"
        self.cfg = cfg
    def _insert_transaction(self, cur, **kw):
        cur.insert(**kw)
    def get_presence_session(self, uid):
        self._robust_conn().close()
        return self.pair
    def resolve_region_server_uri_for_user(self, uid):
        return self.uri
'''


class NativeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "tasia_moneyd.py").write_text(FAKE)
        ini = root / "MoneyServer.ini"
        ini.write_text("fixture")
        self.paths = str(root), str(ini)
        self.sql = self.enterContext(patch.object(grid.pymysql, "connect"))
        self.https = self.enterContext(patch.object(grid.http.client, "HTTPSConnection"))
        self.http = self.enterContext(patch.object(grid.http.client, "HTTPConnection"))
        self.native = grid.Native(*self.paths, ["Grid.Example", "127.0.0.1"])
        self.db = self.native._db
        self.db.pair = SID, SSID
        self.db.uri = "https://grid.example:9001/"
        self.cur = self.sql.return_value.cursor.return_value.__enter__.return_value
        self.cur.fetchone.return_value = {"balance": 42}
        self.response = self.https.return_value.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.response.read.return_value = xmlrpc.client.dumps(
            ({"success": True},), methodresponse=True).encode()
        self.sql.assert_not_called()

    def test_journal_only(self):
        cur = MagicMock()
        self.native.journal(cur, TX, UID, SID, 5, 37, 10, "x" * 300)
        args = cur.insert.call_args.kwargs
        self.assertEqual(uuid.UUID(args["secure"]).version, 4)
        cur.insert.assert_called_once_with(
            txn_uuid=TX, sender=UID, receiver=SID, amount=5, sender_balance=37,
            receiver_balance=10, object_uuid=ZERO, object_name="", region_handle="0",
            region_uuid=ZERO, txn_type=5011, secure=args["secure"], status=0,
            common_name="MoneyD", description="x" * 255)
        self.sql.assert_not_called()
        cur.insert.side_effect = ValueError
        with self.assertRaises(ValueError):
            self.native.journal(cur, TX, UID, SID, 5, 37, 10, "")

    def test_read_only_push(self):
        self.assertTrue(self.native.notify(UID))
        self.cur.execute.assert_called_once_with(
            "SELECT balance FROM balances WHERE `user`=%s", (UID,))
        self.sql.return_value.commit.assert_not_called()
        self.assertEqual([c.kwargs["database"] for c in self.sql.call_args_list],
                         ["money", "presence"])
        for call in self.sql.call_args_list:
            kw = call.kwargs
            self.assertEqual(kw["host"], "127.0.0.1")
            self.assertFalse(kw["autocommit"])
            self.assertIs(kw["cursorclass"], grid.pymysql.cursors.DictCursor)
            for key in ("connect_timeout", "read_timeout", "write_timeout"):
                self.assertTrue(0 < kw[key] <= 5)
        self.https.assert_called_once_with("grid.example", 9001, timeout=3)
        request = self.https.return_value.request.call_args.args
        self.assertEqual(request[:2], ("POST", "/"))
        (payload,), method = xmlrpc.client.loads(request[2])
        self.assertEqual(method, "UpdateBalance")
        self.assertEqual(payload, dict(clientUUID=UID, clientSessionID=SID,
                         clientSecureSessionID=SSID, Balance=42, Message=""))

    def test_fail_closed(self):
        self.assertFalse(grid.Native(*self.paths).notify(UID))
        self.sql.assert_not_called()
        for uri in ("https://grid.example.evil/", "https://evil@grid.example/",
                    "https://grid.example@evil/", "https://grid.example/other",
                    "https://grid.example/?x", "http://grid.example/",
                    "https://grid.example:65536/", "http://localhost/", None):
            self.db.uri = uri
            self.assertFalse(self.native.notify(UID), uri)
        self.https.assert_not_called()
        self.http.assert_not_called()

    def test_missing_balance_or_presence(self):
        self.cur.fetchone.return_value = None
        self.assertFalse(self.native.notify(UID))
        self.cur.execute.assert_called_once()
        self.cur.fetchone.return_value = {"balance": 0}
        self.db.pair = None
        self.assertFalse(self.native.notify(UID))
        self.https.assert_not_called()

    def test_pinned_local_region(self):
        self.native._local = {"grid.example":[9000]}
        self.db.uri = "http://grid.example:9001/"
        self.assertFalse(self.native.notify(UID))
        self.http.assert_not_called()
        self.db.uri = "http://grid.example:9000/"
        self.http.return_value.getresponse.return_value.__enter__.return_value = self.response
        self.assertTrue(self.native.notify(UID))
        self.http.assert_called_once_with("127.0.0.1",9000,timeout=3)

    def test_callback_failure(self):
        self.response.status = 302
        self.assertFalse(self.native.notify(UID))
        self.https.return_value.request.assert_called_once()
        self.db.uri = "http://127.0.0.1:9000/"
        self.http.return_value.request.side_effect = TimeoutError
        self.assertFalse(self.native.notify(UID))
        self.http.assert_called_once_with("127.0.0.1", 9000, timeout=3)

    def test_error_redaction(self):
        self.sql.side_effect = RuntimeError("fixture-sensitive")
        with self.assertRaises(RuntimeError) as err:
            self.native.connect()
        self.assertNotIn("fixture-sensitive", str(err.exception))
        self.assertFalse(self.native.notify(UID))


if __name__ == "__main__":
    unittest.main()
