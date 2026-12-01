# tiktok-youtube-telegram-bot by Cameroonets

бот скачивает доступные видео из tiktok и youtube и отправляет их в telegram.

## установка

```fish
cp .env.example .env
micro .env
```

добавь токен от @botfather в `.env`:

```env
BOT_TOKEN=твой_токен
```

затем выполни:

```fish
python3 -m venv .venv
source .venv/bin/activate.fish
pip install -r requirements.txt
python bot.py
```

## использование

- отправь боту ссылку на tiktok или youtube.
- нажми «⬇️ скачать видео» и отправь ссылку.
- `/download <ссылка>` — скачать видео.
- `/cancel` — отменить ожидание ссылки.
- `/start` — открыть меню.
- `/help` — помощь.
- `@имя_бота <ссылка>` — получить кнопку перехода в личный чат.

для inline-режима включи `/setinline` у @botfather.

## команды

```fish
source .venv/bin/activate.fish  # активировать окружение
deactivate                      # выйти из окружения
pip install -r requirements.txt # установить библиотеки
pip install -U yt-dlp            # обновить загрузчик
python bot.py                    # запустить бота
```

## важно

нужен только токен telegram. приватные или защищённые видео могут быть недоступны
