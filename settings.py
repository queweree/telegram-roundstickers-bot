"""Local configuration. Credentials and Telegram sessions stay outside the project."""

import os
import re
import sys
from dataclasses import dataclass, field
from getpass import getpass
from pathlib import Path

from dotenv import dotenv_values

HOME = Path.home() / ".roundstickers"
CONFIG = HOME / "settings.env"


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    personal: bool
    api_id: int = 0
    api_hash: str = field(default="", repr=False)
    owner_id: int | None = None
    shared: bool = False

    @classmethod
    def parse(cls, values):
        values = {key: value or "" for key, value in values.items()}
        token = values.get("BOT_TOKEN", "").strip()
        if not re.fullmatch(r"[1-9][0-9]*:[a-zA-Z0-9_-]+", token):
            raise ValueError("Проверь токен от @BotFather.")
        mode = values.get("PACK_MODE", "bot")
        if mode not in ("bot", "personal", "shared"):
            raise ValueError("Укажи personal, shared или bot в PACK_MODE.")
        owner = values.get("OWNER_ID", "")
        if owner and not re.fullmatch(r"[1-9][0-9]*", owner):
            raise ValueError("В OWNER_ID укажи числовой ID своего аккаунта.")
        api_id = values.get("TG_API_ID", "")
        api_hash = values.get("TG_API_HASH", "")
        if mode in ("personal", "shared"):
            if not re.fullmatch(r"[1-9][0-9]{0,9}", api_id) or not re.fullmatch(
                r"[a-fA-F0-9]{32}", api_hash
            ):
                raise ValueError("Проверь api_id и api_hash на my.telegram.org/apps.")
            return cls(
                token, True, int(api_id), api_hash, int(owner) if owner else None, mode == "shared"
            )
        return cls(token, False, owner_id=int(owner) if owner else None)


def setup() -> Settings:
    print("1. Личный режим. Ссылка без имени бота. Нужен вход в твой аккаунт Telegram.")
    print("2. Только токен. Имя бота останется в ссылке. У каждого пользователя свой набор.")
    print("3. Общий набор на двоих. Нужен вход в твой аккаунт.")
    choice = "3" if os.getenv("ROUND_PAIR") else input("Выбери 1, 2 или 3 [1]  ").strip() or "1"
    if choice not in ("1", "2", "3"):
        raise ValueError("Для выбора режима введи 1, 2 или 3.")
    print("Отправь /newbot в https://t.me/BotFather и скопируй токен.")
    values = {
        "PACK_MODE": {"1": "personal", "2": "bot", "3": "shared"}[choice],
        "BOT_TOKEN": getpass("Вставь токен и нажми Enter. Символы скрыты  ").strip(),
    }
    if choice != "2":
        print("Открой https://my.telegram.org/apps и возьми api_id и api_hash своего приложения.")
        values["TG_API_ID"] = input("api_id  ").strip()
        values["TG_API_HASH"] = getpass("api_hash (ввод скрыт)  ").strip()
    else:
        values["OWNER_ID"] = input(
            "Для доступа только тебе введи свой Telegram ID. Для всех нажми Enter  "
        ).strip()
    settings = Settings.parse(values)
    with CONFIG.open("w", encoding="utf-8") as file:
        os.chmod(CONFIG, 0o600)
        for key, value in values.items():
            file.write(f"{key}={value}\n")
    return settings


def load_settings(reset: bool) -> Settings:
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    if reset:
        return setup()
    # Use one source at a time, so settings for two accounts never get mixed.
    if "BOT_TOKEN" in os.environ:
        return Settings.parse(os.environ)
    project_config = Path(__file__).with_name(".env")
    for path in (project_config, CONFIG):
        if path.exists():
            values = dotenv_values(path, interpolate=False)
            settings = Settings.parse(values)
            if os.getenv("ROUND_PAIR") and not settings.personal and path == CONFIG:
                pair_path = HOME / "pair.env"
                if pair_path.exists() and not reset:
                    credentials = dotenv_values(pair_path, interpolate=False)
                else:
                    print(
                        "Токен уже настроен. Для общего набора возьми данные на https://my.telegram.org/apps"
                    )
                    credentials = {
                        "TG_API_ID": input("api_id  ").strip(),
                        "TG_API_HASH": getpass("api_hash (ввод скрыт)  ").strip(),
                    }
                settings = Settings.parse({**values, **credentials, "PACK_MODE": "shared"})
                if not pair_path.exists():
                    with pair_path.open("x", encoding="utf-8") as file:
                        os.chmod(pair_path, 0o600)
                        for key, value in credentials.items():
                            file.write(f"{key}={value}\n")
            return settings
    if sys.stdin.isatty():
        return setup()
    raise ValueError("Открой Запустить.command для первой настройки или задай BOT_TOKEN.")
