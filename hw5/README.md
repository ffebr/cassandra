# Домашняя работа №5: DocVault и объектное хранилище

Выполнены критерии оценки 1-9. Критерий №10 **«S3 Select + демонстрация» исключён целиком**:
запросы S3 Select не реализованы и не запускались, видео и скриншоты демонстрации не создавались.
Эндпоинт создания CSV реализован, поскольку входит в критерий №2 «REST API».

## Запуск

Нужны Docker Desktop с Linux containers и PowerShell 7. Порты 8000, 9000 и 9001 должны быть свободны.
Все команды выполняются из `hw5/`.

```powershell
cd D:\cassandra\hw5
./run.ps1 all
```

Команда собирает образы, запускает сервисы, очищает **только четыре диска этого стенда**,
создаёт настройки и контрольные данные, имитирует потерю `drive3`, выполняет проверки.
Она останавливается с ошибкой при неуспехе любого шага.
Данные прежней работы Cassandra находятся в другом Compose-проекте.

```powershell
./run.ps1 setup    # пересоздать учебные данные; удаляет прежнее содержимое drive1..4
./run.ps1 check    # проверки на работающем стенде, без очистки дисков
./run.ps1 erasure  # повторить потерю drive3 и сравнить реальные байты PDF
./run.ps1 stop     # остановить стенд, сохранив данные
```

Без PowerShell скрипта эквивалентная последовательность команд:

```bash
docker compose build worker api
docker compose up -d minio worker cold api
docker compose run --rm helper reset
docker compose run --rm --entrypoint python3 helper /app/setup_storage.py
docker compose run --rm --entrypoint python3 helper /app/erasure_verified.py
docker compose run --rm --entrypoint python3 helper /app/check_homework.py
docker compose run --rm --entrypoint python3 helper /app/check_extra.py
docker compose run --rm --no-deps -v "./tests:/tests:ro" --entrypoint python api -m unittest discover -s /tests -v
```

`worker` и `helper` используют один образ: собираем `worker` один раз. Одновременная
сборка обоих сервисов в Docker 29 может завершаться конфликтом одинакового image tag.

После запуска:

- API / Swagger: <http://localhost:8000/docs>.
- S3: <http://localhost:9000>.
- Консоль MinIO: <http://localhost:9001>, логин и пароль `minioadmin`.

## Устройство решения

Сохранены пять исходных файлов архива: `compose.yaml`, `Dockerfile.tools`, `helper.py`,
`check.py`, `worker/worker.py`. Они побайтово совпадают с архивом; SHA-256 приведены в
[results/source-integrity.json](results/source-integrity.json).

Дополнения:

| Файл | Назначение |
| --- | --- |
| `api/main.py` | Четыре HTTP-эндпоинта, валидация ключа, изоляция владельцев, S3 и CSV |
| `Dockerfile.api`, `requirements.txt` | Контейнер API и закреплённые версии прямых зависимостей |
| `compose.override.yaml` | API, EC:2, совместимость Docker API, отдельный backend COLD |
| `policy.json`, `lifecycle.json` | Декларативные настройки S3 |
| `setup_storage.py` | Настройка tier/webhook и загрузка контрольных данных |
| `erasure_verified.py` | Потеря диска с обязательным совпадением непустого содержимого |
| `check_homework.py` | Запуск неизменённых проверок архива в нужном порядке |
| `check_extra.py` | Проверки lifecycle, HTTP, скачивания, конвертации и CSV на реальном MinIO |
| `tests/test_pagination.py` | Регрессия: continuation tokens и пустая промежуточная страница S3 |
| `run.ps1` | Воспроизводимый запуск и сохранение логов |

Основной MinIO хранит данные на четырёх каталогах `drive1..4`, задано
`MINIO_STORAGE_CLASS_STANDARD=EC:2`. `cold` - отдельный экземпляр MinIO с бакетом
`docvault-cold` и Docker volume `cold_data`. Он не публикует порты на хосте.
Учебный EC-тест имитирует потерю одного каталога диска; все каталоги находятся на одном
Windows-накопителе, поэтому это не проверка физической отказоустойчивости оборудования.

## REST API

