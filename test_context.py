import os
import sys
import json
import tempfile
import unittest
from unittest.mock import Mock,patch
import httpx
import grid_client as grid
import tasia_context as ctx
from tasia_economy import Pipe,Policy


class ContextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        private=self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ,TASIA_PRIVATE_DIR=private,TASIA_CHAT_PLAN=grid.CHAT_PLAN))
        enc=Mock(encode_ordinary=list,decode=lambda tokens,errors: "".join(tokens))
        self.enterContext(patch.dict(sys.modules,{"tiktoken":Mock(get_encoding=Mock(return_value=enc))}))
        self.messages=[dict(role="system",content="s"*3904),
                       dict(role="user",content="Remember: my dog is called Max."),
                       dict(role="assistant",content="a"*200),
                       dict(role="user",content="What is my dog called?")]

    def test_summary_retains_facts_and_recent_turns(self):
        history=self.messages[:-1]+[dict(role="user",content=f"question {i}") if i%2==0
                    else dict(role="assistant",content="z"*900) for i in range(60)]+self.messages[-1:]
        before=json.dumps(history)
        compacted,count,changed=grid.prompt_window(history,ctx.INPUT)
        self.assertTrue(changed)
        self.assertEqual(json.dumps(history),before)
        self.assertEqual(compacted[0],history[0])
        self.assertIn("called Max",compacted[1]["content"])
        self.assertEqual(compacted[1]["role"],"user")
        self.assertEqual(compacted[-3:],history[-3:])
        self.assertLess(count,ctx.INPUT)
        self.assertEqual(count,sum(len(m["content"]) for m in compacted))

    def test_current_input_not_silently_truncated(self):
        with self.assertRaisesRegex(ValueError,"No charge"):
            grid.prompt_window([dict(role="user",content="x"*21000)],ctx.INPUT)

    def test_tiny_remaining_budget_still_sends_current_turn(self):
        size=sum(len(m["content"]) for m in (self.messages[0],self.messages[-1]))
        for spare in (0,12,32,64):
            sent,count,changed=grid.prompt_window(self.messages,size+spare)
            self.assertTrue(changed)
            self.assertEqual(sent[0],self.messages[0])
            self.assertTrue(sent[-1]["content"].endswith(self.messages[-1]["content"]))
            self.assertLessEqual(count,size+spare)

    def test_other_provider_context(self):
        self.assertEqual(ctx.input_limit("MAIN.example",4096,1024,False),4096)
        limit=ctx.input_limit("MAIN.example",4096,8192,True)
        self.assertEqual(limit,16384)
        sent,count,changed=grid.prompt_window(self.messages,limit)
        self.assertFalse(changed)
        large=self.messages[:2]+[dict(role="assistant",content="z"*24000)]+self.messages[-1:]
        sent,count,changed=grid.prompt_window(large,limit)
        self.assertTrue(changed)
        self.assertIn("called Max",sent[-1]["content"])
        self.assertLessEqual(count,limit)

    async def test_short_third_turn_and_consent(self):
        v=Pipe.Valves(engine="grid",mode="live")
        alias,mid=ctx.LOCAL_MODEL.split(".",1)
        model=Policy(id=mid,provider=alias,enabled=True,input=1,output=2)
        data=dict(messages=self.messages,max_tokens=1024)
        for used,extra,full in [(2,False,True),(20,False,False),(20,True,True)]:
            policy=grid.revision(v,"regular")+(ctx.LONG_POLICY if extra else "")
            grid.preferences("fixture",(policy,0,0))
            replies=[dict(chat_plan=grid.CHAT_PLAN,completed_today=used,pending_today=0),
                     dict(chat_plan=grid.CHAT_PLAN,free_chat=used<20),dict(state="paid")]
            response=httpx.Response(200,request=httpx.Request("POST","https://fixture.invalid"),
                                    json={"choices":[{"message":{"content":"ok"}}]})
            with patch.object(grid,"gateway",side_effect=replies) as wallet, \
                 patch.object(httpx.AsyncClient,"post",return_value=response) as provider:
                await grid.run_grid(v,"fixture","regular",v.benefits["regular"],model,data,
                                    "https://fixture.invalid",{},None,{"message_id":"test"},None)
                sent=provider.await_args.kwargs["json"]["messages"]
                self.assertEqual(sent==self.messages,full)
                count=sum(len(m["content"]) for m in sent)
                self.assertEqual(count>4096,full)
                self.assertEqual([x.args[1] for x in wallet.await_args_list],["overview","reserve","finish"])
                self.assertEqual(wallet.await_args_list[1].kwargs["prompt_tokens"],count)
                self.assertEqual(wallet.await_args_list[2].kwargs["prompt_tokens"],count)
                self.assertEqual(wallet.await_args_list[1].kwargs["consent"],used==20)
