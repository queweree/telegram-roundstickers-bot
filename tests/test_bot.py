import asyncio
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from telegram import Bot, Update
from telegram.error import BadRequest
from telegram.request import BaseRequest
from telethon import functions, types

from bot import handle
from packs import ChoiceError, Packs
from settings import Settings
from tests.test_video import make_note


class BotAPI(BaseRequest):
    """Use the real Bot API serializer and deserializer without a network connection."""

    read_timeout = 5

    def __init__(self):
        self.packs = {}
        self.calls = []
        self.uploads = []
        self.download = b""
        self.error = None

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    def add(self, name):
        items = self.packs.setdefault(name, [])
        items.append(
            {
                "file_id": f"file-{len(items)}",
                "file_unique_id": f"id-{len(items)}",
                "type": "regular",
                "width": 512,
                "height": 512,
                "is_animated": False,
                "is_video": True,
                "set_name": name,
            }
        )

    async def do_request(self, url, method, request_data=None, **kwargs):
        endpoint = url.rsplit("/", 1)[-1]
        params = request_data.parameters if request_data else {}
        self.calls.append((endpoint, params))
        name = params.get("name")
        if endpoint == "getMe":
            result = {"id": 502, "is_bot": True, "username": "SampleBot", "first_name": "Test"}
        elif endpoint == "getStickerSet":
            if name not in self.packs:
                return (
                    400,
                    b'{"ok":false,"error_code":400,"description":"Bad Request: STICKERSET_INVALID"}',
                )
            result = {
                "name": name,
                "title": "test",
                "sticker_type": "regular",
                "stickers": self.packs[name],
            }
        elif endpoint in ("createNewStickerSet", "addStickerToSet"):
            if self.error:
                return 400, json.dumps(
                    {"ok": False, "error_code": 400, "description": self.error}
                ).encode()
            if endpoint == "createNewStickerSet":
                assert name not in self.packs
                item = params["stickers"][0]
            else:
                assert name in self.packs
                item = params["sticker"]
            assert item["format"] == "video" and item["emoji_list"]
            assert item["sticker"].startswith("attach://")
            part = request_data.multipart_data[item["sticker"].split("//")[1]]
            assert part[0] == "sticker.webm" and part[2] == "video/webm"
            self.uploads.append(part[1])
            self.add(name)
            result = True
        elif endpoint in ("setStickerSetTitle", "setStickerEmojiList"):
            result = True
        elif endpoint == "getFile":
            result = {"file_path": "note.mp4", "file_id": "file", "file_unique_id": "source"}
        elif endpoint == "note.mp4":
            return 200, self.download
        elif endpoint in ("editMessageText", "sendMessage", "sendSticker"):
            result = {
                "message_id": 88,
                "date": 12345,
                "chat": {"id": params["chat_id"], "type": "private"},
            }
        else:
            raise AssertionError(endpoint)
        return 200, json.dumps({"ok": True, "result": result}).encode()


