"""Observe successful WebUI outputs without changing provider requests or wallet funds."""
import asyncio
import copy
import inspect
import logging
import re
import time
import uuid
from functools import wraps
from types import SimpleNamespace

from grid_client import usage_db, record_media
from tasia_economy import avatar


async def owner(user):
    from open_webui.models.functions import Functions
    data = user if isinstance(user,dict) else user.model_dump()
    if not data.get("id"):
        raise ValueError("Missing authenticated user")
    settings = await Functions.get_function_valves_by_id("tasia_economy")
    if not settings or settings.get("mode") != "simulate":
        return None
    try:
        return avatar(SimpleNamespace(domain=settings["domain"], oauth_provider=settings["oauth_provider"],
                                      require_uuid_subject=True), data)
    except (ValueError,TypeError,AttributeError):
        # Never infer a resident wallet from a display name or unverified email.
        return "webui:" + str(data["id"])


async def actor(user):
    try:
        return await owner(user)
    except Exception as exc:
        logging.warning("Media usage identity unavailable (%s)",type(exc).__name__)
        return None


async def observe(uid, kind, channel, output_id):
    if uid:
        try:
            await asyncio.to_thread(record_media,uid,kind,channel,output_id)
        except Exception as exc:
            logging.error("Media reporting failed (%s)",type(exc).__name__)


def image_outputs(fn):
    signature = inspect.signature(fn)
    @wraps(fn)
    async def tracked(*args,**kwargs):
        outputs = await fn(*args,**kwargs)
        if isinstance(outputs,list) and outputs:
            uid = await actor(signature.bind(*args,**kwargs).arguments.get("user"))
            for item in outputs:
                if isinstance(item,dict) and item.get("id"):
                    await observe(uid,"image","WebUI images",item["id"])
        return outputs
    return tracked


def song_tool(fn, user):
    @wraps(fn)
    async def tracked(*args,**kwargs):
        value = await fn(*args,**kwargs)
        # ACE Step returns a player or a download link on success; error strings are not songs.
        player = getattr(value,"media_type",None) == "text/html" and b"<audio" in getattr(value,"body",b"")
        download = isinstance(value,str) and value.startswith("🎵 Song ") and "generated successfully!" in value and "**Download:**" in value
        if player or download:
            await observe(await actor(user),"song","ACE Step",uuid.uuid4().hex)
        return value
    return tracked


def update_job(uid,job,result,submit=False):
    if not uid or not isinstance(result,dict) or not re.fullmatch(r"[a-f0-9]{32}",str(job)):
        return
    with usage_db() as db:
        if submit and not result.get("existing"):
            db.execute("INSERT OR IGNORE INTO pending_song(job_id,avatar,submitted) VALUES (?,?,?)",
                       (job,uid,int(time.time())))
        found = db.execute("SELECT avatar FROM pending_song WHERE job_id=?",(job,)).fetchone()
        if not found or found["avatar"] != uid:
            return
    if result.get("status") == "complete" and result.get("audio_url"):
        record_media(uid,"song","Tasia Music",job)
    elif result.get("status") != "failed":
        return
    with usage_db() as db:
        db.execute("DELETE FROM pending_song WHERE job_id=? AND avatar=?",(job,uid))


def due_jobs():
    now = int(time.time())
    with usage_db() as db:
        db.execute("DELETE FROM pending_song WHERE submitted<?",(now-7*86400,))
        rows = db.execute("SELECT job_id,avatar FROM pending_song WHERE checked<? ORDER BY checked LIMIT 20",
                          (now-45,)).fetchall()
        db.executemany("UPDATE pending_song SET checked=? WHERE job_id=?",[(now,r["job_id"]) for r in rows])
        return rows


async def reconcile(request):
    from open_webui.functions import get_function_module_by_id
    from open_webui.models.functions import Functions
    jobs = await asyncio.to_thread(due_jobs)
    if not jobs:
        return
    fn = await Functions.get_function_by_id("tasia_music")
    if not fn or not fn.is_active:
        return
    module = await get_function_module_by_id(request,"tasia_music")
    async def check(row):
        job = row["job_id"]
        if not re.fullmatch(r"[a-f0-9]{32}",job):
            return
        try:
            result = await asyncio.to_thread(module._request,"/api/music/jobs/"+job,method="GET")
            await asyncio.to_thread(update_job,row["avatar"],job,result)
        except Exception as exc:
            logging.warning("Music reporting retry pending (%s)",type(exc).__name__)
    for offset in range(0,len(jobs),4):
        await asyncio.gather(*(check(r) for r in jobs[offset:offset+4]))


def media_pipe(module,pipe_id,user):
    if pipe_id=="tasia_music" and hasattr(module,"_request"):
        # Never change the shared Function instance: concurrent users must remain isolated.
        @wraps(module.pipe)
        async def music(*args,**kwargs):
            uid = await actor(user)
            instance = copy.copy(module)
            original = instance._request
            def tracked(path,method="GET",payload=None):
                result = original(path,method=method,payload=payload)
                try:
                    if path=="/api/music/generate" and method=="POST":
                        update_job(uid,result.get("job_id"),result,submit=True)
                    elif path.startswith("/api/music/jobs/") and method=="GET":
                        update_job(uid,path.rsplit("/",1)[1],result)
                except Exception as exc:
                    logging.error("Music reporting failed (%s)",type(exc).__name__)
                return result
            instance._request = tracked
            return await instance.pipe(*args,**kwargs)
        return music
    if pipe_id=="gpt_image_generator" and inspect.isasyncgenfunction(module.pipe):
        @wraps(module.pipe)
        async def images(*args,**kwargs):
            uid = await actor(user)
            async for output in module.pipe(*args,**kwargs):
                if isinstance(output,str) and re.match(r"^!\[image_\d+\]\(data:image/[^;]+;base64,",output):
                    await observe(uid,"image","GPT Image",uuid.uuid4().hex)
                yield output
        return images
    return module.pipe
