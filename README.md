# Telegram Market Bot

Telegram-бот магазина **Telegram Market**: продажа Telegram Stars (выдача через Fragment) и Telegram-аккаунтов.
Стек: Python 3.12+, aiogram 3, SQLAlchemy 2 (async), Alembic, aiohttp, Pydantic, python-dotenv.

## Возможности

**Пользователь**
- `/start` — приветствие и главное меню: 🛍 Магазин, ⭐ Telegram Stars, 📱 Telegram Accounts, 📦 Мои заказы, 👤 Профиль, 🎁 Промокоды, 💬 Поддержка.
- **Stars**: готовые пакеты или своё количество → username получателя (валидация) → расчёт цены (с промокодом) → подтверждение → оплата → проверка статуса → уведомление.
- **Accounts**: каталог с фильтром по стране, поиск (страна/регион/характеристики/ID), карточки товара, пагинация. При оформлении товар **атомарно резервируется** (`UPDATE … WHERE status='available'`), второй покупатель его купить не сможет. Резерв снимается при отмене, отклонении платежа или по истечении `RESERVATION_MINUTES`.
- Данные аккаунта хранятся **зашифрованными (Fernet)** и выдаются покупателю только после подтверждённой оплаты.
- **Отзывы** (⭐ Отзывы в меню): после завершения заказа бот предлагает оценить покупку (1–5 ⭐ + комментарий). Один отзыв на заказ; публикация только после модерации; средний рейтинг и число отзывов, пагинация.
- Мои заказы, профиль со статистикой, промокоды (одноразовые для пользователя, лимит использований, срок действия).

**Администратор** (`/admin` или кнопка в меню; доступ только для `ADMIN_IDS`)
- Статистика продаж и общая выручка (всего / 30 дней / 24 часа), склад.
- Заказы на проверке: подтверждение / отклонение платежей; очередь «к отправке звёзд» со ссылкой на Fragment.
- Добавление аккаунтов (пошаговый мастер, сообщение с данными удаляется из чата), изменение цены, удаление, каталог.
- 🚫 Блокировки: бан по Telegram ID с причиной и сроком (1 час, 24 часа, 7 дней, 30 дней, навсегда), разбан, список активных, карточка пользователя (заказы, оплаты, отзывы, история банов), поиск по ID. Повторный бан обновляет действующий, временный снимается автоматически (при любой проверке и фоновым воркером), администраторы получают уведомления. История хранится в таблице `bans` и не удаляется; заказы, платежи и отзывы при бане не затрагиваются. Администраторов из `ADMIN_IDS` заблокировать нельзя.
- Блокировка проверяется в боте (каждое обновление), в Mini App (каждый запрос к API — ответ 403 и страница «Доступ ограничен» с причиной и сроком), перед созданием заказа и перед созданием счёта xRocket. Личность в Mini App берётся только из подписанного `initData`.
- Отзывы: модерация (на проверке / опубликованные / скрытые), одобрение, скрытие, удаление.
- Промокоды: создание, отключение. Рассылки с предпросмотром. Журнал действий.

## Валюта

Все цены и суммы отображаются в казахстанских тенге (**KZT, ₸**). Валюта зафиксирована в `config.py` и не переопределяется из `.env`; числовые значения цен хранятся без пересчёта.

## Оплата

Оплата не имитируется. Поддерживаются:
1. **Ручная оплата по реквизитам** (`MANUAL_PAYMENT_DETAILS`): пользователь переводит деньги, нажимает «Я оплатил», администратор получает уведомление и подтверждает/отклоняет платёж.
2. **xRocket Pay** (актуальный Pay API, не Legacy) — при заданном `XROCKET_API_TOKEN`. Подробнее — раздел ниже.

Подтверждение идемпотентно: статусы меняются compare-and-set запросами, транзакция в журнале платежей уникальна по `payment_id`, повторные нажатия/повторные проверки ничего не применяют дважды.

**Fragment.** У Fragment нет публичного API для покупки звёзд третьими лицами — покупка выполняется в официальном веб-интерфейсе fragment.com через TON-кошелёк. Поэтому после оплаты администратор получает кнопку с прямой ссылкой `fragment.com/stars/buy?recipient=…&quantity=…`, покупает звёзды и нажимает «Звёзды отправлены» — пользователь получает уведомление.

## xRocket Pay

Документация: https://docs.xrocket.exchange/api/pay/reference/pay-rest-api

- Для каждого заказа создаётся отдельный счёт `POST /api/v1/invoices` с `clientInvoiceId = order-<id>`; ID счёта xRocket хранится в `payments.external_id` и связан с заказом.
- Цена магазина остаётся в ₸. Криптосумма = цена в KZT / курс `GET /api/v1/rates?base=KZT&assets=<XROCKET_ASSET>`, **округляется вверх** до `XROCKET_AMOUNT_DECIMALS` знаков — покупатель не может заплатить меньше. Курс и сумма сохраняются в платеже.
- Покупатель получает ссылку `links.telegramBotLink` из ответа API.
- Webhook: `POST <WEBHOOK_PATH>` на `WEBHOOK_LISTEN_HOST:WEBHOOK_LISTEN_PORT`. Подпись проверяется по документации: `hex(HMAC-SHA256(XROCKET_WEBHOOK_SECRET, "{Signature-Timestamp}.{raw_body}"))`, `Signature-Version = v1`, допуск по времени 5 минут, сравнение в постоянное время; повторы отсекаются по `id` доставки (таблица `webhook_events`).
- Статусы: `paid` → выдача (только если сумма и валюта совпадают со счётом), `expired`/`cancelled` → заказ закрывается, резерв снимается, `partially_paid` → заказ не выдаётся, админ получает уведомление. Оплата уже закрытого заказа не выдаёт товар — админ получает уведомление о возврате.
- Сверка: фоновый воркер каждые 30 с и кнопка «Проверить оплату» запрашивают `GET /api/v1/invoice` — на случай пропущенных webhook (истечение счёта xRocket webhook-ом не присылает).
- При отмене/истечении заказа счёт закрывается через `DELETE /api/v1/invoice`.

