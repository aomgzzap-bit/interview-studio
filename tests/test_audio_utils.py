import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from interview_studio.audio_utils import (
    AudioError, check_ffmpeg, cleanup_file, load_audio_16k, save_upload, validate_extension,
)


def make_wav(path: Path, seconds=1.0, rate=44100):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        n = int(seconds * rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate))) for i in range(n)))


class ValidationTest(unittest.TestCase):
    def test_extensions(self):
        for name in ("a.mp3", "b.WAV", "c.m4a"):
            validate_extension(name)
        with self.assertRaises(AudioError):
            validate_extension("movie.mp4")

    def test_save_upload(self):
        with self.assertRaises(AudioError):
            save_upload(b"", "a.mp3")
        path = save_upload(b"abc", "../../evil.mp3")  # 경로 조작 문자열은 무시되어야 함
        try:
            self.assertEqual(path.name, "input.mp3")
            self.assertTrue(path.exists())
        finally:
            cleanup_file(path)
        self.assertFalse(path.parent.exists())


@unittest.skipUnless(check_ffmpeg(), "ffmpeg 필요")
class DecodeTest(unittest.TestCase):
    def test_wav_decodes_to_16k_mono(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "tone.wav"
            make_wav(p, seconds=1.0)
            audio = load_audio_16k(p)
        self.assertAlmostEqual(audio.size / 16000, 1.0, delta=0.05)
        self.assertEqual(audio.dtype.name, "float32")
        self.assertLessEqual(float(abs(audio).max()), 1.0)

    def test_corrupt_file_raises(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.wav"
            p.write_bytes(b"not audio at all")
            with self.assertRaises(AudioError):
                load_audio_16k(p)


if __name__ == "__main__":
    unittest.main()
