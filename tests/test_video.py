import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from imageio_ffmpeg import get_ffmpeg_exe

from video import MAX_SIZE, ConversionError, convert, preview


def make_note(path, source="color=c=red:s=384x384:r=30:d=1"):
    subprocess.run(
        [
            get_ffmpeg_exe(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            source,
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=550",
            "-shortest",
            "-c:v",
            "libx264",
            "-metadata",
            "title=private name",
            "-metadata",
            "artist=private artist",
            str(path),
        ],
        check=True,
        timeout=20,
    )


def decode(path, *args):
    return subprocess.run(
        [
            get_ffmpeg_exe(),
            "-hide_banner",
            "-c:v",
            "libvpx-vp9",
            "-i",
            str(path),
            *args,
            "-f",
            "rawvideo",
            "-",
        ],
        capture_output=True,
        check=True,
        timeout=20,
    )


class VideoTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.note = Path(folder.name) / "note.mp4"
        self.output = Path(folder.name) / "result.webm"

    def test_video_constraints_and_round_alpha(self):
        make_note(self.note, "testsrc2=s=480x480:r=30:d=5")
        data = convert(self.note)
        self.assertLessEqual(len(data), MAX_SIZE)
        self.assertNotIn(b"private", data)
        self.output.write_bytes(data)
        decoded = decode(self.output, "-vf", "alphaextract")
        info = decoded.stderr.decode().split("Stream mapping:")[0]
        self.assertIn("Video: vp9", info)
        self.assertIn("512x512", info)
        self.assertIn("Duration: 00:00:03.00", info)
        self.assertNotIn("Audio:", info)
        fps = int(re.search(r"(\d+) fps", info).group(1))
        self.assertLessEqual(fps, 30)
        alpha = decoded.stdout
        self.assertEqual(len(alpha), 512 * 512 * fps * 3)
        for i in range(0, len(alpha), 512 * 512):
            self.assertLess(alpha[i + 20 * 512 + 20], 10)
            self.assertLess(alpha[i + 490 * 512 + 490], 10)
            self.assertGreater(alpha[i + 256 * 512 + 256], 245)
            self.assertGreater(alpha[i + 256 * 512 + 15], 235)

    def test_seek_short_note(self):
        make_note(
            self.note,
            "color=c=red:s=384x384:d=1[r];color=c=blue:s=384x384:d=1[b];[r][b]concat=n=2:v=1:a=0",
        )
        self.output.write_bytes(convert(self.note, start=1))
        result = decode(self.output, "-frames:v", "1", "-vf", "crop=2:2,format=rgb24")
        self.assertIn(b"Duration: 00:00:01.00", result.stderr)
        self.assertGreater(result.stdout[2], 220)
        self.assertLess(result.stdout[0], 20)

    def test_bad_or_empty_input(self):
        self.note.write_bytes(b"invalid mp4")
        with self.assertRaises(ConversionError):
            convert(self.note)
        make_note(self.note)
        with self.assertRaises(ConversionError):
            convert(self.note, start=9)

    def test_two_sided_trim(self):
        from bot import parse_clip

        self.assertEqual(parse_clip(["7"]), (7, 3))
        for args in (["2", "1"], ["2", "2"], ["0", "3.1"]):
            with self.assertRaises(ValueError):
                parse_clip(args)
        make_note(self.note)
        self.output.write_bytes(convert(self.note, *parse_clip(["0,2", "0.8"])))
        result = decode(self.output, "-frames:v", "1", "-vf", "alphaextract")
        self.assertIn(b"Duration: 00:00:00.60", result.stderr)

    def test_seekable_preview(self):
        make_note(self.note, "testsrc2=s=384x384:r=25:d=12")
        original = self.note.read_bytes()
        data, strip = preview(original, 12)
        self.assertLess(data.index(b"moov"), data.index(b"mdat"))
        self.assertLess(len(data), len(original))
        self.assertNotIn(b"private", data)
        self.assertNotIn(b"soun", data)
        self.assertTrue(strip.startswith(b"\xff\xd8"))
