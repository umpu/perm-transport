"""Клиент и геометрия портала gortransperm.ru."""
import json
import math
import re
import urllib.request

BASE = "https://map.gortransperm.ru"
UA = "perm-transport-patrol/1.0 (+https://github.com/umpu/perm-transport)"
R = 6371000.0


def get(path, timeout=25):
    req = urllib.request.Request(BASE + path, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def moving(route="03"):
    """Живые борта маршрута."""
    return get(f"/json/get-moving-autos/-{route}-").get("autos", [])


def route_geom(route, date):
    """Остановки + геометрия. date = dd.mm.yyyy."""
    return get(f"/json/full-route-new/{date}/{route}")


def arrivals(stop):
    """Онлайн-прибытия всех маршрутов остановки (JSON)."""
    return get(f"/json/arrival-times-vehicles/{stop}")


def vehicle(kod):
    """Прогноз одного борта по остановкам."""
    return get(f"/json/autos/{kod}").get("data", {}).get("vehicleInfo", {})


def timetable(route, stop, date):
    """Расписание маршрута по остановке на дату."""
    return get(f"/json/time-table-h/{date}/{route}/{stop}")


_NUM = re.compile(r"-?\d+\.?\d*")


def _pairs(text):
    """Все пары чисел «lon lat» → [[lat, lon]]."""
    nums = [float(x) for x in _NUM.findall(text)]
    return [[nums[i + 1], nums[i]] for i in range(0, len(nums) - 1, 2)]


def wkt_points(wkt):
    """MULTILINESTRING → список [lat, lon] (в WKT порядок lon lat)."""
    inner = wkt[wkt.find("(") + 1 :]
    return _pairs(inner)


def point_wkt(wkt):
    """POINT (lon lat) → [lat, lon]."""
    return _pairs(wkt)[0]


def hav(a, b):
    dlat = math.radians(b[0] - a[0])
    dlon = math.radians(b[1] - a[1])
    s = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(a[0]))
        * math.cos(math.radians(b[0]))
        * math.sin(dlon / 2) ** 2
    )
    return 2 * R * math.asin(math.sqrt(s))


def cumulative(track):
    c = [0.0]
    for i in range(1, len(track)):
        c.append(c[i - 1] + hav(track[i - 1], track[i]))
    return c


def project(track, cum, pt):
    """Ближайшая точка на полилинии → (смещение_м, путь_вдоль_м)."""
    best = {"off": float("inf"), "along": 0.0}
    for i in range(len(track) - 1):
        a, b = track[i], track[i + 1]
        lat0 = math.radians((a[0] + b[0]) / 2)
        ax = math.radians(a[1]) * math.cos(lat0) * R
        ay = math.radians(a[0]) * R
        bx = math.radians(b[1]) * math.cos(lat0) * R
        by = math.radians(b[0]) * R
        px = math.radians(pt[1]) * math.cos(lat0) * R
        py = math.radians(pt[0]) * R
        dx, dy = bx - ax, by - ay
        l2 = dx * dx + dy * dy or 1e-9
        u = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
        off = math.hypot(px - (ax + u * dx), py - (ay + u * dy))
        if off < best["off"]:
            best = {"off": off, "along": cum[i] + u * math.sqrt(l2)}
    return best["off"], best["along"]


def build_direction(geom, key="fwd"):
    """Трек + остановки одного направления."""
    track = wkt_points(geom[f"{key}TrackGeom"])
    cum = cumulative(track)
    stops = [
        {
            "id": s["stoppointId"],
            "name": s["stoppointName"],
            "name_": s["stoppointName"],
            "point": point_wkt(s["location"]),
        }
        for s in geom[f"{key}Stoppoints"]
    ]
    for s in stops:
        _, s["along"] = project(track, cum, s["point"])
    return {"track": track, "cum": cum, "length": cum[-1], "stops": stops}
