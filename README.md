# RoadVision AI

Приложение для Android 10 и новее записывает дорогу и GPS. После поездки сервер анализирует ZIP. В браузере доступны маршрут, находки и проверка оператором.

- [Техническое задание](ТЗ.md)
- [План до 30 ноября и текущая готовность](PLAN.md)

## Лендинг

[Публичный лендинг RoadVision AI](https://roadvision-ai.rexcorp.space/) доступен без входа.

[Скачать RoadVision AI для Android](https://download.roadvision.rexcorp.space/) можно на странице с инструкцией по установке и обновлениям. Кнопка скачивает актуальный APK из канала релизов.

Откройте [landing/index.html](landing/index.html) в браузере или запустите `py -3.12 -m http.server 4187 --bind 127.0.0.1 --directory landing` из корня проекта и перейдите на `http://127.0.0.1:4187`. Учебная карта и иллюстрации работают локально без API. Команда `node landing/build.mjs` собирает файлы для статического хостинга в `landing/dist/`.

## Среда разработки на Windows

Подготовлен локальный Git-репозиторий. Зависимости Python находятся в `.venv/`, веб-зависимости — во `frontend/node_modules/`, инструменты Android и PostgreSQL — в `.tools/`. Android-клиент собирает ZIP поездки, сервер принимает архив, worker запускает дорожный детектор. Веб-интерфейс показывает маршрут и поддерживает ручную проверку наблюдений.

Проверенные системные инструменты — Python 3.12.10, Node.js 22.23.2, npm 10.9.8, Git 2.51.0 и FFmpeg/ffprobe 9.0.2. Windows-ПК оснащён Intel Core i5-11400H, 16 ГБ RAM и RTX 3060 Laptop с 6 ГБ VRAM. Базовый инференс планируется на CPU. Ускорение через GPU потребуется проверить отдельно.

### Python и веб

Команды для воспроизведения из корня проекта.

```powershell
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\.venv\Scripts\python.exe -m pip check
npm.cmd --prefix frontend ci
```

`requirements.txt` фиксирует версии для Windows x64 и Python 3.12. `requirements.in` перечисляет прямые зависимости, `frontend/package-lock.json` фиксирует версии для npm. PowerShell-команды используют `npm.cmd` и Python из окружения напрямую.

### Android

В текущем PowerShell-сеансе можно подключить установленные локальные инструменты.

```powershell
$env:JAVA_HOME = (Resolve-Path -LiteralPath '.\.tools\jdk-17.0.21.1+2').Path
$env:ANDROID_HOME = (Resolve-Path -LiteralPath '.\.tools\android-sdk').Path
& "$env:JAVA_HOME\bin\javac.exe" -version
& "$env:ANDROID_HOME\platform-tools\adb.exe" devices
```

Сборка использует SDK API 36 и закреплённые версии Gradle Wrapper, Android Gradle Plugin и Kotlin. Для проверки через USB-отладку нужен статус `device` в выводе ADB. [Android SDK](https://developer.android.com/studio) · [Версии JDK и Gradle](https://developer.android.com/build/jdks)

Портативная IDE Android Studio Rabbit 2 Patch 1 находится в `.tools/android-studio/bin/studio64.exe`. Для проекта укажите путь к SDK `.tools/android-sdk`.

Проверены JDK 17, SDK API 36, Build Tools 36.0.0 и ADB 37.0.3. [Сборка APK и проверка на телефоне](docs/ANDROID.md)

### PostgreSQL и PostGIS

Локальная база использует PostgreSQL 17.12 и PostGIS 3.7.0. База `roadvision` слушает `127.0.0.1:55432` при запуске. Локальный пароль создан при инициализации и хранится в `.tools/postgresql/roadvision-password.txt`.

Подключение проверено через `psql` и `psycopg`. База остановлена после проверки.

```powershell
$pg = (Resolve-Path -LiteralPath '.\.tools\postgresql').Path
& "$pg\bin\pg_ctl.exe" start -D "$pg\data" -l "$pg\server.log" -o '-h 127.0.0.1 -p 55432' -w
$env:PGPASSWORD = [IO.File]::ReadAllText("$pg\roadvision-password.txt")
try {
    & "$pg\bin\psql.exe" -h 127.0.0.1 -p 55432 -U roadvision -d roadvision -c 'SELECT PostGIS_Lib_Version();'
} finally {
    Remove-Item Env:PGPASSWORD
}
& "$pg\bin\pg_ctl.exe" stop -D "$pg\data" -m fast -w
```

На другом ПК можно использовать Windows-сборку PostgreSQL 17 и PostGIS для той же основной версии. [PostgreSQL для Windows](https://www.enterprisedb.com/download-postgresql-binaries) · [PostGIS для PostgreSQL 17](https://download-cache.osgeo.org/postgis/windows/pg17/)

### Запуск API и тестовая поездка

Из корня проекта запустите PostgreSQL на `127.0.0.1:55432` командой из раздела выше. Настройте окружение текущего PowerShell и примените миграцию.

```powershell
$pgPassword = [IO.File]::ReadAllText((Resolve-Path -LiteralPath '.tools/postgresql/roadvision-password.txt').Path)
$env:ROADVISION_DATABASE_URL = 'postgresql+psycopg://roadvision:' + $pgPassword + '@127.0.0.1:55432/roadvision'
$tokenFile = Join-Path (Resolve-Path .tools).Path 'roadvision-device-token.txt'
if (-not (Test-Path -LiteralPath $tokenFile)) {
    [IO.File]::WriteAllText($tokenFile, [Convert]::ToHexString([System.Security.Cryptography.RandomNumberGenerator]::GetBytes(32)))
}
$env:ROADVISION_DEVICE_TOKEN = [IO.File]::ReadAllText($tokenFile)
& .\.venv\Scripts\python.exe -m alembic upgrade head
```

API можно запустить в отдельном PowerShell с теми же переменными окружения.

```powershell
& .\.venv\Scripts\python.exe -m uvicorn backend.main:create_app --factory --host 127.0.0.1 --port 8000
```

OpenAPI доступен в Swagger UI по `http://127.0.0.1:8000/docs`. Для проверки с тестовым архивом в первом PowerShell выполните следующее.

```powershell
$fixture = & .\.venv\Scripts\python.exe -m scripts.generate_fixture storage/fixtures
& .\.venv\Scripts\python.exe -m scripts.upload_fixture $fixture
& .\.venv\Scripts\python.exe -m worker --once
$env:ROADVISION_TEST_DATABASE_URL = $env:ROADVISION_DATABASE_URL
& .\.venv\Scripts\python.exe -m pytest -q
```

Интеграционные тесты создают временные базы PostgreSQL и очищают их. Для теста с реальной моделью укажите `ROADVISION_TEST_MODEL` и `ROADVISION_TEST_ROAD_IMAGE` с путями к выбранному ONNX и проверочному кадру с выбоиной. [Контракты ZIP и API](docs/CONTRACTS.md)

### Android с автоматической отправкой

Подготовленный APK для ProBook подключается к VPS сам. Он отправляет готовые поездки через мобильный интернет или Wi-Fi и сохраняет архивы на телефоне во время обрыва. Для установки на другое устройство подготовьте отдельную сборку с новым приглашением. [Инструкция Android](docs/ANDROID.md) · [Эксплуатация VPS](deploy/probook/README.md)

### Локальная отладка Android и ручная загрузка ZIP

Для телефона в той же доверенной Wi-Fi-сети запустите отдельный API из второго окна PowerShell на IPv4-адресе Wi-Fi компьютера. Задайте в нём переменные БД, хранилища и `ROADVISION_DEVICE_TOKEN` из предыдущего раздела. Создайте отдельный ключ для APK.

```powershell
$uploadKey = '.tools/roadvision-upload-token.txt'
if (!(Test-Path -LiteralPath $uploadKey)) {
    & .\.venv\Scripts\python.exe -c "from pathlib import Path; from secrets import token_hex; Path('.tools/roadvision-upload-token.txt').write_text(token_hex(24), encoding='utf-8')"
}
$env:ROADVISION_UPLOAD_TOKEN = [IO.File]::ReadAllText((Resolve-Path .tools/roadvision-upload-token.txt)).Trim()
$env:ROADVISION_UPLOAD_ONLY = '1'
& .\.venv\Scripts\python.exe -m uvicorn backend.main:create_app --factory --host 192.168.1.10 --port 8000
```

Подставьте текущий Wi-Fi IPv4 компьютера вместо адреса в примере. Запускайте этот API с той же БД и тем же каталогом `storage`, что и worker. В APK укажите URL с этим адресом и портом 8000 и вставьте только ключ загрузки. Если телефон подключён к другой сети, можно записать поездку без настроек и передать ZIP через «Поделиться ZIP».

Для загрузки полученного файла на запущенный локальный API используйте токен ПК из настроек предыдущего раздела. Файл должен сохранить имя `trip_<uuid>.zip`.

```powershell
& .\.venv\Scripts\python.exe -m scripts.upload_fixture 'C:\путь\trip_<uuid>.zip'
```

### Дорожная модель

Для первой локальной интеграции выбрали YOLO11n RDD2022 Multi-Country в формате ONNX. Оба готовых кандидата проверены на CPU. Качество на съёмке с велосипеда предстоит измерить. [Карточка модели](docs/MODEL_CARD.md)

Для обработки принятых поездок на ПК используйте выбранные веса.

```powershell
& .\.venv\Scripts\python.exe -m worker --model .tools/model-candidate/luqman-rdd2022-yolo11n.onnx
```

Добавьте `--watch`, чтобы worker ожидал новых поездок и обрабатывал их по мере поступления. Для остановки нажмите Ctrl+C.

У результата есть оригинальный кадр, снимок с разметкой и метаданные наблюдения. Их можно открыть через защищённые маршруты в Swagger UI. `--fps`, `--confidence`, `--nms-iou`, `--match-iou`, `--max-gap-ms` и `--min-track-hits` управляют выборкой кадров и объединением детекций. Значения по умолчанию предназначены для первого прогона.

### Карта и проверка наблюдений

Кабинет на ProBook доступен по адресу [roadvision-ai.rexcorp.space/cabinet/](https://roadvision-ai.rexcorp.space/cabinet/) после входа в REX ID владельца. Он использует поездки и результаты обработки из базы VPS. Для записей из проверочного прогона выберите «Тестовые поездки» в обзоре.

Запустите PostgreSQL и API, применив `alembic upgrade head` по инструкции выше. Из корня проекта выполните `npm.cmd --prefix frontend run dev` и откройте `http://127.0.0.1:5173`. Введите значение `ROADVISION_DEVICE_TOKEN` из конфигурации API. Приложение хранит токен в памяти вкладки до выхода или перезагрузки страницы.

В разделе «Обзор» доступны число поездок, стадии обработки, длина GPS-маршрутов и число наблюдений, в том числе ожидающих проверки. По умолчанию показаны полевые поездки. Для локальной демонстрации выберите «Тестовые поездки». Раздел «Обследования» открывает поездки, карту и карточки находок.

Выберите поездку, затем нажмите метку или строку наблюдения. Карточка показывает исходный кадр, кадр с разметкой, оценку уверенности модели и данные геопривязки. Можно подтвердить, отклонить или изменить класс с комментарием. Решения сохраняются в PostgreSQL. Наблюдения без координат доступны в разделе «Без геопривязки».

После подтверждения наблюдения создайте дефект или свяжите наблюдение с существующей карточкой того же класса. В разделе «Дефекты» видны связанные наблюдения из разных поездок и их снимки. Несколько связанных наблюдений дают один уникальный дефект в сводке.

Под картой откройте «Прогоны и экспорт», чтобы скачать наблюдения в CSV или GeoJSON, запустить повторную обработку либо удалить поездку. Для повторной обработки и фоновой очистки файлов держите worker запущенным с `--watch`. После повторной обработки включите «Показать предыдущие прогоны», чтобы открыть прежние снимки и решения.

Раздел «Проверка» собирает наблюдения, ожидающие решения, из всех поездок выбранной выборки. Его также открывает ссылка «На проверке» в сводке. Фильтр класса позволяет просматривать, например, только выбоины. После сохранения решения строка исчезает из очереди, а в открытой карточке остаётся история. Ссылка «Открыть поездку» ведёт к карте и обследованию.

Маршрут и метки работают без интернета. Подложку OpenStreetMap можно включить на карте. При этом браузер запрашивает плитки для показанного участка у OpenStreetMap. [Условия использования плиток](https://operations.osmfoundation.org/policies/tiles/)

`npm.cmd --prefix frontend run build` проверяет типы и собирает `frontend/dist/`. `npm.cmd --prefix frontend run preview` открывает локальный просмотр сборки на `http://127.0.0.1:4173`. Обе команды запуска интерфейса используют API на `127.0.0.1:8000`. Для другого адреса задайте `ROADVISION_API_TARGET` перед запуском Vite.
