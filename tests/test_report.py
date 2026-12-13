"""Тесты отчёта: слияние, разбор журнала, рендер, устойчивость без detect."""
import builtins
import io
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stderr

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

import report  # noqa: E402


def snap(ts, date="13.12.2026", **kw):
    base = {"ts": ts, "date": date, "route": "03", "stop": 101100, "errors": []}
    base.update(kw)
    return base


class LoadSnapshotsTest(unittest.TestCase):
    def test_missing_file(self):
        snaps, bad = report.load_snapshots("/nope/none.jsonl")
        self.assertEqual((snaps, bad), ([], 0))

    def test_skips_broken_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "s.jsonl"
            path.write_text(
                '{"ts": "2026-12-13T10:00:00+00:00"}\n'
                "not json\n"
                "\n"
                '{"ts": "2026-12-13T10:05:00+00:00"}\n',
                encoding="utf-8",
            )
            snaps, bad = report.load_snapshots(path)
        self.assertEqual(len(snaps), 2)
        self.assertEqual(bad, 1)
        self.assertLess(snaps[0]["ts"], snaps[1]["ts"])

    def test_empty_file_renders_stub(self):
        snaps, bad = report.load_snapshots("/nope/none.jsonl")
        text = report.render(snaps, bad, "data/snapshots.jsonl")
        self.assertIn("данных нет", text)
        self.assertIn("src/patrol.py", text)


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.day = [
            snap(
                "2026-12-13T18:13:00+00:00",
                slots=[
                    {"min": 1096, "hhmm": "18:16", "ngr": "02", "headsign": "Пермь-I"},
                    {"min": 1100, "hhmm": "18:20", "ngr": "06", "headsign": "Пермь-I"},
                ],
                arrivals=[{"arrivalTime": "18:17:00", "arrivalMinutes": 4}],
                vehicles=[{"kodPe": 1, "gos": "А001АА59", "on_line": True, "eta": "18:30"}],
                n_moving=1,
            ),
            snap(
                "2026-12-13T18:25:00+00:00",
                slots=[
                    {"min": 1096, "hhmm": "18:16", "ngr": "02", "headsign": "Пермь-I"},
                    {"min": 1100, "hhmm": "18:20", "ngr": "06", "headsign": "Пермь-I"},
                ],
                arrivals=[],
                vehicles=[{"kodPe": 1, "gos": "А001АА59", "on_line": True}],
                n_moving=1,
            ),
        ]

    def test_sections_present(self):
        text = report.render(self.day, 0, "data/snapshots.jsonl")
        for title in (
            "# Отчёт патруля",
            "## Сводка",
            "## Расписание vs онлайн по слотам",
            "## Рейтинг источников",
            "## Фантомы",
            "## Пропуски",
            "## Приложение",
        ):
            self.assertIn(title, text)
        self.assertIn("18:16", text)

    def test_date_filter_falls_back_to_latest(self):
        err = io.StringIO()
        with redirect_stderr(err):
            text = report.render(self.day, 0, "data/snapshots.jsonl", "01.01.2020")
        self.assertIn("13.12.2026", text)
        self.assertIn("нет в данных", err.getvalue())

    def test_graceful_without_detect(self):
        """Без detect.py отчёт всё равно собирается и помечает эвристику."""
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "detect":
                raise ImportError("simulated")
            return real_import(name, *args, **kwargs)

        saved_module = sys.modules.pop("detect", None)
        builtins.__import__ = fake_import
        try:
            report.detect = None
            report.DETECT_NOTE = "detect.py недоступен (тест)"
            text = report.render(self.day, 0, "data/snapshots.jsonl")
        finally:
            builtins.__import__ = real_import
            if saved_module is not None:
                sys.modules["detect"] = saved_module
        self.assertIn("detect.py недоступен", text)
        self.assertIn("## Пропуски", text)


class HelpersTest(unittest.TestCase):
    def test_fmt_min(self):
        self.assertEqual(report.fmt_min(None), "—")
        self.assertEqual(report.fmt_min(3, plus=True), "+0:03")
        self.assertEqual(report.fmt_min(-2, plus=True), "-0:02")

    def test_hhmm_to_min(self):
        self.assertAlmostEqual(report.hhmm_to_min("18:16:30"), 1096.5, places=3)
        self.assertIsNone(report.hhmm_to_min("nope"))

    def test_match_arrivals_marks_phantoms(self):
        slots = {600: {"min": 600}}
        arrivals = [{"minute": 603, "time": "10:03"}, {"minute": 900, "time": "15:00"}]
        per_slot, phantoms = report.match_arrivals(slots, arrivals)
        self.assertEqual(len(per_slot[600]), 1)
        self.assertEqual(len(phantoms), 1)


if __name__ == "__main__":
    unittest.main()
