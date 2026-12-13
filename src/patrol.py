"""Один контрольный срез: расписание + онлайн + геометрия → data/snapshots.jsonl."""
import datetime as dt
import json
import os
import pathlib

import config
import gtp

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)


def perm_now():
    return dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=config.TZ_OFFSET)


def slots_today(route, stop, date_str):
    """Статические слоты отправления на остановке (минуты от полуночи)."""
    try:
        tt = gtp.timetable(route, stop, date_str)
    except Exception as e:  # noqa: BLE001
        return [], f"timetable_error: {e}"
    out = []
    for hour in tt.get("timeTable", []):
        for st in hour.get("stopTimes", []):
            t = st.get("scheduledTime", "")
            if not t:
                continue
            hh, mm = int(t[:2]), int(t[3:5])
            out.append(
                {
                    "min": hh * 60 + mm,
                    "hhmm": f"{hh:02d}:{mm:02d}",
                    "headsign": st.get("headsign", ""),
                    "ngr": st.get("ngr", ""),
                }
            )
    return sorted(out, key=lambda x: x["min"]), None


def live_arrivals(stop):
    payload = gtp.arrivals(stop)
    for rt in payload.get("routeTypes", []):
        for r in rt.get("routes", []):
            if r.get("routeId") == config.ROUTE:
                return [
                    {
                        "arrivalTime": v.get("arrivalTime"),
                        "arrivalMinutes": v.get("arrivalMinutes"),
                        "lowFloor": v.get("lowFloor"),
                    }
                    for v in r.get("vehicles", [])
                ]
    return []


def main():
    now = perm_now()
    date_str = now.strftime("%d.%m.%Y")
    snap = {
        "ts": now.isoformat(),
        "date": date_str,
        "route": config.ROUTE,
        "stop": config.STOP_ID,
        "errors": [],
    }

    try:
        geom = gtp.route_geom(config.ROUTE, date_str)
        direction = gtp.build_direction(geom, "fwd")
        stop = next(s for s in direction["stops"] if s["id"] == config.STOP_ID)
        snap["stop_along"] = round(stop["along"], 1)
        snap["route_length"] = round(direction["length"], 1)
    except Exception as e:  # noqa: BLE001
        snap["errors"].append(f"geom: {e}")
        direction, stop = None, None

    snap["slots"], err = slots_today(config.ROUTE, config.STOP_ID, date_str)
    if err:
        snap["errors"].append(err)

    try:
        snap["arrivals"] = live_arrivals(config.STOP_ID)
    except Exception as e:  # noqa: BLE001
        snap["errors"].append(f"arrivals: {e}")
        snap["arrivals"] = []

    vehicles = []
    try:
        autos = gtp.moving(config.ROUTE)
    except Exception as e:  # noqa: BLE001
        snap["errors"].append(f"moving: {e}")
        autos = []

    for a in autos:
        v = {
            "kodPe": a.get("kodPe"),
            "gos": a.get("gosNom"),
            "ngr": a.get("ngr"),
            "lat": a.get("n"),
            "lon": a.get("e"),
            "course": a.get("course"),
            "gps_time": a.get("t"),
            "lf": a.get("lf"),
        }
        if direction and a.get("n") is not None:
            off, along = gtp.project(direction["track"], direction["cum"], [a["n"], a["e"]])
            v["off"] = round(off, 1)
            v["along"] = round(along, 1)
            v["to_stop_m"] = round(stop["along"] - along, 1)
            v["on_line"] = off < 120
        # прогноз борта до нашей остановки
        try:
            info = gtp.vehicle(a["kodPe"])
            eta = None
            for st in info.get("stopTimes", []):
                if st.get("stopId") == config.STOP_ID:
                    eta = st.get("arrivalTime")
                if st.get("stopId") == config.STOP_ID and eta:
                    break
            v["eta"] = eta
            v["eta_next"] = (info.get("stopTimes") or [{}])[0].get("stopName")
        except Exception as e:  # noqa: BLE001
            v["eta"] = None
            snap["errors"].append(f"vehicle {a.get('kodPe')}: {e}")
        vehicles.append(v)

    snap["vehicles"] = vehicles
    snap["n_moving"] = len(vehicles)

    with open(DATA / "snapshots.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(snap, ensure_ascii=False) + "\n")

    print(
        f"{now:%H:%M:%S} autos={len(vehicles)} arrivals={len(snap['arrivals'])} "
        f"slots={len(snap['slots'])} errors={len(snap['errors'])}"
    )
    return snap


if __name__ == "__main__":
    main()
