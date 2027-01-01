"""Backend-only grid client, membership policy and resident preferences."""
import asyncio
import fnmatch
import hashlib
import json
import logging
import os
import sqlite3
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

import httpx
import tasia_context as context
import time
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from grid_ledger import quote, UNIT, CHAT_PLAN, FREE_CHATS, MEDIA_TOKENS


def currency_label(currency):
    # Keep stored policy values unchanged: display names are not a rate change.
    return "Doritos" if currency in ("I$","L$") else currency


def amount(currency,value):
    label=currency_label(currency)
    return f"{value} {label}" if label=="Doritos" else f"{label}{value}"


def directory():
    return Path(os.getenv("TASIA_PRIVATE_DIR", "/app/backend/data/.tasia-wallet"))


def profile(v):
    return json.loads((directory() / (v.credentials_profile + ".json")).read_text())


def authorize(v):
    if (v.mode != "live" or v.engine != "grid" or v.https_check
            or not v.require_uuid_subject or not uuid.UUID(v.treasury).int
            or os.getenv("TASIA_ALLOW_LIVE") != "YES"
            or os.getenv("TASIA_SIMULATION_ONLY") != "0"
            or os.getenv("TASIA_RESIDENT_ROLLOUT") != "1"):
        raise ValueError("Grid settlement locked")


async def gateway(v, action, **data):
    write = action not in ("overview", "stats")
    if write:
        authorize(v)
    cfg = profile(v)
    url = httpx.URL(cfg["url"])
    if (v.connector_url != cfg["url"] or url.scheme != "https" or not url.host
            or url.userinfo or url.query or url.fragment):
        raise ValueError("Connector URL must match server profile")
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(cfg["live_key" if write else "private_key"]))
    nonce = uuid.uuid4().hex
    body = json.dumps(dict(data, action=action, ts=int(time.time()), nonce=nonce)).encode()
    signature = key.sign(b"tasia.grid.v2\n" + body).hex()
    async with httpx.AsyncClient(timeout=25, trust_env=False, follow_redirects=False) as client:
        response = await client.post(url, content=body, headers={
            "Content-Type":"application/json", "X-Tasia-Signature":signature,
        })
    if response.status_code != 200:
        raise ValueError("Wallet unavailable, insufficient funds or spending limit")
    reply = response.json()
    if reply.get("nonce") != nonce or not isinstance(reply.get("result"), dict):
        raise ValueError("Invalid wallet reply")
    return reply["result"]


