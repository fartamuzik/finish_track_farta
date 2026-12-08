# finish_track_farta — бот «Сведение»

Присылаешь в Telegram дорожки бита и референс → выбираешь пресет → через 10–20 минут приходят мастеры (mp3 послушать + WAV) и коротко, что было не так.

Устроен как клип-бот: работает бесплатно в GitHub Actions (репозиторий публичный — минуты без лимита), будильник в Cloudflare раз в минуту проверяет, есть ли новые сообщения. Внутри — программа `beatmix` (автосведение и мастеринг по референсу, пресеты в `beatmix/presets.json`: «КБ Биты», «Перебив»).

## Как пользоваться
1. Дорожки: архив zip/rar/7z (FL → Export → WAV, «Split mixer tracks») или отдельные файлы.
   Telegram отдаёт ботам файлы только до 20 МБ. Большой архив — кнопкой **«📦 Большой файл»** внизу экрана: выбираешь файл, он загружается частями по 19 МБ через Cloudflare-воркер, бот потом склеивает его и удаляет куски из чата. Ещё можно ссылкой на Яндекс Диск / Google Drive (доступ «всем, у кого есть ссылка»), а если когда-нибудь появятся секреты `TG_API_ID`/`TG_API_HASH` — просто файлом до 2 ГБ.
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
| `TG_API_ID` | api_id с my.telegram.org (цифры) — для файлов больше 20 МБ |
| `TG_API_HASH` | api_hash оттуда же (длинный код) |

Как получить `TG_API_ID` / `TG_API_HASH`: my.telegram.org → номер +7… → код придёт в Telegram → **API development tools** → App title `finish track`, Short name `finishtrack`, Platform Other → Create application. Если выскакивает «ERROR» — без VPN или в другом браузере.
Бот подключается этими ключами только когда файл больше 20 МБ (скачать) или готовый WAV больше 50 МБ (отправить); всё остальное идёт обычным путём.

### 2. Будильник в Cloudflare (как у клип-бота)
1. dash.cloudflare.com → Workers & Pages → **Create** → Worker → назови `mix-bot-trigger` → Deploy.
2. **Edit code** → удали всё → вставь содержимое файла `worker.js` из этого репозитория → Deploy.
3. Settings → **Variables and Secrets** → добавь:
   - `TG_TOKEN` (Secret) — токен этого бота
   - `GH_TOKEN` (Secret) — токен GitHub с правом **Actions: Read and write** на репозиторий finish_track_farta (GitHub → Settings → Developer settings → Fine-grained tokens → Generate; Repository access: Only select → finish_track_farta; Permissions → Actions: Read and write). Можно взять тот же способ, что для клип-бота.
   - `GH_REPO` (Text) — `fartamuzik/finish_track_farta`
4. Settings → **Triggers** → Cron Triggers → Add → `* * * * *`.
5. Проверка: открой адрес воркера в браузере — он напишет «no new messages» или что видит.
6. Адрес воркера + `/upload` записан в `.github/workflows/mix.yml` (`UPLOAD_URL`) — это страница кнопки «📦 Большой файл» (сама страница — `upload.html` в этом репозитории, воркер берёт её отсюда, так что менять её можно без правки воркера).

### 3. Проверка
Напиши боту /start. Через минуту-две он ответит (первый запуск — дольше: GitHub ставит программы).

## Файлы
- `bot.py` — бот (диалог в Telegram, очередь, скачивание, отправка результата)
- `.github/workflows/mix.yml` — запуск в GitHub Actions
- `worker.js`, `wrangler.toml` — Cloudflare-воркер: будильник + приём больших файлов по кусочкам
- `upload.html` — страница кнопки «📦 Большой файл» (мини-приложение Telegram)
- `beatmix/` — сведение и мастеринг (см. `beatmix/README.md`, `beatmix/notes.md`)
- `state.json` — очередь и что уже прислано (зашифровано токеном бота: репозиторий публичный)

В логах GitHub Actions названия треков и файлы не печатаются; сами дорожки и мастеры в репозитории не хранятся.

### Обновление воркера
Воркер обновляется сам: любое изменение `worker.js` / `wrangler.toml` в main → workflow `deploy-worker` → Cloudflare (через секрет репозитория `CLOUDFLARE_API_TOKEN`, шаблон токена «Edit Cloudflare Workers»). Вставлять код в дашборде руками больше не нужно.
