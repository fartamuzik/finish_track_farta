# finish_track_farta — бот «Сведение»

Присылаешь в Telegram дорожки бита и референс → выбираешь пресет → через 10–20 минут приходят мастеры (mp3 послушать + WAV) и коротко, что было не так.

Устроен как клип-бот: работает бесплатно в GitHub Actions (репозиторий публичный — минуты без лимита), будильник в Cloudflare раз в минуту проверяет, есть ли новые сообщения. Внутри — программа `beatmix` (автосведение и мастеринг по референсу, пресеты в `beatmix/presets.json`: «КБ Биты», «Перебив»).

## Как пользоваться
1. Дорожки: архив zip/rar/7z (FL → Export → WAV, «Split mixer tracks») или отдельные файлы.
   Telegram отдаёт ботам файлы только до 20 МБ, поэтому большой архив — **ссылкой** на Яндекс Диск или Google Drive (доступ «всем, у кого есть ссылка»).
2. Референс — одним аудиофайлом (или ссылкой с подписью «реф»). Если дорожки отдельными файлами — подпиши референс словом «реф» (для перебива можно «оригинал»).
3. Нажми кнопку пресета.

«отмена» — забыть присланное, /queue — очередь, /help — подсказка.

## Настройка (один раз)

### 1. Секреты репозитория
GitHub → репозиторий **finish_track_farta** → Settings → Secrets and variables → Actions → **New repository secret**:

| Имя | Что вставить |
|---|---|
| `TG_TOKEN` | токен бота от @BotFather |
| `TG_ALLOWED` | твой ник в Telegram без @ (тот же, что у клип-бота). Бот отвечает только ему |
| `TG_API_ID` | (потом, когда разблокируется my.telegram.org) api_id — тогда большие архивы можно кидать прямо в бот |
| `TG_API_HASH` | (потом) api_hash |

### 2. Будильник в Cloudflare (как у клип-бота)
1. dash.cloudflare.com → Workers & Pages → **Create** → Worker → назови `mix-bot-trigger` → Deploy.
2. **Edit code** → удали всё → вставь содержимое файла `worker.js` из этого репозитория → Deploy.
3. Settings → **Variables and Secrets** → добавь:
   - `TG_TOKEN` (Secret) — токен этого бота
   - `GH_TOKEN` (Secret) — токен GitHub с правом **Actions: Read and write** на репозиторий finish_track_farta (GitHub → Settings → Developer settings → Fine-grained tokens → Generate; Repository access: Only select → finish_track_farta; Permissions → Actions: Read and write). Можно взять тот же способ, что для клип-бота.
   - `GH_REPO` (Text) — `fartamuzik/finish_track_farta`
4. Settings → **Triggers** → Cron Triggers → Add → `* * * * *`.
5. Проверка: открой адрес воркера в браузере — он напишет «Новых сообщений нет» или что видит.

### 3. Проверка
Напиши боту /start. Через минуту-две он ответит (первый запуск — дольше: GitHub ставит программы).

## Файлы
- `bot.py` — бот (диалог в Telegram, очередь, скачивание, отправка результата)
- `.github/workflows/mix.yml` — запуск в GitHub Actions
- `worker.js`, `wrangler.toml` — будильник Cloudflare
- `beatmix/` — сведение и мастеринг (см. `beatmix/README.md`, `beatmix/notes.md`)
- `state.json` — очередь и что уже прислано (зашифровано токеном бота: репозиторий публичный)

В логах GitHub Actions названия треков и файлы не печатаются; сами дорожки и мастеры в репозитории не хранятся.
