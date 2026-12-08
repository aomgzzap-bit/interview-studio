import math
import struct
import subprocess
import unittest
import wave
import io

from interview_studio.audio_utils import AudioError, check_ffmpeg, prepare_player_audio


def wav_bytes(seconds=3.0, rate=22050) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate))) for i in range(int(seconds * rate))
        ))
    return buf.getvalue()


class PlayerAudioTest(unittest.TestCase):
    def test_small_file_is_passed_through(self):
        data = wav_bytes(1.0)
        out, mime = prepare_player_audio(data, "a.wav")
        self.assertEqual((out, mime), (data, "audio/wav"))
        self.assertEqual(prepare_player_audio(b"x", "a.m4a")[1], "audio/mp4")

    def test_unsupported_extension(self):
        with self.assertRaises(AudioError):
            prepare_player_audio(b"x", "a.ogg")

    @unittest.skipUnless(check_ffmpeg(), "ffmpeg 필요")
    def test_large_file_is_transcoded_to_mp3(self):
        data = wav_bytes(3.0)
        out, mime = prepare_player_audio(data, "a.wav", max_original=1000)
        self.assertEqual(mime, "audio/mpeg")
        self.assertLess(len(out), len(data))
        self.assertTrue(out[:3] == b"ID3" or out[0] == 0xFF)  # mp3 헤더
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", "-"],
            input=out, capture_output=True, check=True,
        )
        self.assertAlmostEqual(float(probe.stdout.decode().strip()), 3.0, delta=0.2)

    @unittest.skipUnless(check_ffmpeg(), "ffmpeg 필요")
    def test_too_long_after_transcode_and_corrupt(self):
        with self.assertRaises(AudioError):
            prepare_player_audio(wav_bytes(3.0), "a.wav", max_original=1000, max_preview=100)
        with self.assertRaises(AudioError):
            prepare_player_audio(b"not audio" * 500, "a.wav", max_original=1000)


if __name__ == "__main__":
    unittest.main()
