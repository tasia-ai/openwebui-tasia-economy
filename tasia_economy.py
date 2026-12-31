"""
title: Tasia Economy
author: Tasia AI
version: 0.1.0
description: OpenSim wallet billing and managed OpenAI-compatible text models.
requirements: pymysql, psycopg[binary]
"""

import asyncio
import json
import os
import re
import sqlite3
import ssl
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

UNIT = 1_000_000  # millionths of a whole wallet unit


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.:/-]{0,180}$")
    provider: str = Field(default="MAIN", pattern=r"^[A-Z][A-Z0-9_]{0,31}$")
    enabled: bool = False
    input: Decimal = Field(ge=0, le=100000, decimal_places=3)
    output: Decimal = Field(ge=0, le=100000, decimal_places=3)
    group: str = Field(default="", max_length=80)

    def cost(self, prompt, completion):
        return int((prompt * self.input + completion * self.output) * 1000)

    @property
    def key(self):
        return self.provider + "." + self.id


def catalog(raw):
    rows = json.loads(raw)
    if not isinstance(rows, list):
        raise ValueError("Expected a list")
    result = {}
    for entry in rows:
        model = Policy(**entry)
        if model.key in result:
            raise ValueError("Duplicate model")
        result[model.key] = model
    return result


def avatar(v, user):
    email = user.get("email", "")
    local, _, domain = email.partition("@")
    if not v.domain or domain.lower() != v.domain.lower():
        raise ValueError("Grid email required")
    uid = str(uuid.UUID(local))
    if uid != local.lower() or not uuid.UUID(uid).int:
        raise ValueError("Invalid avatar")
    sub = (user.get("oauth") or {}).get(v.oauth_provider, {}).get("sub")
    if not sub or (v.require_uuid_subject and sub.lower() != uid):
        raise ValueError("Grid SSO link required")
    return uid


def source(provider):
    prefix = "TASIA_" + provider
    base = os.environ[prefix + "_URL"].rstrip("/")
    if not base.startswith(("https://", "http://")):
        raise ValueError("Invalid provider URL")
    key = os.getenv(prefix + "_KEY")
    return base, {"Authorization": "Bearer " + key} if key else {}


async def connection(provider):
    """Resolve only explicitly mapped, enabled Open WebUI bearer connections."""
    mapping = os.getenv("TASIA_CONNECTIONS")
    if not mapping:
        return source(provider)
    from open_webui.routers.openai import get_openai_runtime_config

    idx = json.loads(mapping)[provider]
    enabled, urls, keys, configs = await get_openai_runtime_config()
    url = urls[idx].rstrip("/")
    config = configs.get(str(idx), configs.get(urls[idx], {}))
    if (not enabled or not config.get("enable", True)
            or config.get("auth_type", "bearer") != "bearer"
            or not url.startswith(("https://", "http://host.docker.internal:"))):
        raise ValueError("Unsupported or disabled provider")
    return url, {"Authorization": "Bearer " + keys[idx]} if keys[idx] else {}


