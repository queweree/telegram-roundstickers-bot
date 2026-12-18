"""Short-lived previews. Source videos only leave memory for local FFmpeg work."""

import asyncio
import secrets
from collections import OrderedDict
from dataclasses import dataclass

from aiohttp import web

from video import preview

TTL = 300
MAX_ITEMS = 3
MAX_SOURCE = 20 * 1024 * 1024
STREAM_FROM = 160 * 1024


@dataclass
class Clip:
    original: bytearray
    mp4: bytes
    strip: bytes
    ticket: str


class PreviewCache:
    def __init__(self, bot):
        self.bot = bot
        self.entries = OrderedDict()
        self.slots = asyncio.Semaphore(2)

    async def _load(self, note):
        async with self.slots:
            remote = await self.bot.get_file(note.file_id)
            if (remote.file_size or 0) > MAX_SOURCE:
                raise web.HTTPRequestEntityTooLarge(max_size=MAX_SOURCE, actual_size=remote.file_size)
            source = await remote.download_as_bytearray(read_timeout=60)
            mp4, strip = await asyncio.to_thread(preview, source, note.duration)
            return Clip(source, mp4, strip, secrets.token_urlsafe(32))

    def _drop(self, key):
        if item := self.entries.pop(key, None):
            task, timer = item
            timer.cancel()
            if not task.done():
                task.cancel()

    def prepare(self, msg):
        # Start as soon as the bot receives a note. /edit and the WebView join the same task.
        key = (msg.from_user.id, msg.video_note.file_id)
        existing = self.entries.pop(key, None)
        if existing:
            task, timer = existing
            timer.cancel()
        else:
            if len(self.entries) >= MAX_ITEMS:
                self._drop(next(iter(self.entries)))
            task = asyncio.create_task(self._load(msg.video_note))

            def finished(done):
                # Observe failures even if nobody opened the editor. A later request retries.
                if done.cancelled() or done.exception() is not None:
                    entry = self.entries.get(key)
                    if entry and entry[0] is done:
                        self._drop(key)

            task.add_done_callback(finished)
        timer = asyncio.get_running_loop().call_later(TTL, self._drop, key)
        self.entries[key] = (task, timer)
        return task

    async def get(self, msg):
        task = self.prepare(msg)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                raise web.HTTPServiceUnavailable()
            raise

    async def media(self, request):
        # The signed POST gives the native player an unguessable temporary URL.
        # No bot file IDs, initData or user identifiers go into URLs.
        ticket = request.match_info["ticket"]
        for task, _ in self.entries.values():
            if not task.done() or task.cancelled() or task.exception():
                continue
            item = task.result()
            if secrets.compare_digest(item.ticket, ticket):
                return video_range(request, item.mp4)
        raise web.HTTPGone()

    async def close(self):
        tasks = [task for task, _ in self.entries.values()]
        for key in list(self.entries):
            self._drop(key)
        await asyncio.gather(*tasks, return_exceptions=True)


def video_range(request, mp4):
    total = len(mp4)
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store"}
    if "Range" not in request.headers:
        return web.Response(body=mp4, content_type="video/mp4", headers=headers)
    try:
        start, stop, _ = request.http_range.indices(total)
        if stop <= start:
            raise ValueError
    except ValueError:
        raise web.HTTPRequestRangeNotSatisfiable(headers={"Content-Range": f"bytes */{total}"})
    headers["Content-Range"] = f"bytes {start}-{stop - 1}/{total}"
    return web.Response(status=206, body=mp4[start:stop], content_type="video/mp4", headers=headers)
