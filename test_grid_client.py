import asyncio
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch, AsyncMock, Mock

import httpx
import grid_client as grid
from tasia_economy import Pipe, Policy


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_stream_refunds_once(self):
        from tasia_media import stream_managed
        os.environ.update(TASIA_CHAT_PLAN=grid.CHAT_PLAN,TASIA_FREE_STREAM_LIMIT="8192")
        class Chunks(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"choices":[{"delta":{"content":"An unfinished stream of text here."}}]}\n\n'
                await asyncio.Event().wait()
        def provider(req):
            self.assertEqual(json.loads(req.content)["max_tokens"],1024)
            return httpx.Response(200,headers={"content-type":"text/event-stream"},stream=Chunks())
        async def pipe(body,__metadata__):
            data={"messages":[{"content":"hi"}],"max_tokens":1024}
            return await grid.run_grid(*self.args[:5],data,*self.args[6:9],__metadata__,None)
        replies=[dict(chat_plan=grid.CHAT_PLAN,completed_today=0,pending_today=0),
                 dict(chat_plan=grid.CHAT_PLAN,free_chat=True),dict(state="void")]
        client=httpx.AsyncClient(transport=httpx.MockTransport(provider))
        with patch.object(grid,"gateway",side_effect=replies) as wallet, \
             patch.object(httpx,"AsyncClient",return_value=client), \
             patch.object(grid,"tariff_tokens",return_value=1):
            it=stream_managed(Mock(pipe=pipe),(),dict(body={"model":"fixture","max_tokens":1024},__metadata__=self.args[9]))
            self.assertIn("choices",await asyncio.wait_for(anext(it),3))
            await it.aclose()
            self.assertEqual([c.args[1] for c in wallet.await_args_list],["overview","reserve","refund"])

    async def test_free_stream_one_reservation_and_no_replay(self):
        from tasia_media import stream_managed
        os.environ.update(TASIA_CHAT_PLAN=grid.CHAT_PLAN,TASIA_FREE_STREAM_LIMIT="8192")
        first="a"*1200
        resume=asyncio.Event()
        class Chunks(httpx.AsyncByteStream):
            async def __aiter__(self):
                for piece in (first,"end"):
                    yield ("data: "+json.dumps({"choices":[{"delta":{"content":piece}}]})+"\n\n").encode()
                    await resume.wait()
                yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        def provider(req):
            payload=json.loads(req.content)
            self.assertTrue(payload["stream"])
            self.assertEqual(payload["max_tokens"],8192)
            return httpx.Response(200,headers={"content-type":"text/event-stream"},stream=Chunks())
        async def pipe(body,__metadata__):
            data={"messages":[{"content":"hi"}],"max_tokens":1024}
            return await grid.run_grid(*self.args[:5],data,*self.args[6:9],__metadata__,None)
        replies=[dict(chat_plan=grid.CHAT_PLAN,completed_today=0,pending_today=0),
                 dict(chat_plan=grid.CHAT_PLAN,free_chat=True),dict(state="paid")]
        client=httpx.AsyncClient(transport=httpx.MockTransport(provider))
        with patch.object(grid,"gateway",side_effect=replies) as wallet, \
             patch.object(httpx,"AsyncClient",return_value=client), \
             patch.object(grid,"tariff_tokens",side_effect=lambda parts,limit:sum(map(len,parts))):
            it=stream_managed(Mock(pipe=pipe),(),dict(body={"model":"fixture"},__metadata__=self.args[9]))
            chunk=await asyncio.wait_for(anext(it),3)
            self.assertEqual(chunk["choices"][0]["delta"]["content"],first)
            self.assertEqual(wallet.await_count,2)
            resume.set()
            self.assertEqual([x["choices"][0]["delta"]["content"] async for x in it],["end"])
            self.assertEqual([c.args[1] for c in wallet.await_args_list],["overview","reserve","finish"])
            self.assertEqual(wallet.await_args_list[1].kwargs["completion_tokens"],8192)
            self.assertEqual(wallet.await_args_list[2].kwargs["completion_tokens"],1203)

    def test_gateway_ignores_limit(self):
        body='data: '+json.dumps({"choices":[{"delta":{"content":"long reply"},"finish_reason":"stop"}]})+'\n\n'
        def stream(text):
            return httpx.Response(200,headers={"content-type":"text/event-stream"},text=text)
        enc=Mock()
        enc.encode_ordinary.side_effect=lambda s:list(s.encode())
        enc.decode.side_effect=lambda ids,errors:bytes(ids).decode(errors=errors)
        with patch.dict("sys.modules",{"tiktoken":Mock(get_encoding=Mock(return_value=enc))}):
            full=stream(body+"data: [DONE]\n")
            self.assertEqual(grid.managed_reply(full,(3,4),True),("long",3,4,False,True))
            with self.assertRaisesRegex(ValueError,"Paid reply"):
                grid.managed_reply(full,(3,4),False)
            with self.assertRaisesRegex(ValueError,"Incomplete"):
                grid.managed_reply(stream(body),(3,4),True)
            with self.assertRaisesRegex(ValueError,"Upstream stream error"):
                grid.managed_reply(stream(body.replace("long reply","Upstream chat service returned an error.")+"data: [DONE]\n"),(3,4),True)
            emoji=stream(body.replace("long reply","abc🐑xyz")+"data: [DONE]\n")
            self.assertEqual(grid.managed_reply(emoji,(3,5),True),("abc",3,3,False,True))

    def test_accounting_guard_blocks_new_holds_not_refunds(self):
        import grid_worker
        ledger=Mock(config={"require_protected_wallets":True})
        ready=dict(locked=True,offline=True,reconciled=True,holds=1)
        with patch.object(grid_worker,"accounting_status") as check:
            for flag in ("locked","offline","reconciled"):
                check.return_value={**ready,flag:False}
                with self.assertRaises(PermissionError):
                    grid_worker.dispatch(ledger,{"action":"reserve"})
            ledger.reserve.assert_not_called()
            grid_worker.dispatch(ledger,dict(action="refund",avatar="resident",request_id="fixture"))
            ledger.finish.assert_called_once_with("resident","fixture",None)
            check.return_value=ready
            grid_worker.dispatch(ledger,{"action":"reserve"})
            ledger.reserve.assert_called_once()

    def test_sse_requires_complete_stream_and_live_usage(self):
        body = 'data: {"choices":[{"index":0,"delta":{"content":"OK"},"finish_reason":"stop"}]}\n\n'
        def stream(text):
            return httpx.Response(200,headers={"content-type":"text/event-stream; charset=utf-8"},text=text)
        with self.assertRaises(ValueError):
            grid.completion(stream(body),[],False)
        with self.assertRaises(ValueError):
            grid.completion(stream(body+"data: [DONE]\n"),[],True)
        usage = 'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":1}}\n\n'
        self.assertEqual(grid.completion(stream(body+usage+"data: [DONE]\n"),[],True),("OK",4,1,False))
        tokenizer = Mock()
        tokenizer.get_encoding.return_value.encode_ordinary.return_value=[1]
        with patch.dict("sys.modules",{"tiktoken":tokenizer}):
            self.assertEqual(grid.completion(stream(body+"data: [DONE]\n"),[],False),("OK",3,1,True))
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        env = patch.dict(os.environ,TASIA_PRIVATE_DIR=private.name,TASIA_ALLOW_LIVE="YES",
                         TASIA_SIMULATION_ONLY="0",TASIA_RESIDENT_ROLLOUT="1")
        env.start()
        self.addCleanup(env.stop)
        self.uid = str(uuid.uuid4())
        self.v = Pipe.Valves(engine="grid", mode="live",treasury=str(uuid.uuid4()))
        self.m = Policy(id="test",enabled=True,input=1,output=2)
        self.args = (self.v,self.uid,"regular",self.v.benefits["regular"],self.m,{"max_tokens":20},
                     "https://provider.invalid",{},None,{"message_id":"message"},None)

    async def test_preview_locked_capped_and_scoped(self):
        os.environ["TASIA_PREVIEW_DAILY"]="2"
        self.assertEqual(grid.preview_limit(self.v),0)
        self.v.mode="simulate"
        self.assertEqual(grid.preview_limit(self.v),0)
        os.environ.update(TASIA_SIMULATION_ONLY="1",TASIA_ALLOW_LIVE="NO")
        self.v.require_uuid_subject=True
        self.assertEqual(grid.preview_limit(self.v),2)
        with patch.object(grid.time,"time",return_value=86400):
            results=await asyncio.gather(*(asyncio.to_thread(grid.preview_remaining,self.uid,2,True)
                                           for _ in range(8)),return_exceptions=True)
            self.assertEqual(sum(isinstance(x,ValueError) for x in results),6)
            self.assertEqual(grid.preview_remaining(self.uid,2),0)
            self.assertEqual(grid.preview_remaining("other",2),2)
        with patch.object(grid.time,"time",return_value=172800):
            self.assertEqual(grid.preview_remaining(self.uid,2),2)
        self.v.mode="live"
        self.assertEqual(grid.preview_limit(self.v),0)

    async def test_daily_plan_requires_fresh_consent_for_overage(self):
        old=grid.revision(self.v,"regular")
        os.environ["TASIA_CHAT_PLAN"]=grid.CHAT_PLAN
        self.assertNotEqual(old,grid.revision(self.v,"regular"))
        self.args[5]["messages"]=[{"content":"fixture"}]
        status=dict(chat_plan=grid.CHAT_PLAN,completed_today=20,pending_today=0,d=0,m=0)
        grid.preferences(self.uid,(old,0,0))
        with patch.object(grid,"tariff_tokens",return_value=1),patch.object(grid,"gateway",return_value=status) as wallet, \
             patch.object(httpx.AsyncClient,"post") as provider:
            with self.assertRaisesRegex(ValueError,"opt in"):
                await grid.run_grid(*self.args)
            provider.assert_not_awaited()
            self.assertEqual(wallet.await_count,1)
        grid.preferences(self.uid,(grid.revision(self.v,"regular"),0,0))
        for used in (19,20):
            response=httpx.Response(200,request=httpx.Request("POST","https://fixture.invalid"),
                                    json={"choices":[{"message":{"content":"ok"}}]})
            replies=[status|dict(completed_today=used),dict(chat_plan=grid.CHAT_PLAN,free_chat=used<20),
                     dict(state="paid",balance=7095121,charged=int(used==20),micros=1000000 if used==20 else 0)]
            with patch.object(grid,"tariff_tokens",side_effect=[3,1]),patch.object(grid,"gateway",side_effect=replies) as wallet, \
                 patch.object(httpx.AsyncClient,"post",return_value=response):
                emit=AsyncMock()
                self.assertEqual(await grid.run_grid(*self.args[:8],emit,*self.args[9:]),"ok")
                text=emit.await_args.args[0]["data"]["description"]
                self.assertIn("👑 7.095121 Agi (7,095,121 Doritos)",text)
                self.assertNotIn("free 0",text)
                self.assertIn("No charge" if used<20 else "debited 1 Doritos",text)
                self.assertEqual(wallet.await_args_list[1].kwargs["consent"],used==20)
                self.assertEqual(wallet.await_args_list[2].kwargs["completion_tokens"],1)

    def test_scoped_consent(self):
        rev = grid.revision(self.v,"regular")
        self.assertEqual(grid.preferences(self.uid),("",0,0))
        grid.preferences(self.uid,(rev,5,10))
        self.assertEqual(grid.preferences(self.uid),(rev,5,10))
        self.assertEqual(grid.preferences(str(uuid.uuid4())),("",0,0))
        self.v.currency = "other"
        self.assertNotEqual(rev,grid.revision(self.v,"regular"))

    async def test_simulation_report_scope_totals_and_duplicates(self):
        other = str(uuid.uuid4())
        def save(i):
            grid.record_usage(str(i), self.uid if i%2 else other, "MAIN.test",
                              bool(i%2), 8, 2, 1, 1500, "I$")
        await asyncio.gather(*(asyncio.to_thread(save,i%10) for i in range(20)))
        report = grid.usage_report()
        self.assertEqual(len(report["recent"]),10)
        self.assertEqual(len(report["totals"]),2)
        self.assertEqual({row["avatar"] for row in report["recent"]},{self.uid,other})
        personal = grid.usage_report(self.uid)
        self.assertEqual(personal["totals"],[dict(source="estimated",currency="I$",calls=5,
            prompt_tokens=40,completion_tokens=10,free_tokens=5,micros=7500)])
        self.assertTrue(all("avatar" not in row for row in personal["recent"]))
        self.assertEqual(grid.usage_report(str(uuid.uuid4()))["recent"],[])

    async def test_completed_simulations_only(self):
        self.v.mode="simulate"
        def reply(data):
            return httpx.Response(200,request=httpx.Request("POST","https://fixture.invalid"),json=data)
        result={"choices":[{"message":{"content":"private answer"}}]}
        responses=[reply(result|{"usage":{"prompt_tokens":4,"completion_tokens":2}}),
                   reply(result),reply({"error":"broken"})]
        tokenizer=Mock()
        tokenizer.get_encoding.return_value.encode_ordinary.return_value=[42]
        with patch.dict("sys.modules",{"tiktoken":tokenizer}), \
             patch.object(grid,"gateway",return_value=dict(balance=10,d=0,m=0)) as wallet, \
             patch.object(httpx.AsyncClient,"post",side_effect=responses):
            await grid.run_grid(*self.args)
            await grid.run_grid(*self.args)
            with self.assertRaises(ValueError):
                await grid.run_grid(*self.args)
            self.assertTrue(all(call.args[1]=="overview" for call in wallet.await_args_list))
        report=grid.usage_report(self.uid)
        self.assertEqual(len(report["recent"]),2)
        self.assertEqual({r["source"]:r["micros"] for r in report["totals"]},
                         {"provider":8000,"estimated":5000})
        self.assertNotIn("private answer",json.dumps(report))

    def test_membership_filters(self):
        b = self.v.benefits["regular"]
        b.models = ["MAIN.te*"]
        self.assertTrue(grid.allowed(self.m,b,set()))
        self.m.group = "paid"
        self.assertFalse(grid.allowed(self.m,b,set()))
        self.assertTrue(grid.allowed(self.m,b,{"paid"}))
        self.m.enabled = False
        self.assertFalse(grid.allowed(self.m,b,{"paid"}))

    async def test_no_write_when_locked(self):
        for action in ("reserve","finish","refund","recover"):
            with patch.dict(os.environ,TASIA_SIMULATION_ONLY="1"), self.assertRaises(ValueError):
                await grid.gateway(self.v,action)

    async def test_failed_or_interrupted_provider_refunds(self):
        for failure in (httpx.ReadTimeout("timeout"),asyncio.CancelledError()):
            gateway = AsyncMock(side_effect=[{"held":1},{"state":"void"}])
            with patch.object(grid,"gateway",gateway), patch.object(httpx.AsyncClient,"post",side_effect=failure):
                with self.assertRaises((ValueError,asyncio.CancelledError)):
                    await grid.run_grid(*self.args)
            self.assertEqual([x.args[1] for x in gateway.await_args_list],["reserve","refund"])
            self.assertEqual(len({x.kwargs["request_id"] for x in gateway.await_args_list}),1)

    async def test_no_generation_on_duplicate_or_db_failure(self):
        for result in ({"duplicate":True},ConnectionError()):
            with patch.object(grid,"gateway",side_effect=[result]), patch.object(httpx.AsyncClient,"post") as provider:
                with self.assertRaises((ValueError,ConnectionError)):
                    await grid.run_grid(*self.args)
                provider.assert_not_awaited()

    async def test_ambiguous_finish_retries_same_id_without_refund(self):
        gateway = AsyncMock(side_effect=[{"held":1},ConnectionError(),{"state":"paid"}])
        response = httpx.Response(200,request=httpx.Request("POST","https://provider.invalid"),
                                  json={"choices":[{"message":{"content":"ok"}}],
                                        "usage":{"prompt_tokens":4,"completion_tokens":2}})
        with patch.object(grid,"gateway",gateway),patch.object(httpx.AsyncClient,"post",return_value=response):
            self.assertEqual(await grid.run_grid(*self.args),"ok")
        self.assertEqual([x.args[1] for x in gateway.await_args_list],["reserve","finish","finish"])
        self.assertEqual(len({x.kwargs["request_id"] for x in gateway.await_args_list}),1)