class Wallet:
    def __init__(self, v):
        self.v = v
        self.demo = v.engine == "demo"
        self.mysql = v.engine in ("mysql", "mariadb")
        quote = "`" if self.mysql else '"'

        def ident(name):
            if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,62}", name):
                raise ValueError("Unsafe SQL identifier")
            return quote + name + quote

        self.table, self.uid, self.bal, self.log = map(
            ident, (v.wallet_table, v.uuid_column, v.balance_column, v.ledger_table)
        )

    def connect(self):
        v = self.v
        if self.demo:
            return sqlite3.connect(os.environ["TASIA_DEMO_FILE"], timeout=10)
        args = dict(
            host=v.host,
            port=v.port,
            user=v.username,
            password=os.environ["TASIA_DB_PASSWORD"],
            connect_timeout=6,
        )
        ca = os.getenv("TASIA_CA_FILE")
        if self.mysql:
            import pymysql

            ctx = ssl.create_default_context(cafile=ca) if v.tls else None
            return pymysql.connect(
                **args, database=v.database, ssl=ctx, read_timeout=15
            )
        import psycopg

        if ca:
            args["sslrootcert"] = ca
        return psycopg.connect(
            **args, dbname=v.database, sslmode="verify-full" if v.tls else "disable"
        )

    @contextmanager
    def session(self):
        db = self.connect()
        try:
            cur = db.cursor()
            if self.demo:
                cur.execute("BEGIN IMMEDIATE")

            def run(sql, *values):
                cur.execute(sql if self.demo else sql.replace("?", "%s"), values)
                return cur

            yield run
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def balance(self, run, uid):
        lock = " FOR UPDATE" if self.v.mode == "live" and not self.demo else ""
        rows = run(
            f"SELECT {self.bal} FROM {self.table} WHERE {self.uid}=?{lock}", uid
        ).fetchall()
        if len(rows) != 1 or int(rows[0][0]) != rows[0][0]:
            raise ValueError("Expected one integer wallet")
        return int(rows[0][0])

    def adjust(self, run, uid, delta):
        if delta:
            result = run(
                f"UPDATE {self.table} SET {self.bal}={self.bal}+? WHERE {self.uid}=?",
                delta,
                uid,
            )
            if result.rowcount != 1:
                raise ValueError("Wallet update failed")

    def reserve(self, uid, request, model, amount):
        if self.v.https_check:
            if self.v.mode != "simulate":
                raise ValueError("HTTPS checks only support simulation")
            return self.check_https(uid, amount + self.v.minimum_balance)
        with self.session() as run:
            balance = self.balance(run, uid)
            if balance < amount + self.v.minimum_balance:
                raise ValueError("Insufficient funds for hold")
            if self.v.mode == "live":
                if os.getenv("TASIA_ALLOW_LIVE") != "YES":
                    raise ValueError("Live billing locked")
                now = int(time.time())
                for seconds, cap in [
                    (86400, self.v.daily_limit),
                    (30 * 86400, self.v.monthly_limit),
                ]:
                    if cap:
                        spent = run(
                            f"SELECT COALESCE(SUM(CASE WHEN state='held' THEN held*1000000 ELSE micros END),0) FROM {self.log} WHERE avatar=? AND created>=?",
                            uid,
                            now - seconds,
                        ).fetchone()[0]
                        if spent + amount * UNIT > cap * UNIT:
                            raise ValueError("Spending limit")
                run(
                    f"INSERT INTO {self.log} (request_id,avatar,model,created,state,held) VALUES (?,?,?,?,'held',?)",
                    request,
                    uid,
                    model,
                    now,
                    amount,
                )
                self.adjust(run, uid, -amount)
            return balance

    @staticmethod
    def check_https(uid, required):
        from pathlib import Path
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        config = json.loads(Path(os.getenv(
            "TASIA_CONNECTOR_FILE", "/app/backend/data/.tasia-wallet/client.json"
        )).read_text())
        url = httpx.URL(config["url"])
        if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
            raise ValueError("Invalid connector URL")
        key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(config["private_key"]))
        nonce = uuid.uuid4().hex
        payload = json.dumps(dict(ts=int(time.time()), nonce=nonce, avatar=uid, required=required)).encode()
        signature = key.sign(b"tasia.wallet.v1\n" + payload).hex()
        response = httpx.post(
            url, content=payload, timeout=7, trust_env=False, follow_redirects=False,
            headers={"Content-Type": "application/json", "X-Tasia-Signature": signature},
        )
        response.raise_for_status()
        result = response.json()
        if result.get("nonce") != nonce or result.get("sufficient") is not True:
            raise ValueError("Insufficient funds or unavailable wallet")
        # Never disclose the actual wallet balance to the chat backend.
        return "verified"

    def finish(self, uid, request, cost=None, prompt=0, completion=0):
        if self.v.mode != "live" or os.getenv("TASIA_ALLOW_LIVE") != "YES":
            raise ValueError("Live settlement locked")
        with self.session() as run:
            balance = self.balance(run, uid)
            row = run(
                f"SELECT held,state FROM {self.log} WHERE avatar=? AND request_id=?",
                uid,
                request,
            ).fetchone()
            if not row or row[1] != "held":
                return balance
            held = row[0]
            if cost is not None and not 0 <= cost <= held * UNIT:
                raise ValueError("Invalid settlement")
            # Sum the fractional remainder while holding the same avatar lock.
            previous = run(
                f"SELECT COALESCE(SUM(micros),0) FROM {self.log} WHERE avatar=? AND state='paid'",
                uid,
            ).fetchone()[0]
            charge = (int(previous) % UNIT + (cost or 0)) // UNIT
            self.adjust(run, uid, held - charge)
            run(
                f"UPDATE {self.log} SET state=?, micros=?, charged=?, prompt_tokens=?, completion_tokens=? WHERE request_id=?",
                "paid" if cost is not None else "void",
                cost or 0,
                charge,
                prompt,
                completion,
                request,
            )
            return balance + held - charge


