import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path
from urllib.parse import parse_qsl, quote

import httpx
from aiohttp import web
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.error import TelegramError

from activity import log_action
from media import STREAM_FROM, PreviewCache
from packs import ChoiceError, validate_choices


def verify(raw, token, owner):
    try:
        fields = dict(parse_qsl(raw, strict_parsing=True, max_num_fields=40))
        signature = fields.pop("hash")
        key = hmac.digest(b"WebAppData", token.encode(), hashlib.sha256)
        body = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        return (
            hmac.compare_digest(signature, hmac.digest(key, body.encode(), "sha256").hex())
            and -60 <= time.time() - int(fields["auth_date"]) <= 1800
            and json.loads(fields["user"])["id"] == owner
        )
    except (ValueError, KeyError, TypeError):
        return False


class Editor:
    def __init__(self, packs, submit):
        self.packs = packs
        self.submit = submit
        self.cache = PreviewCache(packs.bot)
        self.jobs = {}
        self.busy = set()
        self.tunnel = None
        self.worker = None
        self.ready = asyncio.Event()
        self.url = ""
        self.site = web.Application(client_max_size=16384)
        self.site.router.add_get("/", self.page)
        self.site.router.add_get("/media/{ticket:[A-Za-z0-9_-]+}", self.cache.media)
        self.site.router.add_post("/{action:preview|save}", self.request)

    async def page(self, request):
        response = web.FileResponse(
            Path(__file__).with_name("editor.html"),
            headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-cache"},
        )
        response.enable_compression()
        return response

    async def offer(self, message):
        self.cache.prepare(message)
        now = time.monotonic()
        self.jobs = {k: v for k, v in self.jobs.items() if v[0] > now}
        if len(self.jobs) >= 500:
            del self.jobs[next(iter(self.jobs))]
        key = secrets.token_urlsafe(24)
        self.jobs[key] = (now + 1800, message)
        status = None
        if not self.url:
            status = await message.reply_text("Подключаю редактор…")
            try:
                await asyncio.wait_for(self.ready.wait(), 45)
            except TimeoutError:
                await status.edit_text("Редактор пока недоступен. Ответь /edit на кружочек чуть позже.")
                return
        send = status.edit_text if status else message.reply_text
        await send(
            "Выбери фрагмент до 3 секунд. Ссылка действует 30 минут.",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "✂️ Обрезать кружочек", web_app=WebAppInfo(self.url + "/?clip=" + key)
                        )
                    ]
                ]
            ),
        )

    async def request(self, request):
        try:
            data = await request.json()
        except ValueError:
            raise web.HTTPBadRequest()
        if not isinstance(data, dict):
            raise web.HTTPBadRequest()
        key = str(data.get("clip"))
        expiry, msg = self.jobs.get(key, (0, None))
        if not msg or expiry < time.monotonic():
            raise web.HTTPGone()
        if not verify(str(data.get("auth")), self.packs.bot.token, msg.from_user.id):
            raise web.HTTPForbidden()
        if not self.packs.allowed(msg.from_user.id):
            raise web.HTTPForbidden()
        saving = request.match_info["action"] == "save"
        if saving and key in self.busy:
            raise web.HTTPConflict()
        if saving:
            self.busy.add(key)
        try:
            if not saving:
                movie = await self.cache.get(msg)
                pack = self.packs.view(msg.from_user.id)
                log_action(self.packs, msg.from_user, "editor")
                headers = {
                    "Cache-Control": "private, no-store",
                    "X-Pack": quote(json.dumps(pack, ensure_ascii=False)),
                }
                if data.get("stream") and len(movie.mp4) >= STREAM_FROM:
                    return web.json_response(
                        {
                            "url": "/media/" + movie.ticket,
                            "strip": base64.b64encode(movie.strip).decode(),
                        },
                        headers=headers,
                    )
                return web.Response(body=movie.mp4, content_type="video/mp4", headers=headers)
            a, b = data.get("a"), data.get("b")
            if type(a) is not int or type(b) is not int or not (0 <= a < b <= 600 and b - a <= 30):
                raise web.HTTPBadRequest()
            emoji = data.get("emoji")
            title = validate_choices(emoji, data.get("title"))
            base = data.get("base")
            if title and base != self.packs.view(msg.from_user.id):
                raise ChoiceError("Название уже изменилось. Открой редактор заново через /edit.")
            movie = await self.cache.get(msg)
            ok = await self.submit(
                msg,
                msg.video_note,
                a / 10,
                self.packs,
                (b - a) / 10,
                original=movie.original,
                emoji=emoji,
                title=title,
                base=base,
            )
            if not ok:
                raise web.HTTPUnprocessableEntity()
            return web.json_response({"ok": True})
        except ChoiceError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except (TelegramError, subprocess.SubprocessError):
            raise web.HTTPBadGateway()
        finally:
            if saving:
                self.busy.discard(key)

    async def start(self):
        self.runner = web.AppRunner(self.site, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", int(os.getenv("EDITOR_PORT", "8791"))).start()
        self.url = os.getenv("EDITOR_URL", "").rstrip("/")
        if self.url:
            if not self.url.startswith("https://"):
                raise ValueError("Для редактора нужен адрес HTTPS.")
            return
        self.worker = asyncio.create_task(self.reconnect())

    async def reachable(self, address):
        expected = Path(__file__).with_name("editor.html").read_bytes()
        async with httpx.AsyncClient(timeout=12, headers={"User-Agent": "Mozilla/5.0"}) as client:
            for delay in (1, 2, 4):
                await asyncio.sleep(delay)
                if self.tunnel.returncode is not None:
                    return False
                try:
                    page = await client.get(address + "/")
                    if page.status_code == 200 and page.content == expected:
                        return True
                except httpx.HTTPError:
                    pass
                print("Жду доступности страницы редактора…", flush=True)
        return False

    async def reconnect(self):
        port = self.runner.addresses[0][1]
        while True:
            try:
                hosts = Path(__file__).with_name("editor_hosts").resolve()
                self.tunnel = await asyncio.create_subprocess_exec(
                    "ssh",
                    "-F",
                    "/dev/null",
                    "-T",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "IdentityAgent=none",
                    "-o",
                    "IdentityFile=none",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    "-o",
                    f'UserKnownHostsFile="{hosts}"',
                    "-o",
                    "ConnectTimeout=10",
                    "-o",
                    "ServerAliveInterval=20",
                    "-o",
                    "ServerAliveCountMax=3",
                    "-o",
                    "ExitOnForwardFailure=yes",
                    "-R",
                    f"80:127.0.0.1:{port}",
                    "nokey@localhost.run",
                    stdin=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.STDOUT,
                    stdout=asyncio.subprocess.PIPE,
                )
                while True:
                    line = await asyncio.wait_for(
                        self.tunnel.stdout.readline(), None if self.url else 30
                    )
                    if not line:
                        break
                    match = re.search(rb"https://[a-z0-9.-]+[.]lhr[.]life", line)
                    if not match or match[0].decode() == self.url:
                        continue
                    self.url = ""
                    self.ready.clear()
                    address = match[0].decode()
                    if not await self.reachable(address):
                        break
                    self.url = address
                    self.ready.set()
                    print("Редактор доступен. Пришли кружочек или ответь /edit на старый.", flush=True)
            except (TimeoutError, OSError) as exc:
                print("Ошибка туннеля", type(exc).__name__, flush=True)
            finally:
                self.url = ""
                self.ready.clear()
                if self.tunnel and self.tunnel.returncode is None:
                    try:
                        self.tunnel.terminate()
                        await asyncio.wait_for(self.tunnel.wait(), 4)
                    except TimeoutError:
                        self.tunnel.kill()
                        await self.tunnel.wait()
                    except ProcessLookupError:
                        pass
            print("Редактор отключился. Повторяю подключение через 5 секунд.", flush=True)
            await asyncio.sleep(5)

    async def close(self):
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        await self.runner.cleanup()
        await self.cache.close()
