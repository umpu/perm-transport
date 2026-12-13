# Общественный транспорт Перми — API

Неофициальная документация по JSON-эндпоинтам портала `gortransperm.ru`
(АСУ «НПО САПИР» по заказу МКУ «Гортранс»). Всё проверено запросами,
ответы — `application/json`. Авторизация не нужна, ключи/куки/токены нет.

> Статус проверки: 13.12.2026, HTTP/2, `server: Apache/2.4.54 (Win64)`.

## Хосты

| Хост | Что отдаёт |
|---|---|
| `https://map.gortransperm.ru` | **полный** набор JSON (основной) |
| `https://m.gortransperm.ru` | мобильное зеркало; **нет** `/json/autos/{id}` и `/json/stops` |
| `https://gortransperm.ru` | отдельный сайт МКУ (Bitrix), JSON API нет |
| `http://otp.gortransperm.ru` | старый OTP-планировщик (ограниченный) |

`map.` и `m.` — один и тот же код (САПИР), но у `m.` часть ручек закрыта.
Для полного доступа используйте `map.gortransperm.ru`.

## JSON-эндпоинты

| Метод | Назначение | Пример |
|---|---|---|
| `GET /json/get-moving-autos/-{routeId}-` | онлайн-позиции бортов маршрута | `/json/get-moving-autos/-03-` |
| `GET /json/autos/{kodPe}` | прогноз одного борта по всем остановкам (только `map.`) | `/json/autos/7610` |
| `GET /json/autos?minLon&minLat&maxLon&maxLat` | все борта в bbox (без маршрутов/номеров) | `?minLon=56.15&minLat=57.94&maxLon=56.30&maxLat=58.05` |
| `GET /json/full-route-new/{dd.mm.yyyy}/{routeId}` | остановки + геометрия маршрута (оба направления) | `/json/full-route-new/13.12.2026/03` |
| `GET /json/stops` | справочник всех остановок ≈1373 шт (только `map.`) | `/json/stops` |
| `GET /json/route-types-tree/{dd.mm.yyyy}/` | дерево «вид транспорта → маршруты» | `/json/route-types-tree/13.12.2026/` |
| `GET /json/stoppoint-routes/{dd.mm.yyyy}/{stopId}` | какие маршруты проходят через остановку | `/json/stoppoint-routes/13.12.2026/101100` |
| `GET /json/stoppoint-time-table/{dd.mm.yyyy}/{stopId}` | расписание **всех** маршрутов по остановке за день | `/json/stoppoint-time-table/13.12.2026/101100` |
| `GET /json/time-table-h/{dd.mm.yyyy}/{routeId}/{stopId}` | расписание маршрута по остановке + headsign и борт. номер | `/json/time-table-h/13.12.2026/03/101100` |
| `GET /json/arrival-times-vehicles/{stopId}` | **онлайн-прибытия в JSON** всех маршрутов остановки | `/json/arrival-times-vehicles/101100` |

### Параметры

- `routeId` — **строка с ведущим нулём**: `"03"`, `"01"`. Не `3`.
- `routeType`: `0` автобус, `2` трамвай, `3` маршрутка.
- `date` в `full-route-new` и `route-types-tree` — `dd.mm.yyyy`, диапазон
  примерно 2 недели вперёд. `null` вместо даты → **HTTP 500**.
- `kodPe` в `/json/autos/{...}` — **число** (тот же, что в `get-moving-autos`),
  не госномер и не `routeId`.

## Форматы ответов

### `/json/get-moving-autos/-03-`
Живые GPS-точки бортов маршрута.

```json
{
  "status": "success",
  "autos": [
    {
      "kodPe": 7610,
      "routeType": 0,
      "routeId": "03",
      "routeNumber": "3",
      "n": 57.9817,            // широта
      "e": 56.1983,            // долгота
      "course": 59,            // курс, градусы
      "gosNom": "Н262ХР159",   // госномер
      "ngr": "07",             // бортовой номер
      "lf": true,              // низкий пол (low floor)
      "t": "17:58",            // время последней GPS-фиксации
      "ath": ""
    }
  ]
}
```

### `/json/autos/{kodPe}`
Прогноз прибытия одного борта по остановкам. Список начинается
с ближайшей **ещё не пройденной** остановки.

```json
{
  "status": "success",
  "data": {
    "vehicleInfo": {
      "routeId": "03",
      "routeNumber": "3",
      "routeTypeId": 0,
      "routeTypeName": "Автобус",
      "stopTimes": [
        { "stopId": 22503, "stopName": "ул. Чайковского", "arrivalTime": "18:01" }
      ]
    }
  }
}
```

### `/json/full-route-new/{date}/{routeId}`
Остановки и геометрия маршрута. `fwd` — прямое направление,
`bkwd` — обратное, `two*` — укороченный рейс (если есть).

```json
{
  "routeId": "03",
  "fwdStoppoints": [
    {
      "stoppointId": 101100,
      "stoppointName": "ул. Советской Армии",
      "note": "по ул.Мира, в город",
      "course": 62,
      "location": "POINT (56.197622 57.981525)"
    }
  ],
  "bkwdStoppoints": [],
  "twoStoppoints": [],
  "fwdTrackGeom": "MULTILINESTRING ((56.197622 57.981525, ...))",
  "bkwdTrackGeom": "MULTILINESTRING ((...))"
}
```

**Внимание:** координаты в `location` и `*TrackGeom` — формат WKT,
порядок **`lon lat`** (долгота, затем широта). В `get-moving-autos`
наоборот — явные поля `n` (широта) и `e` (долгота).

