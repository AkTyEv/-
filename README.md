# Telegram Market Bot

Telegram-бот магазина **Telegram Market**: продажа Telegram Stars (выдача через Fragment) и Telegram-аккаунтов.
Стек: Python 3.12+, aiogram 3, SQLAlchemy 2 (async), Alembic, aiohttp, Pydantic, python-dotenv.

## Возможности

**Пользователь**
- `/start` — приветствие и главное меню: 🛍 Магазин, ⭐ Telegram Stars, 📱 Telegram Accounts, 📦 Мои заказы, 👤 Профиль, 🎁 Промокоды, 💬 Поддержка.
- **Stars**: готовые пакеты или своё количество → username получателя (валидация) → расчёт цены (с промокодом) → подтверждение → оплата → проверка статуса → уведомление.
- **Accounts**: каталог с фильтром по стране, поиск (страна/регион/характеристики/ID), карточки товара, пагинация. При оформлении товар **атомарно резервируется** (`UPDATE … WHERE status='available'`), второй покупатель его купить не сможет. Резерв снимается при отмене, отклонении платежа или по истечении `RESERVATION_MINUTES`.
- Данные аккаунта хранятся **зашифрованными (Fernet)** и выдаются покупателю только после подтверждённой оплаты.
- Мои заказы, профиль со статистикой, промокоды (одноразовые для пользователя, лимит использований, срок действия).

**Администратор** (`/admin` или кнопка в меню; доступ только для `ADMIN_IDS`)
- Статистика продаж и общая выручка (всего / 30 дней / 24 часа), склад.
- Заказы на проверке: подтверждение / отклонение платежей; очередь «к отправке звёзд» со ссылкой на Fragment.
- Добавление аккаунтов (пошаговый мастер, сообщение с данными удаляется из чата), изменение цены, удаление, каталог.
- Пользователи: поиск по ID, блокировка/разблокировка.
- Промокоды: создание, отключение. Рассылки с предпросмотром. Журнал действий.

## Валюта

Все цены и суммы отображаются в казахстанских тенге (**KZT, ₸**). Валюта зафиксирована в `config.py` и не переопределяется из `.env`; числовые значения цен хранятся без пересчёта.

## Оплата

Оплата не имитируется. Поддерживаются:
1. **Ручная оплата по реквизитам** (`MANUAL_PAYMENT_DETAILS`): пользователь переводит деньги, нажимает «Я оплатил», администратор получает уведомление и подтверждает/отклоняет платёж.
2. **Crypto Pay (@CryptoBot)** — при заданном `CRYPTOPAY_TOKEN`: создаётся счёт в тенге (KZT), статус проверяется по кнопке и фоновым воркером каждые 20 с.

Подтверждение идемпотентно: статусы меняются compare-and-set запросами, транзакция в журнале платежей уникальна по `payment_id`, повторные нажатия/повторные проверки ничего не применяют дважды.

**Fragment.** У Fragment нет публичного API для покупки звёзд третьими лицами — покупка выполняется в официальном веб-интерфейсе fragment.com через TON-кошелёк. Поэтому после оплаты администратор получает кнопку с прямой ссылкой `fragment.com/stars/buy?recipient=…&quantity=…`, покупает звёзды и нажимает «Звёзды отправлены» — пользователь получает уведомление.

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
30 тестов: регистрация, все кнопки меню, сквозные сценарии покупки Stars и аккаунтов через реальный Dispatcher (с подменённой Telegram-сессией), резервирование и гонка 10 покупателей за один товар, идемпотентность подтверждения, истечение заказов, промокоды, доступ к админке, блокировки, скрытие чужих заказов, Crypto Pay на локальном HTTP-сервере.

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
services/payments/           ручная оплата, Crypto Pay
services/fragment/ notifications/ admin/
utils/                       форматирование, валидация, шифрование
tests/
```

Примечание: FSM-хранилище — в памяти (`MemoryStorage`); незавершённые диалоги сбрасываются при перезапуске, заказы хранятся в БД.
