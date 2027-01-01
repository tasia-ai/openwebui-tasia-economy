import tempfile
import unittest
from unittest.mock import patch,AsyncMock
from types import SimpleNamespace
import os
import uuid
from tasia_economy import Pipe
from pathlib import Path

import grid_client as grid
import tasia_media as media


class MediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_plain_image_requests(self):
        for text in ("Draw me a sunset", "Could you please create an image of a puppy?",
                     "Narysuj mi kota w kosmosie", "Zrób mi obrazek z zamkiem", "Namaluj las",
                     "Please generate a realistic portrait of a fox", "Dibuja un castillo"):
            self.assertTrue(media.image_candidate(text),text)
            self.assertTrue(await media.wants_image(None,text),text)
        for text in ("How do I draw a cat?", "Do not draw a puppy", "Napisz prompt do obrazka",
                     "Translate ‘draw me a sunset’", "Draw a conclusion", "Hello!"):
            self.assertFalse(media.image_candidate(text),text)

    async def test_ambiguous_request_requires_positive_label(self):
        import httpx
        model=SimpleNamespace(provider="MAIN",id="fixture")
        for label in ("IMAGE","TEXT","IMAGE and more",""):
            response=httpx.Response(200,request=httpx.Request("POST","https://fixture.invalid"),
                                    json={"choices":[{"message":{"content":label}}]})
            with patch("tasia_economy.connection",return_value=("https://fixture.invalid",{})), \
                 patch.object(httpx.AsyncClient,"post",return_value=response):
                self.assertEqual(await media.wants_image(model,"A portrait of a fox, please"),label=="IMAGE")

    async def test_managed_route_uses_only_original_user_text(self):
        module=SimpleNamespace(pipe=AsyncMock(return_value="text"))
        with patch.dict(os.environ,TASIA_PROXY_SERVER="fixture"), \
             patch.object(media,"proxy_command",return_value="picture") as call:
            for meta,expected in [({}, "picture"),({"task":"title"},"text"),({"files":[{}]},"text"),
                                  ({"user_message":{"role":"user","content":"Hello"}},"text")]:
                fn=media.media_pipe(module,"tasia_economy",{},meta)
                self.assertEqual(await fn(body={"messages":[{"role":"user","content":"Draw me a sunset"}]}),expected)
            call.assert_awaited_once()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(grid,"directory",return_value=Path(tmp.name)))
        self.enterContext(patch.object(media,"actor",return_value="resident"))

    async def test_images(self):
        @media.image_outputs
        async def generate(user):
            return [{"id":"a"},{"id":"b"},{}]
        for _ in range(2):
            await generate(user={})
        self.assertEqual(grid.usage_report("resident")["media"],
                         [dict(kind="image",items=2,tokens=300000)])
        self.assertEqual(grid.usage_report("other")["outputs"],[])
        self.assertNotIn("avatar",grid.usage_report("resident")["outputs"][0])

    async def test_song(self):
        job = "a"*32
        ready = {"status":"complete","audio_url":"private"}
        class Pipe:
            def _request(self,path,method,payload=None):
                return {"job_id":job,"status":"queued"} if method=="POST" else ready
            async def pipe(self):
                return self._request("/api/music/generate",method="POST")
        pipe = Pipe()
        await media.media_pipe(pipe,"tasia_music",{})()
        self.assertNotIn("_request",vars(pipe))
        self.assertEqual(len(media.due_jobs()),1)
        media.update_job("other",job,ready)
        media.update_job("resident","b"*32,{"status":"failed"},True)
        self.assertFalse(grid.usage_report()["media"])
        for _ in range(2):
            media.update_job("resident",job,ready)
        self.assertEqual(grid.usage_report()["media"],[dict(kind="song",items=1,tokens=150000)])
        self.assertNotIn("private",str(grid.usage_report()))

    async def test_tool(self):
        async def tool(text):
            return text
        wrapped = media.song_tool(tool,{})
        await wrapped("error")
        await wrapped("🎵 Song 'test' generated successfully!\n\n**Download:** [test](file)")
        self.assertEqual(grid.usage_report()["media"],[dict(kind="song",items=1,tokens=150000)])

    def proxy(self,op,fn):
        base="http://fixture.invalid:5300"
        self.enterContext(patch.dict(os.environ,TASIA_PROXY_SERVER="fixture",TASIA_PROXY_ORIGIN=base,
                                     TASIA_PROXY_FILES="https://media.invalid/files"))
        path=media.PROXY_TOOLS[op][1]
        server=dict(url=base+"/openapi.json",openapi={"paths":{path:{"post":{"operationId":op}}}})
        conn=dict(url=server["url"],type="openapi",config=dict(enable=True))
        return media.proxy_tool(fn,{},None,{"message_id":"fixture"},"fixture",op,server,conn)

    async def test_external_proxy_links_and_failures(self):
        for op,content in [
                ("generate_image","Image generated successfully (768x768). Show it to the user as markdown: ![image](https://media.invalid/files/img_123_1234abcd.png)"),
                ("edit_image","Image edited successfully - edit. Show it to the user as markdown: ![image](https://media.invalid/files/img_124_9982.png)"),
                ("generate_music","Song generated successfully (30s). Audio link for the user: https://media.invalid/files/song_125_1234abcd.mp3")]:
            value=([dict(type="text",text=content)],{})
            fn=self.proxy(op,AsyncMock(return_value=value))
            for _ in range(2):
                self.assertEqual(await fn(),value)
            self.assertIsNone(media.proxy_output(([dict(type="text",text=content.replace("media.invalid","other.invalid"))],{}),op))
        self.assertEqual(sum(r["tokens"] for r in grid.usage_report()["media"]),450000)
        self.assertIsNone(media.proxy_output(({"error":"offline"},None),"generate_music"))

    async def test_proxy_live_settle_and_refund(self):
        self.live()
        content="Song generated successfully (30s). Audio link for the user: https://media.invalid/files/song_125_1234abcd.mp3"
        fn=self.proxy("generate_music",AsyncMock(side_effect=[([dict(type="text",text=content)],{}),({"error":"offline"},None)]))
        with patch.object(grid,"gateway",side_effect=[dict(media_tokens=150000),dict(state="paid"),
                dict(media_tokens=150000),dict(state="void")]) as gw:
            for call in ("first","second"):
                token=media.tool_call.set(call)
                try:
                    await fn(description="fixture")
                finally:
                    media.tool_call.reset(token)
            self.assertEqual([x.args[1] for x in gw.await_args_list],["reserve","finish","reserve","refund"])
            self.assertNotEqual(gw.await_args_list[0].kwargs["request_id"],gw.await_args_list[2].kwargs["request_id"])
            self.assertEqual(gw.await_args_list[1].kwargs["completion_tokens"],150000)

    def live(self):
        self.enterContext(patch.dict(os.environ,TASIA_MEDIA_RATE="750",TASIA_ALLOW_LIVE="YES",
                                     TASIA_SIMULATION_ONLY="0",TASIA_RESIDENT_ROLLOUT="1"))
        v=Pipe.Valves(engine="grid",mode="live",treasury=str(uuid.uuid4()),require_uuid_subject=True)
        uid=str(uuid.uuid4())
        self.enterContext(patch.object(media,"actor",return_value=media.Billing(v,uid,{})))
        self.enterContext(patch.object(grid,"membership",return_value=("regular",v.benefits["regular"],set())))
        grid.preferences(uid,("",0,0,grid.revision(v,"regular")))
        return uid

    async def test_live_tool_reserve_before_dispatch(self):
        uid=self.live()
        fn=AsyncMock(return_value="🎵 Song 'test' generated successfully!\n\n**Download:** [test](file)")
        wrapped=media.song_tool(fn,{},{"message_id":"fixture"})
        with patch.object(grid,"gateway",side_effect=[dict(media_tokens=150000),dict(state="paid")]) as gw:
            await wrapped()
            self.assertEqual([x.args[1] for x in gw.await_args_list],["reserve","finish"])
            self.assertEqual(gw.await_args_list[1].kwargs["completion_tokens"],150000)
        grid.preferences(uid,("text-only",0,0))
        with self.assertRaises(ValueError):
            await wrapped()
        self.assertEqual(fn.await_count,1)

    async def test_live_images_partial_and_refund(self):
        self.live()
        @media.image_outputs
        async def images(request,form_data,metadata,user):
            return [{"id":"one"},{"id":"one"}] if metadata["message_id"]=="1" else []
        with patch.object(grid,"gateway",side_effect=[dict(media_tokens=300000),dict(state="paid"),
                dict(media_tokens=300000),dict(state="void")]) as gw:
            for mid in ("1","2"):
                await images(None,SimpleNamespace(n=2),{"message_id":mid},{})
            self.assertEqual([x.args[1] for x in gw.await_args_list],["reserve","finish","reserve","refund"])
            self.assertEqual(gw.await_args_list[1].kwargs["completion_tokens"],150000)

    async def test_live_queued_song(self):
        uid=self.live()
        job="a"*32
        class Pipe:
            def _request(self,path,method,payload=None):
                return {"job_id":job,"status":"queued"} if method=="POST" else {"status":"complete","audio_url":"fixture"}
            async def pipe(self,status):
                if status:
                    return self._request("/api/music/jobs/"+job,method="GET")
                return self._request("/api/music/generate",method="POST")
        fn=media.media_pipe(Pipe(),"tasia_music",{},{"message_id":"fixture"})
        with patch.object(grid,"gateway",side_effect=[dict(media_tokens=150000),dict(state="paid")]) as gw:
            await fn(False)
            self.assertEqual(media.song_record(job,uid)["state"],"pending")
            await fn(True)
            await fn(True)
            self.assertEqual(media.song_record(job,uid)["state"],"paid")
            self.assertEqual([x.args[1] for x in gw.await_args_list],["reserve","finish"])
