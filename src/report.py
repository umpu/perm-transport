#!/usr/bin/env python3
"""Markdown-отчёт по накопленным срезам `data/snapshots.jsonl`.

Запуск:

    PYTHONPATH=src python3 src/report.py
    PYTHONPATH=src python3 src/report.py --date 13.12.2026 --out reports/latest.md

Отчёт пишется в `reports/latest.md` и печатается в stdout.

Источник аналитики — `src/detect.py`:
    slot_vs_live(snaps)      статика vs онлайн по слотам;
    ghost_suspects(snaps)    фантомные автобусы;
    gap_events(snaps)        пропуски по расписанию;
    eta_jumps(snaps)         скачки прогноза;
    source_trust(path)       рейтинг достоверности источников.
Если модуль недоступен или функция упала, включается встроенная эвристика,
а в отчёте появляется пометка (TODO: оставить только детекторы detect.py).
"""
import argparse
import datetime as dt
import json
import pathlib
import re
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_DATA = ROOT / "data" / "snapshots.jsonl"
DEFAULT_OUT = ROOT / "reports" / "latest.md"

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import config  # noqa: E402

# --- необязательные детекторы -------------------------------------------------
detect = None
DETECT_NOTE = ""
try:
    import detect  # noqa: E402
except ImportError:
    DETECT_NOTE = "src/detect.py не найден — используется встроенная эвристика (TODO)."
except Exception as exc:  # noqa: BLE001  сломанный detect.py не должен ронять отчёт
    DETECT_NOTE = "src/detect.py не импортируется (%s) — встроенная эвристика." % exc

MATCH_WINDOW_MIN = 30  # онлайн-прибытие дальше этого от слота — фантом
EXPECTED_LOOKBACK_MIN = 60  # окно «слот должен был уже уехать» для пропусков
GAP_MIN = 15  # разрыв между срезами, после которого это «дыра наблюдений»
STALE_GPS_MIN = 15  # насколько может отставать gps_time борта
TOP_ITEMS = 12  # сколько строк фантомов/пропусков/скачков печатать


def log(msg):
    print("report: %s" % msg, file=sys.stderr)


# --- разбор данных ------------------------------------------------------------
def parse_ts(value):
    """`ts` — время Перми с суффиксом +00:00; возвращаем настенные часы."""
    try:
        return dt.datetime.fromisoformat(str(value)).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def load_snapshots(path):
    """Прочитать JSONL. Возвращает (snapshots, число битых строк)."""
    path = pathlib.Path(path)
    if not path.exists():
        return [], 0
    snaps, bad = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(obj, dict) and parse_ts(obj.get("ts")):
            snaps.append(obj)
        else:
            bad += 1
    snaps.sort(key=lambda s: s["ts"])
    return snaps, bad


def snap_errors(snap):
    return [str(e) for e in (snap.get("errors") or [])]


def has_error(snap, prefix):
    return any(e.startswith(prefix) for e in snap_errors(snap))


def hhmm_to_min(value):
    """'18:16:32' / '18:16' → минуты от полуночи (float)."""
    m = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?", str(value or ""))
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2)) + (int(m.group(3) or 0) / 60.0)


