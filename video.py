"""Convert a Telegram MP4 video note into a circular, silent VP9 sticker."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

try:
    from imageio_ffmpeg import get_ffmpeg_exe
except ImportError:
    # Termux supplies a native FFmpeg package.
    def get_ffmpeg_exe():
        return "ffmpeg"

MAX_SIZE = 256 * 1024
SECONDS = 3
# Lower the frame rate and spatial detail only when compression alone is insufficient.
PROFILES = ((25, 32, 512), (20, 42, 512), (15, 50, 384), (10, 58, 256))


class ConversionError(Exception):
    pass


def _filters(fps: int, detail: int) -> str:
    # Generate a single antialiased mask. alphamerge reuses it for every video frame.
    return (
        f"[0:v:0]setpts=PTS-STARTPTS,fps={fps}:round=up,"
        "crop='min(iw,ih)':'min(iw,ih)',"
        f"scale={detail}:{detail}:flags=lanczos,scale=512:512,setsar=1,format=yuv420p[v];"
        f"nullsrc=s=512x512:r={fps},trim=end_frame=1,format=gray,"
        "geq=lum='clip((256-sqrt((X-255.5)^2+(Y-255.5)^2))*255,0,255)'[mask];"
        "[v][mask]alphamerge,format=yuva420p[out]"
    )


def convert(source: Path, start: float = 0, length: float = SECONDS) -> bytes:
    if not 0.1 <= length <= SECONDS:
        raise ConversionError("Укажи длину от 0,1 до 3 секунд.")
    if start < 0:
        raise ConversionError("Укажи время от начала кружочка в секундах.")
    with TemporaryDirectory(prefix="roundsticker-") as workdir:
        output = Path(workdir) / "sticker.webm"
        for fps, quality, detail in PROFILES:
            command = [
                get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-nostdin", "-abort_on", "empty_output", "-y",
                "-protocol_whitelist", "file", "-threads", "2", "-f", "mov",
                "-ss", str(start), "-t", str(length), "-i", str(source),
                "-filter_complex_threads", "2", "-filter_complex", _filters(fps, detail),
                "-map", "[out]", "-map_metadata", "-1", "-map_chapters", "-1",
                "-an", "-sn", "-dn", "-frames:v", str(int(fps * length)),
                "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p",
                "-deadline", "good", "-cpu-used", "4", "-threads", "4",
                "-row-mt", "1", "-auto-alt-ref", "0", "-b:v", "0", "-crf", str(quality),
                "-fflags", "+bitexact", "-flags:v", "+bitexact", str(output),
            ]
            try:
                subprocess.run(
                    command, capture_output=True, timeout=40, check=True
                )
            except subprocess.TimeoutExpired as exc:
                raise ConversionError("Не успел обработать видео. Пришли другой фрагмент.") from exc
            except subprocess.CalledProcessError as exc:
                raise ConversionError("Не удалось прочитать видео. Пришли кружочек ещё раз.") from exc
            size = output.stat().st_size
            if size == 0:
                raise ConversionError("В этом месте нет видео. Выбери момент пораньше.")
            if size <= MAX_SIZE:
                return output.read_bytes()
    raise ConversionError("Стикер вышел больше 256 КБ. Выбери другой фрагмент.")


def preview(data: bytes, duration) -> tuple[bytes, bytes]:
    """Create a seekable mobile MP4 and, for long clips, a thumbnail strip in one decode."""
    seconds = duration.total_seconds() if hasattr(duration, "total_seconds") else duration
    seconds = min(max(seconds, 1), 60)
    with TemporaryDirectory(prefix="round-preview-") as directory:
        src = Path(directory) / "note.mp4"
        dst = Path(directory) / "preview.mp4"
        strip = Path(directory) / "strip.jpg"
        src.write_bytes(data)
        cmd = [
            get_ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file",
            "-threads", "2", "-filter_threads", "2", "-f", "mov", "-i", str(src),
            "-map", "0:v:0", "-map_metadata", "-1", "-an", "-t", "60",
            "-vf", "fps=12,scale=224:224:flags=fast_bilinear,setsar=1",
            "-c:v", "libx264", "-threads", "2", "-pix_fmt", "yuv420p", "-preset", "veryfast",
            "-crf", "31", "-g", "12", "-maxrate", "100k", "-bufsize", "110k",
            "-movflags", "+faststart", str(dst)
        ]
        if seconds >= 10:
            cmd.extend([
                "-map", "0:v:0", "-an", "-map_metadata", "-1",
                "-vf", f"fps=10/{seconds},scale=104:104,crop=60:104,tile=10x1",
                "-frames:v", "1", "-threads", "1", "-q:v", "5", str(strip)
            ])
        subprocess.run(cmd, check=True, timeout=45, capture_output=True)
        return dst.read_bytes(), strip.read_bytes() if strip.exists() else b""
