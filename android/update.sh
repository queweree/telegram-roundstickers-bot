#!/data/data/com.termux/files/usr/bin/bash
# The release builder appends a code-only bundle below the marker.
set -eu
umask 077
self=$(realpath "$0")
root="$HOME/roundbot"
if [ ! -x "$root/.venv/bin/python" ] || [ ! -f "$root/boot.sh" ] || [ ! -f "$HOME/.roundstickers/packs.sqlite3" ]; then
    echo "Нужна установленная копия бота в Termux. Файлы остались без изменений."
    exit 1
fi
cd "$root"
stage=$(mktemp -d "$root/.update-XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
sed '1,/^__UPDATE__$/d' "$self" | base64 -d > "$stage/code.tar.gz"
echo "DIGEST  $stage/code.tar.gz" | sha256sum -c -
tar -xzf "$stage/code.tar.gz" -C "$stage"
python -m pip --python .venv install 'emoji==2.16.0'
(cd "$stage" && "$root/.venv/bin/python" -c 'import bot, editor, media, packs, video')
backup=$(mktemp -d "$root/backup-XXXXXXXX")
files=(activity.py bot.py settings.py video.py packs.py editor.py media.py editor.html editor_hosts requirements.txt)
for file in "${files[@]}"; do
    [ ! -f "$file" ] || cp "$file" "$backup/"
done
if tmux has-session -t '=rounds' 2>/dev/null; then
    if [ "$(tmux display-message -t rounds -p '#{pane_current_path}')" != "$root" ]; then
        echo "Останови сессию rounds и запусти обновление ещё раз."
        exit 1
    fi
    tmux send-keys -t rounds C-c
    for i in {1..15}; do
        tmux has-session -t '=rounds' 2>/dev/null || break
        sleep 1
    done
    if tmux has-session -t '=rounds' 2>/dev/null; then
        echo "Останови бота вручную и запусти обновление ещё раз."
        exit 1
    fi
fi
for file in "${files[@]}"; do
    mv "$stage/$file" "$file"
done
bash boot.sh
echo "Код обновлён. Предыдущие файлы хранятся в $backup. Ответь /edit на кружочек в Telegram."
exit 0
__UPDATE__
