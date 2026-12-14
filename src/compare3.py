"""Синхронное сравнение трёх источников: Гортранс / Яндекс / 2ГИС."""
import datetime as dt
import json
import re
import urllib.request

import gtp

KEY_2GIS = "292d0592-6e9a-4882-b2c6-5979d678ddea"
YA_OID = "112041956211"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def perm_now():
    """Местное время Перми (UTC+5), tz-aware — timestamp() корректен."""
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=5)))


def _fetch(url, data=None, headers=None, timeout=20):
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8")


def gortrans(stop=101100):
    arr = gtp.arrivals(stop)
    out = []
    for rt in arr.get("routeTypes", []):
        for r in rt.get("routes", []):
            if r.get("routeId") == "03":
                out = [
                    {"time": v["arrivalTime"][:5], "min": v.get("arrivalMinutes")}
                    for v in r.get("vehicles", [])
                ]
    return out


YA_HOSTS = (
    "https://yandex.ru",
    "https://yandex.com",
    "https://m.yandex.ru",
)


def yandex():
    """SSR-страница остановки. Из датацентра Яндекс часто отдаёт челлендж —
    пробуем несколько хостов и повторов."""
    import time

    last = "state-view не найден"
    for attempt in range(3):
        for host in YA_HOSTS:
            try:
                html = _fetch(f"{host}/maps/org/{YA_OID}/",
                              headers={"Accept-Language": "ru-RU,ru;q=0.9"})
            except Exception as e:  # noqa: BLE001
                last = str(e)[:120]
                continue
            m = re.search(r'<script type="application/json" class="state-view">([\s\S]*?)</script>', html)
            if not m:
                last = f"{host}: state-view не найден ({len(html)} байт)"
                continue
            return _yandex_parse(m.group(1))
        time.sleep(2)
    return {"error": last, "blocked": True}


def _yandex_parse(state_json):
    d = json.loads(state_json)["stack"][0]["stops"]["data"]
    for t in d.get("transports", []):
        if t.get("name") == "3":
            ev = t["threads"][0]["BriefSchedule"]["Events"]
            return [
                {
                    "scheduled": e.get("Scheduled", {}).get("text"),
                    "estimated": e.get("Estimated", {}).get("text"),
                    "live": bool(e.get("Estimated")),
                }
                for e in ev
            ]
    return []


def two_gis(now, platform="2252482713485927", route="2252405404073993"):
    body = {
        "requests": [{
            "type": "full_day_platform",
            "project": "perm",
            "request": {
                "departure_time": int(now.timestamp()),
                "platforms": [platform],
                "routes": [route],
            },
        }]
    }
    raw = _fetch(
        f"https://routing.api.2gis.com/ctx/search_schedule?key={KEY_2GIS}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        timeout=25,
    )
    r = json.loads(raw)
    now_min = now.hour * 60 + now.minute
    seen = {}
    for resp in r.get("responses", []):
        for s in resp.get("schedules", []):
            sch = s.get("schedule", {})
            t = sch.get("precise_time")
            if not t:
                continue
            _p = str(t).split(":")
            mins = (int(_p[0]) if _p[0].isdigit() else 0) * 60 + (int(_p[1]) if len(_p) > 1 and _p[1].isdigit() else 0)
            # ночные рейсы (00:xx..03:xx) — это уже следующие сутки
            if mins < 180:
                mins += 1440
            if mins < now_min - 2:
                continue
            seen[t] = {"time": t, "min": mins, "forecast": sch.get("forecast", False)}
    return sorted(seen.values(), key=lambda x: x["min"])


def main():
    now = perm_now()
    print(f"=== СНИМОК {now:%H:%M:%S} Пермь ===\n")
    res = {}
    for name, fn in (("Гортранс", gortrans), ("Яндекс", yandex),
                     ("2ГИС", lambda: two_gis(now))):
        try:
            res[name] = fn()
        except Exception as e:  # noqa: BLE001
            res[name] = {"error": str(e)[:80]}

    print("ГОРТРАНС:", [x["time"] for x in res["Гортранс"]] if isinstance(res["Гортранс"], list) else res["Гортранс"])
    print("ЯНДЕКС:  ", [(x["estimated"] or x["scheduled"]) for x in res["Яндекс"]] if isinstance(res["Яндекс"], list) else res["Яндекс"])
    print("2ГИС:    ", [x["time"] for x in res["2ГИС"]] if isinstance(res["2ГИС"], list) else res["2ГИС"])

    # ближайший рейс у каждого
    print("\nБлижайший рейс:")
    for k in ("Гортранс", "Яндекс", "2ГИС"):
        v = res[k]
        if isinstance(v, list) and v:
            first = v[0]
            t = first.get("time") or first.get("estimated") or first.get("scheduled")
            print(f"  {k:<10} {t}")
    return res


def snapshot():
    """Один синхронный срез трёх источников → строка для data/compare3.jsonl."""
    import pathlib

    now = perm_now()
    row = {"ts": now.isoformat(), "perm": now.strftime("%H:%M:%S"), "sources": {}}
    for name, fn in (("gortrans", gortrans), ("yandex", yandex),
                     ("twogis", lambda: two_gis(now))):
        try:
            v = fn()
            if isinstance(v, list):
                times = [x.get("time") or x.get("estimated") or x.get("scheduled") for x in v]
                times = [t for t in times if t]
                row["sources"][name] = {"ok": True, "next": times[:4], "count": len(times)}
            else:
                row["sources"][name] = {"ok": False, "error": str(v)[:200]}
        except Exception as e:  # noqa: BLE001
            row["sources"][name] = {"ok": False, "error": str(e)[:200]}

    # расхождения по ближайшему рейсу
    firsts = {}
    for k, v in row["sources"].items():
        if v.get("ok") and v.get("next"):
            firsts[k] = v["next"][0]
    def to_min(t):
        t = str(t).strip()
        # "9:34 PM" -> 21:34
        pm = t.upper().endswith("PM")
        am = t.upper().endswith("AM")
        t = t.rstrip("APMapm ").strip()
        parts = t.split(":")
        hh = int(parts[0]) if parts and parts[0].isdigit() else 0
        mm = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        if pm and hh < 12:
            hh += 12
        if am and hh == 12:
            hh = 0
        return hh * 60 + mm
    if len(firsts) >= 2:
        vals = {k: to_min(t) for k, t in firsts.items()}
        row["first"] = firsts
        row["spread_min"] = max(vals.values()) - min(vals.values())

    out = pathlib.Path(__file__).resolve().parent.parent / "data"
    out.mkdir(exist_ok=True)
    with open(out / "compare3.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


if __name__ == "__main__":
    r = main()
    snap = snapshot()
    print("\nспред, мин:", snap.get("spread_min"), "| записано в data/compare3.jsonl")
