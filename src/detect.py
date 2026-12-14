"""Детектор аномалий по накопленным срезам data/snapshots.jsonl.

Модуль работает только со списком срезов (list[dict]) — никаких сетевых
вызовов. Все функции чистые: не читают файлов (кроме source_trust и
__main__), не меняют входные данные и не падают на дырах в данных.

Публичный API
-------------
ghost_suspects(snaps)      — «фантомные» автобусы: слот не закрыт, но борт
                             медленно ползёт к следующему слоту.
gap_events(snaps)          — слоты расписания, которые никто не обслужил.
eta_jumps(snaps)           — скачки eta одного борта между соседними срезами.
slot_vs_live(snaps)        — сверка расписания с фактическими прогнозами.
source_trust(history_path) — рейтинг достоверности каналов за всё время.

Общие понятия
-------------
* «минута» — минуты от полуночи по локальному времени Перми (UTC+5).
  Поле ts в срезах содержит локальное время, но помечено +00:00, поэтому
  берём настенное время как есть, без пересчёта зоны.
* Слот S считается «закрытым», если есть прибытие (arrivals) или eta
  борта в пределах SLOT_TOLERANCE_MIN минут от S.
* Слот «наблюдаем» (observability), если мы видели срез до его наступления
  и хотя бы один срез после него — иначе судить о пропуске нельзя.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
from collections import OrderedDict

import config

# --- параметры с безопасными значениями по умолчанию ----------------------
TOL = float(getattr(config, "SLOT_TOLERANCE_MIN", 7))
SLOW_SPEED_KMH = float(getattr(config, "SLOW_SPEED_KMH", 9.0))
ETA_JUMP_MIN = float(getattr(config, "GHOST_ETA_JUMP_MIN", 8))
MIN_SPEED_SPAN_MIN = float(getattr(config, "MIN_SPEED_SPAN_MIN", 5))
ETA_DRIFT_MIN = float(getattr(config, "GHOST_ETA_DRIFT_MIN", 6))
NEXT_SLOT_MAX_MIN = float(getattr(config, "GHOST_NEXT_SLOT_MAX_MIN", 90))
ETA_LATE_MARGIN_MIN = float(getattr(config, "GHOST_ETA_LATE_MARGIN_MIN", 10))
SEARCH_WINDOW_MIN = float(getattr(config, "SLOT_SEARCH_WINDOW_MIN", 20))
NIGHT_WRAP_MINUTES = float(getattr(config, "NIGHT_WRAP_MINUTES", 240))
CONFIRM_LOOKBACK_MIN = float(getattr(config, "CONFIRM_LOOKBACK_MIN", 20))

DAY = 1440.0

_HHMM = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")


# ---------------------------------------------------------------------------
# Разбор времени
# ---------------------------------------------------------------------------
def _to_minutes(value):
    """'HH:MM[:SS]' | ISO-строка | число → минуты от полуночи, иначе None."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    m = _HHMM.search(text)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        sec = int(m.group(3)) if m.group(3) else 0
        return h * 60 + mi + sec / 60.0
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.hour * 60 + parsed.minute + parsed.second / 60.0


def _snap_minutes(snap):
    """Локальное время среза в минутах (настенное, без сдвига зоны)."""
    t = _to_minutes(snap.get("ts"))
    if t is not None:
        return t
    t = _to_minutes(snap.get("time"))
    if t is not None:
        return t
    for v in snap.get("vehicles") or []:
        if not isinstance(v, dict):
            continue
        t = _to_minutes(v.get("gps_time"))
        if t is not None:
            return t
    return None


def _unwrap(times):
    """Склеиваем таймлайн через полночь: 23:58 → 00:02 = 1438 → 1442."""
    out, shift, prev = [], 0.0, None
    for t in times:
        if t is None:
            out.append(None)
            continue
        value = t + shift
        if prev is not None and value < prev - NIGHT_WRAP_MINUTES:
            shift += DAY
            value = t + shift
        out.append(value)
        prev = value
    return out


def _align(value, ref):
    """Ставим минуты value на ближайшие сутки относительно ref."""
    if value is None or ref is None:
        return value
    return value + DAY * round((ref - value) / DAY)


def _hhmm(minutes):
    minutes = int(round(minutes)) % int(DAY)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


# ---------------------------------------------------------------------------
# Внутренние структуры
# ---------------------------------------------------------------------------
def _day_groups(snaps):
    """Делим срезы по дате, сохраняя порядок; внутри даты — таймлайн."""
    groups = OrderedDict()
    for snap in snaps or []:
        if not isinstance(snap, dict):
            continue
        key = snap.get("date")
        if not key:
            t = _snap_minutes(snap)
            key = "unknown" if t is None else f"t{t // DAY:.0f}"
        groups.setdefault(key, []).append(snap)

    result = []
    for key, day_snaps in groups.items():
        day_snaps = [s for s in day_snaps if isinstance(s, dict)]
        times = _unwrap([_snap_minutes(s) for s in day_snaps])
        keep = [(s, t) for s, t in zip(day_snaps, times) if t is not None]
        if not keep:
            continue
        result.append(
            {"key": key, "snaps": [s for s, _ in keep], "times": [t for _, t in keep]}
        )
    return result


