# #136: доказательства журнала и восстановления #21

10.12.2026 владелец поручил [#136](https://github.com/prmAim/setupAIv2/issues/136)
через TDD, независимые code-review/pre-merge-review, PR и CI. GitHub разрешён;
живые модель, IT, grant, эффекты Orbita и ночь запрещены. Merge отдельно,
к #137 не переходим. База реализации — `3e6d721b71f6020035f55a8b5e017f5ddd813d65`.

## Реализация и критерии

Штатный launch потребляет подтверждённого predecessor и собирает #21 через
существующие `task_base`, `confirmed_predecessor`, `QueueWindow` и candidate factory.
Перед внешними действиями повторяются проверки identity, базы, claim и допуска.
Операторские входы, claim, IT, матрица evidence и digest reviewer принадлежат #21.
Общий обработчик #133 переиспользован; передача задач заново не реализована.
Срез заканчивается `evidence_ready`/`partial`/`stopped`, без publication/closeout/handoff #21.

| Критерий #136 | Доказательство реализации |
| --- | --- |
| Поля и источники всех observations | [Контракт отчётов](../plans/orbita-evidence-reports.md): 16 строк #21, строгие типы, порядок событий, независимые счётчики и состояния |
| Штатный вход и фактический формат | `test_default_cli_accepts_only_confirmed_second_inputs`: CLI/default factory, приватные JSON, production admission/claim/candidate/IT/evidence/reviewer; заменены внешние транспорты |
| Собственные bindings | `test_second_entry_uses_confirmed_base_and_own_evidence_matrix`, `test_second_rejects_foreign_reports`: отдельные run/claim, изменённая база predecessor, запрет чужих context/stage/observation |
| История и текущий FAIL | `test_second_history_keeps_acceptance_but_requires_current_applicability`: сохранено принятие 21.1, проверены полный manifest, пропуск пути, code/dependencies/tests и current FAIL |
| Независимый digest и partial | `test_complete_second_report_has_own_review_and_no_closeout`, `test_every_observation_and_field_is_required`, `test_second_requires_own_durable_review`: полнота до reviewer, отдельная квитанция, запрет closeout |
| Общий обработчик, самостоятельный срез | `assess_result` выбирает матрицу текущей задачи; отдельного evaluator/history/review нет. Predecessor контролируемый, его проверка настоящая. Повторная реализация handoff отсутствует |

Отчёты — документированный импорт доверенных операторских измерений. Эта поставка
не создаёт экспортёр измерений в Orbita и не подтверждает существование живых
отчётов. Синтетические поля не являются живой приёмкой #50. Старые #109/#112
и принятое частичное исполнение не переоткрываются.

## TDD и проверки

Граница согласована в #129: штатный вход и продолжение в новом процессе через
ту же сборку; внешние GitHub/model HTTP, runner и часы заменены. SQLite, policies,
парсинг, native роль и проверка predecessor настоящие.

RED → GREEN зафиксированы последовательно:

1. #21 отвергалась по исходной базе #20; после изменения используется подтверждённый predecessor и собственная матрица.
2. Измерения журнала не подтверждали 21.1; добавлены правила intent/COMMIT и независимых счётчиков.
3. Измерения активной заявки не подтверждали 21.2; добавлены deadline, отмена, конкуренция и A222.
4. Полный отчёт оставался partial; добавлены правила единственного пересчёта, атомарности и отказа БД для 21.3.
5. Default CLI не мог подтвердить claim #21; factory привязана к выбранной задаче и её подтверждённой базе.

Отдельно проверяются пропуск каждого observation и обязательного поля, неверный
источник, противоречия, boolean/float вместо счётчика, чужие bindings и review,
неподтверждённый predecessor. Процессная проба теряет reviewer через `os._exit(24)`;
новый процесс сохраняет stop до коррекции, без повторной модели или IT.

- Host prerequisites и environment: PASS. Host suite: 292 tests, OK, skipped=22 (Linux-only).
- Целевой `tests/deerflow/test_orbita_pair_second_evidence.py`: 24 passed, 124.07 s после исправления тестового helper.
- Первый sandbox-запуск host suite был непригоден: preflight отказал в доступе к дочернему Python/TEMP; повтор с успешным preflight прошёл.
- Repository docs, compileall, структура плана и `git diff --check`: PASS.
- Сверка плана с GitHub: PASS неатомарного readback; это не приёмка критериев.
- Полный provider suite и окончательные PR CI фиксируются в квитанции PR.
- Живой запуск, реальные IT/модель/Orbita и ночь: NOT_RUN по запрету владельца.

Офлайн-контейнер использует закреплённый образ, `--network none`, read-only
исходники и временные копии в tmpfs; credentials и рабочие сервисы не подключены.
Контракт JSON сверён через Context7 с [Python 3.13](https://docs.python.org/3.13/library/json.html).

## Standards

Независимое статическое ревью `c970ba6`: 0 замечаний. Тесты reviewer — NOT_RUN.

## Spec

Независимое статическое ревью `c970ba6`: 0 замечаний по шести критериям #136.
Тесты reviewer — NOT_RUN.

## Security

Независимое статическое ревью `c970ba6`: 0 замечаний. Тесты reviewer — NOT_RUN.

## Business Logic

Независимое статическое ревью `c970ba6`: 0 замечаний. Тесты reviewer — NOT_RUN.

## Duplication + Dead Code

Независимое статическое ревью `c970ba6`: 0 блокирующих замечаний; одно
неблокирующее замечание к тройной сборке тестового отчёта. Сборка вынесена в
`measurement_document` с глубоким копированием измерений для каждого вызывающего.
Production-код после ревью не менялся. Тесты reviewer — NOT_RUN.
Повторный read-only просмотр `e97a742` подтвердил устранение замечания,
новых замечаний нет.

## Граница результата

Подтверждается офлайн-срез обработки evidence #21. Автоматическая композиция
пары остаётся в #137, последующая приёмка — в #138/#50. Главная цель полного
автономного цикла, живая пара и ночь этой поставкой не подтверждены.
После PR/CI следующий шаг — отдельное решение владельца о merge #136.
