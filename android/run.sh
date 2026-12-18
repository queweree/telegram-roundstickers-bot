#!/data/data/com.termux/files/usr/bin/bash
umask 077
cd "$HOME/roundbot" || exit 1
export ROUND_PAIR=1
termux-wake-lock
trap 'termux-wake-unlock' EXIT
trap 'exit 0' INT TERM HUP
while true; do
    .venv/bin/python -u bot.py </dev/null
    echo "Бот остановился. Повторный запуск через 30 секунд."
    sleep 30
done
