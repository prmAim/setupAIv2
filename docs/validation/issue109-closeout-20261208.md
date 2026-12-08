# Итоговая сверка #109 — 08.12.2026

## Область и исходное состояние

По поручению владельца выполнена итоговая сверка 13 критериев
[#109](https://github.com/prmAim/setupAIv2/issues/109), без живого запуска.
Проверенная база — `f8ba997c24029541bd2da32fe28ce555e43e87d1`: локальный HEAD
совпадает с прочитанным GitHub main. До работы дерево было чистым.
Readback #110–115 подтвердил CLOSED/COMPLETED; #109 и #50 были OPEN.

С момента реализации #115 (`682e5b1a7d19a9a06aa8404ac7a6498115f4dd7b`)
изменились только план и checkpoint #115. Код, тесты, зависимости и workflow
не изменились. Проверка не переоткрывает принятую #112 и другие дочерние задачи.

## Доказательства выполнения

Свежим чтением GitHub подтверждены оба workflow для события `push`, ветки
`main` и точного SHA `f8ba997c24029541bd2da32fe28ce555e43e87d1`:

- [CI](https://github.com/prmAim/setupAIv2/actions/runs/48064176475) — SUCCESS;
  журнал: 277 тестов, OK, без пропусков.
- [DeerFlow Codex offline](https://github.com/prmAim/setupAIv2/actions/runs/48064176484)
  — SUCCESS; журнал: 524 passed, отдельная worker-grant проверка — 1 passed;
  deadline/cleanup, host-brokered runner и process restart/publication — SUCCESS.

Это повторное чтение существующих запусков текущего SHA, не новый запуск CI
или локальных тестов. Локальные полные suites заново не запускались: NOT_RUN.
Исторические локальные NOT_COMPLETED из #115 не изменены на PASS.
Проверены содержимое матрицы, сборка адаптеров, проверки обоих исходов,
отказы и процессное восстановление; наличие файлов тестов само по себе
не используется как доказательство успешного выполнения.

Квитанции независимых ревью и приёмки дочерних частей:
[#110](https://github.com/prmAim/setupAIv2/issues/110#issuecomment-7483866066),
[#111](https://github.com/prmAim/setupAIv2/issues/111#issuecomment-7486885457),
[#112](https://github.com/prmAim/setupAIv2/issues/112#issuecomment-7488896414),
[#113](https://github.com/prmAim/setupAIv2/issues/113#issuecomment-7491146440),
[#114](https://github.com/prmAim/setupAIv2/issues/114#issuecomment-7515151891),
[#115](https://github.com/prmAim/setupAIv2/issues/115#issuecomment-7517460409).
Новый независимый code-review в рамках этой сверки не выполнялся;
использованы принятые ревью реализации и текущие успешные CI.
Разовое исключение поставки #114 сохранено: исходные push-CI #122 имеют
startup_failure и тесты NOT_RUN; им не приписывается успех потомка.

## Матрица приёмки — 13/13 PASS в офлайн-области

Порядок строк совпадает с критериями #109. Пути относятся к проверенной базе;
этот документационный этап их не изменяет.

| № | Подтверждённое требование | Конкретные доказательства |
|---|---|---|
| 1 | Все исходные критерии сохранены; история и внешний остаток различаются | [Матрица](../../tools/orbita_queue_evidence.json): свежая дословная сверка с GitHub Orbita #20/#21 — 3/3 + 3/3. У каждой строки есть источник, наблюдения, применимость, история и остаток. Независимое Spec-ревью #111 не выявило подмены требований. |
| 2 | Изменённая #20 завершается и один раз передаёт точную базу #21 | [Completion](../../tests/deerflow/test_orbita_queue_completion.py), [pair](../../tests/deerflow/test_orbita_queue_pair.py): closeout/readback, `test_pair_runs_both_outcomes_without_manual_handoff`, точная revision второй задачи, один dispatch. |
| 3 | Обе задачи поддерживают завершение без фиктивного PR/merge | [No changes](../../tests/deerflow/test_orbita_queue_no_changes.py): `verified_main`, отсутствие `merge_commit` и публикации; pair проверяет четыре сочетания исходов. |
| 4 | CI точного SHA используется при достаточности; неполный/чужой/неуспешный блокирует | No-changes проверки `ci-sha`, `ci-missing`, `ci-coverage`, `ci-failed`; [MainCI](../../tests/test_cycle_ci.py). Путь чтения CI не запускает его повторно. |
| 5 | Общий GREEN не закрывает неполную Issue и не разрешает переход | Completion: `test_green_with_missing_observation_keeps_partial_report_and_stops`; pair: missing/partial, OPEN и отсутствие следующего claim/dispatch. Сохраняется конкретный остаток. |
| 6 | Историческая приёмка не заменяет актуальную применимость | [Evidence](../../tests/test_orbita_queue_evidence.py): изменение code/dependencies/tests, неполное покрытие, текущий FAIL; CLI `second-history`/`second-history-changed` сохраняет принятую историю и требует актуального подтверждения. |
| 7 | Чтение шире записи; приватные данные недоступны; смешанная запись атомарно отвергается | [Packet](../../tests/test_orbita_queue_packet.py): `test_role_reads_dependency_but_mixed_write_leaves_saved_candidate_unchanged`, `test_candidate_rebinding_is_a_durable_refusal_without_exposing_local_files`; [QueueCandidate](../../tools/orbita_operator_candidate.py) читает только переданное закреплённое дерево. |
| 8 | Claim, пакет, repository, база, профиль и назначение связаны; #21 перепроверяется | [Candidate](../../tests/deerflow/test_orbita_queue_candidate.py), pair old-base/profile-missing/IT-grant; [recovery](../../tests/deerflow/test_orbita_queue_recovery.py) database/profile/claim/base/claim-marker. [Сборка](../../tools/orbita_operator_adapters.py) проверяет `confirmed_predecessor` и фактическую базу до второй задачи. |
| 9 | Продвижение main не переносит старое подтверждение | No-changes: `test_recovery_rechecks_main_after_confirmed_completion`; pair `main-moved` и `old-base` останавливаются без эффектов #21. |
| 10 | Процессное восстановление не дублирует подтверждённые эффекты; неизвестность сохраняет stop | Recovery: claim/comment/close/dispatch/closeout, PR первой и второй задач, оба исхода #20, unknown claim. [JSON трёх репетиций](issue115-pair-recovery-20261208.json): counts=requests, каждый эффект однократен, readback и исходное окно сохранены. |
| 11 | Бюджеты, clock domain, запрет третьей задачи и supervisor сохранены | [Window](../../tests/test_orbita_queue_window.py), [budget](../../tests/deerflow/test_orbita_queue_budget.py), recovery: pair-expired/clock, durable supervisor stop, общий CI-бюджет для no-changes; pair блокирует неподтверждённый closeout. |
| 12 | Обычный launch выключен; IT требует действующих точных grant/review | [Launcher](../../tools/orbita_operator_launch.py): `queue_live_disabled` до Docker; packet/window тесты проверяют отсутствующие/чужие/истёкшие/отозванные допуски и отсутствие переносимой квитанции. Реальный IT не выполнялся. |
| 13 | Итог содержит ревизии, привязки, счётчики и границы наблюдений | [Отчёт #115](issue115-pair-recovery-20261208.md), его JSON, [checkpoint #115](issue115-closeout-20261208.md) и настоящая сверка. Синтетические SHA/URL в JSON не являются реальными запусками Orbita. |

Остаток в согласованной офлайн-области #109 не обнаружен. Существующий
`check_plan_tracker.py --github` подтвердил исходную согласованность плана
и трекера; проверка неатомарна и не заменяет приведённую смысловую сверку.

## Закрытие и readback

Опубликована [итоговая сверка](https://github.com/prmAim/setupAIv2/issues/109#issuecomment-7518234473).
В теле #109 отмечены 13 критериев без изменения формулировок. После закрытия
повторное чтение подтвердило CLOSED/COMPLETED, 13/13 отметок и ровно одну
квитанцию с маркером `setupaiv2:issue109-closeout:f8ba997`.
Только после этого роль #109 в плане изменена на `completed`.

## Следующий этап и граница результата

После подтверждённого закрытия #109 следующий этап — подготовка отдельной живой
приёмки [#50](https://github.com/prmAim/setupAIv2/issues/50): сверить её пять
критериев и подготовить конкретные условия допуска на кандидат и запуск
для решения владельца. Эта сверка не выдаёт такого допуска.

Реальный IT изменённого дерева, живая модель, фактическое исполнение Orbita
#20/#21, торговые сервисы, живая пара, ночь и пять живых критериев #50 — NOT_RUN.
Orbita #20/#21 только прочитаны; их критерии, назначения и состояния не менялись.
Подтверждено офлайн-подключение адаптеров и восстановление пары, а не полный
автономный ночной цикл. #50 остаётся OPEN, обычный launch выключен.

Изменения плана и эта квитанция поставляются документационным PR. Его merge
и push-CI являются отдельной поставкой и не входят в доказательства выше.
