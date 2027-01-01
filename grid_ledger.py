"""Grid-local accounting. The WebUI never has SQL credentials or supplies SQL."""
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

UNIT = 1_000_000
HOLD_TTL = 900
CHAT_PLAN = "text20-cl100k-v1"
FREE_CHATS = 20
MEDIA_TOKENS = 150_000
MEDIA_MODELS = ("@image","@song")
PUBLIC = "model,created,state,held,charged,micros,prompt_tokens,completion_tokens"


def canonical(value):
    uid = uuid.UUID(value)
    if str(uid) != value or not uid.int:
        raise ValueError("Invalid UUID")
    return value


def number(n, high=2_147_483_647):
    if type(n) is not int or not 0 <= n <= high:
        raise ValueError("Invalid quantity")
    return n


def quote(p, c, daily, monthly, rate_in, rate_out, discount):
    # Apply daily allowance first, then monthly. Input tokens are used first.
    d = min(daily, p + c)
    m = min(monthly, p + c - d)
    units = max(0, p-d-m)*rate_in + max(0, c-max(0, d+m-p))*rate_out
    return d, m, (units * (100-discount) + 99) // 100


class Ledger:
    def __init__(self, native, config):
        self.native = native
        self.config = config

    def require_live(self):
        if (self.config.get("live") is not True
                or self.config.get("simulation_only", True) is not False
                or os.getenv("TASIA_SIMULATION_ONLY") == "1"):
            raise PermissionError("Settlement locked")
        if canonical(self.config["escrow"]) == canonical(self.config["treasury"]):
            raise ValueError("Separate escrow required")

    @contextmanager
    def transaction(self, write=False):
        if write:
            self.require_live()
        db = self.native.connect()
        try:
            with db.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                cur.execute("START TRANSACTION READ WRITE" if write else "START TRANSACTION READ ONLY")
                if write:
                    cur.execute("SELECT COUNT(*) AS n FROM information_schema.tables "
                                "WHERE table_schema=DATABASE() AND table_name IN "
                                "('balances','transactions','tasia_holds','tasia_sync') AND engine='InnoDB'")
                    if cur.fetchone()["n"] != 4:
                        raise ValueError("Transactional tables required")
                yield cur
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def accounts(self, cur, uid, write):
        ids = [canonical(uid)]
        if write:
            ids += [self.config["escrow"], self.config["treasury"]]
            if len(set(ids)) != 3:
                raise ValueError("Invalid transfer")
        result = {}
        for key in sorted(ids):
            cur.execute("SELECT balance FROM balances WHERE `user`=%s" +
                        (" FOR UPDATE" if write else ""), (key,))
            rows = cur.fetchall()
            if len(rows) != 1:
                raise ValueError("No unique wallet")
            result[key] = number(rows[0]["balance"])
        return result

    @staticmethod
    def queue_balance(cur, uid):
        rev = str(uuid.uuid4())
        cur.execute("INSERT INTO tasia_sync(avatar,revision) VALUES (%s,%s) "
                    "ON DUPLICATE KEY UPDATE revision=%s,attempted=0", (uid, rev, rev))
        return rev

    def transfer(self, cur, balances, sender, receiver, amount, rid, kind):
        self.require_live()
        if not number(amount):
            return
        if sender == receiver or balances[sender] < amount:
            raise ValueError("Insufficient funds")
        for uid, delta in ((sender, -amount), (receiver, amount)):
            after = number(balances[uid]+delta)
            cur.execute("UPDATE balances SET balance=%s WHERE `user`=%s AND balance=%s",
                        (after, uid, balances[uid]))
            if cur.rowcount != 1:
                raise ValueError("Concurrent change")
            balances[uid] = after
            self.queue_balance(cur,uid)
        self.native.journal(cur, str(uuid.uuid4()), sender, receiver, amount,
                            balances[sender], balances[receiver], f"Tasia {kind} {rid}")

    @staticmethod
    def usage(cur, uid, now=None):
        now = int(time.time()) if now is None else now
        today = datetime.fromtimestamp(now,timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        cur.execute("""SELECT
          COUNT(IF(created >= %s AND state='paid' AND model NOT IN ('@image','@song'),1,NULL)) AS completed_today,
          COUNT(IF(created >= %s AND state='held' AND model NOT IN ('@image','@song'),1,NULL)) AS pending_today,
          COALESCE(SUM(IF(created >= %s,daily_free,0)),0) AS d,
          COALESCE(SUM(IF(created >= %s,monthly_free,0)),0) AS m,
          COALESCE(SUM(IF(created >= %s OR state='held',IF(state='held',held*1000000,micros),0)),0) AS day_cost,
          COALESCE(SUM(IF(created >= %s OR state='held',IF(state='held',held*1000000,micros),0)),0) AS month_cost,
          COALESCE(SUM(micros),0) AS lifetime
          FROM tasia_holds WHERE avatar=%s AND state IN ('paid','held')""",
                    (int(today.timestamp()),int(today.timestamp()),
                     int(today.timestamp()), int(today.replace(day=1).timestamp()),
                     now-86400, now-2592000, uid))
        return {k:int(v) for k,v in cur.fetchone().items()}

    def overview(self, uid):
        with self.transaction() as cur:
            result = {"balance":self.accounts(cur, uid, False)[uid], "transactions":[], "d":0, "m":0}
            cur.execute("SELECT COUNT(*) AS n FROM information_schema.tables WHERE "
                        "table_schema=DATABASE() AND table_name='tasia_holds'")
            result["installed"] = bool(cur.fetchone()["n"])
            if result["installed"]:
                result.update(self.usage(cur, uid))
                result["chat_plan"] = self.config.get("chat_plan","")
                result["media_rate"] = self.config.get("media_rate",0)
                cur.execute(f"SELECT {PUBLIC} FROM tasia_holds WHERE avatar=%s ORDER BY created DESC LIMIT 100", (uid,))
                result["transactions"] = list(cur.fetchall())
            return result

    def stats(self):
        with self.transaction() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM information_schema.tables WHERE "
                        "table_schema=DATABASE() AND table_name='tasia_holds'")
            if not cur.fetchone()["n"]:
                return {"transactions":[],"summary":{"ledger":"Not installed; read-only checks only"}}
            cur.execute(f"SELECT avatar,{PUBLIC} FROM tasia_holds ORDER BY created DESC LIMIT 200")
            rows = list(cur.fetchall())
            cur.execute("SELECT COUNT(*) AS calls, SUM(charged) AS charged, "
                        "SUM(prompt_tokens+completion_tokens) AS tokens FROM tasia_holds WHERE state='paid'")
            return {"transactions":rows, "summary":{k:int(v or 0) for k,v in cur.fetchone().items()}}

    def reserve(self, q):
        self.require_live()
        plan = self.config.get("chat_plan","")
        if plan not in ("", CHAT_PLAN) or q.get("chat_plan","") != plan:
            raise ValueError("Chat plan mismatch")
        uid, rid = canonical(q["avatar"]), canonical(q["request_id"])
        if q["treasury"] != self.config["treasury"]:
            raise ValueError("Treasury mismatch")
        with self.transaction(True) as cur:
            balances = self.accounts(cur, uid, True)
            cur.execute("SELECT * FROM tasia_holds WHERE request_id=%s FOR UPDATE",(rid,))
            existing = cur.fetchone()
            if existing:
                if existing["state"]!="held" or (not plan and existing["discount"]!=q["discount"]) or any(existing[k] != q[k] for k in (
                        "avatar","model","prompt_tokens","completion_tokens",
                        "input_rate","output_rate","treasury")):
                    raise ValueError("Request conflict")
                return {"duplicate":True,"held":existing["held"],"balance":balances[uid]}
            now = int(time.time())
            usage = self.usage(cur, uid, now)
            media = q["model"] in MEDIA_MODELS
            p = number(q["prompt_tokens"], 2_000_000)
            c = number(q["completion_tokens"], 10*MEDIA_TOKENS if media else 100000)
            i, o = number(q["input_rate"],100_000_000), number(q["output_rate"],100_000_000)
            if media and (p or i or not c or c%MEDIA_TOKENS or not o or
                          o!=number(self.config.get("media_rate",0)) or q.get("consent") is not True
                          or (q["model"]=="@song" and c!=MEDIA_TOKENS)):
                raise ValueError("Invalid media reservation")
            discount = number(q["discount"], 100)
            daily = max(0, number(q["daily_tokens"])-usage["d"])
            monthly = max(0, number(q["monthly_tokens"])-usage["m"])
            free_chat = bool(not media and plan and usage["completed_today"] < FREE_CHATS)
            if free_chat:
                # Never turn an outstanding free request into a paid overage.
                if usage["completed_today"] + usage["pending_today"] >= FREE_CHATS:
                    raise ValueError("Last free chat in progress")
                daily = monthly = 0
                discount = 100
            d, m, cost = quote(p,c,daily,monthly,i,o,discount)
            hold = (cost+UNIT-1)//UNIT
            if cost and q.get("consent") is not True:
                raise PermissionError("Consent required")
            if hold and balances[uid] < hold + number(q["minimum_balance"]):
                raise ValueError("Insufficient funds")
            for name, spent in (("daily_limit","day_cost"),("monthly_limit","month_cost")):
                cap = number(q[name])
                if cost and cap and usage[spent]+cost > cap*UNIT:
                    raise ValueError("Spending limit")
            escrow = self.config["escrow"]
            cur.execute("""INSERT INTO tasia_holds
              (request_id,avatar,escrow,treasury,model,created,state,held,daily_free,monthly_free,
               prompt_tokens,completion_tokens,input_rate,output_rate,discount)
              VALUES (%s,%s,%s,%s,%s,%s,'held',%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (rid,uid,escrow,q["treasury"],q["model"],now,hold,d,m,p,c,i,o,discount))
            self.transfer(cur, balances,uid,escrow,hold,rid,"hold")
        self.sync(uid)
        result = {"balance":balances[uid],"held":hold}
        if media:
            result["media_tokens"] = c
        if plan:
            result.update(chat_plan=plan,free_chat=free_chat)
        return result

    def finish(self, uid, rid, tokens=None, abandoned=False):
        self.require_live()
        canonical(rid)
        with self.transaction(True) as cur:
            balances = self.accounts(cur, uid, True)
            cur.execute("SELECT * FROM tasia_holds WHERE request_id=%s AND avatar=%s FOR UPDATE", (rid,uid))
            row = cur.fetchone()
            if not row or any(row[k]!=self.config[k] for k in ("treasury","escrow")):
                raise ValueError("Unknown hold")
            if row["state"] != "held":
                return {"state":row["state"],"balance":balances[uid],"charged":row["charged"],"micros":row["micros"]}
            if abandoned and row["created"] > time.time()-HOLD_TTL:
                raise ValueError("Not expired")
            state = "void" if tokens is None else "paid"
            p,c = (0,0) if tokens is None else tokens
            number(p,row["prompt_tokens"])
            number(c,row["completion_tokens"])
            if row["model"] in MEDIA_MODELS and tokens is not None and (not c or c%MEDIA_TOKENS):
                raise ValueError("Whole media outputs required")
            d,m,cost = quote(p,c,row["daily_free"],row["monthly_free"],
                             row["input_rate"],row["output_rate"],row["discount"])
            charge = (self.usage(cur,uid)["lifetime"] % UNIT + cost)//UNIT
            if charge > row["held"]:
                raise ValueError("Hold exceeded")
            self.transfer(cur, balances,row["escrow"],uid,row["held"]-charge,rid,"refund")
            self.transfer(cur, balances,row["escrow"],row["treasury"],charge,rid,"charge")
            # A full capture moves escrow to treasury without touching the
            # resident row. Still notify the resident after the commit.
            receipt_revision = self.queue_balance(cur,uid) if charge else None
            cur.execute("""UPDATE tasia_holds SET state=%s, charged=%s, micros=%s, daily_free=%s,
                         monthly_free=%s, prompt_tokens=%s, completion_tokens=%s WHERE request_id=%s""",
                        (state,charge,cost,d,m,p,c,rid))
        self.sync(uid,receipt_revision,charge)
        return {"state":state,"charged":charge,"micros":cost,"balance":balances[uid],"free":d+m}

    def sync(self, priority=None, receipt_revision=None, charge=0):
        self.require_live()
        try:
            with self.transaction() as cur:
                if priority:
                    cur.execute("SELECT avatar,revision FROM tasia_sync WHERE avatar IN (%s,%s,%s) "
                                "ORDER BY (avatar=%s) DESC",(priority,self.config["escrow"],
                                                          self.config["treasury"],priority))
                else:
                    cur.execute("SELECT avatar,revision FROM tasia_sync ORDER BY attempted LIMIT 20")
                rows = cur.fetchall()
            for row in rows:
                uid = row["avatar"]
                with self.transaction(True) as cur:
                    cur.execute("UPDATE tasia_sync SET attempted=%s WHERE avatar=%s AND revision=%s",
                                (time.time_ns(),uid,row["revision"]))
                # Retry balances silently; never replay a possibly delivered alert.
                amount = charge if uid==priority and receipt_revision==row["revision"] else 0
                delivered = self.native.notify(uid,amount) if amount else self.native.notify(uid)
                if delivered:
                    with self.transaction(True) as cur:
                        cur.execute("DELETE FROM tasia_sync WHERE avatar=%s AND revision=%s",(uid,row["revision"]))
        except Exception:
            # A committed transfer must not be reversed on a viewer timeout.
            return

    def recover(self):
        self.require_live()
        with self.transaction() as cur:
            cur.execute("SELECT avatar,request_id FROM tasia_holds WHERE state='held' AND created<=%s LIMIT 25",
                        (int(time.time())-HOLD_TTL,))
            rows = cur.fetchall()
        for row in rows:
            self.finish(row["avatar"],row["request_id"],abandoned=True)
        self.sync()
        return {"processed":len(rows)}