def fmt_min(m, plus=False):
    if m is None:
        return "—"
    sign = "-" if m < 0 else ("+" if plus else "")
    m = abs(m)
    return "%s%d:%02d" % (sign, int(m // 60), int(round(m % 60)))


def fmt_num(value, digits=1):
    if value is None:
        return "—"
    return ("%%.%df" % digits) % value


def truncate(text, limit=48):
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def rel(path):
    try:
        return str(pathlib.Path(path).resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


# --- встроенная эвристика (fallback без detect.py) ----------------------------
def group_by_date(snaps):
    groups = {}
    for snap in snaps:
        groups.setdefault(str(snap.get("date") or ""), []).append(snap)
    return groups


def date_key(date_str):
    """'13.12.2026' → date (для сортировки)."""
    try:
        return dt.date(*reversed([int(x) for x in date_str.split(".")]))
    except (ValueError, TypeError):
        return dt.date.min


def snap_minutes(snap):
    ts = parse_ts(snap.get("ts"))
    return ts.hour * 60 + ts.minute + ts.second / 60.0 if ts else None


def date_slots(snaps):
    slots = {}
    for snap in snaps:
        for slot in snap.get("slots") or []:
            if not isinstance(slot, dict):
                continue
            minute = slot.get("min")
            if not isinstance(minute, (int, float)) or isinstance(minute, bool):
                minute = hhmm_to_min(slot.get("hhmm"))
            if minute is None:
                continue
            slots.setdefault(int(minute), dict(slot, min=int(minute)))
    return dict(sorted(slots.items()))


def unique_arrivals(snaps):
    seen = {}
    for snap in snaps:
        for arr in snap.get("arrivals") or []:
            if not isinstance(arr, dict):
                continue
            minute = hhmm_to_min(arr.get("arrivalTime"))
            if minute is None:
                continue
            key = int(round(minute * 60))
            seen.setdefault(key, {"minute": minute, "time": str(arr.get("arrivalTime"))})
    return [seen[k] for k in sorted(seen)]


def match_arrivals(slots, arrivals):
    per_slot = {minute: [] for minute in slots}
    phantoms = []
    for arr in arrivals:
        if not slots:
            phantoms.append(arr)
            continue
        nearest = min(slots, key=lambda m: abs(m - arr["minute"]))
        delta = arr["minute"] - nearest
        if abs(delta) <= MATCH_WINDOW_MIN:
            per_slot[nearest].append(delta)
        else:
            phantoms.append(dict(arr, delta=delta, nearest=nearest))
    return per_slot, phantoms


def slot_observations(snaps, slots):
    counts = {minute: 0 for minute in slots}
    for snap in snaps:
        now = snap_minutes(snap)
        if now is None:
            continue
        for minute in slots:
            if now - EXPECTED_LOOKBACK_MIN <= minute < now - 5:
                counts[minute] += 1
    return counts


def builtin_slot_rows(day):
    """Fallback-таблица «слот × онлайн», когда detect.py недоступен."""
    slots = date_slots(day)
    arrivals = unique_arrivals(day)
    per_slot, phantoms = match_arrivals(slots, arrivals)
    obs = slot_observations(day, slots)
    rows = {}
    for minute, slot in slots.items():
        deltas = per_slot.get(minute, [])
        observations = obs.get(minute, 0)
        mean = statistics.fmean(deltas) if deltas else None
        if deltas:
            tol = config.SLOT_TOLERANCE_MIN
            status = "late" if mean > tol else ("early" if mean < -tol else "ok")
        elif observations:
            status = "missing"
        else:
            status = "no_data"
        rows[minute] = {
            "slot_hhmm": slot.get("hhmm") or fmt_min(minute).lstrip("+"),
            "ngr": slot.get("ngr") or "—",
            "headsign": slot.get("headsign") or "",
            "observations": observations,
            "confirmed": len(deltas),
            "mean": mean,
            "min": min(deltas) if deltas else None,
            "max": max(deltas) if deltas else None,
            "status": status,
        }
    return rows, phantoms


def builtin_phantoms(day, phantoms):
    """Фантомы без detect.py: лишние прибытия, дубли, борта вне линии, старый GPS."""
    out = []
    for item in phantoms:
        out.append(
            "онлайн-прибытие %s вне допуска ближайшего слота (%s мин)"
            % (item.get("time"), fmt_min(item.get("delta"), plus=True))
        )
    dup, off_route, stale = {}, {}, {}
    for snap in day:
        ts = parse_ts(snap.get("ts"))
        now = snap_minutes(snap)
        seen = {}
        for veh in snap.get("vehicles") or []:
            if not isinstance(veh, dict):
                continue
            gos = veh.get("gos") or veh.get("kodPe")
            if not gos:
                continue
            seen[gos] = seen.get(gos, 0) + 1
            if veh.get("on_line") is False:
                off_route[gos] = off_route.get(gos, 0) + 1
            gps = hhmm_to_min(veh.get("gps_time"))
            if gps is not None and now is not None and now - gps > STALE_GPS_MIN:
                stale[gos] = stale.get(gos, 0) + 1
        for gos, count in seen.items():
            if count > 1:
                dup[gos] = max(dup.get(gos, 0), count - 1)
    for gos, count in sorted(dup.items(), key=lambda kv: -kv[1]):
        out.append("борт %s дублируется в одном срезе (×%d)" % (gos, count + 1))
    for gos, count in sorted(off_route.items(), key=lambda kv: -kv[1])[:TOP_ITEMS]:
        out.append("борт %s вне линии (on_line=false), срезов: %d" % (gos, count))
    for gos, count in sorted(stale.items(), key=lambda kv: -kv[1])[:TOP_ITEMS]:
        out.append("борт %s с устаревшим GPS > %d мин, срезов: %d" % (gos, STALE_GPS_MIN, count))
    return out


def builtin_gaps(day):
    """Пропуски без detect.py: дыры в наблюдении и неподтверждённые слоты."""
    out = []
    times = [parse_ts(s.get("ts")) for s in day if parse_ts(s.get("ts"))]
    for prev, cur in zip(times, times[1:]):
        delta = (cur - prev).total_seconds() / 60.0
        if delta > GAP_MIN:
            out.append(
                "нет срезов %s → %s (%s мин)"
                % (prev.strftime("%d.%m %H:%M"), cur.strftime("%d.%m %H:%M"), fmt_num(delta, 0))
            )
    rows, _ = builtin_slot_rows(day)
    for row in rows.values():
        if row["status"] == "missing":
            out.append(
                "слот %s (№%s) не подтверждён онлайном: наблюдений %d, подтверждений %d"
                % (row["slot_hhmm"], row["ngr"], row["observations"], row["confirmed"])
            )
    return out


def builtin_source_scores(snaps):
    """Fallback-рейтинг источников: доступность + наполнение, 0..100."""
    total = len(snaps) or 1
    have_geom = sum(1 for s in snaps if "stop_along" in s)
    have_tt = sum(1 for s in snaps if s.get("slots") and not has_error(s, "timetable_error"))
    have_arr = sum(1 for s in snaps if "arrivals" in s and not has_error(s, "arrivals:"))
    arr_nonempty = sum(1 for s in snaps if s.get("arrivals"))
    have_mov = sum(1 for s in snaps if "vehicles" in s and not has_error(s, "moving:"))
    mov_nonempty = sum(1 for s in snaps if s.get("n_moving"))
    etas = [v for s in snaps for v in (s.get("vehicles") or []) if isinstance(v, dict)]
    eta_ratio = (sum(1 for v in etas if v.get("eta")) / len(etas)) if etas else 0.0

    def score(availability, quality=1.0):
        return round(100 * (0.7 * availability + 0.3 * quality))

    return [
        {"channel": "Расписание (timetable)", "score": score(have_tt / total), "note": "%d/%d срезов" % (have_tt, len(snaps))},
        {"channel": "Геометрия маршрута", "score": score(have_geom / total), "note": "%d/%d срезов" % (have_geom, len(snaps))},
        {"channel": "Онлайн-прибытия", "score": score(have_arr / total, arr_nonempty / total), "note": "%d/%d непустых" % (arr_nonempty, len(snaps))},
        {"channel": "GPS-позиции (moving)", "score": score(have_mov / total, mov_nonempty / total), "note": "%d/%d непустых" % (mov_nonempty, len(snaps))},
        {"channel": "Прогноз борта (ETA)", "score": score(have_mov / total, eta_ratio), "note": "заполнен у %d%% бортов" % round(100 * eta_ratio)},
    ]


# --- адаптеры к detect.py -----------------------------------------------------
def _call(name, *args):
    fn = getattr(detect, name, None) if detect is not None else None
    if not callable(fn):
        return None
    try:
        return fn(*args)
    except Exception as exc:  # noqa: BLE001
        log("detect.%s упал: %s" % (name, exc))
        return None


def get_slot_rows(day, phantoms_builtin):
    """Строки «слот × онлайн». Приоритет — detect.slot_vs_live."""
    live = _call("slot_vs_live", day)
    if live is None:
        return builtin_slot_rows(day)[0], False

    # База — всё расписание дня; вердикты detect накладываем поверх.
    builtin, _ = builtin_slot_rows(day)
    rows = {
        minute: dict(row, status="no_data", confirmed=0, live_hhmm=None)
        for minute, row in builtin.items()
    }
    gaps_by_slot = {
        e.get("slot"): e
        for e in (_call("gap_events", day) or [])
        if isinstance(e, dict)
    }
    overlaid = set()
    for item in live:
        if not isinstance(item, dict):
            continue
        minute = item.get("slot")
        if minute is None:
            continue
        minute = int(round(float(minute)))
        status = item.get("status")
        row = rows.get(minute, {
            "slot_hhmm": item.get("static_hhmm") or fmt_min(minute).lstrip("+"),
            "ngr": "—",
            "headsign": "",
            "observations": 0,
            "confirmed": 0,
            "mean": None,
            "min": None,
            "max": None,
        })
        row["status"] = status if status in ("ok", "late", "early", "missing") else "ok"
        row["observations"] = item.get("n_observations") or row["observations"]
        row["confirmed"] = 0 if status == "missing" else 1
        row["mean"] = item.get("delta_min")
        row["min"] = item.get("delta_min")
        row["max"] = item.get("delta_min")
        row["live_hhmm"] = item.get("live_hhmm")
        row["source"] = item.get("source")
        overlaid.add(minute)
        gap = gaps_by_slot.get(minute)
        if gap and gap.get("ngr"):
            row["ngr"] = gap["ngr"]
        rows[minute] = row
    # Слоты, о которых detect молчит, берут вердикт встроенной эвристики.
    for minute, row in rows.items():
        if minute in overlaid:
            continue
        row["status"] = builtin[minute]["status"]
        row["confirmed"] = builtin[minute]["confirmed"]
        row["mean"] = builtin[minute]["mean"]
    return dict(sorted(rows.items())), True


def get_phantoms(day, builtin):
    ghosts = _call("ghost_suspects", day)
    if ghosts is None:
        return builtin_phantoms(day, builtin), False
    return ghosts, True


def get_gaps(day):
    gaps = _call("gap_events", day)
    if gaps is None:
        return builtin_gaps(day), False
    return gaps, True


def get_arrival_outliers(day):
    r = _call("arrival_outliers", day)
    return (r or []), r is not None


def get_rollbacks(day):
    r = _call("eta_rollbacks", day)
    return (r or []), r is not None


def get_jumps(day):
    jumps = _call("eta_jumps", day)
    return (jumps or []), jumps is not None


def get_sources(data_path, snaps):
    trust = _call("source_trust", data_path)
    if isinstance(trust, dict) and trust.get("channels"):
        return trust["channels"], True
    return builtin_source_scores(snaps), False


# --- агрегаты ----------------------------------------------------------------
def vehicle_stats(snaps):
    gos, kod = set(), set()
    per_snap, on_line, total_veh = [], 0, 0
    for snap in snaps:
        vehicles = [v for v in (snap.get("vehicles") or []) if isinstance(v, dict)]
        per_snap.append(len(vehicles))
        for veh in vehicles:
            total_veh += 1
            if veh.get("gos"):
                gos.add(veh["gos"])
            if veh.get("kodPe") is not None:
                kod.add(veh["kodPe"])
            if veh.get("on_line"):
                on_line += 1
    return {
        "unique_gos": len(gos),
        "unique_kod": len(kod),
        "avg": statistics.fmean(per_snap) if per_snap else 0.0,
        "max": max(per_snap) if per_snap else 0,
        "on_line_share": (on_line / total_veh) if total_veh else 0.0,
    }


def error_stats(snaps):
    stats = {}
    for snap in snaps:
        for err in snap_errors(snap):
            key = err.split(":")[0].strip() or err
            stats[key] = stats.get(key, 0) + 1
    return dict(sorted(stats.items(), key=lambda kv: -kv[1]))


def coverage(snaps):
    times = [parse_ts(s["ts"]) for s in snaps]
    span = (times[-1] - times[0]).total_seconds() / 3600.0 if len(times) > 1 else 0.0
    expected = max(1, int(round(span * 60 / 5)) + 1) if span else 1
    return {"first": times[0], "last": times[-1], "span_h": span, "expected": expected}


STATUS_RU = {"ok": "ок", "late": "опаздывает", "early": "раньше", "missing": "пропуск", "no_data": "нет данных"}


# --- рендер Markdown ----------------------------------------------------------
def render(snaps, bad_lines, data_path, date_filter=None):
    lines = []
    add = lines.append
    if not snaps:
        add("# Отчёт патруля — данных нет")
        add("")
        add("Файл `%s` пуст или отсутствует." % rel(data_path))
        add("Запустите `PYTHONPATH=src python3 src/patrol.py` и повторите отчёт.")
        return "\n".join(lines) + "\n"

    dates = group_by_date(snaps)
    target = date_filter if date_filter in dates else sorted(dates, key=date_key)[-1]
    if date_filter and date_filter not in dates:
        log("даты %s нет в данных — беру %s" % (date_filter, target))
    day = dates[target]

    builtin_phantoms_list = builtin_slot_rows(day)[1]
    rows, rows_external = get_slot_rows(day, builtin_phantoms_list)
    phantoms, ph_external = get_phantoms(day, builtin_phantoms_list)
    gaps, gaps_external = get_gaps(day)
    jumps, jumps_external = get_jumps(day)
    rollbacks, rollbacks_external = get_rollbacks(day)
    outliers, outliers_external = get_arrival_outliers(day)
    sources, src_external = get_sources(data_path, snaps)
    vehicles = vehicle_stats(day)
    cov = coverage(snaps)
    route = day[-1].get("route", "—")
    stop = day[-1].get("stop", "—")
    tol = config.SLOT_TOLERANCE_MIN

    add("# Отчёт патруля — маршрут %s, остановка %s" % (route, stop))
    add("")
    add("Данные: `%s` · дата детализации **%s** · срезов всего: **%d**" % (rel(data_path), target, len(snaps)))
    add("")
    if DETECT_NOTE:
        add("> %s" % DETECT_NOTE)
        add("")

    add("## Сводка")
    add("")
    add("| Показатель | Значение |")
    add("| --- | --- |")
    add("| Период наблюдений | %s → %s |" % (cov["first"].strftime("%d.%m.%Y %H:%M"), cov["last"].strftime("%d.%m %H:%M")))
    add("| Длительность | %s ч |" % fmt_num(cov["span_h"], 1))
    add("| Срезов | %d (ожидалось ~%d, покрытие %d%%) |" % (len(snaps), cov["expected"], round(100 * min(len(snaps) / cov["expected"], 1.0))))
    add("| Бортов (уникальных) | %d по госномеру / %d по kodPe |" % (vehicles["unique_gos"], vehicles["unique_kod"]))
    add("| Бортов в срезе | в среднем %s, максимум %d |" % (fmt_num(vehicles["avg"]), vehicles["max"]))
    add("| Доля бортов на линии | %d%% |" % round(100 * vehicles["on_line_share"]))
    add("| Слотов в расписании | %d |" % len(date_slots(day)))
    add("| Онлайн-прибытий (уникальных) | %d |" % len(unique_arrivals(day)))
    add("| Битых строк в JSONL | %d |" % bad_lines)
    add("")

    add("### По датам")
    add("")
    add("| Дата | Срезов | Период | Бортов (уник.) |")
    add("| --- | --- | --- | --- |")
    for name in sorted(dates, key=date_key):
        part = dates[name]
        v = vehicle_stats(part)
        add("| %s | %d | %s–%s | %d |" % (name, len(part), parse_ts(part[0]["ts"]).strftime("%H:%M"), parse_ts(part[-1]["ts"]).strftime("%H:%M"), v["unique_gos"]))
    add("")

    add("## Расписание vs онлайн по слотам")
    add("")
    add("Допуск: ±%d мин. Отклонение = онлайн − расписание (плюс — автобус пришёл позже)." % tol)
    if not rows_external:
        add("")
        add("_detect.slot_vs_live недоступен — таблица собрана встроенной эвристикой (TODO)._")
    add("")
    counts = {}
    for row in rows.values():
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    add("| Статус | Слотов |")
    add("| --- | --- |")
    for status in ("ok", "late", "early", "missing", "no_data"):
        if counts.get(status):
            add("| %s | %d |" % (STATUS_RU[status], counts[status]))
    add("")
    add("| Слот | № | Направление | Наблюдений | Откл. | Онлайн | Статус |")
    add("| --- | --- | --- | --- | --- | --- | --- |")
    for row in rows.values():
        add(
            "| %s | %s | %s | %d | %s | %s | %s |"
            % (
                row["slot_hhmm"],
                row["ngr"],
                truncate(row["headsign"]),
                row["observations"],
                fmt_min(row["mean"], plus=True),
                row.get("live_hhmm") or "—",
                STATUS_RU.get(row["status"], row["status"]),
            )
        )
    add("")

    add("## Рейтинг источников")
    add("")
    add("| # | Источник | Оценка | Данные |")
    add("| --- | --- | --- | --- |")
    ranked = sorted(sources, key=lambda c: (c.get("score") is None, -(c.get("score") or 0)))
    for rank, item in enumerate(ranked, 1):
        score = item.get("score")
        note = item.get("note")
        if not note:
            note = "подтв. %s / проп. %s, avg %s" % (item.get("confirmed", "—"), item.get("missed", "—"), fmt_num(item.get("avg_delta_min")))
        add("| %d | %s | %s | %s |" % (rank, item.get("channel", "—"), "n/a" if score is None else round(score), note))
    add("")
    if not src_external:
        add("Оценка: 70% доступность источника + 30% качество наполнения (встроенная эвристика).")
        add("")

    add("## Фантомы")
    add("")
    if phantoms:
        for item in phantoms[:TOP_ITEMS]:
            add("- %s" % phantom_text(item))
        if len(phantoms) > TOP_ITEMS:
            add("- … ещё %d" % (len(phantoms) - TOP_ITEMS))
    else:
        add("Не обнаружено.")
    add("")

    add("## Пропуски")
    add("")
    if gaps:
        for item in gaps[:TOP_ITEMS]:
            add("- %s" % gap_text(item))
        if len(gaps) > TOP_ITEMS:
            add("- … ещё %d" % (len(gaps) - TOP_ITEMS))
    else:
        add("Не обнаружено.")
    add("")

    if jumps_external:
        add("## Скачки прогноза (ETA)")
        add("")
        if jumps:
            for item in jumps[:TOP_ITEMS]:
                add(
                    "- борт %s (№%s) в %s: eta %s → %s (%s мин)"
                    % (item.get("kodPe"), item.get("ngr") or "—", item.get("at_hhmm"), item.get("from_hhmm"), item.get("to_hhmm"), fmt_num(item.get("delta_min"), 0))
                )
            if len(jumps) > TOP_ITEMS:
                add("- … ещё %d" % (len(jumps) - TOP_ITEMS))
        else:
            add("Не обнаружено.")
        add("")

    if outliers_external:
        add("## Выбросы ближайших прибытий")
        add("")
        add("Список «ближайшие прибытия» на сайте Гортранса — то, что видит")
        add("пассажир. Здесь фиксируются резкие скачки вперёд (автобус выпал)")
        add("и откаты назад (борт вышел с конечной, система переключилась")
        add("с «позиция + ход» на расписание).")
        add("")
        if outliers:
            summary = _call("arrival_outliers_summary", outliers) or {}
            add(
                "Итого: **%s** выбросов — %s вперёд, %s назад."
                % (summary.get("total"), summary.get("jumps"), summary.get("drops"))
            )
            add("")
            add("| Время | Было | Стало | Сдвиг | Тип |")
            add("| --- | --- | --- | --- | --- |")
            for item in outliers[:TOP_ITEMS]:
                kind = "вперёд" if item.get("kind") == "jump" else "назад"
                add(
                    "| %s | %s | %s | %+d мин | %s |"
                    % (
                        item.get("at_hhmm"),
                        item.get("prev_hhmm"),
                        item.get("cur_hhmm"),
                        round(item.get("delta_min", 0)),
                        kind,
                    )
                )
            if len(outliers) > TOP_ITEMS:
                add("")
                add("… ещё %d" % (len(outliers) - TOP_ITEMS))
        else:
            add("Выбросов не зафиксировано.")
        add("")

    if rollbacks_external:
        add("## Откаты прогноза назад (ETA rollback)")
        add("")
        add("Прогноз резко уехал назад — признак, что борт стоял на конечной")
        add("и система переключилась с расчёта «позиция + ход» на расписание.")
        add("В такие минуты прогнозу верить нельзя, смотрите расписание.")
        add("")
        if rollbacks:
            add("| Время | Борт | № | Было | Стало | Откат | Залипло |")
            add("| --- | --- | --- | --- | --- | --- | --- |")
            for item in rollbacks[:TOP_ITEMS]:
                add(
                    "| %s | %s | %s | %s | %s | -%s мин | %s срезов |"
                    % (
                        item.get("at_hhmm"),
                        item.get("gos") or "—",
                        item.get("ngr") or "—",
                        item.get("from_hhmm"),
                        item.get("to_hhmm"),
                        fmt_num(item.get("rollback_min"), 0),
                        item.get("stuck_after"),
                    )
                )
            if len(rollbacks) > TOP_ITEMS:
                add("")
                add("… ещё %d" % (len(rollbacks) - TOP_ITEMS))
        else:
            add("Не обнаружено.")
        add("")

    errors = error_stats(day)
    add("## Ошибки источников (дата %s)" % target)
    add("")
    if errors:
        add("| Ошибка | Срезов |")
        add("| --- | --- |")
        for key, count in errors.items():
            add("| %s | %d |" % (key, count))
    else:
        add("Ошибок не зафиксировано.")
    add("")

    add("## Приложение: последние срезы")
    add("")
    add("| Время | Бортов | Онлайн | Слотов | Ошибок |")
    add("| --- | --- | --- | --- | --- |")
    for snap in day[-10:]:
        add(
            "| %s | %s | %d | %d | %d |"
            % (
                parse_ts(snap["ts"]).strftime("%H:%M"),
                snap.get("n_moving", len(snap.get("vehicles") or [])),
                len(snap.get("arrivals") or []),
                len(snap.get("slots") or []),
                len(snap_errors(snap)),
            )
        )
    add("")
    return "\n".join(lines) + "\n"


def phantom_text(item):
    if isinstance(item, str):
        return item
    if not isinstance(item, dict):
        return str(item)
    if "ghost_vehicle" in item:
        head = "слот %s «закрыт» фантомом %s (№%s, %s): едет к %s, %s км/ч, дрейф %s мин, уверенность %s" % (
            item.get("slot_hhmm"),
            item.get("ghost_vehicle"),
            item.get("ghost_ngr") or "—",
            item.get("ghost_gos") or "—",
            item.get("next_slot_hhmm"),
            fmt_num(item.get("speed_kmh")),
            fmt_num(item.get("eta_drift_min"), 0),
            fmt_num(item.get("confidence"), 2),
        )
        evidence = item.get("evidence") or []
        return head + ("; " + "; ".join(str(e) for e in evidence) if evidence else "")
    if "time" in item:
        return "онлайн-прибытие %s вне допуска (%s мин)" % (item.get("time"), fmt_min(item.get("delta"), plus=True))
    return json.dumps(item, ensure_ascii=False)


def gap_text(item):
    if isinstance(item, str):
        return item
    if not isinstance(item, dict):
        return str(item)
    if "slot_hhmm" in item:
        return "слот %s (№%s): %s; наблюдение %s–%s, срезов %s" % (
            item.get("slot_hhmm"),
            item.get("ngr") or "—",
            item.get("reason") or "нет подтверждения",
            item.get("observed_from") or "—",
            item.get("observed_to") or "—",
            item.get("n_snapshots", "—"),
        )
    return json.dumps(item, ensure_ascii=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Markdown-отчёт по срезам патруля")
    parser.add_argument("--data", default=str(DEFAULT_DATA), help="JSONL со срезами")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="куда писать Markdown")
    parser.add_argument("--date", default=None, help="дата детализации, ДД.ММ.ГГГГ (по умолчанию последняя)")
    parser.add_argument("--no-write", action="store_true", help="только stdout")
    parser.add_argument("--no-print", action="store_true", help="не печатать в stdout")
    args = parser.parse_args(argv)

    data_path = pathlib.Path(args.data)
    snaps, bad = load_snapshots(data_path)
    text = render(snaps, bad, data_path, args.date)

    if not args.no_print:
        sys.stdout.write(text)
    if not args.no_write:
        out = pathlib.Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        log("записано %s (%d байт, срезов %d)" % (rel(out), len(text.encode("utf-8")), len(snaps)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