def _slots_of(day_snaps):
    """Уникальные слоты дня: {min, hhmm, ngr} по возрастанию."""
    seen = OrderedDict()
    for snap in day_snaps:
        for slot in snap.get("slots") or []:
            if not isinstance(slot, dict):
                continue
            minutes = slot.get("min")
            if not isinstance(minutes, (int, float)) or isinstance(minutes, bool):
                minutes = _to_minutes(slot.get("hhmm"))
            if minutes is None:
                continue
            key = float(minutes)
            if key not in seen:
                seen[key] = {
                    "min": float(minutes),
                    "hhmm": slot.get("hhmm") or _hhmm(float(minutes)),
                    "ngr": slot.get("ngr"),
                }
    return [seen[k] for k in sorted(seen)]


def _arrival_points(day_snaps, times):
    """Онлайн-прибытия: абсолютное время + исходная запись."""
    points = []
    for snap, t in zip(day_snaps, times):
        for item in snap.get("arrivals") or []:
            if not isinstance(item, dict):
                continue
            when = _to_minutes(item.get("arrivalTime"))
            source = "arrivals"
            if when is None and isinstance(item.get("arrivalMinutes"), (int, float)):
                when = t + float(item["arrivalMinutes"])
                source = "arrivals_offset"
            if when is None:
                continue
            when = _align(when, t)
            if not (t - 5 <= when <= t + 240):
                continue
            points.append(
                {
                    "abs": when,
                    "at": t,
                    "kind": "arrivals",
                    "source": source,
                    "hhmm": item.get("arrivalTime"),
                    "raw": item,
                }
            )
    return points


def _eta_points(day_snaps, times):
    """Прогнозы отдельных бортов до нашей остановки."""
    points = []
    for snap, t in zip(day_snaps, times):
        for v in snap.get("vehicles") or []:
            if not isinstance(v, dict):
                continue
            when = _to_minutes(v.get("eta"))
            if when is None:
                continue
            when = _align(when, t)
            if not (t - 10 <= when <= t + 240):
                continue
            points.append(
                {
                    "abs": when,
                    "at": t,
                    "kind": "vehicle_eta",
                    "source": "vehicle_eta",
                    "kodPe": v.get("kodPe"),
                    "ngr": v.get("ngr"),
                    "gos": v.get("gos"),
                    "hhmm": v.get("eta"),
                    "raw": v,
                }
            )
    return points


class _SlotMatch:
    """Состояние слота: подтверждение, наблюдаемость, ближайшие точки.

    best — самый поздний по времени наблюдения прогноз, сделанный «живьём»
    к моменту слота (в окне [S - CONFIRM_LOOKBACK, S + TOL]). Именно он
    решает, закрыт ли слот: прогноз, который был на слоте, а потом уехал
    вперёд, слот НЕ закрывает.
    nearest — ближайшая по времени прибытия точка в широком окне (для
    отчётов), даже если она сделана не «живьём».
    """

    __slots__ = (
        "slot",
        "observable",
        "best",
        "nearest",
        "asof",
        "owned",
        "observations",
        "n_before",
        "n_after",
        "points",
    )

    def __init__(
        self, slot, observable, best, nearest, asof, owned, observations, n_before, n_after, points
    ):
        self.slot = slot
        self.observable = observable
        self.best = best
        self.nearest = nearest
        self.asof = asof
        self.owned = owned
        self.observations = observations
        self.n_before = n_before
        self.n_after = n_after
        self.points = points


def _owner_slot(abs_min, slot_mins, window=SEARCH_WINDOW_MIN):
    """Слот, которому принадлежит прогноз: ближайший по времени.

    Не даёт «уехавшему» прогнозу закрывать брошенный слот: прогноз на 18:53
    принадлежит слоту 18:53, а не 18:35.
    """
    if not slot_mins:
        return None
    best = min(slot_mins, key=lambda s: abs(_align(s, abs_min) - abs_min))
    return best if abs(_align(best, abs_min) - abs_min) <= window else None


def _match_slots(day, tol=TOL, window=SEARCH_WINDOW_MIN):
    """Для каждого слота дня — подтверждение «по состоянию на слот».

    Каждый прогноз/прибытие сначала приписывается ближайшему слоту, и только
    потом решается, закрыт ли слот. Поэтому прогноз, который стоял на 18:35,
    а к 19:00 уехал на 19:10, закроет 19:10, но не 18:35.

    best — самый свежий прогноз, приписанный слоту и сделанный в окне
    [S - CONFIRM_LOOKBACK, S + TOL]; слот закрыт, если |дельта| ≤ TOL.
    """
    slots = _slots_of(day["snaps"])
    times = day["times"]
    if not slots or not times:
        return []
    first, last = times[0], times[-1]
    slot_mins = [s["min"] for s in slots]
    all_points = _arrival_points(day["snaps"], times) + _eta_points(day["snaps"], times)

    matches = []
    for slot in slots:
        s_abs = _align(slot["min"], (first + last) / 2)
        # чтобы судить о слоте, нужен хотя бы один срез ДО его момента и один
        # после — иначе мы просто не видели, что было на остановке
        n_before = sum(1 for t in times if t <= s_abs)
        n_after = sum(1 for t in times if t >= s_abs)
        observable = n_before > 0 and n_after > 0 and s_abs <= last + tol

        near = [p for p in all_points if abs(p["abs"] - s_abs) <= window]
        nearest = min(near, key=lambda p: abs(p["abs"] - s_abs)) if near else None
        # все прогнозы/прибытия, приписанные этому слоту (ownership)
        owned = [
            p
            for p in all_points
            if _owner_slot(p["abs"], slot_mins, window) == slot["min"]
        ]
        # прогнозы/прибытия, известные К МОМЕНТУ слота и принадлежащие ему
        at_slot = [p for p in owned if s_abs - CONFIRM_LOOKBACK_MIN <= p["at"] <= s_abs + tol]
        asof = max(at_slot, key=lambda p: p["at"]) if at_slot else None
        # Борт, обещавший слот, но к его наступлению переключившийся на другой
        # слот расписания → прогноз «уехал», рейс пропущен (фантом).
        promised_by = {p.get("kodPe") for p in owned if p.get("kodPe") is not None}
        slipped = None
        for kod in promised_by:
            same = [p for p in all_points if p.get("kodPe") == kod and p["at"] <= s_abs + tol]
            if not same:
                continue
            latest = max(same, key=lambda p: p["at"])
            if (
                abs(latest["abs"] - s_abs) > tol
                and _owner_slot(latest["abs"], slot_mins, window) != slot["min"]
            ):
                slipped = latest
        # ближайший к слоту по времени прибытия прогноз (может быть early/late)
        best = min(at_slot, key=lambda p: abs(p["abs"] - s_abs)) if at_slot else None
        slot = dict(slot)
        if slipped is not None:
            slot["_slipped"] = {
                "hhmm": slipped.get("hhmm") or _hhmm(slipped["abs"]),
                "abs": slipped["abs"],
            }
        matches.append(
            _SlotMatch(
                slot,
                observable,
                best,
                nearest,
                asof,
                owned,
                len(near),
                n_before,
                n_after,
                near,
            )
        )
    return matches


