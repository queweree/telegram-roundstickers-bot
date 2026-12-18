import json
import subprocess
from getpass import getpass
from pathlib import Path


def unlock(folder=Path("/sdcard/Download/RedmiBot"), archive=Path("transfer.bin")):
    try:
        code = (folder / "Код переноса.txt").read_text(encoding="utf-8-sig").strip()
    except OSError:
        code = getpass("Код переноса с Mac  ").strip()
    cmd = [
        "openssl",
        "enc",
        "-d",
        "-aes-256-cbc",
        "-pbkdf2",
        "-iter",
        "200000",
        "-md",
        "sha256",
        "-in",
        str(archive),
        "-pass",
        "stdin",
    ]
    for extra in (["-saltlen", "8"], []):
        result = subprocess.run(
            cmd + extra, input=(code + "\n").encode(), capture_output=True, check=False
        )
        if result.returncode == 0:
            try:
                info = json.loads(result.stdout)
                if (
                    isinstance(info, dict)
                    and {"owner", "partner", "bot", "packs", "clips"} <= info.keys()
                ):
                    print("Код принят. Данные набора открыты.")
                    return info
            except ValueError:
                pass
    raise SystemExit(
        "Не удалось открыть transfer.bin. Диагностика OpenSSL: "
        + result.stderr.decode(errors="replace").split("\n")[0][:140]
    )