Все четыре эндпоинта требуют `X-API-Key`, соответствующий `[A-Za-z0-9_-]+`.
Отсутствующий или невалидный ключ даёт 401. Ключ служит идентификатором владельца по условию задания.

| Метод и путь | Поведение |
| --- | --- |
| `POST /api/v1/documents` | Поле `file` multipart/form-data; UUID, загрузка оригинала, ответ 201 |
| `GET /api/v1/documents` | Только `docs/{owner}/originals/`, исходное имя, размер, время загрузки |
| `GET /api/v1/documents/{doc_id}/url` | 404 при отсутствии; 403 при несовпадении metadata.owner; presigned URL на 3600 секунд |
| `POST /api/v1/analytics/rebuild` | Общий CSV-инвентарь бакета `owner,type,size_bytes` по текущей дате UTC |

Для загрузки одновременно обязательны MIME `application/pdf` и расширение `.pdf`.
При нарушении - 415 с точным телом `{"error":"UNSUPPORTED_FORMAT"}`.
Оригинал сохраняется как `docs/{owner}/originals/{doc_id}.pdf`, с `Content-Type`,
метаданными `owner`, `filename` и тегами `type=original`, `visibility=private`.
Кириллица и символ `%` в filename обратимо кодируются для ASCII-заголовков S3;
HTTP API возвращает исходное имя. Ключи объектов не зависят от имени загружаемого файла.

Для списков используется paginator, поэтому учитываются все страницы S3.
Presigned URL подписывается сразу для `localhost:9000`, доступного с компьютера пользователя.
Внутренние запросы API идут на `minio:9000`. Подписанный Host после генерации не заменяется.

Примеры в PowerShell:

```powershell
curl.exe -H "X-API-Key: user-12345" -F "file=@contract.pdf;type=application/pdf" http://localhost:8000/api/v1/documents
curl.exe -H "X-API-Key: user-12345" http://localhost:8000/api/v1/documents
curl.exe -H "X-API-Key: user-12345" http://localhost:8000/api/v1/documents/contract/url
curl.exe -X POST -H "X-API-Key: user-12345" http://localhost:8000/api/v1/analytics/rebuild
```

## Выполнение критериев 1-9

| № | Критерий | Результат и проверка |
| --- | --- | --- |
| 1 | Инфраструктура | `docvault`, четыре диска online, EC:2; `infrastructure` |
| 2 | REST API | Все четыре эндпоинта; `api` и дополнительные HTTP-проверки |
| 3 | Структура и метаданные | Настоящий `contract.pdf`, метаданные, теги и `public/example.txt`; `structure` |
| 4 | Версионирование | Три версии, delete marker и восстановление его удалением по VersionId; `versioning` |
| 5 | Multipart | `big.pdf`, 52 428 800 байт, 10 частей по 5 MiB, ETag заканчивается на `-10`; `multipart` |
| 6 | Presigned URL + policy | Анонимно public: 200, originals: 403; TTL=3600; подписанный URL возвращает исходные байты |
| 7 | Lifecycle | Три включённых правила и достижимый tier COLD; `check_extra.py` |
| 8 | События + конвертация | Настоящие webhook, Poppler и TXT с текстом, owner/source и тегами; `events` и дополнительные проверки |
| 9 | EC | 613 байт PDF совпадают до/после очистки drive3; `resilience`, `erasure_verified.py` |

Правила lifecycle:

1. `ExpireOldVersions`: неактуальные версии под `docs/` удаляются через 7 дней.
2. `TransitionConverted`: объекты под `docs/` с тегом `type=converted` переходят в COLD через день.
3. `RemoveExpiredDeleteMarkers`: удаляются истёкшие delete marker под `docs/`.

В PDF написано «3 правила», но таблица содержит только два. Третье правило добавлено как
очистка истёкших delete marker, поддерживаемая образом MinIO из архива.
Проверены сохранение конфигурации и доступность COLD; ожидание реальных суток/семи дней не выполнялось.

Воркер получен из архива без изменений: он создаёт TXT по событию и пропускает ключ,
для которого TXT уже существует. Поэтому он не обновляет текст при перезаписи той же фикстуры;
документы API получают новые UUID. Cleanup в штатном `check.py` иногда удаляет оригинал
раньше, чем воркер начинает скачивание; дополнительный E2E-тест ждёт результат конвертации.