def _confirmed(match, tol=TOL, slot_mins=None):
    """Слот закрыт, если последний известный прогноз попал в допуск.

    Прогноз, «уехавший» на другой слот расписания, слот не закрывает —
    это и есть пропуск рейса (фантомный автобус).
    """
    if match.slot.get("_slipped"):
        return False
    point = getattr(match, "asof", None) or match.best
    if point is None:
        return False
    if abs(point["abs"] - match.slot["min"]) <= tol:
        return True
    mins = slot_mins or [match.slot["min"]]
    return _owner_slot(point["abs"], mins, SEARCH_WINDOW_MIN) == match.slot["min"]


def _slot_mins_of(day):
    return [s["min"] for s in _slots_of(day["snaps"])]


def _confirmed_by_others(match, kod, tol=TOL):
    """Слот закрыт живым прибытием/прогнозом, сделанным не этим бортом."""
    for p in match.owned:
        if p["kind"] == "vehicle_eta" and p.get("kodPe") == kod:
            continue
        if not (match.slot["min"] - CONFIRM_LOOKBACK_MIN <= p["at"] <= match.slot["min"] + tol):
            continue
        if abs(p["abs"] - match.slot["min"]) <= tol:
            return True
    return False


def _vehicle_series(day):
    """История каждого борта: t, eta, along, to_stop_m, ngr, gos."""
    series = OrderedDict()
    for snap, t in zip(day["snaps"], day["times"]):
        for v in snap.get("vehicles") or []:
            if not isinstance(v, dict):
                continue
            kod = v.get("kodPe")
            if kod is None:
                continue
            eta = _to_minutes(v.get("eta"))
            if eta is not None:
                eta = _align(eta, t)
            series.setdefault(kod, []).append(
                {
                    "t": t,
                    "eta": eta,
                    "along": v.get("along"),
                    "to_stop_m": v.get("to_stop_m"),
                    "ngr": v.get("ngr"),
                    "gos": v.get("gos"),
                }
            )
    for points in series.values():
        points.sort(key=lambda p: p["t"])
    return series


def _distance_m(p1, p2):
    """Пройденный путь между точками наблюдения, метры (или None)."""
    a1, a2 = p1.get("along"), p2.get("along")
    if isinstance(a1, (int, float)) and isinstance(a2, (int, float)):
        return float(a2) - float(a1)
    s1, s2 = p1.get("to_stop_m"), p2.get("to_stop_m")
    if isinstance(s1, (int, float)) and isinstance(s2, (int, float)):
        return float(s1) - float(s2)
    return None


def _speed_kmh(p1, p2):
    """Средняя скорость вдоль маршрута между двумя наблюдениями."""
    span = p2["t"] - p1["t"]
    if span < MIN_SPEED_SPAN_MIN:
        return None
    moved = _distance_m(p1, p2)
    if moved is None:
        return None
    return max(moved, 0.0) / 1000.0 * 60.0 / span


def _window_speed(points):
    """Скорость по первой точке окна и первому валидному интервалу."""
    if len(points) < 2:
        return None
    for i in range(1, len(points)):
        speed = _speed_kmh(points[0], points[i])
        if speed is not None:
            return speed
    return None


def _eta_drift(points):
    """Сдвиг eta вперёд (мин) между первым и последним прогнозом окна."""
    etas = [p for p in points if p["eta"] is not None]
    if len(etas) < 2:
        return 0.0
    return etas[-1]["eta"] - etas[0]["eta"]


def _veh_field(points, field):
    for p in points:
        if p.get(field):
            return p[field]
    return None


def _nearest_text(match):
    # что система говорила про слот к его наступлению (даже если прогноз уехал)
    point = match.asof or match.best or match.nearest
    if point is None:
        return "нет прибытий/eta в окне"
    delta = point["abs"] - match.slot["min"]
    label = point.get("hhmm") or _hhmm(point["abs"])
    return f"{label}, {delta:+.0f} мин"


