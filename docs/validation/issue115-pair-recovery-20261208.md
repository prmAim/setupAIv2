# #115: восстановление подключённой пары

Источник: [#115](https://github.com/prmAim/setupAIv2/issues/115), часть
[#109](https://github.com/prmAim/setupAIv2/issues/109). База изменений и ревью:
`d4fb8af6ebc57141c18e3ec9bd72771d2d23f81e`. Это офлайн-реализация; фактические
Orbita #20/#21, реальный IT, живая модель, пара и ночь не запускались.

## Восстановление

Публичный вход — `python -B -m tools.orbita_operator queue-packet rehearse-pair`
с прежними `--packet`, `--root` и `--scenario`. Хостовый вход
`rehearse-pair-host` сохраняет изоляцию, закреплённый образ, сеть none и отсутствие
credentials. Опция `--crash` есть только у этих офлайн-входов; `none` — обычный
режим. Значения `claim`, `pr`, `comment`, `close`, `dispatch`, `closeout`,
`handoff`, `claim-intent`, `second-pr` обрывают отдельный процесс с кодом 81.
Следующий процесс запускается с тем же пакетом и журналом, без `--crash`.

Синтетические внешние состояния каждой задачи теперь сохраняются раздельно.
Журнал контроллера, публикации, claim, кандидата, IT, closeout и dispatch
переиспользуется. Подтверждённый результат первой задачи читается и проверяется
без повторного исполнения и открытия её окна. Неподтверждённый handoff проходит
существующий контроллер согласования эффектов с исходным бюджетом.
Неизвестный claim сохраняет остановку; новый процесс не повторяет запрос.

Readback проверяет сохранённые привязки и наличие локального claim-маркера.
Потеря базы или профиля не исправляется молчаливой инициализацией.
Сохранённый отказ supervisor имеет приоритет перед прежним успешным отчётом.
Исход без изменений теперь использует тот же `TimedCI`, что и исход с merge:
повторные чтения CI учитываются в первоначальном общем CI-бюджете задачи.

Отчёт репетиции содержит оба digest пакета, bundle, результаты с SHA/деревьями,
CI и доказательствами, счётчики фактических синтетических эффектов `counts`
и запросов `requests`. Они должны совпадать; каждый эффект выполняется один раз.
`live_calls=0` и `authorized=false` относятся к изолированной репетиции.

## Соответствие всем 13 критериям #109

| № | Критерий | Воспроизводимые офлайн-доказательства |
|---|---|---|
| 1 | Матрица всех критериев, история и остаток | [Матрица](../../tools/orbita_queue_evidence.json), [проверки evidence](../../tests/test_orbita_queue_evidence.py), #110/#112 |
| 2 | Изменение #20, closeout, один dispatch, точная база #21 | [Пара](../../tests/deerflow/test_orbita_queue_pair.py), [восстановление](../../tests/deerflow/test_orbita_queue_recovery.py), #114 |
| 3 | Оба исхода без изменений, без фиктивного PR/merge | [No changes](../../tests/deerflow/test_orbita_queue_no_changes.py), четыре сочетания в проверках пары, #113/#114 |
| 4 | Достаточный CI точного SHA, отказы при недостаточности | [CI](../../tests/test_cycle_ci.py), [no changes](../../tests/deerflow/test_orbita_queue_no_changes.py), `test_unchanged_completion_obeys_shared_ci_budget` |
| 5 | GREEN не заменяет доказательство критерия | [Completion](../../tests/deerflow/test_orbita_queue_completion.py), `second-missing` через launcher |
| 6 | Историческая приёмка отдельно от применимости | [Evidence](../../tests/test_orbita_queue_evidence.py), `second-history`/`second-history-changed` через launcher, #112 |
| 7 | Широкое чтение, узкая атомарная запись | [Candidate](../../tests/deerflow/test_orbita_queue_candidate.py), [профили](../../tests/test_orbita_operator_queue.py), #111 |
| 8 | Привязки claim/пакета/репозитория/базы/профиля/назначения | [Пакет](../../tests/test_orbita_queue_packet.py), проверки пары и повреждения состояния в #115 |
| 9 | Продвижение main требует новой сверки | `main-moved`/`old-base` в проверках пары, no-changes guards |
| 10 | Восстановление без повторов; неизвестный исход — stop | Отдельные процессы launcher: оба исхода #20, closeout/handoff/dispatch, публикация #21, unknown claim; `counts == requests` |
| 11 | Бюджеты, clock domain, третья задача, supervisor | [Окна](../../tests/test_orbita_queue_window.py), [процессы/budget](../../tests/deerflow/test_orbita_queue_budget.py), восстановление #115 |
| 12 | Launch выключен, IT-grant/review ограничен | [Пакет и IT](../../tests/test_orbita_queue_packet.py), проверки launcher: запрет до Docker; отзыв во время stage не сохраняет пригодную квитанцию и не разрешает повтор |
| 13 | Ревизии, привязки, счётчики, границы наблюдений | Настоящий отчёт, JSON результата `rehearse-pair`, тесты изолированных процессов и квитанция PR CI |

Предыдущие результаты: [#113](issue113-no-changes-20261207.md),
[#114](issue114-pair-handoff-20261207.md). Их исторические отчёты не изменены.

## Проверки и поставка

TDD воспроизвёл: отсутствие входа прерывания, отказ чтения завершённой задачи
после срока, ложный PASS поверх durable stop, восстановление исчезнувшего
профиля/claim-маркера и пропуск общего CI-бюджета для no-changes.
Host suite на `af4f1f2`: **277 тестов, 22 Linux-only skips, 0 failures/errors**.
Preflight, environment, проверка документации, структуры плана и сверка
`check_plan_tracker.py --github` — PASS. Сверка GitHub неатомарна.
[Квитанция на `af4f1f2`](issue115-pair-recovery-20261208.json): три процессные
репетиции и повторный readback — PASS. Проверены `merge-unchanged/handoff`,
`unchanged-unchanged/claim`, `merge-merge/second-pr`; исходное окно пары
сохранено, все счётчики запросов и эффектов равны единице. Эта проверка
включает общий интерфейс пути claim из финальной ревизии кода.
Полный provider suite запускается на неизменяемом архиве `6256cb5`;
его итог и удалённый CI точного head сохраняются в PR. Это разные области
доказательств: последующая `af4f1f2` меняет только helper пути claim и план.

Независимые code-review: Standards — PASS (рекомендация централизовать путь
claim устранена и перепроверена на `af4f1f2`), Spec — PASS на `6256cb5`.
Pre-merge-review на `af4f1f2`: Security, Business Logic,
Duplication + Dead Code — PASS, открытых замечаний нет. Это статические ревью,
не отдельные прогоны тестов. Историческое чтение полностью завершённой пары
не открывает окна заново; незавершённая #21 проверяет исходный clock domain
и оставшееся окно пары.

На момент подготовки этого отчёта удалённый PR CI — NOT_RUN;
его квитанция точного head сохраняется в PR. Merge и push-CI main — NOT_RUN.

## Граница приёмки

Все пять живых критериев [#50](https://github.com/prmAim/setupAIv2/issues/50)
остаются неподтверждёнными этой работой. Реальный IT изменённого дерева,
вызовы модели и торговых сервисов, исполнение реальных Orbita #20/#21,
живая пара и ночь — **NOT_RUN**. Офлайн-доказательства не выдают живой допуск.
Слияние и закрытие задач требуют отдельного этапа поставки после принятия PR.
