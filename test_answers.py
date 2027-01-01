import os
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch

import grid_client as grid
import tasia_answers as answers
from tasia_economy import Pipe
from tasia_media import media_pipe


class Answers(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,TASIA_PROXY_SERVER="fixture",TASIA_MEDIA_RATE="750",
                                     TASIA_CHAT_PLAN=grid.CHAT_PLAN))
        self.uid=str(uuid.uuid4())
        self.user=SimpleNamespace(model_dump=lambda:dict(id="user",role="user",email=self.uid+"@grid.example",
            oauth={"oidc":{"sub":self.uid}}))
        self.v=Pipe.Valves(engine="grid",mode="live",models_json='[{"id":"test","enabled":true,"input":0.25,"output":0.75}]')
        self.module=SimpleNamespace(pipe=AsyncMock(return_value="text"),valves=self.v)
        self.meta=dict(session_id="fixture",message_id="message",chat_id="chat",user_id="user")
        self.gateway=self.enterContext(patch.object(grid,"gateway",return_value={
            "balance":87654,"chat_plan":grid.CHAT_PLAN,"completed_today":12,"pending_today":2}))
        self.enterContext(patch.object(grid,"membership",return_value=("regular",self.v.benefits["regular"],set())))
        self.notify=self.enterContext(patch.object(answers,"notify"))

    async def ask(self,text):
        fn=media_pipe(self.module,"tasia_economy",self.user,self.meta)
        return await fn(body={"model":"tasia_economy.MAIN.test","messages":[{"role":"user","content":text}]})

    async def test_prices_are_free_and_follow_settings(self):
        for s in ("How much does an image cost?","How much does a song cost?","Ile kosztuje obrazek?","how much cost"):
            self.assertIn("112.50 Doritos",await self.ask(s))
        self.assertIn("112.50 Doritos",await self.ask("How many Doritos does an image cost?"))
        with patch.dict(os.environ,TASIA_MEDIA_RATE="1000"):
            self.assertIn("150.00 Doritos",await self.ask("Price of a song"))
        rates=await self.ask("How much does this model cost?")
        self.assertIn("0.25 Doritos input",rates)
        self.assertIn("0.75 Doritos output",rates)
        self.gateway.assert_not_called()
        self.module.pipe.assert_not_called()

    async def test_private_lookup(self):
        self.assertIn("6 of 20",await self.ask("How many free chats do I have left?"))
        self.gateway.assert_awaited_once_with(self.v,"overview",avatar=self.uid)
        reply=await self.ask("What's my balance?")
        self.assertNotIn("87,654",reply)
        self.notify.assert_awaited_once_with(self.meta,"Available I-Grid balance: 🐑 8.7654 Sheepies (87,654 Doritos)")
        self.assertEqual(answers.question("How many Doritos do I have?"),"balance")
        self.assertEqual(self.gateway.await_count,2)
        self.module.pipe.assert_not_called()

    async def test_denominations(self):
        self.assertIn("1 Agi = 100 Sheepies = 10,000 Bags = 1,000,000 Doritos",await self.ask("List denominations"))
        self.assertIn("12.5 Sheepies",await self.ask("125,000 Doritos in Sheepies"))
        self.assertIn("1 Agi = 10,000 Bags",await self.ask("How many Bags in one Agi?"))
        self.assertIn("1.125 Bags",await self.ask("How much does an image cost?"))
        self.gateway.assert_not_called()
        self.module.pipe.assert_not_called()

    async def test_live_status(self):
        with patch.object(grid,"authorize") as authorize:
            answer=await self.ask("Is this still a simulation?")
            authorize.assert_called_once_with(self.v)
        self.assertIn("Billing is live",answer)
        self.assertIn("Doritos",answer)
        self.gateway.assert_not_called()
        self.module.pipe.assert_not_called()

    async def test_fail_closed(self):
        self.meta["chat_id"]="channel:room"
        await self.ask("What is my balance?")
        self.meta["chat_id"]="chat"
        self.meta["user_id"]="other"
        await self.ask("What is my balance?")
        self.meta["user_id"]="user"
        self.uid=str(uuid.uuid4())
        self.user=SimpleNamespace(model_dump=lambda:dict(id="user",role="user",email=self.uid+"@grid.example"))
        await self.ask("What is my balance?")
        self.gateway.assert_not_called()
        self.notify.assert_not_called()
        self.module.pipe.assert_not_called()

    async def test_unavailable_does_not_spend_a_chat(self):
        self.gateway.side_effect=TimeoutError()
        self.assertIn("free",await self.ask("How many free chats do I have left?"))
        self.module.pipe.assert_not_called()

    def test_normal_questions(self):
        for s in ("How much does a car cost?", "What is balance in art?", "What is Alice's balance?",
                  "How much does a picture frame cost?", "Draw a song cover", "Write a song about prices"):
            self.assertIsNone(answers.question(s))

    def test_browser_envelopes(self):
        question={"role":"user","content":"How much does an image cost?"}
        ordinary={"role":"user","content":"Tell me a story."}
        for key in ("user_message","parent_message"):
            self.assertEqual(answers.incoming({key:question,"messages":[],"stream":True}),"media")
            self.assertIsNone(answers.incoming({key:ordinary,"messages":[question]}))
        parts=[{"type":"text","text":"How much does"},{"type":"input_text","text":"an image cost?"}]
        self.assertEqual(answers.incoming({"messages":[dict(question,content=parts)]}),"media")
        for data in ({},{"messages":[question,ordinary]},{"user_message":dict(question,role="assistant")},
                     {"messages":[question],"automation_id":"fixture"},{"messages":[question],"assistant_message_id":"fixture"}):
            self.assertIsNone(answers.incoming(data))