def _slot_diagnosis(match, slot_mins=None):
    """Состояние слота: подтверждено / уехало / нет данных.

    Возвращает (status, point, delta, slipped_to, promise):
      status — ok/late/early/missing по прогнозу, сделанному К моменту слота
               (match.asof). Прогноз, который «стоял» на слоте, а к его
               наступлению уехал вперёд, слот НЕ закрывает.
      point  — этот «живой» прогноз (может быть None).
      delta  — его дельта к слоту, минуты.
      slipped_to — куда уехал живой прогноз, если он вне допуска.
      promise — (когда обещали, на сколько минут) последний прогноз слота,
                даже если он устарел: так видно, что слот был обещан.
    """
    point = match.asof
    promise = None
    slot_mins = slot_mins or [match.slot["min"]]
    if match.slot.get("_slipped"):
        slipped = match.slot["_slipped"]
        return "missing", point, None, slipped["hhmm"], promise
    if match.owned:
        last = max(match.owned, key=lambda p: p["at"])
        promise = (last.get("hhmm") or _hhmm(last["abs"]), round(match.slot["min"] - last["at"], 1))
    if point is None:
        return "missing", None, None, None, promise
    delta = point["abs"] - match.slot["min"]
    if abs(delta) <= TOL:
        status = "ok"
    elif _owner_slot(point["abs"], slot_mins, SEARCH_WINDOW_MIN) != match.slot["min"]:
        # прогноз ушёл обслуживать ДРУГОЙ слот — этот рейс пропущен
        return "missing", point, delta, point.get("hhmm") or _hhmm(point["abs"]), promise
    elif delta > 0:
        status = "late"
    else:
        status = "early"
    slipped_to = None
    if delta > TOL:
        slipped_to = point.get("hhmm") or _hhmm(point["abs"])
    return status, point, delta, slipped_to, promise


def _fmt_eta_range(points):
    values = [p["eta"] for p in points if p["eta"] is not None]
    if not values:
        return "—"
    if len(values) == 1:
        return _hhmm(values[0])
    return f"{_hhmm(min(values))}…{_hhmm(max(values))}"


# ---------------------------------------------------------------------------
# 1. Фантомный автобус
# ---------------------------------------------------------------------------
def ghost_suspects(snaps, min_confidence=0.45):
    """Слоты, которые «обслуживает» только фантом, ползущий к другому слоту.

    Логика на одного борта:
      * слот S «заявлен» бортом, если он хоть раз давал eta ≈ S до момента S
        (или номер выхода борта совпадает со слотом);
      * S наблюдён и не закрыт другими прибытиями;
      * после S борт даёт eta уже у более позднего слота N;
      * при этом борт ползёт (< SLOW_SPEED_KMH) или его eta уезжает вперёд.
    На один борт выдаём не более одного (самого позднего) фантомного слота,
    иначе один «ползун» наследил бы во всех предыдущих слотах.

    Возвращает список dict:
        {slot, slot_hhmm, ghost_vehicle, ghost_ngr, ghost_gos,
         next_slot, next_slot_hhmm, speed_kmh, eta_drift_min,
         confidence 0..1, evidence: [str, ...]}
    """
    out = []
    for day in _day_groups(snaps):
        matches = _match_slots(day)
        if not matches:
            continue
        by_min = {m.slot["min"]: m for m in matches}
        slots = sorted(by_min)
        last = day["times"][-1]
        series = _vehicle_series(day)

        for kod, all_points in series.items():
            eta_pts = [p for p in all_points if p["eta"] is not None]
            if len(eta_pts) < 2:
                continue
            ngr = _veh_field(eta_pts, "ngr")
            gos = _veh_field(eta_pts, "gos")
            terminal_eta = max(p["eta"] for p in eta_pts)

            # слоты, которые борт «заявлял»: eta на слоте до его наступления
            # либо совпадение номера выхода с расписанием
            claimed = []
            for s_min in slots:
                s_abs = _align(s_min, eta_pts[0]["t"])
                if s_abs > last:  # слот ещё не наступил
                    continue
                match = by_min[s_min]
                if not match.observable or _confirmed_by_others(match, kod):
                    continue
                was_at = any(
                    abs(p["eta"] - s_abs) <= TOL and p["t"] <= s_abs + TOL
                    for p in eta_pts
                )
                ngr_match = bool(ngr) and str(ngr) == str(match.slot.get("ngr"))
                if was_at or ngr_match:
                    claimed.append((s_abs, match, was_at))

            # Фантом — это слот, который борт обещал, но к которому так и не
            # поехал: его итоговый eta уехал дальше этого слота. Берём самый
            # ранний такой слот, иначе один «ползун» наследил бы во всех
            # последующих.
            slipped = [c for c in claimed if terminal_eta > c[0] + TOL]
            if not slipped:
                continue
            s_abs, match, was_at = min(slipped, key=lambda c: c[0])

            # более поздний слот N, к которому борт теперь едет
            candidates = [
                s
                for s in slots
                if s_abs + TOL < _align(s, s_abs) <= s_abs + NEXT_SLOT_MAX_MIN
            ]
            if not candidates:
                continue
            n_min = min(candidates, key=lambda s: abs(_align(s, s_abs) - terminal_eta))
            n_abs = _align(n_min, s_abs)
            near_next = [
                p
                for p in eta_pts
                if abs(p["eta"] - n_abs) <= TOL + ETA_LATE_MARGIN_MIN
                and p["eta"] > s_abs + TOL
                and p["t"] >= s_abs - TOL
            ]
            if not near_next:
                continue

            window = [p for p in all_points if s_abs - 25 <= p["t"]]
            speed = _window_speed(window)
            drift = _eta_drift(eta_pts)
            slow = speed is not None and speed < SLOW_SPEED_KMH
            drifted = drift >= ETA_DRIFT_MIN
            if not (slow or drifted):
                continue

            slot = match.slot
            next_slot = by_min[n_min].slot
            name = gos or kod
            evidence = [
                f"слот {slot['hhmm']} не закрыт прибытием "
                f"(ближайшее: {_nearest_text(match)})"
            ]
            if was_at:
                evidence.append(
                    f"борт {kod} ({name}) раньше показывал eta на {slot['hhmm']}"
                )
            elif ngr:
                evidence.append(
                    f"у слота {slot['hhmm']} по расписанию выход {slot.get('ngr')}, "
                    f"а этот выход ({ngr}) встал на другой слот"
                )
            evidence.append(
                f"сейчас борт даёт eta {_fmt_eta_range(near_next)} у слота {next_slot['hhmm']}"
            )
            if slow:
                evidence.append(
                    f"скорость вдоль маршрута {speed:.1f} км/ч < {SLOW_SPEED_KMH:g} км/ч"
                )
            if drifted:
                evidence.append(
                    f"eta ползёт вперёд на {drift:.0f} мин за окно наблюдения"
                )

            confidence = 0.40
            confidence += 0.10 * min(len(near_next), 2)
            if slow:
                confidence += 0.25
            if drifted:
                confidence += 0.18
            if was_at:
                confidence += 0.07
            if ngr and str(ngr) == str(slot.get("ngr")):
                confidence += 0.05
            confidence = min(round(confidence, 2), 1.0)
            if confidence < min_confidence:
                continue

            out.append(
                {
                    "slot": s_abs,
                    "slot_hhmm": slot["hhmm"],
                    "date": day["key"],
                    "ghost_vehicle": kod,
                    "ghost_ngr": ngr,
                    "ghost_gos": gos,
                    "next_slot": n_abs,
                    "next_slot_hhmm": next_slot["hhmm"],
                    "speed_kmh": None if speed is None else round(speed, 1),
                    "eta_drift_min": round(drift, 1),
                    "confidence": confidence,
                    "evidence": evidence,
                }
            )
    out.sort(key=lambda e: (e["slot"], -e["confidence"]))
    return out


