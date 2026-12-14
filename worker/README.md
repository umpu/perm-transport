# Cloudflare Worker: расписание для патруля

GitHub Actions на бесплатном тарифе **не соблюдает cron**: за 15 часов вместо
~184 запусков случилось 23. Воркер дёргает `workflow_dispatch` строго каждые
5 минут — Cloudflare cron работает надёжно.

## Лимиты (Free)

| Параметр | Лимит | Нам нужно |
|---|---|---|
| Запросы в сутки | 100 000 | ~288 |
| CPU на запуск | 10 мс | ~2 мс |
| Subrequests | 50 | 1–2 |
| **Cron-триггеров на аккаунт** | **5** | **1** |

Cron-триггер один: `*/5 * * * *`. У аккаунта он занимает **пятый, последний**
слот (два уже в `perm-monitor`, два в `moscow-monitor`).

## Установка

```bash
cd worker
npx wrangler login            # один раз на машине
npx wrangler secret put GH_TOKEN
```

`GH_TOKEN` — fine-grained PAT на репозиторий `umpu/perm-transport` с правами:

- **Actions: Read and write** (dispatch + чтение статуса)
- **Contents: Read** (workflow читает код)

Классический PAT тоже подойдёт: scopes `repo`, `workflow`.

```bash
npx wrangler deploy
npx wrangler tail             # смотреть логи
```

## Проверка

```bash
curl https://perm-transport-cron.<account>.workers.dev
# perm-transport cron worker: configured
```

Ручной запуск, не дожидаясь cron:

```bash
npx wrangler dev --test-scheduled
curl "http://localhost:8787/__scheduled?cron=*/5+*+*+*+*"
```

## Логика

1. Спрашивает GitHub, нет ли прогона `patrol.yml` в статусе `in_progress`
   моложе 6 минут.
2. Если есть — **ничего не делает** (не плодит очередь).
3. Если нет — `POST workflow_dispatch`.

Так исключаются наложения, когда прогон длится дольше интервала.