class Account:
    def __init__(self, api):
        self.api = api
        self.requests = []

    async def upload_file(self, data, file_name):
        return types.InputFile(id=22, parts=1, name=file_name, md5_checksum="abc")

    async def __call__(self, request):
        bytes(request)  # Ensure the actual Telegram schema can encode the request.
        self.requests.append(request)
        if isinstance(request, functions.messages.UploadMediaRequest):
            assert request.media.mime_type == "video/webm"
            assert isinstance(request.peer, types.InputPeerSelf)
            doc = types.Document(1, 2, b"file", None, "video/webm", 100, 4, [])
            return types.MessageMediaDocument(document=doc)
        if isinstance(request, functions.messages.GetStickerSetRequest):
            return SimpleNamespace(
                documents=[types.Document(1, 2, b"file", None, "video/webm", 100, 4, [])]
            )
        if isinstance(
            request,
            (functions.stickers.RenameStickerSetRequest, functions.stickers.ChangeStickerRequest),
        ):
            return
        if isinstance(request, functions.stickers.CreateStickerSetRequest):
            assert isinstance(request.user_id, types.InputUserSelf)
            assert request.software is None
            self.api.add(request.short_name)
        elif isinstance(request, functions.stickers.AddStickerToSetRequest):
            self.api.add(request.stickerset.short_name)
        else:
            raise TypeError(type(request))


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.console = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, {"PTB_TIMEDELTA": "1"}))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "packs.sqlite"
        self.api = BotAPI()
        self.bot = await self.enterAsyncContext(Bot("502:dummy", request=self.api))
        self.packs = self.open_packs()

    def open_packs(self, *args):
        packs = Packs(self.path, self.bot, *args)
        self.addCleanup(packs.db.close)
        return packs

    async def send(self, user_id, **kwargs):
        message = {
            "message_id": 100,
            "date": 12345,
            "chat": {"id": user_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Private Name"},
            **kwargs,
        }
        update = Update.de_json({"message": message, "update_id": 10}, self.bot)
        context = SimpleNamespace(bot_data={"packs": self.packs})
        await handle(update, context)

    async def test_real_conversion_and_bot_requests(self):
        path = self.path.with_name("src.mp4")
        await asyncio.to_thread(make_note, path)
        self.api.download = path.read_bytes()
        await self.send(
            10, video_note={"file_id": "file", "file_unique_id": "source", "length": 384, "duration": 1}
        )
        self.assertEqual(len(self.api.uploads), 1)
        self.assertTrue(self.api.uploads[0].startswith(b"\x1aE\xdf\xa3"))
        create = next(p for m, p in self.api.calls if m == "createNewStickerSet")
        self.assertEqual(create["title"], "Кружочки")
        self.assertRegex(create["name"], r"^v[0-9a-f]{24}_by_SampleBot$")
        self.assertEqual(self.api.calls[-1][0], "sendSticker")
        self.assertEqual(self.api.calls[-1][1]["sticker"], "file-0")
        self.assertIn("отправка кружочка", self.console.getvalue())
        self.assertIn("добавление стикера", self.console.getvalue())
        await self.send(10, text="/pack")
        self.assertIn(create["name"], str(self.api.calls[-1][1]["reply_markup"]))

    async def test_terminal_actions(self):
        self.packs = self.open_packs(Account(self.api), 10, True)
        code = self.packs.invite().split("start=")[1]
        await self.send(11, text="/start " + code)
        await self.send(10, text="/edit")
        partner = {"id": 11, "username": "Sample_Partner", "is_bot": False, "first_name": "Test"}
        await self.send(11, text="/pack@SampleBot", **{"from": partner})
        await self.send(10, text="/clip 1 2")
        await self.send(10, text="/invite")
        await self.send(10, text="private chat text")
        await self.send(11, text="/unknown")
        await self.send(12, text="/edit")
        lines = self.console.getvalue().splitlines()
        self.assertEqual(len(lines), 5)
        for line in lines:
            self.assertRegex(line, r"^\[\d\d:\d\d:\d\d\] ")
        self.assertEqual(
            [line[11:] for line in lines],
            [
                "Участница использовала /start",
                "Вы использовали /edit",
                "@Sample_Partner использовала /pack",
                "Вы использовали /clip",
                "Вы использовали /invite",
            ],
        )
        self.assertNotIn(code, self.console.getvalue())

    async def test_shared(self):
        client = Account(self.api)
        private = await self.open_packs(client, 10).add(10, "private", 0, b"video")
        self.packs = self.open_packs(client, 10, True)
        self.assertFalse(self.packs.allowed(11))
        code = self.packs.invite().split("start=")[1]
        for uid, attempt in [(12, "pair"), (11, code), (13, code)]:
            await self.send(uid, text="/start " + attempt)
        self.assertIsNone(self.packs.invite())
        one = await self.packs.add(11, "first", 0, b"first")
        two = await self.packs.add(10, "second", 0, b"second")
        self.assertEqual(one.pack, two.pack)
        self.assertNotEqual(private.pack.name, one.pack.name)
        self.assertNotIn("_by_", one.pack.name)
        again = self.open_packs(client, 10, True)
        self.assertEqual(again.list_for(11), [two.pack])
        for uid in (12, 13):
            with self.assertRaises(PermissionError):
                await again.add(uid, "other", 0, b"other")

    async def test_personal_mode(self):
        account = Account(self.api)
        self.packs = self.open_packs(account, 10)
        await self.send(11, text="/pack")
        self.assertEqual(self.api.calls, [("getMe", {})])
        with self.assertRaises(PermissionError):
            await self.packs.add(11, "clip", 0, b"clip")
        first = await self.packs.add(10, "clip", 0, b"clip")
        self.assertRegex(first.pack.name, r"^v[0-9a-f]{24}$")
        self.assertEqual(first.pack.title, "Кружочки")
        second = await self.packs.add(10, "clip", 7, b"clip2")
        self.assertEqual(first.pack, second.pack)
        self.assertEqual(second.file_id, "file-1")
        self.assertEqual(len(account.requests), 4)
        self.assertFalse(self.api.uploads)

    async def test_restart_duplicate_and_multiple_users(self):
        first = await self.packs.add(10, "clip", 0, b"video")
        self.packs.db.close()
        packs = self.open_packs()
        repeated = await packs.add(10, "clip", 0, b"video")
        self.assertTrue(repeated.duplicate)
        self.assertEqual(len(self.api.uploads), 1)
        second = await packs.add(10, "clip", 3, b"clip2")
        self.assertEqual(second.pack, first.pack)
        self.assertEqual(second.file_id, "file-1")
        other = await packs.add(11, "clip", 0, b"clip3")
        self.assertNotEqual(other.pack, first.pack)
        self.assertEqual(packs.list_for(10), [first.pack])

    async def test_full_and_deleted(self):
        first = await self.packs.add(10, "file", 0, b"clip")
        with patch("packs.LIMIT", 1):
            second = await self.packs.add(10, "file2", 0, b"clip")
        self.assertNotEqual(first.pack.name, second.pack.name)
        self.assertEqual(second.pack.title, "Кружочки 2")
        del self.api.packs[second.pack.name]
        third = await self.packs.add(10, "file3", 0, b"clip")
        self.assertEqual(third.pack.number, 3)
        self.assertEqual(self.packs.list_for(10), [third.pack, first.pack])

    async def test_rejection_does_not_create_new_pack(self):
        await self.packs.add(10, "file", 0, b"clip")
        self.api.error = "Bad Request: STICKER_VIDEO_NOWEBM"
        with self.assertRaises(BadRequest):
            await self.packs.add(10, "file", 1, b"clip")
        self.assertEqual(len(self.packs.list_for(10)), 1)

    async def test_validate_clip_and_size_before_download(self):
        await self.send(10, text="/clip 8")
        await self.send(
            10,
            video_note={
                "file_id": "file",
                "file_unique_id": "source",
                "length": 384,
                "duration": 1,
                "file_size": 22_000_000,
            },
        )
        self.assertEqual([m for m, p in self.api.calls], ["getMe", "sendMessage", "sendMessage"])

    def test_bad_account_config_doesnt_fall_back_to_bot(self):
        with self.assertRaises(ValueError):
            Settings.parse({"BOT_TOKEN": "502:abc", "PACK_MODE": "personal"})
        self.assertNotIn("secret", repr(Settings.parse({"BOT_TOKEN": "502:secret"})))

    async def test_emoji_and_title_bot(self):
        pack = (await self.packs.add(10, "a", 0, b"video", title="Звёзды", emoji="🌟")).pack
        create = next(p for m, p in self.api.calls if m == "createNewStickerSet")
        self.assertEqual(create["stickers"][0]["emoji_list"], ["🌟"])
        self.assertEqual(create["title"], "Звёзды")
        added = await self.packs.add(10, "b", 0, b"2", title="Лето", emoji="🥰")
        self.assertEqual(added.pack.name, pack.name)
        self.assertEqual(self.open_packs().list_for(10)[0].title, "Лето")
        self.assertTrue(
            any(m == "setStickerSetTitle" and p["title"] == "Лето" for m, p in self.api.calls)
        )
        self.assertTrue(
            any(
                m == "addStickerToSet" and p["sticker"]["emoji_list"] == ["🥰"]
                for m, p in self.api.calls
            )
        )
        dup = await self.packs.add(10, "b", 0, b"2", emoji="👀")
        self.assertTrue(dup.duplicate)
        self.assertEqual(self.api.calls[-1][0], "setStickerEmojiList")
        self.assertEqual(len(self.api.uploads), 2)

    async def test_shared_choices_and_stale_editor(self):
        account = Account(self.api)
        packs = self.open_packs(account, 10, True)
        token = packs.invite().split("=")[1]
        packs.join(SimpleNamespace(id=11, is_bot=False), token)
        first = await packs.add(10, "a", 0, b"clip", title="Наши", emoji="🫶")
        created = account.requests[-1]
        self.assertEqual((created.title, created.stickers[0].emoji), ("Наши", "🫶"))
        snapshot = packs.view(10)
        second = await packs.add(11, "b", 0, b"clip2", title="Котики", emoji="😻", base=packs.view(11))
        self.assertEqual(first.pack.name, second.pack.name)
        self.assertEqual(account.requests[-1].sticker.emoji, "😻")
        self.assertEqual(packs.view(10)["title"], "Котики")
        self.assertTrue(
            any(
                isinstance(r, functions.stickers.RenameStickerSetRequest) and r.title == "Котики"
                for r in account.requests
            )
        )
        with self.assertRaises(ChoiceError):
            await packs.add(10, "c", 0, b"clip3", title="Другое", base=snapshot)
        other = self.open_packs(account, 10, True)
        dup = await other.add(11, "b", 0, b"clip2", emoji="🥰")
        self.assertTrue(dup.duplicate)
        self.assertEqual(account.requests[-1].emoji, "🥰")
        self.assertEqual(len(self.api.packs[second.pack.name]), 2)
