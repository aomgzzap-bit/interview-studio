import logging
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from interview_studio import logging_setup
from interview_studio.config import Settings, resolve_runtime


class ConfigTest(unittest.TestCase):
    def test_defaults_and_env(self):
        env = {"HF_TOKEN": "  hf_abcdefghijk ", "WHISPER_MODEL": "medium", "BATCH_SIZE": "abc", "LOG_LEVEL": "bogus"}
        with mock.patch.dict(os.environ, env, clear=True):
            s = Settings.from_env()
        self.assertEqual(s.hf_token, "hf_abcdefghijk")
        self.assertEqual((s.whisper_model, s.device, s.compute_type, s.language), ("medium", "cpu", "int8", "ko"))
        self.assertEqual(s.batch_size, 4)
        self.assertEqual(s.log_level, "INFO")

    def test_empty_token_is_none(self):
        with mock.patch.dict(os.environ, {"HF_TOKEN": "  "}, clear=True):
            self.assertIsNone(Settings.from_env().hf_token)

    def test_resolve_runtime(self):
        self.assertEqual(resolve_runtime("mps", "float16")[:2], ("cpu", "int8"))
        self.assertEqual(resolve_runtime("cpu", "int8")[:2], ("cpu", "int8"))
        self.assertEqual(resolve_runtime("cuda", "float16")[:2], ("cuda", "float16"))
        self.assertTrue(resolve_runtime("cpu", "float16")[2])


class LoggingTest(unittest.TestCase):
    def test_token_redaction_including_traceback(self):
        fmt = logging_setup.RedactingFormatter("%(message)s")
        try:
            raise ValueError("auth failed hf_AbCdEfGhIjKlMn")
        except ValueError:
            import sys
            rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "token=hf_AbCdEfGhIjKlMn", None, sys.exc_info())
        out = fmt.format(rec)
        self.assertNotIn("AbCdEfGhIjKlMn", out)
        self.assertIn("hf_***", out)

    def test_setup_creates_file_and_memory_buffer(self):
        with tempfile.TemporaryDirectory() as d:
            logging_setup._configured = False
            lg = logging.getLogger(logging_setup.LOGGER_NAME)
            lg.handlers.clear()
            s = replace(Settings.from_env(), log_dir=Path(d), log_level="INFO")
            logging_setup.setup_logging(s)
            logging.getLogger("interview_studio.test").warning("테스트 경고 hf_SecretSecret123")
            for h in lg.handlers:
                h.flush()
            text = (Path(d) / logging_setup.LOG_FILE_NAME).read_text(encoding="utf-8")
            self.assertIn("테스트 경고", text)
            self.assertNotIn("SecretSecret123", text)
            self.assertTrue(any("테스트 경고" in l for l in logging_setup.MEMORY_HANDLER.lines()))
            for h in list(lg.handlers):  # 임시 폴더 삭제 전에 파일 핸들 닫기
                h.close(); lg.handlers.remove(h)
            logging_setup._configured = False


if __name__ == "__main__":
    unittest.main()
