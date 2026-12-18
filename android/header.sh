#!/data/data/com.termux/files/usr/bin/bash
set -eu
umask 077
if [ ! -x /data/data/com.termux/files/usr/bin/pkg ]; then
    echo "Запусти этот файл в Termux на Redmi."
    exit 1
fi
if command -v tmux >/dev/null && tmux has-session -t rounds 2>/dev/null; then
    echo "Бот уже запущен. Для просмотра введи tmux attach -t rounds"
    exit 0
fi
pkg update -y
pkg upgrade -y
pkg install -y python python-pip ffmpeg openssh openssl-tool tmux clang make pkg-config libffi
mkdir -p "$HOME/roundbot" "$HOME/.termux/boot"
archive="$HOME/roundbot/payload.tar.gz"
sed '1,/^__ROUNDBOT__$/d' "$0" | base64 -d > "$archive"
echo "DIGEST  $archive" | sha256sum -c -
cd "$HOME/roundbot"
tar -xzf "$archive"
python -m venv --without-pip .venv
export AIOHTTP_NO_EXTENSIONS=1 MULTIDICT_NO_EXTENSIONS=1 YARL_NO_EXTENSIONS=1 FROZENLIST_NO_EXTENSIONS=1 PROPCACHE_NO_EXTENSIONS=1
python -m pip --python .venv install -r requirements.txt
.venv/bin/python -c 'import aiohttp,telethon,telegram;from video import get_ffmpeg_exe;print(get_ffmpeg_exe())'
ffmpeg -hide_banner -encoders 2>/dev/null | grep -q libvpx-vp9
ffmpeg -hide_banner -encoders 2>/dev/null | grep -q libx264
echo "Останови бота на Mac через Ctrl+C. Подготовь код переноса, токен прежнего бота, api_id и api_hash."
.venv/bin/python setup_phone.py
cp boot.sh "$HOME/.termux/boot/roundbot"
chmod 700 "$HOME/.termux/boot/roundbot"
bash boot.sh
echo "Бот запущен. Проверь /pack в Telegram. Для просмотра журнала введи tmux attach -t rounds"
exit 0
__ROUNDBOT__
