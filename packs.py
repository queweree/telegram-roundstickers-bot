"""Publish sticker packs via the Bot API or the owner's Telegram session."""

import asyncio
import logging
import secrets
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from emoji import is_emoji
from telegram import Bot, InputFile, InputSticker
from telegram.error import BadRequest, TelegramError
from telethon import TelegramClient, errors, functions, types, utils

logger = logging.getLogger(__name__)

LIMIT = 120
EMOJI = "😄"
TITLE = "Кружочки"


class ChoiceError(ValueError):
    """An invalid or stale choice. Safe to display to the editor user."""


def validate_choices(emoji, title):
    if emoji is not None and (not isinstance(emoji, str) or len(emoji) > 32 or not is_emoji(emoji)):
        raise ChoiceError("Выбери один эмодзи для стикера.")
    if title is not None:
        if (
            not isinstance(title, str)
            or not 1 <= len(title.strip()) <= 64
            or any(unicodedata.category(c) in ("Cc", "Cs") for c in title)
            or not any(unicodedata.category(c)[0] in "LNPS" for c in title)
        ):
            raise ChoiceError("Введи название от 1 до 64 символов.")
        return title.strip()


@dataclass(frozen=True)
class Pack:
    number: int
    name: str
    custom_title: str | None = None

    @property
    def title(self) -> str:
        return self.custom_title or (TITLE if self.number == 1 else f"{TITLE} {self.number}")

    @property
    def url(self) -> str:
        return f"https://t.me/addstickers/{self.name}"


@dataclass(frozen=True)
class Result:
    pack: Pack
    file_id: str | None
    duplicate: bool = False


def _missing(error: BadRequest) -> bool:
    message = str(error).lower().replace("_", " ")
    return any(
        s in message
        for s in (
            "stickerset invalid",
            "sticker set name is invalid",
            "sticker set not found",
        )
    )


def _full(error: BadRequest) -> bool:
    message = str(error).lower().replace("_", " ")
    return any(
        s in message
        for s in (
            "stickers too much",
            "too many stickers",
            "sticker set is full",
        )
    )


