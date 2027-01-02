"""Request-scoped bridge to a trusted local MoneyD installation (no server startup)."""

from __future__ import annotations

import http.client
import importlib.util
import re
import sys
import uuid
import xmlrpc.client
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import pymysql


def _load(directory: str, ini: str):
    # Explicit file import works under python -I without extending sys.path.
    path = Path(directory).resolve(strict=True) / "tasia_moneyd.py"
    name = "_grid_moneyd_" + uuid.uuid4().hex
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through this entry
    try:
        # Do not write bytecode into the MoneyD installation.
        exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)
        # Windows-authored MoneyServer.ini may start with a UTF-8 BOM.
        # Scope the tolerant reader to this private module during load only.
        config_path = Path(ini).resolve(strict=True)
        def read_config(path, mode="r", encoding=None):
            if Path(path) != config_path or mode != "r":
                raise ValueError("Unexpected configuration read")
            return config_path.open("r", encoding="utf-8-sig")
        module.open = read_config
        try:
            cfg = module.load_config(str(config_path))
        finally:
            del module.open
        cfg.mysql_host = "127.0.0.1"
        return module, cfg
    finally:
        sys.modules.pop(name, None)


class Native:
    """Only deployment-controlled paths and hosts may be supplied. Empty hosts disable push."""

    def __init__(self, moneyd_dir: str, ini: str, region_hosts: list[str] | None = None,
                 local_regions: dict[str,list[int]] | None = None):
        try:
            module, self._cfg = _load(moneyd_dir, ini)
            self._hosts = frozenset(h.lower() for h in (region_hosts or ()))
            self._local = local_regions or {}
            if isinstance(region_hosts, str):
                raise ValueError
            connect = self._connect

            class LocalDB(module.DB):
                def _robust_conn(db):
                    return connect(db.cfg.robust_database)

            self._db = LocalDB(self._cfg)
            self._zero = module.UUID_ZERO
            self._success = module.TXN_STATUS_SUCCESS
        except Exception:
            raise RuntimeError("MoneyD initialization failed") from None

    def _connect(self, database):
        cfg = self._cfg
        try:
            return pymysql.connect(
                host="127.0.0.1", port=cfg.mysql_port, database=database,
                user=cfg.mysql_user, password=cfg.mysql_password,
                charset="utf8mb4", autocommit=False, cursorclass=pymysql.cursors.DictCursor,
                connect_timeout=3, read_timeout=5, write_timeout=5,
            )
        except Exception:
            raise RuntimeError("Local database connection failed") from None

    def connect(self) -> pymysql.connections.Connection:
        """Caller owns the connection, commit/rollback and close."""
        return self._connect(self._cfg.mysql_database)

    def journal(self, cur, txid: str, sender: str, receiver: str, amount: int,
                sender_balance: int, receiver_balance: int, description: str) -> None:
        """Append a MoveMoney journal row; balances are supplied post-transfer."""
        self._db._insert_transaction(
            cur, txn_uuid=txid, sender=sender, receiver=receiver, amount=amount,
            sender_balance=sender_balance, receiver_balance=receiver_balance,
            object_uuid=self._zero, object_name="", region_handle="0",
            region_uuid=self._zero, txn_type=5011, secure=str(uuid.uuid4()),
            status=self._success, common_name="MoneyD", description=description[:255],
        )

    def notify(self, uid: str, charged: int = 0) -> bool:
        """Best effort after commit only. No account creation, retries or redirects."""
        if not self._hosts:
            return False
        try:
            uid = str(uuid.UUID(uid))
            if uid == self._zero:
                return False
            with closing(self.connect()) as conn, conn.cursor() as cur:
                cur.execute("SELECT balance FROM balances WHERE `user`=%s", (uid,))
                row = cur.fetchone()
                if not row:
                    return False
                balance = int(row["balance"])

            pair = self._db.get_presence_session(uid)
            if not pair:
                return False
            sid, secure_sid = (str(uuid.UUID(s)) for s in pair)
            if self._zero in (sid, secure_sid):
                return False
            uri = self._db.resolve_region_server_uri_for_user(uid)
            # Only root XML-RPC endpoints; no userinfo, escapes, paths or query.
            if not uri or not re.fullmatch(
                r"https?://(?:[A-Za-z0-9.-]+|\[::1\])(?::[0-9]{1,5})?/?", uri
            ):
                return False
            url = urlsplit(uri)
            host = url.hostname
            if host not in self._hosts or url.port == 0:
                return False
            transport = http.client.HTTPSConnection
            if url.scheme == "http":
                # Never transmit session identifiers in cleartext off loopback.
                if url.port in self._local.get(host, ()):
                    host = "127.0.0.1"
                if host not in ("127.0.0.1", "::1", "localhost"):
                    return False
                host = "127.0.0.1" if host == "localhost" else host
                transport = http.client.HTTPConnection
            message = f"Tasia AI: paid {charged} Doritos." if charged > 0 else ""
            body = xmlrpc.client.dumps(({
                "clientUUID": uid, "clientSessionID": sid,
                "clientSecureSessionID": secure_sid, "Balance": balance, "Message": message,
            },), methodname="UpdateBalance", encoding="utf-8").encode("utf-8")
            with closing(transport(host, url.port, timeout=3)) as client:
                client.request("POST", "/", body, {"Content-Type": "text/xml"})
                with client.getresponse() as response:
                    if response.status != 200:
                        return False
                    data = response.read(65537)
                    if len(data) > 65536:
                        return False
                    (result,), _ = xmlrpc.client.loads(data)
                    return isinstance(result, dict) and result.get("success") is True
        except Exception:
            # Never log connection details, callback bodies or session material.
            return False
