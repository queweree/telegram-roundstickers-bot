#!/bin/zsh
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
echo "Редактор подключается через временный HTTPS-туннель localhost.run."
export EDITOR_TUNNEL=1
exec "${0:A:h}/Запустить.command" "$@"