# ---------------------------------------------------------------------------
# 2. Пропуски по расписанию
# ---------------------------------------------------------------------------
def gap_events(snaps):
    """Слоты, для которых за окно наблюдения не было ни одного прибытия.

    Слот считается пропущенным, если к его моменту не было живого прибытия
    или прогноза в допуске ±SLOT_TOLERANCE_MIN. Прогноз, который был на
    слоте, но потом уехал вперёд, слот НЕ закрывает — такой случай
    дополнительно помечается slipped_from (откуда уехал прогноз).
    """
    out = []
    for day in _day_groups(snaps):
        matches = _match_slots(day)
        if not matches:
            continue
        first, last = day["times"][0], day["times"][-1]
        slot_mins = _slot_mins_of(day)
        for match in matches:
            if not match.observable or _confirmed(match, slot_mins=slot_mins):
                continue
            status, point, delta, slipped_to, promise = _slot_diagnosis(match, slot_mins)
            near = point or match.nearest
            if slipped_to:
                reason = (
                    "обещали к слоту, но прогноз уехал на %s (±%g мин)"
                    % (slipped_to, TOL)
                )
            elif promise:
                promised_hhmm, promised_min = promise
                reason = (
                    "последний прогноз был %s за %.0f мин до слота, к слоту пропал"
                    % (promised_hhmm, promised_min)
                )
            else:
                reason = "нет arrivals и eta в допуске ±%g мин" % TOL
            out.append(
                {
                    "slot": match.slot["min"],
                    "slot_hhmm": match.slot["hhmm"],
                    "ngr": match.slot.get("ngr"),
                    "date": day["key"],
                    "observed_from": _hhmm(first),
                    "observed_to": _hhmm(last),
                    "n_snapshots": len(day["times"]),
                    "nearest_min": (
                        None
                        if near is None
                        else round(near["abs"] - match.slot["min"], 1)
                    ),
                    "nearest_hhmm": (
                        None
                        if near is None
                        else (near.get("hhmm") or _hhmm(near["abs"]))
                    ),
                    "slipped_from": slipped_to,
                    "reason": reason,
                }
            )
    out.sort(key=lambda e: (e["slot"], e["date"]))
    return out


# ---------------------------------------------------------------------------
# 3. Скачок прогноза
# ---------------------------------------------------------------------------
def eta_jumps(snaps, threshold=ETA_JUMP_MIN):
    """Скачки eta одного борта между соседними срезами.

    Скачком считаем рост абсолютного eta больше threshold минут и/или рост
    «оставшегося времени» (eta − момент среза) больше threshold.
    """
    out = []
    for day in _day_groups(snaps):
        series = _vehicle_series(day)
        for kod, points in series.items():
            prev = None
            for point in points:
                if point["eta"] is None or point["t"] is None:
                    prev = point
                    continue
                if prev is None or prev["eta"] is None:
                    prev = point
                    continue
                dt_min = point["t"] - prev["t"]
                if dt_min <= 0:
                    prev = point
                    continue
                delta = point["eta"] - prev["eta"]
                remaining = (point["eta"] - point["t"]) - (prev["eta"] - prev["t"])
                if delta > threshold or remaining > threshold:
                    out.append(
                        {
                            "kodPe": kod,
                            "ngr": point.get("ngr"),
                            "gos": point.get("gos"),
                            "date": day["key"],
                            "at_min": round(point["t"], 1),
                            "at_hhmm": _hhmm(point["t"]),
                            "from_hhmm": _hhmm(prev["eta"]),
                            "to_hhmm": _hhmm(point["eta"]),
                            "delta_min": round(delta, 1),
                            "remaining_delta_min": round(remaining, 1),
                            "span_min": round(dt_min, 1),
                            "kind": "forward" if delta > threshold else "remaining",
                        }
                    )
                prev = point
    out.sort(key=lambda e: (e["at_min"], str(e["kodPe"])))
    return out


