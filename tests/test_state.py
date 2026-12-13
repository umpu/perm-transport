"""Тесты scripts/state.py: слияние JSONL и разбор аргументов."""
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import state  # noqa: E402


class MergeJsonlTest(unittest.TestCase):
    def test_merge_dedupes_and_sorts(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp) / "base.jsonl"
            extra = pathlib.Path(tmp) / "extra.jsonl"
            base.write_text(
                '{"ts": "2026-12-13T10:05:00+00:00", "n": 2}\n', encoding="utf-8"
            )
            extra.write_text(
                '{"ts": "2026-12-13T10:00:00+00:00", "n": 1}\n'
                '{"ts": "2026-12-13T10:05:00+00:00", "n": 2}\n'
                '{"ts": "2026-12-13T10:10:00+00:00", "n": 3}\n',
                encoding="utf-8",
            )
            added = state.merge_jsonl(extra, base)
            rows = [json.loads(x) for x in base.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(added, 2)
        self.assertEqual([r["n"] for r in rows], [1, 2, 3])

    def test_merge_no_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp) / "base.jsonl"
            line = '{"ts": "2026-12-13T10:00:00+00:00"}\n'
            base.write_text(line, encoding="utf-8")
            extra = pathlib.Path(tmp) / "extra.jsonl"
            extra.write_text(line, encoding="utf-8")
            before = base.read_text(encoding="utf-8")
            self.assertEqual(state.merge_jsonl(extra, base), 0)
            self.assertEqual(base.read_text(encoding="utf-8"), before)


class RedactTest(unittest.TestCase):
    def test_redacts_url_credentials(self):
        text = "fatal: https://ghp_secret@github.com/o/r.git rejected"
        self.assertNotIn("ghp_secret", state.redact(text))
        self.assertIn("https://***@", state.redact(text))


if __name__ == "__main__":
    unittest.main()