## Несоответствия служебных файлов и обходы

Эти особенности проверены на образе и Docker из текущего окружения. Исходные файлы не исправлялись.

1. **`helper reset`** не проверяет коды возврата команд. В регистрации tier пропущен
   аргумент `local`; webhook требует `enable=on`; `mc admin service restart` требует TTY.
   `setup_storage.py` выполняет корректные команды с проверкой ошибок и перезапускает MinIO
   через Docker. Регистрация COLD на тот же MinIO зависала при PUT `probeobject`, поэтому
   в override используется отдельный S3 backend. Синтаксис tier соответствует
   [документации MinIO](https://docs.min.io/aistor/reference/cli/mc-ilm-tier/mc-ilm-tier-add/).
2. **Lifecycle в `check.py`** ищет словарь `Transition`. Boto3 возвращает список `Transitions`,
   как указано в [документации SDK](https://docs.aws.amazon.com/boto3/latest/reference/services/s3/client/get_bucket_lifecycle_configuration.html).
   Поэтому `helper check lifecycle` даёт ложный FAIL при корректной конфигурации.
   Лог сохранён отдельно: [results/lifecycle-original-known-issue.txt](results/lifecycle-original-known-issue.txt).
   `check_extra.py` проверяет фактические три правила через S3 SDK, дни, фильтры, статус и COLD.
3. **`helper erasure`** в новом helper-контейнере не устанавливает alias `local`.
   Неуспешный `mc cat | md5sum` может дать хеш пустого потока с обеих сторон и ложный `MATCH`.
   `erasure_verified.py` читает реальные байты через SDK, проверяет их непустоту, точное
   совпадение и MD5. Перед очисткой проверяет Docker mount `/data3` и удаляет только его содержимое.
4. **Порядок сценариев:** delete marker скрывает `contract.pdf`. Поэтому `versioning`
   запускается перед `structure`, восстанавливая объект. `check_homework.py` восстанавливает
   предусловие delete marker при повторном запуске проверки.
5. **Docker 29** требует API не ниже 1.44. Override задаёт `DOCKER_API_VERSION=1.44`
   для CLI из исходного контейнера.

## Результаты реального запуска

Полный запуск `./run.ps1 all` выполнен 11 декабря 2026 года.

- [results/check.txt](results/check.txt): **PASS=29, FAIL=0, SKIP=0** в неизменённых сценариях
  `infrastructure versioning structure multipart access events resilience api`.
- [results/extra.txt](results/extra.txt): **PASS=30, FAIL=0**; включая lifecycle, отрицательные
  запросы, Unicode filename, реальное скачивание по подписи, извлечённый текст и содержимое CSV.
- [results/pagination.txt](results/pagination.txt): **1 тест, OK** с S3 Stubber на три страницы.
  Это единственная проверка со стабом; HTTP/S3-сценарии выше выполняются на живом стенде.
- [results/erasure-verified.txt](results/erasure-verified.txt): **MATCH**, до и после 613 байт,
  MD5 `c21613f5a2c79b94abaa69a8e7bd5fc7`. Запущен `mc admin heal --recursive --scan deep`.
  Вывод heal остаётся `Yellow -> Yellow`: подтверждено чтение исходных данных после потери
  диска, полное восстановление всех шардов этим выводом не подтверждается.
- [results/minio-info.txt](results/minio-info.txt): четыре диска online, EC:2.
- [results/lifecycle.txt](results/lifecycle.txt), [results/tiers.txt](results/tiers.txt),
  [results/events.txt](results/events.txt): фактические правила, tier и подписка на события.

Штатный сценарий `lifecycle` имеет описанный выше ложный FAIL; он не включён в число 29.
Вместо него конфигурация проверяется дополнительным сценарием. Команда `helper check all`
не используется: она запускает исключённый критерий S3 Select и дефектную проверку lifecycle.
Заголовок «10. REST API» в логах исходного `check.py` - его внутренняя нумерация;
это критерий оценки №2, а не исключённый критерий №10.
