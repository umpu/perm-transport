"""Реестр источников данных по общественному транспорту Перми.

trust — оценка достоверности 0..100 (100 = официальный первоисточник).
poll_in_ci — можно ли опрашивать из GitHub Actions без риска и нарушения ToS.
"""

_CHECKED = "2026-12-13"

SOURCES = [
    {
        "id": "gortransperm_json",
        "name": "Гортранс — JSON API (map.gortransperm.ru)",
        "url": "https://map.gortransperm.ru/json/",
        "kind": "official",
        "provides": ["schedule", "online", "stops", "fleet"],
        "api": True,
        "status": "ok",
        "trust": 100,
        "poll_in_ci": True,
        "notes": "Первоисточник. Расписание, GPS-позиции бортов, прогнозы. Без ключа, без CORS. Эталон для сверки.",
        "evidence": "json/get-moving-autos, json/autos/{id}, json/arrival-times-vehicles, json/time-table-h",
        "checked": _CHECKED,
    },
    {
        "id": "gortransperm_mobile",
        "name": "Гортранс — мобильный портал (m.gortransperm.ru)",
        "url": "https://m.gortransperm.ru/",
        "kind": "official",
        "provides": ["schedule", "online", "stops"],
        "api": False,
        "status": "ok",
        "trust": 100,
        "poll_in_ci": True,
        "notes": "Тот же движок САПИР, HTML. Нет /json/autos/{id} и /json/stops — берите map-хост.",
        "evidence": "time-table/03/101100, arrival-times/03/101100",
        "checked": _CHECKED,
    },
    {
        "id": "gortransperm_site",
        "name": "Гортранс — сайт МКУ (gortransperm.ru)",
        "url": "https://gortransperm.ru/",
        "kind": "official",
        "provides": ["stops", "reference"],
        "api": False,
        "status": "ok",
        "trust": 95,
        "poll_in_ci": False,
        "notes": "Карточка маршрута, тарифы, новости. JSON API нет. Десктопный маршрут: /routs/?transport=4&rout=173.",
        "evidence": "routs/?transport=4&rout=173",
        "checked": _CHECKED,
    },
    {
        "id": "kudikina",
        "name": "Кудыкина (kudikina.ru)",
        "url": "https://kudikina.ru/perm/bus/3/A",
        "kind": "aggregator",
        "provides": ["schedule"],
        "api": False,
        "status": "ok",
        "trust": 85,
        "poll_in_ci": True,
        "notes": "Зеркало официального расписания, совпадает до минуты. Онлайн вторичный. Источник — публичные данные МКУ «Гортранс».",
        "evidence": "сверка 13.12: 60/63/70 рейсов совпали",
        "checked": _CHECKED,
    },
    {
        "id": "2gis",
        "name": "2ГИС (2gis.ru/perm)",
        "url": "https://2gis.ru/perm",
        "kind": "aggregator",
        "provides": ["schedule", "online", "stops"],
        "api": True,
        "status": "limited",
        "trust": 80,
        "poll_in_ci": False,
        "notes": "Данные верные (63/70/60). API за ключом: публичный webApiKey → 403 apiKeyIsBlocked, рабочий — webApiOutsourceKey из Wayback. Сайт за JS-челленджем ServicePipe.",
        "evidence": "catalog.api.2gis.ru / eta.api.2gis.ru",
        "checked": _CHECKED,
    },
    {
        "id": "yandex_maps",
        "name": "Яндекс.Карты / Транспорт",
        "url": "https://yandex.ru/maps/50/perm/transport/buses/",
        "kind": "aggregator",
        "provides": ["schedule", "online", "stops"],
        "api": False,
        "status": "limited",
        "trust": 80,
        "poll_in_ci": False,
        "notes": "Данные верные (остановка stop__9906950). Внутренний masstransit-API за подписью + антибот. В каталоге API транспорта НЕТ; официальный api.rasp.yandex.net городской №3 не покрывает. В автоцикл не тянуть.",
        "evidence": "SSR state-view, getStopInfo",
        "checked": _CHECKED,
    },
    {
        "id": "mybuses",
        "name": "MyBuses (mybuses.ru)",
        "url": "https://mybuses.ru/perm/station/yl_sovetskoi_armii",
        "kind": "reference",
        "provides": ["stops", "schedule"],
        "api": False,
        "status": "limited",
        "trust": 60,
        "poll_in_ci": False,
        "notes": "Справочник. Время считает от конечной — легко спутать с временем на остановке.",
        "evidence": "первый рейс 05:55–06:22 по колонкам",
        "checked": _CHECKED,
    },
    {
        "id": "your_bus",
        "name": "YourBus (your-bus.ru)",
        "url": "https://your-bus.ru/perm/route?id=5267",
        "kind": "reference",
        "provides": ["stops"],
        "api": False,
        "status": "limited",
        "trust": 50,
        "poll_in_ci": False,
        "notes": "Список остановок, раздел «ТС» пустой. Только справочник.",
        "evidence": "остановки совпадают с официальными",
        "checked": _CHECKED,
    },
    {
        "id": "territory_perm",
        "name": "Территория Пермь (territory-perm.ru)",
        "url": "https://territory-perm.ru/transport/avtobus/3",
        "kind": "aggregator",
        "provides": ["schedule"],
        "api": False,
        "status": "stale",
        "trust": 30,
        "poll_in_ci": False,
        "notes": "Устаревший срез (дата 13.11.2026), интервалы усреднены «≈15 мин» вместо реальных 9–43.",
        "evidence": "«Расписание на 13.11.2026»",
        "checked": _CHECKED,
    },
    {
        "id": "ginfo",
        "name": "Ginfo (perm.ginfo.ru)",
        "url": "https://perm.ginfo.ru/marshruty/3_avtobus/",
        "kind": "aggregator",
        "provides": ["stops"],
        "api": False,
        "status": "broken",
        "trust": 20,
        "poll_in_ci": False,
        "notes": "НЕВЕРНАЯ схема: «Блюхера», «Гознак», «Манеж Спартак», «Баумана» — трасса до реконструкции у «Мориона». Вводит в заблуждение.",
        "evidence": "остановки не совпадают с официальными",
        "checked": _CHECKED,
    },
    {
        "id": "fotobus",
        "name": "Fotobus (fotobus.msk.ru)",
        "url": "https://fotobus.msk.ru/route/6732",
        "kind": "reference",
        "provides": ["fleet"],
        "api": False,
        "status": "limited",
        "trust": 40,
        "poll_in_ci": False,
        "notes": "База подвижного состава и фото. Без расписания и онлайна. Отстаёт от реального выпуска (текущих бортов нет).",
        "evidence": "перевозчик Пермьгорэлектротранс подтверждён",
        "checked": _CHECKED,
    },
    {
        "id": "busti",
        "name": "Busti (ru.busti.me)",
        "url": "https://ru.busti.me/perm/bus-3/",
        "kind": "aggregator",
        "provides": ["schedule", "online"],
        "api": False,
        "status": "broken",
        "trust": 0,
        "poll_in_ci": False,
        "notes": "HTTP 429 (rate limit) на момент проверки. Данные не получены.",
        "evidence": "429",
        "checked": _CHECKED,
    },
    {
        "id": "rasp_yandex",
        "name": "Яндекс.Расписания (rasp.yandex.ru)",
        "url": "https://rasp.yandex.ru/",
        "kind": "aggregator",
        "provides": [],
        "api": False,
        "status": "not_applicable",
        "trust": 0,
        "poll_in_ci": False,
        "notes": "Только междугородние автовокзальные рейсы. Городского №3 нет.",
        "evidence": "rasp.yandex.ru/bus/perm — без маршрута 3",
        "checked": _CHECKED,
    },
    {
        "id": "gtfs",
        "name": "GTFS Перми",
        "url": "",
        "kind": "opendata",
        "provides": [],
        "api": False,
        "status": "not_found",
        "trust": 0,
        "poll_in_ci": False,
        "notes": "Публичного GTFS (static/realtime) не существует. Проверены порталы открытых данных, GitHub, data.gov.ru.",
        "evidence": "0 репозиториев, порталы без транспортных наборов",
        "checked": _CHECKED,
    },
]


def sources_df():
    """Плоская таблица для отчётов."""
    cols = ("id", "name", "kind", "provides", "api", "status", "trust", "poll_in_ci")
    return [{c: s.get(c) for c in cols} for s in SOURCES]


def rate(sources=None):
    """Отсортировать по достоверности (по убыванию)."""
    return sorted(sources or SOURCES, key=lambda s: s.get("trust", 0), reverse=True)


def mark(source_id, **kw):
    """Обновить поля источника по id."""
    for s in SOURCES:
        if s["id"] == source_id:
            s.update(kw)
            return s
    raise KeyError(source_id)


def reliable(min_trust=70, ci_only=False):
    """Источники, которым можно доверять (и, опционально, опрашивать в CI)."""
    out = [s for s in SOURCES if s.get("trust", 0) >= min_trust]
    if ci_only:
        out = [s for s in out if s.get("poll_in_ci")]
    return out


if __name__ == "__main__":
    for s in rate():
        flag = "CI" if s["poll_in_ci"] else "  "
        print(f"{s['trust']:>3} {flag} {s['status']:<14} {s['name']}")
