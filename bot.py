import argparse
import asyncio
import logging
import os
import re
import sys
from datetime import timedelta
from getpass import getpass
from pathlib import Path
from tempfile import TemporaryDirectory

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.error import BadRequest, InvalidToken, NetworkError, RetryAfter, TelegramError
from telegram.ext import Application, ContextTypes, MessageHandler, filters
from telethon import TelegramClient, errors

from activity import COMMANDS, log_action
from editor import Editor
from packs import ChoiceError, Pack, Packs
from settings import HOME, Settings, load_settings
from video import ConversionError, convert

logger = logging.getLogger(__name__)

HELP = (
    "Пришли или перешли мне видеокружочек. Я добавлю первые 3 секунды "
    "в твой набор «Кружочки» без звука и подписи.\n\n"
    "Чтобы выбрать другой момент, ответь на кружочек командой /clip 7, "
    "и я сделаю стикер с отметки 0:07. Для точной обрезки укажи начало и конец в секундах, например /clip 7 9,5.\n"
    "/pack открывает твои наборы.\n\n"
    "Все стикеры набора доступны по ссылке."
)
DOWNLOAD_LIMIT = 20 * 1024 * 1024


def keyboard(packs: list[Pack]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(f"Открыть «{pack.title}»", url=pack.url)] for pack in packs]
    )


def parse_clip(args):
    if len(args) not in (1, 2) or not all(re.fullmatch(r"[0-9]{1,4}([.,][0-9])?", a) for a in args):
        raise ValueError(
            "Ответь на кружочек командой /clip 7 9,5. Укажи секунды с точностью до десятых."
        )
    ticks = [round(float(a.replace(",", ".")) * 10) for a in args]
    length = ticks[1] - ticks[0] if len(ticks) == 2 else 30
    if not 1 <= length <= 30:
        raise ValueError("Конец должен идти после начала. Длина стикера от 0,1 до 3 секунд.")
    return ticks[0] / 10, length / 10


async def make_sticker(
    message: Message,
    note,
    start: float,
    packs: Packs,
    length: float = 3,
    *,
    original=None,
    emoji=None,
    title=None,
    base=None,
):
    duration = note.duration
    if isinstance(duration, timedelta):
        duration = duration.total_seconds()
    if start and start >= duration:
        await message.reply_text("Этот момент за пределами кружочка. Укажи секунду пораньше.")
        return
    if note.file_size and note.file_size > DOWNLOAD_LIMIT:
        await message.reply_text("Кружочек больше 20 МБ. Пришли видео покороче.")
        return

    status = await message.reply_text("Делаю стикер…")
    try:
        with TemporaryDirectory(prefix="roundnote-") as directory:
            video = Path(directory) / "note.mp4"
            if original is not None:
                await asyncio.to_thread(video.write_bytes, original)
            else:
                remote = await packs.bot.get_file(note.file_id)
                if remote.file_size and remote.file_size > DOWNLOAD_LIMIT:
                    raise ConversionError("Кружочек больше 20 МБ. Пришли видео покороче.")
                await remote.download_to_drive(video, read_timeout=60)
            data = await asyncio.to_thread(convert, video, start, length)
        source = note.file_unique_id
        if length != 3:
            source += f":{round(length * 10)}"
        result = await packs.add(
            message.from_user.id, source, start, data, emoji=emoji, title=title, base=base
        )
    except ChoiceError as exc:
        await status.edit_text(str(exc))
        raise
    except ConversionError as exc:
        await status.edit_text(str(exc))
        return
    except (RetryAfter, errors.FloodWaitError) as exc:
        wait = exc.retry_after if isinstance(exc, RetryAfter) else exc.seconds
        if isinstance(wait, timedelta):
            wait = int(wait.total_seconds())
        await status.edit_text(f"Telegram ограничил запросы. Повтори через {wait} сек.")
        return
    except (BadRequest, errors.RPCError) as exc:
        logger.warning("Telegram отклонил запрос (%s)", type(exc).__name__)
        await status.edit_text(
            "Telegram отклонил запрос. Проверь набор через /pack и попробуй ещё раз."
        )
        return
    except (NetworkError, OSError) as exc:
        logger.warning("Ошибка обработки (%s)", type(exc).__name__)
        await status.edit_text("Связь прервалась. Проверь /pack перед повторной отправкой.")
        return

    log_action(packs, message.from_user, "duplicate" if result.duplicate else "added")
    text = "Стикер уже в наборе." if result.duplicate else "Готово! Стикер в наборе."
    if emoji:
        text = f"{emoji} {text}"
    await status.edit_text(text, reply_markup=keyboard([result.pack]))
    if result.file_id:
        await message.reply_sticker(result.file_id)
    return True


