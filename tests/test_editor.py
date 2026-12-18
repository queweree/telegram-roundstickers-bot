import asyncio
import hmac
import io
import time
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

from aiohttp.test_utils import TestClient, TestServer

from editor import Editor


def signed(user):
    fields = {"user": f'{{"id":{user}}}', "auth_date": str(int(time.time()))}
    key = hmac.digest(b"WebAppData", b"secret", "sha256")
    raw = f"auth_date={fields['auth_date']}\nuser={fields['user']}"
    fields["hash"] = hmac.digest(key, raw.encode(), "sha256").hex()
    return urlencode(fields)


class EditorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.console = self.enterContext(redirect_stdout(io.StringIO()))
        self.preview = self.enterContext(patch("media.preview", return_value=(b"movie", b"")))
        file = SimpleNamespace(
            file_size=6, download_as_bytearray=AsyncMock(return_value=bytearray(b"source"))
        )
        bot = SimpleNamespace(token="secret", get_file=AsyncMock(return_value=file))
        self.submit = AsyncMock(return_value=True)
        packs = SimpleNamespace(
            bot=bot,
            owner_id=42,
            shared=True,
            allowed=lambda uid: uid == 42,
            view=lambda uid: {"number": 1, "title": "Пара", "shared": True},
        )
        self.editor = Editor(packs, self.submit)
        self.addAsyncCleanup(self.editor.cache.close)
        self.editor.url = "https://example.org"
        msg = SimpleNamespace(
            from_user=SimpleNamespace(id=42),
            video_note=SimpleNamespace(file_id="note", duration=4),
            reply_text=AsyncMock(),
        )
        await self.editor.offer(msg)
        self.data = {"clip": next(iter(self.editor.jobs)), "auth": signed(42), "a": 15, "b": 39}
        self.client = await self.enterAsyncContext(TestClient(TestServer(self.editor.site)))

    async def test_access(self):
        for auth in [signed(41), signed(42) + "x", ""]:
            resp = await self.client.post("/preview", json=dict(self.data, auth=auth))
            self.assertEqual(resp.status, 403)
        self.assertEqual(self.console.getvalue(), "")
        resp = await self.client.post("/preview", json=self.data)
        self.assertEqual(await resp.read(), b"movie")
        self.assertEqual(self.console.getvalue().split("] ", 1)[1], "Вы открыли редактор\n")

    async def test_submit(self):
        resp = await self.client.post("/save", json=dict(self.data, b=46))
        self.assertEqual(resp.status, 400)
        self.submit.assert_not_awaited()
        resp = await self.client.post("/save", json=self.data)
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.submit.await_args.args[2::2], (1.5, 2.4))

    async def test_single_webapp_button(self):
        key = self.data["clip"]
        message = self.editor.jobs[key][1]
        rows = message.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual([len(row) for row in rows], [1])
        self.assertEqual(rows[0][0].web_app.url, "https://example.org/?clip=" + key)
        self.assertIsNone(rows[0][0].callback_data)

    async def test_cached_prefetch(self):
        msg = self.editor.jobs[self.data["clip"]][1]
        await asyncio.sleep(0.02)
        self.editor.packs.bot.get_file.assert_awaited_once()
        await self.editor.offer(msg)
        for _ in range(2):
            resp = await self.client.post("/preview", json=self.data)
            self.assertEqual(await resp.read(), b"movie")
        await self.client.post("/save", json=self.data)
        self.assertEqual(self.submit.await_args.kwargs["original"], b"source")
        self.preview.assert_called_once()
        self.editor.packs.bot.get_file.assert_awaited_once()

    async def test_progressive_player(self):
        with patch("editor.STREAM_FROM", 1):
            resp = await self.client.post("/preview", json=dict(self.data, stream=True))
        self.assertEqual(resp.status, 200)
        url = (await resp.json())["url"]
        self.assertNotIn(self.data["clip"], url)
        for index, content in [("0-1", b"mo"), ("2-", b"vie"), ("-2", b"ie")]:
            part = await self.client.get(url, headers={"Range": "bytes=" + index})
            self.assertEqual(part.status, 206)
            self.assertEqual(await part.read(), content)
        self.assertEqual((await self.client.get(url, headers={"Range": "bytes=20-"})).status, 416)
        await self.editor.cache.close()
        self.assertEqual((await self.client.get(url)).status, 410)
        self.assertEqual(len(self.console.getvalue().splitlines()), 1)

    async def test_choices(self):
        base = self.editor.packs.view(42)
        data = dict(self.data, emoji="👩‍💻", title=" Вместе ", base=base)
        for invalid in [
            {"emoji": "xx"},
            {"emoji": "😄🔥"},
            {"title": " "},
            {"title": "x" * 65},
            {"base": {}},
        ]:
            resp = await self.client.post("/save", json={**data, **invalid})
            self.assertEqual(resp.status, 400)
        self.submit.assert_not_awaited()
        self.assertEqual((await self.client.post("/save", json=data)).status, 200)
        self.assertEqual(self.submit.await_args.kwargs["title"], "Вместе")
        self.assertEqual(self.submit.await_args.kwargs["emoji"], "👩‍💻")
