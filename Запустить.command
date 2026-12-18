#!/bin/zsh
cd -- "${0:A:h}" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
if command -v uv >/dev/null 2>&1; then
    uv run --frozen python bot.py "$@"
elif [[ -x .venv/bin/python ]]; then
    .venv/bin/python bot.py "$@"
else
    echo "Установи uv с https://docs.astral.sh/uv/ и открой этот файл ещё раз."
    exit 1
fi
result=$?
if (( result != 0 )) && [[ -t 0 ]]; then
    read -r "?Нажми Enter, чтобы закрыть окно."
fi
exit "$result"