def preferences(uid, update=None, media=False):
    with closing(sqlite3.connect(directory() / "preferences.sqlite", timeout=5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS choices (avatar TEXT PRIMARY KEY, policy TEXT NOT NULL, "
                   "daily INTEGER NOT NULL, monthly INTEGER NOT NULL, updated INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS media_optin (avatar TEXT PRIMARY KEY, policy TEXT NOT NULL)")
        if update is not None:
            db.execute("INSERT OR REPLACE INTO choices VALUES (?,?,?,?,?)",
                       (uid, *update[:3], int(time.time())))
            db.execute("INSERT OR REPLACE INTO media_optin VALUES (?,?)",(uid,update[3] if len(update)>3 else ""))
        if media:
            return db.execute("SELECT m.policy,c.daily,c.monthly FROM choices c JOIN media_optin m USING(avatar) "
                              "WHERE c.avatar=?",(uid,)).fetchone() or ("",0,0)
        return db.execute("SELECT policy,daily,monthly FROM choices WHERE avatar=?", (uid,)).fetchone() or ("",0,0)


@contextmanager
def usage_db():
    """Local only. No chat text, wallet balances, credentials or provider replies."""
    with closing(sqlite3.connect(directory() / "simulation.sqlite", timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS simulation (
            request_id TEXT PRIMARY KEY, created INTEGER NOT NULL, avatar TEXT NOT NULL,
            model TEXT NOT NULL, source TEXT NOT NULL CHECK(source IN ('estimated','provider')),
            prompt_tokens INTEGER NOT NULL, completion_tokens INTEGER NOT NULL,
            free_tokens INTEGER NOT NULL, micros INTEGER NOT NULL, currency TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS by_resident ON simulation(avatar,created DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS by_time ON simulation(created DESC)")
        db.execute("""CREATE TABLE IF NOT EXISTS media (
            event_id TEXT PRIMARY KEY, created INTEGER NOT NULL, avatar TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('image','song')), channel TEXT NOT NULL,
            equivalents INTEGER NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS media_owner ON media(avatar,created DESC)")
        db.execute("""CREATE TABLE IF NOT EXISTS pending_song (
            job_id TEXT PRIMARY KEY, avatar TEXT NOT NULL, submitted INTEGER NOT NULL,
            checked INTEGER NOT NULL DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS billed_song (
            job_id TEXT PRIMARY KEY, avatar TEXT NOT NULL, rid TEXT NOT NULL UNIQUE,
            submitted INTEGER NOT NULL, checked INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT 'pending')""")
        yield db


def preview_limit(v):
    if (v.engine != "grid" or v.mode != "simulate" or not v.require_uuid_subject
            or os.getenv("TASIA_SIMULATION_ONLY") != "1" or os.getenv("TASIA_ALLOW_LIVE") != "NO"
            or os.getenv("TASIA_RESIDENT_ROLLOUT") != "1"):
        return 0
    limit = int(os.getenv("TASIA_PREVIEW_DAILY", "0"))
    if not 0 <= limit <= 100:
        raise ValueError("Invalid preview limit")
    return limit


def preview_remaining(uid, limit, consume=False, day=None):
    with usage_db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS preview (
            avatar TEXT PRIMARY KEY, day INTEGER NOT NULL, attempts INTEGER NOT NULL)""")
        day = int(time.time()) // 86400 if day is None else day
        row = db.execute("SELECT attempts FROM preview WHERE avatar=? AND day=?", (uid,day)).fetchone()
        used = row[0] if row else 0
        if consume:
            if used >= limit:
                raise ValueError("Free preview limit reached. Try again after 00:00 UTC.")
            used += 1
            db.execute("INSERT OR REPLACE INTO preview VALUES (?,?,?)",(uid,day,used))
        return max(0,limit-used)


def release_preview(uid,day):
    with usage_db() as db:
        db.execute("UPDATE preview SET attempts=attempts-1 WHERE avatar=? AND day=? AND attempts>0",(uid,day))


def record_usage(rid, uid, model, estimated, prompt, completion, free, micros, currency):
    with usage_db() as db:
        db.execute("""INSERT INTO simulation VALUES (?,?,?,?,?,?,?,?,?,?)
                      ON CONFLICT(request_id) DO NOTHING""",
                   (rid,int(time.time()),uid,model,"estimated" if estimated else "provider",
                    prompt,completion,free,micros,currency))


def record_media(uid, kind, channel, output_id):
    if not uid or not output_id:
        raise ValueError("Missing media attribution")
    key = hashlib.sha256(f"{channel}:{output_id}".encode()).hexdigest()
    with usage_db() as db:
        db.execute("INSERT INTO media VALUES (?,?,?,?,?,?) ON CONFLICT(event_id) DO NOTHING",
                   (key,int(time.time()),uid,kind,channel,MEDIA_TOKENS))


def usage_report(uid=None):
    """Only the administrator endpoint may request an unscoped report."""
    scope, args = ("", ()) if uid is None else (" WHERE avatar=?", (uid,))
    fields = "created,model,source,prompt_tokens,completion_tokens,free_tokens,micros,currency"
    if uid is None:
        fields += ",avatar"
    with usage_db() as db:
        db.execute("BEGIN")
        totals = db.execute("""SELECT source,currency,COUNT(*) AS calls,
            SUM(prompt_tokens) AS prompt_tokens, SUM(completion_tokens) AS completion_tokens,
            SUM(free_tokens) AS free_tokens, SUM(micros) AS micros FROM simulation""" +
            scope + " GROUP BY source,currency ORDER BY source,currency", args).fetchall()
        recent = db.execute("SELECT "+fields+" FROM simulation"+scope+
                            " ORDER BY created DESC,rowid DESC LIMIT 200",args).fetchall()
        media = db.execute("SELECT kind, COUNT(*) AS items, SUM(equivalents) AS tokens "
                           "FROM media"+scope+" GROUP BY kind ORDER BY kind",args).fetchall()
        columns = "created,kind,channel,equivalents" + (",avatar" if uid is None else "")
        outputs = db.execute("SELECT "+columns+" FROM media"+scope+
                             " ORDER BY created DESC,rowid DESC LIMIT 200",args).fetchall()
    return {"totals":[dict(r) for r in totals],"recent":[dict(r) for r in recent],
            "media":[dict(r) for r in media],"outputs":[dict(r) for r in outputs]}


async def membership(v, user):
    from open_webui.models.groups import Groups
    groups = {g.id for g in await Groups.get_groups_by_member_id(user["id"])}
    tier = "regular"
    if user.get("role") == "admin":
        tier = "admin"
    else:
        for name in ("lifetime","paid_sim","grant"):
            if v.benefits[name].group and v.benefits[name].group in groups:
                tier = name
                break
    return tier, v.benefits[tier], groups


def allowed(model, benefit, groups):
    return (model.enabled and (not model.group or model.group in groups)
            and any(fnmatch.fnmatchcase(model.key, pattern) or fnmatch.fnmatchcase(model.id, pattern)
                    for pattern in benefit.models))


def revision(v, tier):
    data = v.model_dump(mode="json", exclude={"previous_json","rules","discovery_minutes"})
    data["tier"] = tier
    data["chat_plan"] = chat_plan(v)
    data["media_rate"] = media_rate(v)
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def media_rate(v):
    rate = int(os.getenv("TASIA_MEDIA_RATE","0")) if v.mode=="live" else 0
    if not 0 <= rate <= 100_000_000:
        raise ValueError("Invalid media rate")
    return rate


def chat_plan(v):
    plan = os.getenv("TASIA_CHAT_PLAN","") if v.engine=="grid" and v.mode=="live" else ""
    if plan not in ("", CHAT_PLAN):
        raise ValueError("Invalid chat plan")
    return plan


def tariff_tokens(parts, maximum):
    """Contract units: cl100k_base over each text separately, no framing or hidden reasoning."""
    import tiktoken
    enc = tiktoken.get_encoding("cl100k_base")
    if len(parts)>maximum or sum(len(s) for s in parts)>maximum*128:
        raise ValueError("Text limit exceeded")
    count=sum(len(enc.encode_ordinary(s)) for s in parts)
    if not 0<count<=maximum:
        raise ValueError("Text limit exceeded")
    return count


def prompt_window(messages, maximum):
    """Measure only the final request. Never edit stored history."""
    try:
        count=tariff_tokens([m["content"] for m in messages],maximum)
        # Leave space for chat templates on unusually long chains of short turns.
        if len(messages)<=128 or count+8*len(messages)<=maximum:
            return messages,count,False
    except ValueError as exc:
        if str(exc)!="Text limit exceeded":
            raise

    import tiktoken
    kept=context.compact(messages,maximum,tiktoken.get_encoding("cl100k_base"))
    count=tariff_tokens([m["content"] for m in kept],maximum)
    return kept,count,True


def cap(*values):
    return min((v for v in values if v), default=0)


def request_id(uid, model, metadata, request):
    key = (metadata or {}).get("message_id")
    if not key and request is not None:
        key = request.headers.get("Idempotency-Key")
    if not key:
        raise ValueError("A message ID or Idempotency-Key is required for live usage")
    return str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([uid, model, key])))


def response_text(response):
    """Some compatible servers send SSE even when stream=false."""
    usage = None
    if response.headers.get("content-type","").split(";")[0].strip().lower() == "text/event-stream":
        pieces, finished, done = [], False, False
        for line in response.text.splitlines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                done = True
                break
            event = json.loads(payload)
            if "error" in event:
                raise ValueError("Upstream stream error")
            if event.get("usage") is not None:
                usage = event["usage"]
            for choice in event.get("choices", []):
                if choice.get("index",0) != 0:
                    continue
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    pieces.append(delta["content"])
                if choice.get("finish_reason") in ("stop","length"):
                    finished = True
        if not (finished and done):
            raise ValueError("Incomplete upstream stream")
        answer = "".join(pieces)
    else:
        result = response.json()
        answer = result["choices"][0]["message"]["content"]
        usage = result.get("usage")
    if not isinstance(answer,str) or not answer.strip():
        raise ValueError("Empty provider response")
    return answer,usage


def completion(response, messages, live):
    answer,usage=response_text(response)
    if usage is None or usage == {}:
        if live:
            raise ValueError("Verified usage required")
        import tiktoken
        tokenizer = tiktoken.get_encoding("cl100k_base")
        prompt = 3 + sum(4 + len(tokenizer.encode_ordinary(m["content"])) for m in messages)
        return answer,prompt,len(tokenizer.encode_ordinary(answer)),True
    return answer,usage["prompt_tokens"],usage["completion_tokens"],False


def check_provider_text(answer):
    if answer.strip().endswith(("Upstream chat service returned an error.","Internal server error.")) or \
            "Upstream human verification is required for this browser profile." in answer:
        raise ValueError("Upstream stream error")


def managed_reply(response,tariff,free_chat):
    answer,_=response_text(response)
    check_provider_text(answer)
    prompt,maximum=tariff
    try:
        return answer,prompt,tariff_tokens([answer],maximum),False,False
    except ValueError as exc:
        if str(exc)!="Text limit exceeded":
            raise
        if not free_chat:
            raise ValueError("Paid reply exceeded output limit") from None
    # Some gateways ignore max_tokens. Keep a valid Unicode prefix and
    # re-meter exactly what is delivered, never an incomplete UTF-8 token.
    import tiktoken
    enc=tiktoken.get_encoding("cl100k_base")
    tokens=enc.encode_ordinary(answer[:maximum*128+1])[:maximum]
    while tokens:
        prefix=enc.decode(tokens,errors="ignore")
        if not prefix.strip() or not answer.startswith(prefix):
            break
        count=len(enc.encode_ordinary(prefix))
        if 0<count<=maximum:
            return prefix,prompt,count,False,True
        tokens=tokens[:max(0,len(tokens)-(count-maximum))]
    raise ValueError("Empty provider response")


async def stream_free(client,base,data,headers,emit,tariff):
    """Only free reservations stream before settlement. Never replay a request."""
    async with client.stream("POST",base+"/chat/completions",json={**data,"stream":True},headers=headers) as response:
        response.raise_for_status()
        if response.headers.get("content-type","").split(";")[0].strip().lower()!="text/event-stream":
            await response.aread()
            return await asyncio.to_thread(managed_reply,response,tariff,True)
        lines=[]
        pending=""
        sent=""
        size=0
        maximum=tariff[1]
        buffering=False
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            size+=len(line)
            if size>32_000_000:
                raise ValueError("Excessive upstream stream")
            lines.append(line)
            payload=line[5:].strip()
            if payload=="[DONE]":
                break
            if buffering:
                continue
            event=json.loads(payload)
            if "error" in event:
                raise ValueError("Upstream stream error")
            for choice in event.get("choices",[]):
                if choice.get("index",0)==0:
                    delta=(choice.get("delta") or {}).get("content") or ""
                    check_provider_text(delta)
                    pending+=delta
            if len(pending)>=32 and len(sent)<maximum*128:
                candidate=sent+pending
                # Byte count is a safe upper bound on cl100k token count.
                if len(candidate.encode())>maximum:
                    if len(pending)<256:
                        continue
                    try:
                        count=await asyncio.to_thread(tariff_tokens,[candidate],maximum)
                    except ValueError:
                        buffering=True
                        continue
                    if count>maximum-64:
                        buffering=True
                        continue
                await emit(pending)
                sent=candidate
                pending=""
        buffered=httpx.Response(200,headers={"content-type":"text/event-stream"},text="\n".join(lines))
        result=await asyncio.to_thread(managed_reply,buffered,tariff,True)
        if not result[0].startswith(sent):
            raise ValueError("Inconsistent upstream stream")
        return result


async def run_grid(v, uid, tier, benefit, model, data, base, headers, emitter, metadata, request):
    live = v.mode == "live"
    preview = preview_limit(v)
    pmax, cmax = v.prompt_limit, data["max_tokens"]
    discount = 100 if benefit.unlimited else benefit.discount
    rates = int(model.input*1000), int(model.output*1000)
    policy, daily, monthly = await asyncio.to_thread(preferences, uid)
    rid = request_id(uid, model.key, metadata, request) if live else str(uuid.uuid4())
    ref = dict(avatar=uid, request_id=rid)
    plan = chat_plan(v)
    tariff = None
    delta=(metadata or {}).get("_tasia_delta")
    extended=False
    windowed=False
    if live:
        current=revision(v,tier)
        long_context=policy==current+context.LONG_POLICY
        consent = policy==current or long_context
        if plan:
            status = await gateway(v,"overview",avatar=uid)
            if status.get("chat_plan")!=plan:
                raise ValueError("Billing plan unavailable. No charge.")
            free_slot=status["completed_today"]<FREE_CHATS
            if free_slot:
                if status["completed_today"]+status["pending_today"]>=FREE_CHATS:
                    raise ValueError("Your last free chat is still in progress. Try again shortly.")
                consent = False
                free_max=int(os.getenv("TASIA_FREE_STREAM_LIMIT","0"))
                if callable(delta) and not metadata.get("_tasia_limit") and cmax==v.output_limit and cmax<free_max<=100000:
                    cmax=free_max
                    data={**data,"max_tokens":cmax}
                    extended=True
            pmax=context.input_limit(model.key,pmax,cmax,free_slot or long_context)
            messages,pmax,windowed=await asyncio.to_thread(prompt_window,data["messages"],pmax)
            data={**data,"messages":messages}
            tariff=(pmax,cmax)
            extended=extended or (free_slot and pmax>v.prompt_limit)
            if not free_slot and not consent and quote(pmax,cmax,max(0,benefit.daily_tokens-status["d"]),
                    max(0,benefit.monthly_tokens-status["m"]),*rates,discount)[2]:
                raise ValueError("20 free chats used. Review rates and opt in at /api/v1/tasia-wallet/ or wait until 00:00 UTC.")
        reservation = await gateway(v, "reserve", **ref, model=model.key, treasury=v.treasury,
                      chat_plan=plan,
                      input_rate=rates[0], output_rate=rates[1], discount=discount,
                      prompt_tokens=pmax, completion_tokens=cmax,
                      daily_tokens=benefit.daily_tokens, monthly_tokens=benefit.monthly_tokens,
                      minimum_balance=v.minimum_balance, consent=consent,
                      daily_limit=cap(v.daily_limit,benefit.daily_limit,daily),
                      monthly_limit=cap(v.monthly_limit,benefit.monthly_limit,monthly))
        if reservation.get("duplicate"):
            raise ValueError("Generation already reserved")
    elif preview:
        messages = data["messages"]
        if len(messages)>pmax or sum(len(m["content"]) for m in messages)>pmax*8:
            raise ValueError("Preview prompt too long. Start a new chat or shorten the message.")
        def count_input():
            import tiktoken
            enc = tiktoken.get_encoding("cl100k_base")
            return 3+sum(4+len(enc.encode_ordinary(m["content"])) for m in messages)
        if await asyncio.to_thread(count_input)>pmax:
            raise ValueError("Preview prompt too long. Start a new chat or shorten the message.")
        preview_day = int(time.time())//86400
        remaining = await asyncio.to_thread(preview_remaining,uid,preview,True,preview_day)
        snapshot = {"balance":None}
        d,m = benefit.daily_tokens,benefit.monthly_tokens
    else:
        snapshot = await gateway(v,"overview",avatar=uid)
        d = max(0,benefit.daily_tokens-snapshot["d"])
        m = max(0,benefit.monthly_tokens-snapshot["m"])
        ceiling = quote(pmax,cmax,d,m,*rates,discount)[2]
        if ceiling and snapshot["balance"] < v.minimum_balance+(ceiling+UNIT-1)//UNIT:
            raise ValueError("Insufficient wallet funds")
    try:
        if plan and reservation.get("chat_plan")!=plan:
            raise ValueError("Incompatible reservation")
        if extended and not reservation["free_chat"]:
            raise ValueError("Free slot unavailable")
        clipped=False
        async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
            if tariff and reservation["free_chat"] and callable(delta):
                answer,p,c,estimated,clipped=await asyncio.wait_for(
                    stream_free(client,base,data,headers,delta,tariff),timeout=180)
            else:
                response = await asyncio.wait_for(client.post(base+"/chat/completions",
                                                  json=data, headers=headers), timeout=180)
                response.raise_for_status()
                if tariff:
                    answer,p,c,estimated,clipped=await asyncio.to_thread(managed_reply,response,tariff,reservation["free_chat"])
                else:
                    answer,p,c,estimated = await asyncio.to_thread(completion,response,data.get("messages",[]),live)
        if (type(p) is not int or type(c) is not int or not 0<p<=pmax or not 0<=c<=cmax
                or not isinstance(answer,str) or not answer):
            raise ValueError()
    except BaseException as exc:
        if preview:
            await asyncio.shield(asyncio.to_thread(release_preview,uid,preview_day))
        if live:
            try:
                await asyncio.shield(gateway(v,"refund",**ref))
            except Exception:
                raise ValueError(f"Refund pending reconciliation: {rid}") from None
        if isinstance(exc, asyncio.CancelledError):
            raise
        reasons={"Paid reply exceeded output limit":"Reply exceeded the output limit. Ask for a shorter answer",
                 "Incomplete upstream stream":"Provider stopped before completing the reply",
                 "Empty provider response":"Provider returned no text",
                 "Upstream stream error":"Provider reported an error"}
        reason=reasons.get(str(exc),"Provider failed")
        if isinstance(exc,(TimeoutError,httpx.TimeoutException)):
            reason="Provider timed out"
        if isinstance(exc,httpx.HTTPStatusError):
            reason=f"Provider returned HTTP {exc.response.status_code}"
        logging.warning("Managed chat %s: %s (%s)",model.key,reason,type(exc).__name__)
        raise ValueError(f"{reason}; no charge") from None
    if live:
        for attempt in range(2):
            try:
                receipt = await gateway(v,"finish",**ref,prompt_tokens=p,completion_tokens=c)
                if receipt["state"] != "paid":
                    raise ValueError()
                break
            except Exception:
                if attempt:
                    raise ValueError(f"Check settlement before retrying: {rid}") from None
    else:
        fd,fm,micros = quote(p,c,d,m,*rates,discount)
        receipt = {"balance":snapshot["balance"],"micros":micros,"charged":0,"free":fd+fm}
        if v.mode == "simulate":
            await asyncio.to_thread(record_usage,rid,uid,model.key,estimated,p,c,fd+fm,micros,v.currency)
    if emitter:
        label = "simulate (estimated tokens and cost)" if estimated and not live else v.mode
        if plan:
            label = "Live · daily free chat" if reservation["free_chat"] else "Live · metered text"
        if preview:
            text = (f"Free preview · {remaining}/{preview} requests left today (UTC) · "
                    f"{p+c} {'estimated' if estimated else 'reported'} tokens · no charge")
        else:
            from tasia_units import wallet_balance
            balance=await asyncio.to_thread(wallet_balance,v.currency,receipt["balance"])
            text=f"{label} · {p} in / {c} out"
            if windowed:
                text+=" · Earlier context compacted"
            if clipped:
                text+=" · Output limit reached — ask to continue"
            if receipt.get("free"):
                text+=f" · {receipt['free']} free tokens"
            if plan and reservation["free_chat"] and not receipt["micros"] and not receipt["charged"]:
                text+=" · No charge"
            else:
                text+=(f" · cost {amount(v.currency,format(receipt['micros']/UNIT,'.6f'))}"
                       f" · debited {amount(v.currency,receipt['charged'])}")
            text+=f" · Balance: {balance}"
            if receipt["balance"] <= v.low_balance:
                text += " · Low balance"
        try:
            await emitter({"type":"status","data":{"description":text,"done":True}})
        except Exception:
            pass
    return answer
