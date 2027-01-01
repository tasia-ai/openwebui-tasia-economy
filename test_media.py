import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import grid_client as grid
import tasia_media as media


class MediaTests(unittest.IsolatedAsyncioTestCase):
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