# ---------------------------------------------------------------------------
# 3b. Откат прогноза назад (ETA jump back)
# ---------------------------------------------------------------------------
ETA_ROLLBACK_MIN = float(getattr(config, "ETA_ROLLBACK_MIN", 4))
# после отката прогноз обычно «залипает» на расписании: это индикатор,
# что борт ещё не вышел с конечной и прогноз считать нельзя
ETA_STUCK_MIN = float(getattr(config, "ETA_STUCK_MIN", 3))


def eta_rollbacks(snaps, threshold=ETA_ROLLBACK_MIN):
    """Резкие откаты eta НАЗАД между соседними срезами.

    Практический кейс (пойман 14.12.2026 21:39): Гортранс показывал 22:05,
    затем за один цикл перескочил на 21:56 — минус 9 минут. Это означает,
    что борт стоял на конечной: до выхода система считала «позиция + ход»,
    после выхода переключилась на расписание. В такие моменты прогнозу
    верить нельзя — надо смотреть расписание.

    Возвращает список событий с полями:
      from_hhmm / to_hhmm — было/стало
      rollback_min        — на сколько откатилось (положительное число)
      span_sec            — через сколько секунд после прошлого среза
      stuck_after         — сколько следующих срезов прогноз не менялся
      unreliable_from/to  — окно, в котором прогнозу верить нельзя
    """
    out = []
    for day in _day_groups(snaps):
        series = _vehicle_series(day)
        for kod, points in series.items():
            for i in range(1, len(points)):
                prev, cur = points[i - 1], points[i]
                if prev["eta"] is None or cur["eta"] is None:
                    continue
                if prev["t"] is None or cur["t"] is None:
                    continue
                rollback = prev["eta"] - cur["eta"]
                if rollback < threshold:
                    continue
                # сколько срезов подряд прогноз держится на новом значении
                stuck = 0
                for nxt in points[i + 1 :]:
                    if nxt["eta"] is None or abs(nxt["eta"] - cur["eta"]) < 0.01:
                        stuck += 1
                    else:
                        break
                out.append(
                    {
                        "kodPe": kod,
                        "ngr": cur.get("ngr"),
                        "gos": cur.get("gos"),
                        "date": day["key"],
                        "at_min": round(cur["t"], 1),
                        "at_hhmm": _hhmm(cur["t"]),
                        "from_hhmm": _hhmm(prev["eta"]),
                        "to_hhmm": _hhmm(cur["eta"]),
                        "rollback_min": round(rollback, 1),
                        "span_sec": round((cur["t"] - prev["t"]) * 60, 1),
                        "stuck_after": stuck,
                        "stuck": stuck >= ETA_STUCK_MIN,
                        "kind": "rollback",
                    }
                )
    out.sort(key=lambda e: (e["at_min"], str(e["kodPe"])))
    return out


# ---------------------------------------------------------------------------
# 3c. Выбросы списка ближайших прибытий (arrivals)
# ---------------------------------------------------------------------------
ARRIVAL_JUMP_MIN = float(getattr(config, "ARRIVAL_JUMP_MIN", 15))
ARRIVAL_DROP_MIN = float(getattr(config, "ARRIVAL_DROP_MIN", 5))
# разрыв между срезами, после которого сравнение бессмысленно
ARRIVAL_MAX_GAP_MIN = float(getattr(config, "ARRIVAL_MAX_GAP_MIN", 20))


def arrival_outliers(snaps, jump=ARRIVAL_JUMP_MIN, drop=ARRIVAL_DROP_MIN,
                     max_gap=ARRIVAL_MAX_GAP_MIN):
    """Выбросы ПЕРВОГО ближайшего прибытия — то, что человек видит на сайте.

    Это отдельный канал от eta конкретного борта: на сайте Гортранса
    показывается список «ближайшие прибытия», и именно он скачет.
    Реальные примеры 14.12.2026:
      21:35 22:05 → 21:40 21:56  (откат 9 мин, борт стоял на конечной)
      21:25 21:29 → 21:30 22:04  (скачок 35 мин)
      20:55 20:58 → 21:00 21:40  (скачок 42 мин)

    kind:
      jump  — прогноз резко уехал вперёд (автобус выпал / застрял)
      drop  — прогноз резко вернулся назад (борт вышел с конечной)
      stale — нет данных в arrivals (список пуст)
    """
    out = []
    for day in _day_groups(snaps):
        prev_val = prev_t = None
        for snap, t in zip(day["snaps"], day["times"]):
            arrivals = snap.get("arrivals") or []
            if not arrivals:
                continue
            first = arrivals[0]
            when = _to_minutes(first.get("arrivalTime")) or _to_minutes(first.get("arrivalMinutes"))
            if when is None and isinstance(first.get("arrivalMinutes"), (int, float)):
                when = t + float(first["arrivalMinutes"])
            if when is None:
                continue
            when = _align(when, t)
            if prev_val is not None:
                gap = t - prev_t
                if 0 < gap <= max_gap:
                    delta = when - prev_val
                    if abs(delta) >= jump or delta <= -drop:
                        out.append(
                            {
                                "date": day["key"],
                                "at_min": round(t, 1),
                                "at_hhmm": _hhmm(t),
                                "prev_hhmm": _hhmm(prev_val),
                                "cur_hhmm": _hhmm(when),
                                "delta_min": round(delta, 1),
                                "gap_min": round(gap, 1),
                                "kind": "jump" if delta > 0 else "drop",
                            }
                        )
            prev_val, prev_t = when, t
    out.sort(key=lambda e: e["at_min"])
    return out