### `/json/stops`
Плоский массив всех остановок. Направление зашито в `note`.

```json
[
  {
    "id": 101100,
    "name": "ул. Советской Армии",
    "note": "по ул.Мира, в город",
    "n": 57.981525,
    "e": 56.197622
  }
]
```

### `/json/stoppoint-routes/{date}/{stopId}`
Маршруты, обслуживающие остановку, сгруппированные по виду транспорта.

```json
{
  "status": "success",
  "routeTypes": [
    {
      "routeTypeId": 0,
      "title": "Автобусы",
      "children": [
        { "routeId": "03", "routeNumber": "3", "routeName": "Cтанция Пермь I  - м/р Нагорный", "routeTypeId": 0 }
      ]
    }
  ]
}
```

### `/json/stoppoint-time-table/{date}/{stopId}`
Плоский массив всех отправлений всех маршрутов через остановку за день.

```json
[
  {
    "stoppointId": 101100,
    "scheduledTime": "06:26:00",
    "routeId": "03",
    "routeNumber": "3",
    "routeName": "Cтанция Пермь I  - м/р Нагорный",
    "routeTypeId": 0,
    "routeTypeName": "Автобусы",
    "ngr": "01",
    "lowFloor": true
  }
]
```

### `/json/time-table-h/{date}/{routeId}/{stopId}`
Расписание одного маршрута, сгруппированное по часам, с headsign и бортом.
Удобнее для парсинга, чем HTML-страница `time-table`.

```json
{
  "date": "13.12.2026",
  "route": { "routeId": "03", "routeNumber": "3", "routeName": "Cтанция Пермь I  - м/р Нагорный", "routeTypeId": 0 },
  "timeTable": [
    {
      "hour": 6,
      "stopTimes": [
        {
          "scheduledTime": "06:26:00",
          "headsign": "рейс до остановки «Станция Пермь-I»",
          "note": "рейс до остановки «Станция Пермь-I»",
          "fn": "*",
          "ngr": "01",
          "lowFloor": true
        }
      ]
    }
  ]
}
```

`headsign` — куда идёт рейс (полный или укороченный), `fn` — сноска (`*`),
`ngr` — бортовой номер, `lowFloor` — низкий пол.

### `/json/arrival-times-vehicles/{stopId}`
Живые «ближайшие прибытия» в JSON — замена парсингу HTML-страницы
`arrival-times`. Обновляется так же (~30 с).

```json
{
  "routeTypes": [
    {
      "routeTypeId": 0,
      "routeTypeName": "Автобусы",
      "routes": [
        {
          "routeId": "03",
          "routeNumber": "3",
          "vehicles": [
            { "arrivalTime": "18:16:09", "lowFloor": true, "arrivalMinutes": 12 }
          ]
        }
      ]
    }
  ]
}
```

`arrivalMinutes` — через сколько минут, `arrivalTime` — точное время прибытия.

## HTML-страницы (JSON-версий нет)

Отдельные страницы для человека. Для программ лучше брать
`/json/time-table-h/...` и `/json/arrival-times-vehicles/...` — это те же данные.

- `GET /time-table/{routeId}/{stopId}?date=dd.mm.yyyy` — полное расписание;
- `GET /arrival-times/{routeId}/{stopId}` — «ближайшие прибытия» (обновление ~30 с);
- `GET /map/{routeId}/{stopId}` — карта, данные тянет JS через `/json/*`.

## Особенности и подводные камни

- **Время GPS (`t`) отстаёт** от реального на 0–2 мин. Карта обновляется ~15 с,
  страница прибытий перезагружается ~30 с.
- **CORS-заголовков нет** — вызывать только с сервера, не из браузера.
- **Остановки-тёзки.** «ул. Советской Армии» в Перми существует в нескольких
  вариантах (на ул. Мира, на самой ул. Советской Армии, трамвайные платформы).
  Различайте по `note` и набору маршрутов, а не по названию.
- **`/json/autos/{kodPe}`** работает на `map.`, на `m.` даёт 404.
- **`showAllRoutes`** у `/arrival-times/...` — присутствует в разметке, но
  фактически не расширяет вывод.
- **Дата в пути** (`{d.m.Y}` / `{dd.mm.yyyy}`) обязательна для `full-route-new`,
  `route-types-tree`, `stoppoint-routes`, `stoppoint-time-table`, `time-table-h`.
- **Ночные рейсы** (`00:01`, `00:09`) относятся к границе суток — при парсинге
  по дате легко попасть не в тот день.

## Примеры

```bash
curl 'https://map.gortransperm.ru/json/get-moving-autos/-03-'
curl 'https://map.gortransperm.ru/json/autos/7610'
curl 'https://map.gortransperm.ru/json/full-route-new/13.12.2026/03'
curl 'https://map.gortransperm.ru/json/stops'
curl 'https://map.gortransperm.ru/json/route-types-tree/13.12.2026/'
curl 'https://map.gortransperm.ru/json/stoppoint-routes/13.12.2026/101100'
curl 'https://map.gortransperm.ru/json/stoppoint-time-table/13.12.2026/101100'
curl 'https://map.gortransperm.ru/json/time-table-h/13.12.2026/03/101100'
curl 'https://map.gortransperm.ru/json/arrival-times-vehicles/101100'
```

## Источник данных

Официальная система: НПО «САПИР» по заказу МКУ «Гортранс».
Данные те же, что показывает сайт `gortransperm.ru` и мобильное приложение.
