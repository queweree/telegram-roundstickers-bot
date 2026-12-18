import base64
import hashlib
import io
import json
import os
import secrets
import sqlite3
import subprocess
import tarfile
from pathlib import Path

os.umask(0o077)
source = Path.home() / ".roundstickers/packs.sqlite3"
db = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
db.execute("BEGIN")
[(bot, owner, partner)] = db.execute("SELECT bot,owner,partner FROM partners").fetchall()
scope = f"shared:{bot}:{owner}"
packs = db.execute("SELECT number,name FROM packs WHERE scope=?", (scope,)).fetchall()
assert packs
clips = db.execute(
    "SELECT name,source,offset,sticker FROM clips JOIN packs USING(name) WHERE scope=?", (scope,)
).fetchall()
tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
titles = (
    db.execute(
        "SELECT name,title FROM pack_titles JOIN packs USING(name) WHERE scope=?", (scope,)
    ).fetchall()
    if "pack_titles" in tables
    else []
)
documents = (
    db.execute(
        "SELECT name,sticker,doc FROM documents JOIN packs USING(name) WHERE scope=?", (scope,)
    ).fetchall()
    if "documents" in tables
    else []
)
db.close()
data = json.dumps(
    {
        "bot": bot,
        "owner": owner,
        "partner": partner,
        "packs": packs,
        "clips": clips,
        "titles": titles,
        "documents": documents,
    }
).encode()
password = secrets.token_hex(10)
cmd = [
    "openssl",
    "enc",
    "-aes-256-cbc",
    "-pbkdf2",
    "-iter",
    "200000",
    "-md",
    "sha256",
    "-pass",
    "env:TRANSFER_PASSWORD",
]
encrypted = subprocess.run(
    cmd, input=data, env={**os.environ, "TRANSFER_PASSWORD": password}, capture_output=True, check=True
).stdout
assert (
    subprocess.run(
        ["/opt/homebrew/opt/openssl@3/bin/openssl", "enc", "-d", *cmd[2:-1], "stdin"],
        input=password.encode() + b"\n" + encrypted,
        capture_output=True,
        check=True,
    ).stdout
    == data
)
buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w:gz") as archive:
    for name in [
        "activity.py",
        "bot.py",
        "settings.py",
        "video.py",
        "packs.py",
        "editor.py",
        "media.py",
        "editor.html",
        "editor_hosts",
        "android/setup_phone.py",
        "android/transfer.py",
        "android/boot.sh",
        "android/run.sh",
        "android/requirements.txt",
    ]:
        content = Path(name).read_bytes()
        entry = tarfile.TarInfo(Path(name).name)
        entry.size = len(content)
        archive.addfile(entry, io.BytesIO(content))
    entry = tarfile.TarInfo("transfer.bin")
    entry.size = len(encrypted)
    archive.addfile(entry, io.BytesIO(encrypted))
payload = buf.getvalue()
header = Path("android/header.sh").read_text().replace("DIGEST", hashlib.sha256(payload).hexdigest())
Path("redmi.sh").write_bytes(header.encode() + base64.encodebytes(payload))
Path("Код переноса.txt").write_text(password + "\n")