def arrival_outliers_summary(events):
    """Сводка: сколько скачков/откатов, худший случай, по часам."""
    jumps = [e for e in events if e["kind"] == "jump"]
    drops = [e for e in events if e["kind"] == "drop"]
    worst = max(events, key=lambda e: abs(e["delta_min"])) if events else None
    by_hour = {}
    for e in events:
        hh = e["at_hhmm"][:2]
        by_hour[hh] = by_hour.get(hh, 0) + 1
    return {
        "total": len(events),
        "jumps": len(jumps),
        "drops": len(drops),
        "worst": worst,
        "by_hour": dict(sorted(by_hour.items())),
    }


# ---------------------------------------------------------------------------
# 4. Расписание vs онлайн
# ---------------------------------------------------------------------------
def slot_vs_live(snaps):
    """По каждому прошедшему наблюдаемому слоту: статика, прогноз, дельта.

    status ∈ {ok, late, early, missing}:
      * ok      — ожидаемое прибытие в пределах ±SLOT_TOLERANCE_MIN;
      * late    — прогноз/прибытие позже слота более чем на допуск;
      * early   — раньше слота более чем на допуск;
      * missing — к моменту слота не было никакого живого прогноза.
    Для missing дополнительно показываем, куда «уехал» последний прогноз
    (nearest_hhmm/nearest_delta_min) — типичный признак фантома.
    """
    out = []
    for day in _day_groups(snaps):
        matches = _match_slots(day)
        if not matches:
            continue
        last = day["times"][-1]
        for match in matches:
            s_abs = match.slot["min"]
            if s_abs > last:  # слот ещё не прошёл
                continue
            if not match.observable:  # наблюдение не покрыло этот слот
                continue
            status, point, delta, slipped_to, promise = _slot_diagnosis(match)
            if status == "missing":
                out.append(
                    {
                        "slot": s_abs,
                        "static_hhmm": match.slot["hhmm"],
                        "date": day["key"],
                        "source": None,
                        "live_hhmm": None,
                        "delta_min": None,
                        "status": "missing",
                        "n_observations": match.observations,
                        "nearest_hhmm": slipped_to,
                    }
                )
                continue
            out.append(
                {
                    "slot": s_abs,
                    "static_hhmm": match.slot["hhmm"],
                    "date": day["key"],
                    "source": point["source"],
                    "live_hhmm": point.get("hhmm") or _hhmm(point["abs"]),
                    "live_abs": round(point["abs"], 1),
                    "delta_min": round(delta, 1),
                    "status": status,
                    "n_observations": match.observations,
                }
            )
    out.sort(key=lambda e: (e["slot"], e["date"]))
    return out


# ---------------------------------------------------------------------------
# 5. Рейтинг достоверности источников
# ---------------------------------------------------------------------------
def _trust_score(confirmed, missed, avg_abs_delta):
    """0..100: доля подтверждённых слотов + точность по времени.

    None, если канал вообще нечего было проверять (нет наблюдаемых слотов).
    """
    total = confirmed + missed
    if total == 0:
        return None
    coverage = confirmed / total
    if avg_abs_delta is None:
        accuracy = 1.0
    else:
        accuracy = max(0.0, 1.0 - avg_abs_delta / (3.0 * TOL))
    return round(100.0 * (0.55 * coverage + 0.45 * accuracy), 1)


def _bucket(channel, confirmed, missed, deltas):
    avg = round(sum(deltas) / len(deltas), 1) if deltas else None
    mx = round(max(deltas), 1) if deltas else None
    return {
        "channel": channel,
        "slots_observed": confirmed + missed,
        "confirmed": confirmed,
        "missed": missed,
        "avg_delta_min": avg,
        "max_delta_min": mx,
        "score": _trust_score(confirmed, missed, avg),
    }


def source_trust(history_path):
    """Считает достоверность каналов по всей истории срезов.

    Каналы:
      * arrivals_forecast — онлайн-прибытия остановки;
      * per_vehicle_eta   — прогнозы отдельных бортов;
      * static_schedule   — само расписание: доля слотов, реально
        обслуженных любым живым каналом, и точность их времени.
    """
    path = pathlib.Path(history_path)
    snaps = []
    bad_lines = 0
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    snaps.append(json.loads(line))
                except json.JSONDecodeError:
                    bad_lines += 1

    arrivals = {"c": 0, "m": 0, "d": []}
    vehicle_eta = {"c": 0, "m": 0, "d": []}
    static = {"c": 0, "m": 0, "d": []}
    dates, slots_total = set(), 0

    for day in _day_groups(snaps):
        matches = _match_slots(day)
        dates.add(day["key"])
        slots_total += sum(1 for m in matches if m.observable)
        for match in matches:
            if not match.observable:
                continue
            s_abs = match.slot["min"]
            # ближайший к слоту ЖИВОЙ прогноз канала (сделанный к моменту слота)
            arr = [
                p for p in match.owned
                if p["kind"] == "arrivals" and abs(p["abs"] - s_abs) <= TOL
                and s_abs - CONFIRM_LOOKBACK_MIN <= p["at"] <= s_abs + TOL
            ]
            eta = [
                p for p in match.owned
                if p["kind"] == "vehicle_eta" and abs(p["abs"] - s_abs) <= TOL
                and s_abs - CONFIRM_LOOKBACK_MIN <= p["at"] <= s_abs + TOL
            ]

            for bucket, picks in ((arrivals, arr), (vehicle_eta, eta)):
                if picks:
                    bucket["c"] += 1
                    bucket["d"].append(min(abs(p["abs"] - s_abs) for p in picks))
                else:
                    bucket["m"] += 1

            if arr or eta:
                static["c"] += 1
                static["d"].append(min(abs(p["abs"] - s_abs) for p in arr + eta))
            else:
                static["m"] += 1

    channels = [
        _bucket("arrivals_forecast", arrivals["c"], arrivals["m"], arrivals["d"]),
        _bucket("per_vehicle_eta", vehicle_eta["c"], vehicle_eta["m"], vehicle_eta["d"]),
        _bucket("static_schedule", static["c"], static["m"], static["d"]),
    ]
    channels.sort(
        key=lambda c: (c["score"] is not None, c["score"] if c["score"] is not None else 0),
        reverse=True,
    )

    return {
        "history_path": str(path),
        "n_snapshots": len(snaps),
        "bad_lines": bad_lines,
        "dates": sorted(dates),
        "slots_observed": slots_total,
        "channels": channels,
        "ranking": [c["channel"] for c in channels],
    }


