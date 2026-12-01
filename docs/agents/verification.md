# Проверки и завершение поставки

## Host suite: Windows и Linux CI

Из корня репозитория, после штатного `uv sync --locked`:

```text
uv run --locked python tools/check_test_prerequisites.py
uv run --locked python tools/check_environment.py
uv run --locked python tools/check_repository_docs.py
uv run --locked python -m unittest discover -s tests -v
```

Preflight требует Python 3.13+, Git, запуска дочернего Python и записи/очистки
TEMP. Он не устанавливает зависимости и не меняет системные настройки.
При отказе доступа к Python/TEMP сначала диагностировать окружение. Допустим
явно заданный доступный временный каталог в игнорируемом `.scratch/`;
ограничения доступа обходить нельзя. При необходимости использовать штатный
механизм разрешения запуска. Исправление кода не следует из ошибки sandbox.
Для уже установленной `.venv` команды можно выполнять её Python напрямую,
без повторного `uv sync`. Windows пропускает Linux-only claim tests;
полный набор проверяет Linux CI.

## DeerFlow provider и process probes

Runtime-образ предназначен для provider-тестов и embedded Harness probes,
а не для host suite: в нём может отсутствовать Git и используется другая
версия Python. Перед Docker-проверкой убедиться, что Docker доступен,
закреплённый образ из `.scratch/deerflow-codex/image.json` уже существует
локально, исходники probes присутствуют. Проверка доступности:

```powershell
docker version
$candidateImage = (Get-Content .scratch/deerflow-codex/image.json | ConvertFrom-Json).image
docker image inspect $candidateImage
```

Точные параметры контейнеров и команды — единый источник в
[workflow DeerFlow](../../.github/workflows/deerflow-codex.yml): provider pytest
и семь `verify_*` probes, а также `verify_profile_runner` через host broker.
Последний требует локальный закреплённый Python runner image; загрузка публичных
образов выполняется отдельно от исполнения тестов. Контроллер не получает
Docker socket, runner не получает mounts. Сеть `none`, нет mounts credentials или рабочего
состояния сервисов. Эти probes не заменяют живую приёмку Gateway, refresh
или удалённых эффектов. Не запускать весь `unittest discover` в runtime-образе.

## Документация и evidence

`check_repository_docs.py` читает только отслеживаемые Git Markdown-файлы
и JSON в `docs/validation`. Новые файлы перед проверкой добавить в index.
Проверяются inline-ссылки и reference definitions на файлы/каталоги репозитория
вне блоков кода, а также синтаксис JSON. Не проверяются внешние URL,
host-local ссылки, anchors, HTML-ссылки и содержательная достаточность evidence.
Использовать простые Markdown destinations; вложенные скобки в пути не поддержаны.
Локальные `.scratch`-артефакты упоминать как код, не как переносимые ссылки.
Корректный JSON со статусом NOT_RUN не становится доказательством PASS.

## Завершение поставки

1. Проверить точный head PR, независимое ревью, CI и открытые обсуждения.
2. Слить по разрешённой политике и прочитать merge SHA обратно из GitHub.
3. Для setupAIv2 дождаться `CI` и `DeerFlow Codex offline` события `push`
   в `main` на этом SHA. Push-триггеры не имеют path-фильтра, поэтому ожидаются
   оба workflow и при документационных изменениях. До введения этих триггеров
   отсутствие push-CI фиксируется как NOT_RUN, а не PASS.
4. Включить ссылки на PR, merge SHA и CI в итоговый комментарий исходного PR.
   Обновить изменившийся следующий шаг в разделе продолжения плана; исторический
   отчёт не переписывать. Для файловых изменений нужен обычный PR. Не создавать
   бесконечную цепочку коммитов ради записи SHA самого документа: квитанция
   его поставки находится в PR, а цель/следующий шаг — в плане.
5. Сверить критерии исходной Issue, если она есть, и сохранить readback.
   Неполная Issue остаётся открытой. Обновить локальный main fast-forward
   при чистой рабочей копии. Сообщить PASS/FAIL/NOT_RUN и оставшийся шаг.

Семантика триггеров сверена через Context7 01.12.2026:
[GitHub Actions workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax).