class Pipe:
    class Valves(BaseModel):
        mode: Literal["simulate", "off", "live"] = "simulate"
        domain: str = "grid.example"
        oauth_provider: str = "oidc"
        require_uuid_subject: bool = True
        engine: Literal["mysql", "mariadb", "postgres", "demo"] = "mysql"
        host: str = "localhost"
        port: int = Field(3306, ge=1, le=65535)
        database: str = "grid_money"
        username: str = "tasia_billing"
        tls: bool = True
        https_check: bool = False
        wallet_table: str = "balances"
        uuid_column: str = "userUUID"
        balance_column: str = "balance"
        ledger_table: str = "tasia_ledger"
        currency: str = "I$"
        minimum_balance: int = Field(0, ge=0)
        daily_limit: int = Field(0, ge=0)
        monthly_limit: int = Field(0, ge=0)
        prompt_limit: int = Field(4096, ge=1, le=2000000)
        output_limit: int = Field(1024, ge=1, le=100000)
        models_json: str = "[]"

    def __init__(self):
        self.valves = self.Valves()
        self.name = "Tasia · "

    async def pipes(self):
        return [
            {"id": m.key, "name": f"{m.id} [{m.provider}]"}
            for m in catalog(self.valves.models_json).values()
            if m.enabled
        ]

    async def pipe(
        self, body: dict, __user__: dict, __event_emitter__=None, __task__=None
    ):
        v = self.valves.model_copy()
        if v.https_check and v.mode != "simulate":
            raise ValueError("HTTPS checks only support simulation")
        if os.getenv("TASIA_SIMULATION_ONLY") == "1":
            if v.mode != "simulate" or not v.require_uuid_subject:
                raise ValueError("Strict simulation required")
            if __user__.get("role") != "admin":
                if os.getenv("TASIA_RESIDENT_ROLLOUT") != "1":
                    raise ValueError("Resident rollout is closed")
                avatar(v, __user__)
        try:
            model = catalog(v.models_json)[body["model"].split(".", 1)[1]]
            if not model.enabled:
                raise ValueError()
            if model.group:
                from open_webui.models.groups import Groups

                groups = await Groups.get_groups_by_member_id(__user__["id"])
                if model.group not in {g.id for g in groups}:
                    raise ValueError()
        except Exception:
            raise ValueError("Model unavailable or access denied") from None
        if __task__ and v.mode != "off":
            raise ValueError("Configure a separate system model for background tasks")
        output = min(
            v.output_limit,
            int(
                body.get("max_completion_tokens")
                or body.get("max_tokens")
                or v.output_limit
            ),
        )
        messages = body["messages"]
        if (
            output < 1
            or not messages
            or not all(
                m.get("role") in ("system", "user", "assistant", "developer")
                and isinstance(m.get("content"), str)
                for m in messages
            )
        ):
            raise ValueError("Text chat only")
        data = {
            "messages": [
                {"role": m["role"], "content": m["content"]} for m in messages
            ],
            "model": model.id,
            "max_tokens": output,
            "stream": False,
        }
        base, headers = await connection(model.provider)
        hold = (model.cost(v.prompt_limit, output) + UNIT - 1) // UNIT
        request = str(uuid.uuid4())
        balance = None
        live = False
        if v.mode != "off" and hold:
            try:
                uid = avatar(v, __user__)
                wallet = Wallet(v)
                pending = asyncio.create_task(
                    asyncio.to_thread(wallet.reserve, uid, request, model.key, hold)
                )
                try:
                    balance = await asyncio.shield(pending)
                except asyncio.CancelledError:
                    await pending
                    if v.mode == "live":
                        await asyncio.to_thread(wallet.finish, uid, request)
                    raise
                live = v.mode == "live"
            except Exception:
                raise ValueError(
                    f"Check SSO, wallet and limits. Required hold {v.currency}{hold}."
                ) from None
        try:
            async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
                response = await client.post(
                    base + "/chat/completions", json=data, headers=headers
                )
                response.raise_for_status()
                result = response.json()
            answer = result["choices"][0]["message"]["content"]
            if not isinstance(answer, str) or not answer:
                raise ValueError()
            if balance is not None:
                usage = result["usage"]
                p, c = usage["prompt_tokens"], usage["completion_tokens"]
                if (
                    type(p) is not int
                    or type(c) is not int
                    or not (0 < p <= v.prompt_limit and 0 <= c <= output)
                ):
                    raise ValueError()
                cost = model.cost(p, c)
        except BaseException as exc:
            if live:
                await asyncio.shield(asyncio.to_thread(wallet.finish, uid, request))
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise ValueError(
                "Provider failed or usage outside limits. No charge."
            ) from None
        if balance is not None:
            if live:
                try:
                    balance = await asyncio.shield(
                        asyncio.to_thread(wallet.finish, uid, request, cost, p, c)
                    )
                except Exception:
                    raise ValueError(
                        f"Check ledger before retrying • {request}"
                    ) from None
            if __event_emitter__:
                wallet_status = "wallet verified" if v.https_check else f"balance {v.currency}{balance}"
                status = f"{v.mode} · {p} in / {c} out · {v.currency}{Decimal(cost)/UNIT} · {wallet_status}"
                try:
                    await __event_emitter__(
                        {
                            "type": "status",
                            "data": {"description": status, "done": True},
                        }
                    )
                except Exception:
                    pass
        return answer