def load_snapshots(path):
    """Читает JSONL-историю срезов, пропуская битые строки."""
    return _read_jsonl(path)


def _read_jsonl(path):
    snaps = []
    p = pathlib.Path(path)
    if not p.exists():
        return snaps
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                snaps.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return snaps


# ---------------------------------------------------------------------------
# CLI-отчёт
# ---------------------------------------------------------------------------
def report(snaps, trust=None):
    """Человекочитаемый отчёт по всем детекторам."""
    lines = [f"Срезов: {len(snaps)}"]
    if trust:
        observed = trust["slots_observed"]
        lines.append(
            f"Дней: {len(trust['dates'])}  битых строк: {trust['bad_lines']}"
        )
        if observed == 0:
            first = _first_last(snaps)
            lines.append(
                "Окно наблюдения слишком короткое: ни один слот расписания "
                "не был покрыт срезами и до, и после своего времени."
            )
            if first:
                lines.append(f"Наблюдение: {first[0]}–{first[1]}")

    ghosts = ghost_suspects(snaps)
    lines.append("")
    lines.append(f"1. ФАНТОМНЫЕ АВТОБУСЫ: {len(ghosts)}")
    for g in ghosts:
        lines.append(
            f"   слот {g['slot_hhmm']} -> фантом {g['ghost_vehicle']}"
            f" (нгр {g['ghost_ngr']}, {g['ghost_gos']}), едет к {g['next_slot_hhmm']},"
            f" скорость {g['speed_kmh']} км/ч, дрейф eta {g['eta_drift_min']} мин,"
            f" уверенность {g['confidence']:.2f}"
        )
        for ev in g["evidence"]:
            lines.append(f"      - {ev}")

    gaps = gap_events(snaps)
    lines.append("")
    lines.append(f"2. ПРОПУСКИ ПО РАСПИСАНИЮ: {len(gaps)}")
    for e in gaps:
        lines.append(
            f"   {e['slot_hhmm']} (нгр {e['ngr']}) - {e['reason']};"
            f" наблюдение {e['observed_from']}-{e['observed_to']},"
            f" срезов {e['n_snapshots']}"
        )

    jumps = eta_jumps(snaps)
    lines.append("")
    lines.append(f"3. СКАЧКИ ПРОГНОЗА: {len(jumps)}")
    for e in jumps:
        lines.append(
            f"   борт {e['kodPe']} (нгр {e['ngr']}) в {e['at_hhmm']}:"
            f" eta {e['from_hhmm']} -> {e['to_hhmm']} (+{e['delta_min']} мин,"
            f" остаток +{e['remaining_delta_min']}, интервал {e['span_min']} мин)"
        )

    live = slot_vs_live(snaps)
    lines.append("")
    lines.append(f"4. РАСПИСАНИЕ vs ОНЛАЙН: {len(live)} слотов")
    for e in live:
        if e["status"] == "missing":
            lines.append(f"   {e['static_hhmm']}: MISSING (нет данных)")
        else:
            lines.append(
                f"   {e['static_hhmm']}: {e['status']:5s} {e['delta_min']:+.0f} мин"
                f" (источник {e['source']}, {e['live_hhmm']})"
            )

    if trust:
        lines.append("")
        lines.append("5. ДОСТОВЕРНОСТЬ ИСТОЧНИКОВ (0..100)")
        if trust["slots_observed"] == 0:
            lines.append("   мало данных: ни один слот не наблюдался целиком")
        for c in trust["channels"]:
            score = "n/a  " if c["score"] is None else f"{c['score']:5.1f}"
            lines.append(
                f"   {c['channel']:18s} score={score}"
                f" подтверждено={c['confirmed']} пропущено={c['missed']}"
                f" avg={c['avg_delta_min']} max={c['max_delta_min']}"
            )
    return "\n".join(lines)


def _first_last(snaps):
    """Первое и последнее время среза в истории (HH:MM)."""
    for day in _day_groups(snaps):
        return _hhmm(day["times"][0]), _hhmm(day["times"][-1])
    return None


def main():
    root = pathlib.Path(__file__).resolve().parent.parent
    path = root / "data" / "snapshots.jsonl"
    snaps = _read_jsonl(path)
    trust = source_trust(path)
    print(report(snaps, trust))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