async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    packs: Packs = context.bot_data["packs"]
    if not message or not message.from_user:
        return
    words = (message.text or "").split()
    command = words[0].split("@")[0].lower() if words else ""
    if command == "/start" and len(words) == 2:
        packs.join(message.from_user, words[1])
    if not packs.allowed(message.from_user.id):
        return
    if command in COMMANDS:
        log_action(packs, message.from_user, command)
    elif message.video_note:
        log_action(packs, message.from_user, "note")
    if packs.shared and command in ("/start", "/invite") and message.from_user.id == packs.owner_id:
        link = packs.invite()
        if link:
            await message.reply_text(
                "Отправь эту ссылку только второму участнику. Она действует 15 минут до первого входа. "
                "Для новой ссылки отправь /invite.\n" + link,
                disable_web_page_preview=True,
            )
            return
    if packs.shared and command == "/start":
        await message.reply_text(
            "Это общий набор на двоих. Вы оба увидите все добавленные стикеры. Пришли кружочек для обрезки. /pack откроет общий набор."
        )
        return
    if command == "/pack":
        saved = packs.list_for(message.from_user.id)
        if not saved:
            await message.reply_text("Пришли первый кружочек, и я создам набор.")
        for i in range(0, len(saved), 20):
            await message.reply_text(
                "Общие наборы" if packs.shared else "Твои наборы",
                reply_markup=keyboard(saved[i : i + 20]),
            )
    elif command == "/clip":
        reply = message.reply_to_message
        if not reply or not reply.video_note:
            await message.reply_text("Ответь на исходный кружочек командой /clip 7 9.")
            return
        try:
            start, length = parse_clip(words[1:])
        except ValueError as exc:
            await message.reply_text(str(exc))
            return
        await make_sticker(message, reply.video_note, start, packs, length)
    elif (editor := context.bot_data.get("editor")) and (message.video_note or command == "/edit"):
        source = message if message.video_note else message.reply_to_message
        if not source or not source.video_note or source.from_user.id != message.from_user.id:
            await message.reply_text("Ответь командой /edit на свой кружочек.")
        elif (source.video_note.file_size or 0) > DOWNLOAD_LIMIT:
            await message.reply_text("Пришли кружочек до 20 МБ.")
        else:
            await editor.offer(source)
    elif message.video_note:
        await make_sticker(message, message.video_note, 0, packs)
    else:
        if context.bot_data.get("editor"):
            await message.reply_text(
                "Пришли кружочек и выбери фрагмент ползунком в редакторе. /edit в ответ на кружочек откроет редактор повторно. /pack покажет наборы."
            )
        else:
            await message.reply_text(HELP)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    # Telegram exceptions may include private URLs, so don't log request data.
    logger.error("Ошибка бота (%s)", type(context.error).__name__)
    if isinstance(update, Update) and update.message:
        await update.message.reply_text("Не удалось завершить запрос. Проверь набор через /pack.")


def build_app(settings: Settings) -> Application:
    async def startup(app: Application):
        shared = settings.shared or bool(os.getenv("ROUND_PAIR"))
        if shared and not settings.personal:
            raise ValueError("Для общего набора выбери режим 3 в Настроить.command.")
        owner = settings.owner_id
        client = None
        if settings.personal:
            client = TelegramClient(
                str(HOME / f"account-{app.bot.id}"),
                settings.api_id,
                settings.api_hash,
                receive_updates=False,
                device_model="Roundstickers",
                flood_sleep_threshold=0,
            )
            app.bot_data["session"] = client
            await client.start(
                phone=lambda: input("Введи номер Telegram с кодом страны  ").strip(),
                code_callback=lambda: getpass("Код входа из Telegram (ввод скрыт)  ").strip(),
                password=lambda: getpass("Пароль двухэтапной проверки Telegram  "),
            )
            me = await client.get_me()
            if not me or me.bot or (owner and me.id != owner):
                raise ValueError("Войди в нужный личный аккаунт Telegram.")
            owner = me.id
        app.bot_data["packs"] = Packs(HOME / "packs.sqlite3", app.bot, client, owner, shared)
        if shared or os.getenv("EDITOR_URL") or os.getenv("EDITOR_TUNNEL"):
            editor = Editor(app.bot_data["packs"], make_sticker)
            app.bot_data["editor"] = editor
            await editor.start()
            print("Редактор подключён." if editor.url else "Подключаю редактор…")
        await app.bot.set_my_commands(
            [
                BotCommand("start", "Как сделать стикер"),
                BotCommand("pack", "Мои наборы"),
                BotCommand("clip", "В ответ на кружочек укажи начало и конец, например /clip 7 9"),
            ]
        )
        if shared:
            print("Для первой привязки второго участника отправь боту /invite с аккаунта владельца.")
        print(f"Бот готов. Открой https://t.me/{app.bot.username} и пришли кружочек.")
        print("Оставь окно открытым. Чтобы остановить бота, нажми Ctrl+C.")

    async def shutdown(app: Application):
        if "editor" in app.bot_data:
            await app.bot_data["editor"].close()
        if "packs" in app.bot_data:
            app.bot_data["packs"].db.close()
        if "session" in app.bot_data:
            await app.bot_data["session"].disconnect()

    app = (
        Application.builder()
        .token(settings.token)
        .concurrent_updates(False)
        .post_init(startup)
        .post_shutdown(shutdown)
        .build()
    )
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE, handle))

    app.add_error_handler(on_error)
    return app


def main():
    os.umask(0o077)
    os.environ.setdefault("PTB_TIMEDELTA", "1")
    parser = argparse.ArgumentParser(description="Стикеры из видеокружочков Telegram")
    parser.add_argument("--setup", action="store_true", help="заново настроить бота")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    try:
        app = build_app(load_settings(args.setup))
        app.run_polling(allowed_updates=["message"])
    except InvalidToken:
        sys.exit("Telegram не принял токен. Проверь его в @BotFather и открой Настроить.command.")
    except (ValueError, EOFError) as exc:
        sys.exit(f"{exc} Для повторной настройки открой Настроить.command.")
    except (TelegramError, errors.RPCError, OSError, RuntimeError) as exc:
        sys.exit(f"Ошибка запуска ({type(exc).__name__}). Проверь подключение и настройки Telegram.")


if __name__ == "__main__":
    main()
