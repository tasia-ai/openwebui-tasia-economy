import tempfile
import unittest
from unittest.mock import patch,AsyncMock
from types import SimpleNamespace
import os
import sys
import uuid
from tasia_economy import Pipe
from pathlib import Path

import grid_client as grid
import tasia_media as media


class MediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_renderer_error_is_private_and_not_a_format_error(self):
        raw={"isError":True,"content":[{"type":"text","text":"private prompt"}]}
        with self.assertRaisesRegex(ValueError,"local renderer failed") as err:
            await media.save_mcp_image(raw,None,{},None)
        self.assertNotIn("private",str(err.exception))
        with self.assertRaisesRegex(ValueError,"format or count"):
            await media.save_mcp_image({"content":[]},None,{},None)

    async def test_interactive_prompt_choice(self):
        ask=AsyncMock()
        meta=dict(user_id="u",chat_id="c",session_id="s",message_id="m")
        socket=SimpleNamespace(get_event_call=AsyncMock(return_value=ask))
        with patch.dict(sys.modules,{"open_webui.socket.main":socket}):
            for operation in media.PROXY_TOOLS:
                key="description" if operation=="generate_music" else "prompt"
                params={key:"a portrait"}
                for label in ("Enhance my prompt","Use original","Cancel","unexpected"):
                    ask.return_value=dict(status="answered",answers=dict(prompt=dict(type="option",label=label)))
                    result=await media.choose_prompt(meta,operation,params)
                    event=ask.await_args.args[0]
                    self.assertEqual(event["type"],"request:user_input")
                    if label=="Enhance my prompt":
                        extra=event["data"]["questions"][0]["options"][0]["description"].removeprefix("Append: ")
                        self.assertEqual(result[key],"a portrait\n\n"+extra)
                    elif label=="Use original":
                        self.assertEqual(result,params)
                    else:
                        self.assertIsNone(result)
                ask.return_value={"error":"disconnected"}
                self.assertIsNone(await media.choose_prompt(meta,operation,params))

    async def test_edit_route_and_music(self):
        module=SimpleNamespace(pipe=AsyncMock(return_value="text"))
        with patch.dict(os.environ,TASIA_PROXY_SERVER="fixture"), \
             patch.object(media,"proxy_command",return_value="media") as call:
            for text,attached,op in [
                ("!edit change sky",False,"edit_image"),("!img2img a castle",True,"edit_image"),
                ("!image a castle",True,"edit_image"),("!image a castle",False,"generate_image"),
                ("Change the sky to blue",True,"edit_image"),("Zmień tło",True,"edit_image"),
                ("Edit the previous image",False,"edit_image"),("Generate a song about snow",False,"generate_music"),
                ("!song ambient music",False,"generate_music"),("Describe this image",True,None),
                ("How do I edit this picture?",True,None)]:
                content=[dict(type="text",text=text)]
                if attached:
                    content.append(dict(type="image_url",image_url={"url":"data:image/png;base64,fixture"}))
                fn=media.media_pipe(module,"tasia_economy",{}, {})
                call.reset_mock()
                result=await fn(body={"messages":[{"role":"user","content":content}]})
                self.assertEqual(result,"media" if op else "text",text)
                if op:
                    self.assertEqual(call.await_args.args[5],op)
                else:
                    call.assert_not_called()

    async def test_edit_source_ownership(self):
        file_id=str(uuid.uuid4())
        url=f"/api/v1/files/{file_id}/content"
        body=dict(messages=[dict(role="assistant",content=f"![image]({url})"),dict(role="user",content="!edit blue")])
        lookup=AsyncMock(return_value=None)
        models=SimpleNamespace(Files=SimpleNamespace(get_file_by_id_and_user_id=lookup))
        user=SimpleNamespace(id="owner")
        with patch.dict(sys.modules,{"open_webui.models.files":models}),patch.object(media,"checked_image",return_value="safe") as read:
            for bad in ("last","https://example.org/a.png",url):
                with self.assertRaises(ValueError):
                    await media.edit_source(user,{"files":[dict(type="image",url=bad)]},body)
            lookup.assert_awaited_once_with(file_id,"owner")
            read.assert_not_called()
            lookup.return_value=SimpleNamespace(path="owned")
            self.assertEqual(await media.edit_source(user,{},body),"safe")
            read.assert_called_once_with(url,"owned")

    async def test_edit_cancel_and_generation(self):
        fn=self.proxy("edit_image",AsyncMock())
        permission=SimpleNamespace(requires_tool_approval=AsyncMock(return_value=True))
        with patch.dict(sys.modules,{"open_webui.utils.tool_permissions":permission}), \
             patch.object(media,"resolve_proxy",return_value={"callable":fn}), \
             patch.object(media,"edit_source",return_value="private-pixels"), \
             patch.object(media,"choose_prompt",return_value=None) as choice, \
             patch.object(media,"confirm_image",return_value=True) as approval, \
             patch.object(media,"mcp_call") as render, \
             patch.object(media,"save_mcp_image",return_value="/api/v1/files/test/content"):
            async def edit():
                return await media.run_media(None,None,{},{}, "edit_image",{"prompt":"blue"},"u",True)
            self.assertIn("No charge",await edit())
            approval.assert_not_called()
            render.assert_not_called()
            choice.return_value=choice.await_args.args[2]
            self.assertIn("![image]",await edit())
            self.assertNotIn("private-pixels",str(approval.await_args))
            self.assertEqual(render.await_args.args[2:],
                ("edit_image",dict(prompt="blue",image="private-pixels",mode="img2img",model="qwen-image-2.1-uc")))
            self.assertEqual(grid.usage_report()["media"],[dict(kind="image",items=1,tokens=150000)])

    async def test_edit_respects_selected_model(self):
        tool=SimpleNamespace(tasia_mcp_image=AsyncMock(return_value="fixture"))
        with patch.dict(sys.modules,{"open_webui.utils.tool_permissions":SimpleNamespace(requires_tool_approval=AsyncMock())}), \
             patch.object(media,"resolve_proxy",return_value={"callable":tool}), \
             patch.object(media,"edit_source",return_value="pixels") as source, \
             patch.object(media,"choose_prompt",side_effect=lambda m,o,p:p), \
             patch.object(media,"confirm_image",return_value=True):
            async def edit(prompt):
                return await media.run_media(None,None,{"chat_id":"chat"},{},"edit_image",media.image_params(prompt),"u",True)
            for name in media.IMAGE_MODELS:
                media.renderer("u","chat",name)
                await edit("blue")
                self.assertEqual(tool.tasia_mcp_image.await_args.args[0]["model"],name)
            media.renderer("u","chat","nano-banana-pro")
            source.reset_mock()
            tool.tasia_mcp_image.reset_mock()
            self.assertIn("nano-banana-pro",await edit("blue"))
            source.assert_not_called()
            tool.tasia_mcp_image.assert_not_called()
            await edit("blue using Qwen")
            self.assertEqual(tool.tasia_mcp_image.await_args.args[0]["model"],"qwen-image-2.1-uc")
            self.assertEqual(media.renderer("u","chat"),"nano-banana-pro")

    def test_select_renderer(self):
        examples=[
            ("Draw a lighthouse using Flux 9B","Draw a lighthouse","flux2-klein-9b"),
            ("Use Qwen Image to draw a lighthouse","draw a lighthouse","qwen-image-2.1-uc"),
            ("Narysuj kota w modelu Z-Image","Narysuj kota","z-image"),
            ("a mountain using Flux Mood","a mountain","flux2-klein-4b-mood"),
            ("Draw a dog using OpenAI","Draw a dog","gpt-image-2"),
            ("Draw a dog using external model vendor/art","Draw a dog","vendor/art"),
            ("Use Flux 4B: a mountain","a mountain","flux2-klein-4b")]
        for text,prompt,model in examples:
            self.assertEqual(media.image_params(text),dict(prompt=prompt,model=model))
        self.assertEqual(media.image_params("a face with mood lighting"),{"prompt":"a face with mood lighting"})
        self.assertEqual(media.image_params("Draw a fox"),{"prompt":"Draw a fox"})
        for args in [("test using Qwen with Flux 4B",),("   ",)]:
            with self.assertRaises(ValueError):
                media.image_params(*args)

    async def test_chat_selection(self):
        for text in ("give me list of models","Give me a list of models.","List image models","Show me available models",
                     "I want a full list of models of generating image","What image models do you have?"):
            self.assertEqual(media.model_request(text),"list")
        self.assertIsNone(media.model_request("Explain how to switch model to Qwen"))
        with patch.object(media,"external_catalog",return_value=("base",{},{"nano-banana-pro"})):
            self.assertIn("nano-banana-pro",await media.select_image("u","chat","list"))
            for text,key in [("switch model to Flux 9B","flux2-klein-9b"),
                             ("Switch image model to Nano Banana Pro","nano-banana-pro"),
                             ("Switch model to unknown","nano-banana-pro"),
                             ("Switch model to GPT Image 2","nano-banana-pro"),
                             ("Switch back to local",None)]:
                await media.select_image("u","chat",media.model_request(text))
                self.assertEqual(media.renderer("u","chat"),key)
                self.assertIsNone(media.renderer("u","other"))
                self.assertIsNone(media.renderer("other","chat"))

    async def test_native_scope(self):
        body={"model":"native","messages":[{"role":"user","content":"give me list of models"}]}
        meta={"user_id":"fixture","chat_id":"fixture"}
        admin=SimpleNamespace(id="fixture",role="admin")
        with patch.dict(os.environ,TASIA_PROXY_SERVER="fixture"),patch.object(media,"resolve_proxy") as resolve:
            for user,metadata in [(SimpleNamespace(id="fixture",role="user"),meta),(admin,dict(meta,task="title")),
                                  (admin,dict(meta,user_id="other")),(admin,dict(meta,internal=True))]:
                self.assertIsNone(await media.native_admin_image(None,user,body,metadata))
            self.assertIsNone(await media.native_admin_image(None,admin,dict(body,model="tasia_economy.MAIN.test"),meta))
            resolve.assert_not_called()

    async def test_external_access(self):
        import httpx
        url="http://host.docker.internal:8088/v1"
        params=media.image_params("Draw a fox using Nano Banana Pro")
        result=httpx.Response(200,request=httpx.Request("POST",url),json={"data":[{"b64_json":"fixture"}]})
        with patch.object(media,"external_catalog",return_value=(url,{},{"nano-banana-pro"})), \
             patch.object(media,"confirm_image",return_value=False) as confirm, \
             patch.object(httpx.AsyncClient,"post",return_value=result) as post, \
             patch.object(media,"save_image",return_value="/api/v1/files/test/content"):
            await media.external_image(None,None,{},params)
            post.assert_not_called()
            confirm.return_value=True
            await media.external_image(None,None,{},params)
            post.assert_awaited_once_with(url+"/images/generations",json={
                "model":"nano-banana-pro","prompt":"Draw a fox","n":1,"response_format":"b64_json"})
        self.assertEqual(grid.usage_report()["media"][0]["tokens"],150000)

    async def test_mcp_image_meter(self):
        other=AsyncMock()
        fn=self.proxy("generate_image",other)
        params=media.image_params("Draw a fox with Flux 9B")
        with patch.object(media,"mcp_call") as render, \
             patch.object(media,"save_mcp_image",return_value="/api/v1/files/test/content"):
            await fn.tasia_mcp_image(params)
            self.assertEqual(render.await_args.args[3],dict(prompt="Draw a fox",model="flux2-klein-9b"))
            render.side_effect=ValueError("offline")
            with self.assertRaises(ValueError):
                await fn.tasia_mcp_image(params)
        other.assert_not_called()
        self.assertEqual(grid.usage_report()["media"],[dict(kind="image",items=1,tokens=150000)])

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
        conn=dict(url=server["url"],key="fixture",type="openapi",config=dict(enable=True))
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