class Packs:
    """The bot processes updates sequentially, including the first upload per user."""

    def __init__(
        self,
        path: Path,
        bot: Bot,
        client: TelegramClient | None = None,
        owner_id: int | None = None,
        shared: bool = False,
    ):
        if client is not None and not owner_id:
            raise ValueError("Для личного режима нужен владелец.")
        self.write_lock = asyncio.Lock()
        self.bot = bot
        self.client = client
        if shared and client is None:
            raise ValueError("Для общего набора нужен личный аккаунт.")
        self.shared = shared
        self.invitation = None
        self.owner_id = owner_id
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS partners (
                bot INTEGER, owner INTEGER, partner INTEGER NOT NULL, PRIMARY KEY(bot, owner)
            );
            CREATE TABLE IF NOT EXISTS packs (
                scope TEXT, number INTEGER, name TEXT UNIQUE,
                PRIMARY KEY (scope, number)
            );
            CREATE TABLE IF NOT EXISTS pack_titles (
                name TEXT PRIMARY KEY, title TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS documents (
                name TEXT, sticker TEXT, doc INTEGER, PRIMARY KEY(name, sticker)
            );
            CREATE TABLE IF NOT EXISTS clips (
                name TEXT, source TEXT, offset INTEGER, sticker TEXT,
                PRIMARY KEY (name, source, offset)
            );
        """)

    def allowed(self, user_id: int) -> bool:
        if self.owner_id is None or user_id == self.owner_id:
            return True
        return self.shared and self.db.execute(
            "SELECT partner FROM partners WHERE bot=? AND owner=?", (self.bot.id, self.owner_id)
        ).fetchone() == (user_id,)

    def invite(self):
        """One short-lived, single-use link. Existing pairs stay bound to their numeric IDs."""
        if (
            not self.shared
            or self.db.execute(
                "SELECT 1 FROM partners WHERE bot=? AND owner=?", (self.bot.id, self.owner_id)
            ).fetchone()
        ):
            return None
        code = secrets.token_urlsafe(24)
        self.invitation = (code, time.monotonic() + 900)
        return f"https://t.me/{self.bot.username}?start={code}"

    def join(self, user, code):
        if not self.shared or not self.invitation or user.is_bot or user.id == self.owner_id:
            return
        expected, expires = self.invitation
        if time.monotonic() >= expires or not secrets.compare_digest(code.encode(), expected.encode()):
            return
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO partners VALUES (?, ?, ?)",
                (self.bot.id, self.owner_id, user.id),
            )
        self.invitation = None

    def _scope(self, user_id: int) -> str:
        if not self.allowed(user_id):
            raise PermissionError
        if self.shared:
            return f"shared:{self.bot.id}:{self.owner_id}"
        mode = "personal" if self.client else "bot"
        return f"{mode}:{self.bot.id}:{user_id}"

    def list_for(self, user_id: int) -> list[Pack]:
        rows = self.db.execute(
            "SELECT number, name, title FROM packs LEFT JOIN pack_titles USING(name) WHERE scope=? ORDER BY number DESC",
            (self._scope(user_id),),
        )
        return [Pack(*row) for row in rows]

    def view(self, user_id):
        packs = self.list_for(user_id)
        current = packs[0] if packs else None
        return {
            "number": current.number if current else 0,
            "title": current.title if current else TITLE,
            "shared": self.shared,
        }

    async def _rename(self, pack, title):
        if not title or title == pack.title:
            return pack
        if self.client is None:
            await self.bot.set_sticker_set_title(name=pack.name, title=title)
        else:
            await self.client(
                functions.stickers.RenameStickerSetRequest(
                    stickerset=types.InputStickerSetShortName(pack.name), title=title
                )
            )
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO pack_titles VALUES (?,?)", (pack.name, title))
        return Pack(pack.number, pack.name, title)

    async def _change_emoji(self, pack, sticker, emoji):
        if not emoji or sticker.emoji == emoji:
            return
        if self.client is None:
            await self.bot.set_sticker_emoji_list(sticker=sticker.file_id, emoji_list=[emoji])
            return
        row = self.db.execute(
            "SELECT doc FROM documents WHERE name=? AND sticker=?", (pack.name, sticker.file_unique_id)
        ).fetchone()
        if not row:
            raise ChoiceError("Этот стикер добавлен раньше. Измени его эмодзи в самом Telegram.")
        current = await self.client(
            functions.messages.GetStickerSetRequest(
                stickerset=types.InputStickerSetShortName(pack.name), hash=0
            )
        )
        document = next((doc for doc in current.documents if doc.id == row[0]), None)
        if not document:
            raise ChoiceError("Не нашёл стикер в наборе. Проверь его через /pack.")
        await self.client(
            functions.stickers.ChangeStickerRequest(
                sticker=utils.get_input_document(document), emoji=emoji
            )
        )

    async def _publish(self, user_id: int, pack: Pack, data: bytes, *, create: bool, emoji: str):
        if self.client is None:
            video = InputFile(data, filename="sticker.webm", attach=True)
            sticker = InputSticker(sticker=video, emoji_list=[emoji], format="video")
            if create:
                await self.bot.create_new_sticker_set(
                    user_id=user_id, name=pack.name, title=pack.title, stickers=[sticker]
                )
            else:
                await self.bot.add_sticker_to_set(user_id=user_id, name=pack.name, sticker=sticker)
            return

        # Upload without sending a message. The normal user API accepts a neutral short name.
        if not self.allowed(user_id):
            raise PermissionError
        uploaded = await self.client.upload_file(data, file_name="sticker.webm")
        media = await self.client(
            functions.messages.UploadMediaRequest(
                peer=types.InputPeerSelf(),
                media=types.InputMediaUploadedDocument(
                    file=uploaded,
                    mime_type="video/webm",
                    attributes=[types.DocumentAttributeFilename("sticker.webm")],
                ),
            )
        )
        item = types.InputStickerSetItem(document=utils.get_input_document(media), emoji=emoji)
        if create:
            await self.client(
                functions.stickers.CreateStickerSetRequest(
                    user_id=types.InputUserSelf(),
                    title=pack.title,
                    short_name=pack.name,
                    stickers=[item],
                )
            )
        else:
            await self.client(
                functions.stickers.AddStickerToSetRequest(
                    stickerset=types.InputStickerSetShortName(pack.name),
                    sticker=item,
                )
            )

        return item.document.id

    async def add(
        self,
        user_id: int,
        source: str,
        offset: float,
        data: bytes,
        *,
        emoji=None,
        title=None,
        base=None,
    ) -> Result:
        title = validate_choices(emoji, title)
        async with self.write_lock:
            if title and base is not None and base != self.view(user_id):
                raise ChoiceError("Название набора изменилось. Открой редактор заново через /edit.")
            return await self._add(user_id, source, offset, data, emoji, title)

    async def _add(self, user_id, source, offset, data, emoji, title) -> Result:
        packs = self.list_for(user_id)
        pack = packs[0] if packs else None
        document_id = None
        deleted = None
        before = {}
        if pack:
            try:
                current = await self.bot.get_sticker_set(pack.name)
                before = {s.file_unique_id: s.file_id for s in current.stickers}
                saved = self.db.execute(
                    "SELECT sticker FROM clips WHERE name=? AND source=? AND offset=?",
                    (pack.name, source, offset),
                ).fetchone()
                if saved and saved[0] in before:
                    sticker = next(s for s in current.stickers if s.file_unique_id == saved[0])
                    await self._change_emoji(pack, sticker, emoji)
                    pack = await self._rename(pack, title)
                    return Result(pack, before[saved[0]], duplicate=True)
                if len(current.stickers) >= LIMIT:
                    pack = None
                else:
                    pack = await self._rename(pack, title)
                    document_id = await self._publish(
                        user_id, pack, data, create=False, emoji=emoji or EMOJI
                    )
            except BadRequest as exc:
                if _missing(exc):
                    deleted = pack
                elif not _full(exc):
                    raise
                pack = None
            except errors.StickersetInvalidError:
                deleted, pack = pack, None
            except (errors.StickersTooMuchError, errors.StickerpackStickersTooMuchError):
                pack = None

        if pack is None:
            suffix = "" if self.client else f"_by_{self.bot.username}"
            number = packs[0].number + 1 if packs else 1
            if not title and packs and packs[0].custom_title:
                title = f"{packs[0].custom_title[:58]} {number}"
            pack = Pack(number, "v" + secrets.token_hex(12) + suffix, title)
            document_id = await self._publish(user_id, pack, data, create=True, emoji=emoji or EMOJI)
            with self.db:
                if title:
                    self.db.execute("INSERT INTO pack_titles VALUES (?,?)", (pack.name, title))
                if deleted:
                    self.db.execute("DELETE FROM pack_titles WHERE name=?", (deleted.name,))
                    self.db.execute("DELETE FROM documents WHERE name=?", (deleted.name,))
                    self.db.execute("DELETE FROM clips WHERE name=?", (deleted.name,))
                    self.db.execute("DELETE FROM packs WHERE name=?", (deleted.name,))
                self.db.execute(
                    "INSERT INTO packs VALUES (?, ?, ?)", (self._scope(user_id), pack.number, pack.name)
                )
            before = {}

        # A successful write can precede a cache refresh. Never send an unrelated last sticker.
        for delay in (0, 0.6, 1.4):
            await asyncio.sleep(delay)
            try:
                current = await self.bot.get_sticker_set(pack.name)
            except BadRequest as exc:
                if _missing(exc):
                    continue
                break
            except TelegramError as exc:
                logger.warning("Не удалось получить набор (%s)", type(exc).__name__)
                break
            added = [s for s in current.stickers if s.file_unique_id not in before]
            if len(added) == 1:
                sticker = added[0]
                with self.db:
                    if document_id is not None:
                        self.db.execute(
                            "INSERT OR REPLACE INTO documents VALUES (?,?,?)",
                            (pack.name, sticker.file_unique_id, document_id),
                        )
                    self.db.execute(
                        "INSERT OR REPLACE INTO clips VALUES (?, ?, ?, ?)",
                        (pack.name, source, offset, sticker.file_unique_id),
                    )
                return Result(pack, sticker.file_id)
        return Result(pack, None)