**Подключение (testnet):** в тестовом боте xRocket создайте приложение → Settings → API Version → **Current**; там же возьмите **API Token** и **Webhook Token** (это разные секреты). Заполните `XROCKET_API_TOKEN`, `XROCKET_WEBHOOK_SECRET`, `XROCKET_WEBHOOK_URL` (публичный HTTPS-адрес, проксирующий на порт 8080). `XROCKET_API_BASE_URL` по умолчанию — testnet.

**Боевые платежи:** только после проверки на testnet: `XROCKET_API_BASE_URL=https://pay.api.xrocket.exchange` **и** `XROCKET_ALLOW_MAINNET=true`, токены production-приложения. Без флага бот не запустится с production URL.

## Telegram Mini App «Vladik shop»

Премиальная витрина Telegram Stars внутри Telegram (стиль Old Money: чёрный, графит, тёмно-зелёный, приглушённое золото, шрифты Cormorant Garamond + Manrope). Это **тот же магазин**: те же пользователи, заказы, промокоды, цены и оплата xRocket — Mini App лишь вызывает существующие сервисы.

- Frontend: `miniapp/static/` (HTML/CSS/JS без сборки, Telegram WebApp SDK). Раздаётся самим ботом по адресу `/app/` на том же порту, что и webhook xRocket (`WEBHOOK_LISTEN_PORT`, по умолчанию 8080).
- Backend: `miniapp/api.py` → `/api/miniapp/*`. Каждый запрос подписан `initData` (заголовок `Authorization: tma <initData>`), подпись проверяется по документации Telegram (`miniapp/auth.py`), срок действия — `MINIAPP_INIT_DATA_MAX_AGE`.
- Клиент передаёт только размер пакета (50/100/250/500/1000), получателя и идентификатор запроса. Telegram ID берётся из подписанных данных, цена считается сервером (`STAR_PRICE` + промокод), статус оплаты — только из xRocket (webhook/сверка).
- Повторное нажатие «Подтвердить» использует тот же идентификатор запроса → тот же заказ; повторная оплата → тот же счёт.
- Оплата в Mini App разрешена только на xRocket **Testnet**, пока `MINIAPP_TESTNET_ONLY=true`.
- Звёзды выдаются как и раньше: после подтверждённой оплаты админ отправляет их через Fragment в боте.

**Подключение:**
1. Нужен публичный HTTPS-домен, проксирующий на порт 8080 (nginx/Caddy/Cloudflare Tunnel). Telegram открывает Mini App только по HTTPS.
2. В `.env`: `MINIAPP_URL=https://ваш-домен/app/`.
3. В @BotFather: `/mybots` → бот → **Bot Settings → Configure Mini App** (или Menu Button) → укажите тот же URL. Бот при запуске сам ставит кнопку меню «Vladik shop», а в `/start` появляется кнопка «✨ Открыть Vladik shop».
4. Перезапустите бота: `python main.py`.

## Запуск

```bash
cp .env.example .env
# заполните BOT_TOKEN, ADMIN_IDS, ENCRYPTION_KEY, MANUAL_PAYMENT_DETAILS
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"  # ENCRYPTION_KEY

python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python main.py          # миграции Alembic применяются автоматически
```

Docker: `docker compose up -d --build` (SQLite в `./data`).
PostgreSQL: `docker compose --profile postgres up -d` и `DATABASE_URL=postgresql+asyncpg://market:market@db:5432/market`.

⚠️ Не теряйте `ENCRYPTION_KEY` — без него нельзя расшифровать данные аккаунтов.

## Миграции

```bash
alembic upgrade head
alembic revision --autogenerate -m "описание"
```

## Тесты

```bash
pip install -r requirements-dev.txt
pytest -q
```
Тесты: регистрация, все кнопки меню, сквозные сценарии покупки Stars и аккаунтов через реальный Dispatcher (с подменённой Telegram-сессией), резервирование и гонка 10 покупателей за один товар, идемпотентность подтверждения, истечение заказов, промокоды, доступ к админке, блокировки, скрытие чужих заказов, xRocket Pay на локальном фейковом сервере (invoice, подпись webhook, статусы, повторы, ошибки API).

## Структура

```
main.py, config.py           точка входа и настройки (.env)
bot/handlers/                пользовательские хендлеры + admin/
bot/keyboards/ states/ filters/ middlewares/
database/models/             ORM: users, products, categories, orders, payments,
                             promocodes, promocode_usages, transactions, admins, logs
database/repositories/       доступ к данным
database/migrations/         Alembic
services/orders/             бизнес-логика заказов, выдача, фоновые воркеры
services/payments/           ручная оплата, xRocket Pay, webhook, сверка статусов, общий checkout
miniapp/                     Telegram Mini App: проверка initData, JSON API, static/ (frontend)
services/fragment/ notifications/ admin/
utils/                       форматирование, валидация, шифрование
tests/
```

Примечание: FSM-хранилище — в памяти (`MemoryStorage`); незавершённые диалоги сбрасываются при перезапуске, заказы хранятся в БД.
