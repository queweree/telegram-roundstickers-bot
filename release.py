"""Create public source and a Termux update from explicit file lists, never a project tree."""

import base64
import hashlib
import io
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNTIME = (
    "activity.py",
    "bot.py",
    "editor.py",
    "editor.html",
    "editor_hosts",
    "media.py",
    "packs.py",
    "settings.py",
    "video.py",
    "android/requirements.txt",
)
PUBLIC = RUNTIME + (
    ".gitignore",
    "pyproject.toml",
    "uv.lock",
    "README.md",
    "Как запустить.txt",
    "На двоих.command",
    "С обрезкой.command",
    "Настроить.command",
    "Запустить.command",
    "release.py",
    "android/build.py",
    "android/header.sh",
    "android/boot.sh",
    "android/run.sh",
    "android/setup_phone.py",
    "android/transfer.py",
    "android/update.sh",
    "tests/__init__.py",
    "tests/test_video.py",
    "tests/test_bot.py",
    "tests/test_editor.py",
)


def read(name):
    path = ROOT / name
    if path.resolve() != path or not path.is_file():
        raise ValueError(name)
    return path.read_bytes()


def release():
    with zipfile.ZipFile(ROOT / "Кружочки.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for name in PUBLIC:
            entry = zipfile.ZipInfo("roundstickers/" + name)
            entry.create_system = 3
            entry.external_attr = (0o100755 if name.endswith((".command", ".sh")) else 0o100644) << 16
            archive.writestr(entry, read(name), compress_type=zipfile.ZIP_DEFLATED)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        for name in RUNTIME:
            content = read(name)
            entry = tarfile.TarInfo(Path(name).name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    payload = buf.getvalue()
    header = read("android/update.sh").replace(b"DIGEST", hashlib.sha256(payload).hexdigest().encode())
    (ROOT / "update-redmi.sh").write_bytes(header + base64.encodebytes(payload))


if __name__ == "__main__":
    release()
