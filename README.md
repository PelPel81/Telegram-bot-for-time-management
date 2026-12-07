# UrFU Study Assistant

Единый асинхронный сервис на **Python 3.11+** для сбора учебных данных УрФУ (`.ics`, закрытые чаты Telegram через `Telethon`, `elearn.urfu.ru`, `exam1.urfu.ru`, `exam2.urfu.ru`, `courses.openedu.ru`), структурирования через **Nano-GPT** (`z-ai/glm-5.3-flash`, Structured Outputs) и приватного интерфейса в Telegram (`aiogram 3.x`).

Оптимизирован под небольшой VPS (**2 ГБ RAM, 1 vCPU**) с соседними Docker-контейнерами (`3x-ui`):
- Playwright запускает Chromium с флагами экономии памяти (`--disable-dev-shm-usage`, `--no-gpu`, `--disable-extensions`, `--no-sandbox`), блокирует картинки/шрифты/медиа и гарантированно закрывает браузер в `finally`.
- `systemd`-юнит ограничивает память (`MemoryHigh=700M`, `MemoryMax=950M`).
- Все даты событий приводятся к единому часовому поясу `Asia/Yekaterinburg` (`+05:00`) перед сохранением в SQLite.

---

## Развертывание на VPS (Ubuntu / Debian)

```bash
# 1. Создать пользователя и директорию
sudo useradd -r -m -s /bin/bash urfu
sudo mkdir -p /opt/urfu-assistant
sudo chown -R urfu:urfu /opt/urfu-assistant

# 2. Скопировать код в /opt/urfu-assistant и создать venv
sudo -u urfu -i
cd /opt/urfu-assistant
python3.11 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e .

# 3. Установить Chromium для Playwright (и системные зависимости)
playwright install chromium
exit
sudo /opt/urfu-assistant/.venv/bin/playwright install-deps chromium
```

### Настройка секретов и первый вход в Telethon (строго по SSH)

```bash
sudo -u urfu -i
cd /opt/urfu-assistant
cp .env.example .env
nano .env   # Заполните реальные токены, логин/пароль УрФУ, ALLOWED_USER_ID, ICS_URL и т.д.

# Одноразовая интерактивная авторизация Telethon (создаст *.session)
source .venv/bin/activate
python scripts/auth_telethon.py

# Закрыть доступ к секретным файлам
chmod 600 .env *.session
```

> **Чеклист безопасности:**
> 1. Включите облачный пароль (2FA) на аккаунте Telegram.
> 2. После первого обновления SSO также выполните `chmod 600 urfu_auth.json` (скрипт выставляет `0o600` автоматически).
> 3. Никогда не коммитьте `.env`, `*.session`, `urfu_auth.json` и `study_data.db`.

### Установка и запуск `systemd`

```bash
sudo cp /opt/urfu-assistant/deploy/urfu-assistant.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now urfu-assistant
sudo journalctl -u urfu-assistant -f
```

## Команды бота (доступны только `ALLOWED_USER_ID`)

- `/start` — справка по командам.
- `/today` — сводка расписания и дедлайнов на сегодня и завтра (время ЕКБ).
- `/sync` — принудительный запуск всех парсеров (`.ics`, `openedu.ru`, `elearn`, `exam1`, `exam2`).
- Любой свободный текст — вопрос к базе знаний (события + извлеченные тексты файлов `elearn`).
