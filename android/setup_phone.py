import asyncio
import os
from getpass import getpass

from telegram import Bot
from telegram.error import TelegramError
from telethon import TelegramClient

from packs import Packs
from settings import CONFIG, HOME, load_settings


def restore(packs, info):
    if (packs.bot.id, packs.owner_id) != (info["bot"], info["owner"]):
        raise SystemExit("Нужны прежний бот и аккаунт владельца общего набора.")
    with packs.db:
        packs.db.execute(
            "INSERT OR IGNORE INTO partners VALUES (?,?,?)",
            (info["bot"], info["owner"], info["partner"]),
        )
        for number, name in info["packs"]:
            packs.db.execute(
                "INSERT OR IGNORE INTO packs VALUES (?,?,?)",
                (packs._scope(packs.owner_id), number, name),
            )
        packs.db.executemany("INSERT OR IGNORE INTO pack_titles VALUES (?,?)", info.get("titles", []))
        packs.db.executemany(
            "INSERT OR IGNORE INTO documents VALUES (?,?,?)", info.get("documents", [])
        )
        packs.db.executemany("INSERT OR IGNORE INTO clips VALUES (?,?,?,?)", info["clips"])
    if not packs.allowed(info["partner"]) or not packs.list_for(packs.owner_id):
        raise SystemExit("Не удалось восстановить общий набор.")


async def main():
    os.umask(0o077)
    os.environ["ROUND_PAIR"] = "1"
    from transfer import unlock

    info = unlock()
    if CONFIG.exists() and input("Обновить токен и ключи? [да/нет]  ").strip().lower() == "да":
        settings = load_settings(True)
    else:
        settings = load_settings(False)
    async with Bot(settings.token) as bot:
        if bot.id != info["bot"]:
            raise SystemExit("Введи токен того же бота при повторной установке.")
        session = HOME / f"account-{bot.id}"
        client = TelegramClient(
            str(session),
            settings.api_id,
            settings.api_hash,
            device_model="Roundstickers Redmi",
            receive_updates=False,
        )
        try:
            await client.start(
                phone=lambda: input("Номер Telegram с кодом страны  "),
                code_callback=lambda: getpass("Код Telegram  "),
                password=lambda: getpass("Пароль двухэтапной проверки  "),
            )
            me = await client.get_me()
            if me.id != info["owner"]:
                await client.log_out()
                raise SystemExit("Войди с аккаунта владельца набора.")
            packs = Packs(HOME / "packs.sqlite3", bot, client, me.id, True)
            try:
                restore(packs, info)
                await bot.get_sticker_set(packs.list_for(me.id)[0].name)
            finally:
                packs.db.close()
        finally:
            await client.disconnect()
        print("Общий набор найден. Доступ для двоих восстановлен.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except TelegramError as exc:
        raise SystemExit("Проверь токен, интернет и доступ к набору. " + type(exc).__name__) from None
