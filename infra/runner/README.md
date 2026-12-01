# Офлайн runner Orbita

Контроллер: `tools/orbita_runner.py`. Внутри контейнера нет GitHub/модельных
credentials, рабочего checkout, Docker socket и mutable кэшей владельца.
Команды фиксированы в `COMMANDS`, а Issue не может подставлять host-команду.
Полный `verify` требует отдельного изолированного Testcontainers backend;
текущая конфигурация его не предоставляет и прекращает приёмку на ошибке.

## Подготовка dependency image без сети

Нужны существующий локальный образ runner по полному image ID и заполненные
artifact volumes `orbita-runner-npm-cache`, `orbita-runner-m2`.

```powershell
.venv/Scripts/python.exe -B -m tools.build_orbita_runner --base sha256:60339a5f03c5ac76717f8641161e4bfa7ea581af2d720824add147a03621d59e
```

Сборщик читает только `_cacache`, `repository`, `wrapper/dists`, экспортирует
копии в `.scratch/orbita-runner-build/<id>` и создаёт image через stopped
container, `docker cp`, `docker commit`. `--pull=never` исключает загрузку base.
`--snapshot PATH` позволяет повторно использовать уже экспортированную копию.
Пользовательские `npmrc`, `settings.xml`, home и credentials не копируются.
Контейнер экспорта и остановленный image container удаляются в finally;
исходные cache volumes не меняются. Кэш не является доказательством проверки.

## Проверка

`export_tree(repository, exact_commit)` читает Git blobs, сохраняет modes и
сверяет пересчитанный tree SHA. Перед передачей необходим operator review
отслеживаемых файлов на отсутствие секретов. Набор хранится локально в JSON:
`files` — path/base64 bytes, `modes` — path/100644 либо 100755.
Нельзя передавать рабочий каталог или JSON от непроверенного внешнего источника.

```powershell
.venv/Scripts/python.exe -B -m tools.orbita_runner --bundle .scratch/cycle-tests/orbita-bundle.json --image <полный-image-ID> --scope build --output .scratch/cycle-tests/build.json
.venv/Scripts/python.exe -B -m tools.orbita_runner --bundle .scratch/cycle-tests/orbita-bundle.json --image <полный-image-ID> --scope full --output .scratch/cycle-tests/full.json
.venv/Scripts/python.exe -B -m tools.verify_orbita_runner --image <полный-base-image-ID>
```

`build`: схема, dev-check unittest, npm offline install, typecheck, build,
пять архитектурных Java-классов с Spotless. `full` дополнительно выполняет
Maven verify. Любой отказ даёт exit 1; отсутствующие/пропущенные Java-тесты
не принимаются. Артефакт содержит tree, image, container, команды, exit codes,
XML-сводку и признак неизменности tracked inputs. Запись не даёт разрешения
публиковать, менять PR или выполнять merge.

Ограничения: контейнерная изоляция не является независимым скрытым test service;
код и тесты внутри контейнера имеют одну UID. Результат runner необходимо связать
с claim, полной целью, разрешённым diff, проверенным commit и политикой проекта.
Не заменять эти проверки одним успешным exit code.

[Доказательства и точка продолжения](../../docs/validation/orbita-offline-cycle-20261130.md).

## PostgreSQL IT на проверенной базовой редакции

Для дерева `d0173d848ac41fd4967e4f9b44c9377498f5ec59` доступна отдельная
команда. Она запускает полный набор `COMMANDS`, включая Maven verify, и
передаёт Testcontainers адрес одноразового Docker Engine во внутренней сети.
Требуются локальные postgres:17.11, postgres:17.11-alpine, testcontainers/ryuk:0.14.0,
закреплённые образы runner и docker:dind. Образы для вложенного Engine
передаются через docker save/load. Данные PostgreSQL создаются внутри стенда.

```powershell
.venv/Scripts/python.exe -B -m tools.verify_orbita_postgres --bundle .scratch/cycle-tests/orbita-bundle.json --output .scratch/cycle-tests/orbita-postgres.json
```

Служба DinD работает с `--privileged`. Поэтому доступ к ней в этом сценарии
ограничен проверенным деревом, фиксированными командами и конкретным образом
runner. Для допуска новых правок потребуется среда, рассчитанная на выполнение
предложенного агентом кода. После штатного выхода контроллер удаляет контейнеры,
анонимный том Engine и временную сеть.

Прогон 30.11.2026 на Orbita `8141476` дошёл до конца Maven verify.
Вывод Failsafe: 332 теста, failures 0, errors 1, skipped 0. Ошибка
`CapitalTimingIT.completionWaitingOnAnnotationLockUsesTheCommittedPayload`:
в строке 342 результат `annotateUndelivered(...)` оказался false.
На этом историческом прогоне причина ещё не была установлена, допуск был закрыт.
Последующее исправление теста и полный успешный verify описаны в
[отчёте CapitalTiming](../../docs/validation/orbita-capital-timing-20261130.md);
актуальные границы приёмки — в [сводке состояния](../../docs/validation/project-status-20261201.md).
Первая попытка с лимитом 128 PID завершилась ошибкой создания потока JVM;
завершённый прогон использовал 1024 PID и 4 ГБ. Исходное дерево сохранилось.
Доказательства в рабочей копии: `.scratch/cycle-tests/orbita-postgres-final.json`,
`.scratch/cycle-tests/capital-timing-error.txt`. Этот прогон собирал XML
автоматически только при успешном Maven. Для последующих запусков сбор
расширен на красный результат; полнота всех 29 XML в данном прогоне не доказана.

Для сравнения исходного и исправленного тестов `--capital-only` запускает
только метод `CapitalTimingIT#completionWaitingOnAnnotationLockUsesTheCommittedPayload`
на свежем стенде. Для этого эксперимента добавлена ровно одна проверенная
редакция дерева `084b5e921bfdb339a6219ed84869f3df6837b718`. Она меняет
исполнитель двух параллельных операций внутри теста. Лимиты runner одинаковы
для обоих деревьев. Подготовка локального коммита требует полного verify.

```powershell
.venv/Scripts/python.exe -B -m tools.prepare_orbita_draft --repository .scratch/orbita-capital-fix --base 81414767b80be77444675872aba1c34892d69b93 --evidence .scratch/cycle-tests/capital-full.json
```

Входом служит JSON доверенного контроллера. SHA-256 канонической сериализации
(отсортированные ключи, без пробелов) входит в
сообщение коммита. Проверяются команды и результаты всех этапов, отчёты Maven,
покрытие IT и неизменность дерева. Git index отдельной копии должен содержать
ровно проверенное дерево. Возвращаемые SHA коммита, дерева и родителя проверены
чтением объекта Git. Для сохранения объекта вызывающий контроллер закрепляет
возвращённый SHA локальной ссылкой. Внешние действия требуют отдельного допуска.

[Результаты полного прогона и проверенный коммит Orbita](../../docs/validation/orbita-capital-timing-20261130.md).
