"""Синтетические тесты детектора аномалий (только stdlib).

Главный кейс: в расписании есть слот 18:30, но реального автобуса под
него нет; при этом на карте «едет» борт-фантом, который ползёт вдвое
медленнее обычного и приезжает не к 18:30, а к следующему слоту 19:00.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import detect  # noqa: E402


SLOTS = [
    {"min": 18 * 60 + 30, "hhmm": "18:30", "headsign": "до Пермь-I", "ngr": "05"},
    {"min": 19 * 60 + 0, "hhmm": "19:00", "headsign": "до Пермь-I", "ngr": "14"},
    {"min": 19 * 60 + 30, "hhmm": "19:30", "headsign": "до Пермь-I", "ngr": "03"},
]

STOP_ALONG = 3284.9
GHOST_KOD = 9911
NORMAL_KOD = 9912


def _clock(minutes):
    minutes = int(minutes)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _snap(minutes, vehicles, arrivals=None, date="01.01.2026", slots=None):
    return {
        "ts": f"{date}T{_clock(minutes)}:00+00:00",
        "date": date,
        "route": "03",
        "stop": 101100,
        "stop_along": STOP_ALONG,
        "route_length": 9930.2,
        "slots": list(SLOTS if slots is None else slots),
        "arrivals": list(arrivals or []),
        "vehicles": list(vehicles),
        "errors": [],
    }


def _vehicle(kod, ngr, along, eta, gos=None):
    return {
        "kodPe": kod,
        "gos": gos or f"TEST{kod}",
        "ngr": ngr,
        "lat": 57.98,
        "lon": 56.20,
        "course": 60,
        "gps_time": "00:00",
        "off": 5.0,
        "along": along,
        "to_stop_m": STOP_ALONG - along,
        "eta": eta,
        "eta_next": "ул. Советской Армии",
        "lf": True,
    }


def ghost_case_snaps():
    """Срезы 18:10..18:58 каждые 2 мин.

    * под слот 18:30 никто не приезжает (arrivals пуст, eta нет у 18:30);
    * борт 9911 (нгр 05, «рейс» на 18:30) ползёт со скоростью ~3 км/ч
      и всё время показывает eta 19:00;
    * борт 9912 (нгр 14) едет нормально и подтверждает слот 19:00.
    """
    snaps = []
    for minutes in range(18 * 60 + 10, 18 * 60 + 58 + 1, 2):
        elapsed = minutes - (18 * 60 + 10)
        ghost_along = 1500.0 + elapsed * 50.0        # 50 м/мин = 3 км/ч
        normal_along = 500.0 + elapsed * 400.0       # 400 м/мин = 24 км/ч
        vehicles = [
            _vehicle(GHOST_KOD, "05", ghost_along, "19:00"),
            _vehicle(NORMAL_KOD, "14", normal_along, "19:00"),
        ]
        snaps.append(_snap(minutes, vehicles))
    return snaps


class GhostSuspectTest(unittest.TestCase):
    def test_detects_missing_1830_and_slow_ghost(self):
        ghosts = detect.ghost_suspects(ghost_case_snaps())
        self.assertTrue(ghosts, "фантом под слотом 18:30 не найден")
        ghost = ghosts[0]
        self.assertEqual(ghost["slot_hhmm"], "18:30")
        self.assertEqual(ghost["next_slot_hhmm"], "19:00")
        self.assertEqual(ghost["ghost_vehicle"], GHOST_KOD)
        self.assertLess(ghost["speed_kmh"], detect.SLOW_SPEED_KMH)
        self.assertGreaterEqual(ghost["confidence"], 0.5)
        self.assertLessEqual(ghost["confidence"], 1.0)
        self.assertTrue(any("не закрыт" in e for e in ghost["evidence"]))
        self.assertTrue(any("скорость" in e for e in ghost["evidence"]))

    def test_no_ghost_when_slot_is_covered(self):
        snaps = ghost_case_snaps()
        for snap in snaps:
            snap["arrivals"] = [{"arrivalTime": "18:31:00", "arrivalMinutes": 1, "lowFloor": True}]
        self.assertEqual(detect.ghost_suspects(snaps), [])

    def test_no_ghost_when_vehicle_moves_normally(self):
        snaps = []
        for minutes in range(18 * 60 + 10, 18 * 60 + 58 + 1, 2):
            elapsed = minutes - (18 * 60 + 10)
            along = 1200.0 + elapsed * 400.0  # 24 км/ч, никакого ползания
            snaps.append(_snap(minutes, [_vehicle(7777, "05", along, "18:32")]))
        self.assertEqual(detect.ghost_suspects(snaps), [])

    def test_slipped_forecast_does_not_confirm_slot(self):
        """Слот 18:30 «обещан», но к его наступлению прогноз уехал к 19:00."""
        slots = [
            {"min": 18 * 60 + 30, "hhmm": "18:30", "ngr": "05"},
            {"min": 19 * 60, "hhmm": "19:00", "ngr": "14"},
        ]
        snaps = []
        for minutes in range(18 * 60, 18 * 60 + 50, 2):
            # до 18:30 борт обещает 18:30, потом прогноз уезжает на 19:00
            eta = "18:30" if minutes <= 18 * 60 + 20 else "19:00"
            snaps.append(
                _snap(
                    minutes,
                    [_vehicle(4242, "05", 1000.0 + (minutes - 18 * 60) * 60, eta)],
                    slots=slots,
                )
            )
        gaps = [g["slot_hhmm"] for g in detect.gap_events(snaps)]
        self.assertIn("18:30", gaps)
        live = {row["static_hhmm"]: row for row in detect.slot_vs_live(snaps)}
        self.assertEqual(live["18:30"]["status"], "missing")


class GapEventsTest(unittest.TestCase):
    def test_missing_slot_reported(self):
        gaps = detect.gap_events(ghost_case_snaps())
        missing = [g["slot_hhmm"] for g in gaps]
        self.assertIn("18:30", missing)
        self.assertNotIn("19:30", missing, "слот вне окна наблюдения не должен считаться пропуском")
        gap = next(g for g in gaps if g["slot_hhmm"] == "18:30")
        self.assertEqual(gap["slot"], 18 * 60 + 30)
        self.assertGreater(gap["n_snapshots"], 0)


class EtaJumpsTest(unittest.TestCase):
    def test_forward_eta_jump_detected(self):
        snaps = []
        for i, minutes in enumerate(range(18 * 60, 18 * 60 + 12, 2)):
            eta = "18:12" if i < 3 else "18:40"  # скачок на 28 минут
            snaps.append(_snap(minutes, [_vehicle(5555, "09", 1000.0 + i * 100, eta)]))
        jumps = detect.eta_jumps(snaps)
        self.assertTrue(jumps)
        self.assertEqual(jumps[0]["kodPe"], 5555)
        self.assertGreater(jumps[0]["delta_min"], detect.ETA_JUMP_MIN)

    def test_stable_eta_has_no_jumps(self):
        snaps = [
            _snap(m, [_vehicle(5555, "09", 1000.0 + i * 100, "18:30")])
            for i, m in enumerate(range(18 * 60, 18 * 60 + 12, 2))
        ]
        self.assertEqual(detect.eta_jumps(snaps), [])


class SlotVsLiveTest(unittest.TestCase):
    def test_late_and_missing_classification(self):
        # слот 18:00 закрыт прибытием 17:50 (early, −10 мин),
        # слот 18:30 закрыт прибытием 18:40 (late, +10 мин),
        # слот 19:00 ещё не наступил и в отчёт не попадает.
        slots = [
            {"min": 18 * 60, "hhmm": "18:00", "ngr": "01"},
            {"min": 18 * 60 + 30, "hhmm": "18:30", "ngr": "05"},
            {"min": 19 * 60, "hhmm": "19:00", "ngr": "14"},
        ]
        plan = [17 * 60 + 50, 18 * 60 + 40]
        snaps = []
        for minutes in range(17 * 60 + 40, 18 * 60 + 50, 2):
            # онлайн показывает только ещё не наступившие прибытия
            arrivals = [
                {"arrivalTime": f"{_clock(when)}:00", "arrivalMinutes": when - minutes, "lowFloor": True}
                for when in plan
                if minutes - 5 <= when <= minutes + 240
            ]
            snaps.append(_snap(minutes, [], arrivals=arrivals, slots=slots))

        report = {row["static_hhmm"]: row for row in detect.slot_vs_live(snaps)}
        self.assertEqual(report["18:00"]["status"], "early")
        self.assertLess(report["18:00"]["delta_min"], 0)
        self.assertEqual(report["18:30"]["status"], "late")
        self.assertGreater(report["18:30"]["delta_min"], detect.TOL)
        self.assertNotIn("19:00", report, "будущий слот не должен попадать в отчёт")


class SourceTrustTest(unittest.TestCase):
    def _write(self, snaps):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for snap in snaps:
                fh.write(json.dumps(snap, ensure_ascii=False) + "\n")
            fh.write("{this is not json}\n")
        self.addCleanup(os.remove, path)
        return path

    def test_scores_and_bad_lines(self):
        # в этом наборе arrivals подтверждает слот 18:30, но не 18:00;
        # борт 7801 даёт eta на 18:30 и 19:00
        snaps = []
        slots = [
            {"min": 18 * 60, "hhmm": "18:00", "ngr": "01"},
            {"min": 18 * 60 + 30, "hhmm": "18:30", "ngr": "05"},
            {"min": 19 * 60, "hhmm": "19:00", "ngr": "14"},
        ]
        for minutes in range(17 * 60 + 45, 19 * 60 + 10, 3):
            arrivals = []
            if 18 * 60 <= minutes < 18 * 60 + 3:
                arrivals.append({"arrivalTime": "18:31:00", "arrivalMinutes": 1, "lowFloor": True})
            eta = "18:30" if minutes < 18 * 60 + 30 else "19:00"
            snaps.append(_snap(minutes, [_vehicle(7801, "05", 1000.0, eta)], arrivals, slots=slots))

        path = self._write(snaps)
        trust = detect.source_trust(path)
        self.assertEqual(trust["bad_lines"], 1)
        self.assertGreater(trust["n_snapshots"], 0)
        names = {c["channel"] for c in trust["channels"]}
        self.assertEqual(names, {"arrivals_forecast", "per_vehicle_eta", "static_schedule"})
        for channel in trust["channels"]:
            self.assertIsNotNone(channel["score"])
            self.assertGreaterEqual(channel["score"], 0)
            self.assertLessEqual(channel["score"], 100)
        self.assertEqual(trust["ranking"][0], trust["channels"][0]["channel"])

    def test_missing_file_is_safe(self):
        trust = detect.source_trust("/nonexistent/definitely-not-here.jsonl")
        self.assertEqual(trust["n_snapshots"], 0)
        self.assertTrue(all(c["score"] is None for c in trust["channels"]))


class RobustnessTest(unittest.TestCase):
    def test_empty_input(self):
        for func in (detect.ghost_suspects, detect.gap_events, detect.eta_jumps, detect.slot_vs_live):
            self.assertEqual(func([]), [])

    def test_broken_entries_do_not_crash(self):
        snaps = [
            {"ts": None, "date": "01.01.2026", "slots": None, "arrivals": None, "vehicles": None},
            {"ts": "not-a-date", "date": None, "slots": [{"min": None}, {}], "vehicles": [{}]},
            {"date": "01.01.2026", "slots": [{"min": 1110, "hhmm": "18:30"}],
             "vehicles": [{"kodPe": None, "eta": None}, {"kodPe": 1, "eta": "bad", "along": None}]},
            "не словарь",
        ]
        for func in (detect.ghost_suspects, detect.gap_events, detect.eta_jumps, detect.slot_vs_live):
            func(snaps)  # не должно падать

    def test_night_slots_and_midnight_rollover(self):
        # наблюдение 23:40 → 00:20, срез ts переходит через полночь
        slots = [
            {"min": 23 * 60 + 50, "hhmm": "23:50", "ngr": "01"},
            {"min": 24 * 60 + 10, "hhmm": "00:10", "ngr": "02"},
        ]
        snaps = []
        for minutes in (23 * 60 + 40, 23 * 60 + 48, 23 * 60 + 55, 24 * 60, 24 * 60 + 5, 24 * 60 + 12):
            clock = _clock(minutes % 1440)
            snaps.append(
                {
                    "ts": f"01.01.2026T{clock}:00+00:00",
                    "date": "01.01.2026",
                    "slots": slots,
                    "arrivals": [],
                    "vehicles": [],
                }
            )
        gaps = detect.gap_events(snaps)
        self.assertIsInstance(gaps, list)  # главное — не упасть и не путать сутки
        self.assertTrue(detect.slot_vs_live(snaps))

    def test_slots_with_min_over_1440(self):
        """Слоты после полуночи приходят как min>1440 — не должно падать."""
        slots = [
            {"min": 23 * 60 + 30, "hhmm": "23:30", "ngr": "01"},
            {"min": 24 * 60 + 30, "hhmm": "00:30", "ngr": "02"},
        ]
        snaps = []
        for minutes in (23 * 60 + 20, 23 * 60 + 29, 23 * 60 + 35, 23 * 60 + 50,
                        24 * 60 + 10, 24 * 60 + 40):
            snaps.append(
                {
                    "ts": f"01.01.2026T{_clock(minutes % 1440)}:00+00:00",
                    "date": "01.01.2026",
                    "slots": slots,
                    "arrivals": [],
                    "vehicles": [],
                }
            )
        rows = detect.slot_vs_live(snaps)
        self.assertTrue(rows)
        self.assertTrue(all(r["status"] == "missing" for r in rows))

    def test_report_renders(self):
        text = detect.report(ghost_case_snaps(), detect.source_trust("/nonexistent/x.jsonl"))
        self.assertIn("ФАНТОМНЫЕ", text)
        self.assertIn("18:30", text)


if __name__ == "__main__":
    unittest.main()


class EtaRollbackTest(unittest.TestCase):
    """Кейс 14.12.2026: прогноз 22:05 → 21:56 (минус 9 минут)."""

    def _snaps(self):
        rows = [
            (21 * 60 + 38, "22:05"),
            (21 * 60 + 39, "22:05"),
            (21 * 60 + 40, "21:56"),
            (21 * 60 + 41, "21:56"),
            (21 * 60 + 42, "21:56"),
            (21 * 60 + 43, "21:56"),
            (21 * 60 + 44, "21:56"),
        ]
        return [
            _snap(m, [_vehicle(7615, "10", 1500.0, eta)]) for m, eta in rows
        ]

    def test_detects_rollback(self):
        events = detect.eta_rollbacks(self._snaps())
        self.assertEqual(len(events), 1)
        e = events[0]
        self.assertEqual(e["from_hhmm"], "22:05")
        self.assertEqual(e["to_hhmm"], "21:56")
        self.assertGreaterEqual(e["rollback_min"], 8)

    def test_marks_stuck_forecast(self):
        e = detect.eta_rollbacks(self._snaps())[0]
        self.assertGreaterEqual(e["stuck_after"], detect.ETA_STUCK_MIN)
        self.assertTrue(e["stuck"])

    def test_normal_countdown_not_reported(self):
        rows = [(21 * 60 + i, "21:56") for i in range(6)]
        snaps = [_snap(m, [_vehicle(1, "01", 1500.0, eta)]) for m, eta in rows]
        self.assertEqual(detect.eta_rollbacks(snaps), [])


class ArrivalOutlierTest(unittest.TestCase):
    """Выбросы списка ближайших прибытий (то, что видит пассажир)."""

    def _snap_with_arrival(self, minutes, hhmm):
        return _snap(minutes, [], arrivals=[{"arrivalTime": hhmm + ":00", "arrivalMinutes": 0}])

    def test_drop_when_bus_leaves_depot(self):
        """21:35 22:05 → 21:40 21:56: откат на 9 минут."""
        snaps = [
            self._snap_with_arrival(21 * 60 + 30, "22:04"),
            self._snap_with_arrival(21 * 60 + 35, "22:05"),
            self._snap_with_arrival(21 * 60 + 40, "21:56"),
        ]
        events = detect.arrival_outliers(snaps)
        self.assertEqual(len(events), 1)
        e = events[0]
        self.assertEqual(e["kind"], "drop")
        self.assertEqual(e["prev_hhmm"], "22:05")
        self.assertEqual(e["cur_hhmm"], "21:56")
        self.assertAlmostEqual(e["delta_min"], -9, delta=1)

    def test_jump_when_bus_disappears(self):
        """21:25 21:29 → 21:30 22:04: скачок на 35 минут."""
        snaps = [
            self._snap_with_arrival(21 * 60 + 25, "21:29"),
            self._snap_with_arrival(21 * 60 + 30, "22:04"),
        ]
        events = detect.arrival_outliers(snaps)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "jump")
        self.assertGreaterEqual(events[0]["delta_min"], 30)

    def test_normal_countdown_ignored(self):
        snaps = [self._snap_with_arrival(21 * 60 + i, "21:56") for i in range(0, 6)]
        self.assertEqual(detect.arrival_outliers(snaps), [])

    def test_big_gap_ignored(self):
        """Срезы через час — сравнивать нельзя, это не выброс."""
        snaps = [
            self._snap_with_arrival(21 * 60, "22:00"),
            self._snap_with_arrival(22 * 60 + 30, "23:30"),
        ]
        self.assertEqual(detect.arrival_outliers(snaps), [])

    def test_summary_counts(self):
        snaps = [
            self._snap_with_arrival(21 * 60 + 25, "21:29"),
            self._snap_with_arrival(21 * 60 + 30, "22:04"),
            self._snap_with_arrival(21 * 60 + 35, "22:05"),
            self._snap_with_arrival(21 * 60 + 40, "21:56"),
        ]
        ev = detect.arrival_outliers(snaps)
        s = detect.arrival_outliers_summary(ev)
        self.assertEqual(s["jumps"], 1)
        self.assertEqual(s["drops"], 1)
        self.assertEqual(s["total"], 2)
