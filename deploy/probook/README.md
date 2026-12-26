# RoadVision на ProBook

Публичный приём работает на `https://roadvision.rexcorp.space`. Установки Android получают ключ загрузки по одноразовому приглашению. Автоматический CPU-worker обрабатывает очередь из общей БД PostgreSQL 18 с PostGIS.

- `roadvision-api@intake` слушает `127.0.0.1:18280`. Nginx публикует только маршруты загрузки, активации и диагностики.
- `roadvision-api@operator` слушает `127.0.0.1:18281`. [Кабинет](https://roadvision-ai.rexcorp.space/cabinet/) использует REX ID владельца с двухфакторным входом. Nginx передаёт ключ API только в локальный upstream после проверки сессии. Для диагностики доступен SSH-проброс защищённого API.
- `roadvision-worker` использует YOLO11n ONNX, квоту в два CPU и отдельный каталог `/var/lib/roadvision/storage`. Код и зависимости размещены под `/opt/roadvision`. Конфигурация и ключ оператора защищены правами доступа в `/etc/roadvision/runtime.env`.

При подготовке следующего выпуска создайте `application.tar.gz` из каталогов `backend`, `worker`, `scripts`, `contracts` и файлов `alembic.ini`, `requirements.txt`. Добавьте к закрытому каталогу размещения проверенный `model.onnx`, оба unit-файла, конфигурацию Nginx и `install.sh`. Запустите `install.sh` с путём к каталогу через проверенный root-доступ ProBook. Скрипт сохраняет бэкап существующей БД перед миграциями в `/etc/roadvision/backups`. Проверьте статусы трёх служб, HTTPS health и обработку явно помеченной тестовой поездки.

Для выпуска кабинета выполните `npm ci` в `frontend` и `npm run build` с `VITE_ROADVISION_REX_ID=1`. Упакуйте содержимое `frontend/dist` в `web.tar.gz` и загрузите его вместе с `roadvision-ai.rexcorp.space.conf` и `install-web.sh` в отдельный каталог на VPS. `install-web.sh` проверяет правила Authelia и Nginx, переключает версию статики и откатывает конфигурацию при неуспешной проверке входа. `/cabinet/` без сессии должен перенаправлять на портал REX ID с кодом `302`. Защищённый API возвращает `401` без сессии и `403` для запросов на изменение с чужого origin. Публичный адрес приёма APK — `https://roadvision.rexcorp.space`.

## Публикация лендинга

[Лендинг](https://roadvision-ai.rexcorp.space/) доступен без входа. HTML главной и публичные ресурсы `/landing/…` обслуживаются из `/var/www/roadvision-ai-public/current/landing`. Старый адрес `/landing/` ведёт на главную, ссылки кабинета с параметрами на корневом адресе перенаправляются на `/cabinet/` с сохранением параметров.

Соберите `node landing/build.mjs --probook` из корня проекта. Упакуйте содержимое `landing/dist` в `landing.tar.gz` и загрузите архив, конфигурацию Nginx и `install-landing.sh` в отдельный каталог на ProBook. Запустите `install-landing.sh <каталог> <sha256 действующего vhost>` через root-доступ. Скрипт проверяет конфигурацию, переключает статический релиз, проверяет доступность страницы и защиту кабинета и откатывает изменения при ошибке. После выпуска проверьте публичный HTTPS-адрес `/` и переход в `/cabinet/` через REX ID.

## Публикация обновления Android

Канал читает [latest.json](https://roadvision.rexcorp.space/android-updates/latest.json) по [схеме](../../contracts/android-update-v1.schema.json). Файлы обслуживает Nginx из `/var/www/roadvision-android`.

1. В чистом окружении без `ROADVISION_AUTO_URL`, `ROADVISION_INVITE_FILE`, `ROADVISION_TEST_RECORDINGS` и `ROADVISION_UPDATE_URL` задайте новый `ROADVISION_VERSION_CODE` и `ROADVISION_VERSION_NAME`. Соберите `:app:assemblePilot` тем же ключом, которым подписан установленный APK. Сборка для общего канала должна быть без одноразового приглашения.
2. Проверьте подпись и сертификат через `apksigner verify --print-certs`, а код версии через `aapt dump badging`. Передайте файл на ProBook под именем `roadvision-<versionCode>.apk`. Выполните [publish-android.sh](publish-android.sh) с путём к этому файлу через существующий root-доступ ProBook. Скрипт публикует APK перед сменой индекса. Повтор той же операции допустим с тем же файлом.
3. Скачайте индекс и APK по HTTPS и сверьте размер, SHA-256 и сертификат с локальной сборкой. Перезагрузка Nginx при выпуске APK не нужна.

Постоянная [ссылка на скачивание APK](https://roadvision.rexcorp.space/android-updates/latest.apk) обновляется скриптом публикации вместе с индексом.

## Публикация страницы скачивания

[Страница скачивания](https://download.roadvision.rexcorp.space/) размещена в Cloudflare Workers как статические файлы. Custom Domain выпускает сертификат для `download.roadvision.rexcorp.space`. Кнопка использует постоянную ссылку `latest.apk` на ProBook. После выпуска APK страницу пересобирать не нужно.

Для выпуска самой страницы выполните из корня проекта `node landing/download/build.mjs` и `npx --yes wrangler@4.177.0 deploy --config landing/download/wrangler.jsonc` с доступом на публикацию Worker в зоне `rexcorp.space`. Проверьте HTTPS страницы, переход по кнопке и размер скачанного файла по `latest.json`.
