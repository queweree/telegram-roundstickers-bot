"""Console-only activity for authorized bot and Mini App requests."""

import re
from datetime import datetime

COMMANDS = {"/start", "/invite", "/pack", "/edit", "/clip"}
EVENTS = {
    "note": ("отправили кружочек", "отправила кружочек", "отправка кружочка"),
    "editor": ("открыли редактор", "открыла редактор", "открытие редактора"),
    "added": ("добавили стикер", "добавила стикер", "добавление стикера"),
    "duplicate": ("повторно выбрали стикер", "повторно выбрала стикер", "повторный выбор стикера"),
}


def log_action(packs, user, event: str) -> None:
    # Never print arbitrary chat text, command arguments, or Mini App data.
    if event in COMMANDS:
        actions = (f"использовали {event}", f"использовала {event}", f"команда {event}")
    elif event in EVENTS:
        actions = EVENTS[event]
    else:
        return

    if user.id == packs.owner_id:
        line = f"Вы {actions[0]}"
    else:
        username = user.username or ""
        handle = f"@{username}" if re.fullmatch(r"[a-zA-Z0-9_]{1,32}", username) else None
        if packs.shared:
            line = f"{handle or 'Участница'} {actions[1]}"
        else:
            line = f"{handle or 'Пользователь'} · {actions[2]}"
    print(f"[{datetime.now():%H:%M:%S}] {line}", flush=True)
