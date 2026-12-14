# #138: восстановление новой сборки пары и сверка #129

Задача: [#138](https://github.com/prmAim/setupAIv2/issues/138),
спецификация: [#129](https://github.com/prmAim/setupAIv2/issues/129).
10.12.2026 владелец разрешил TDD, независимые code-review/pre-merge-review,
PR, CI и merge. Живой запуск запрещён; #50 остаётся открытой приёмкой.

## Граница и воспроизведение

Используется согласованная в #129 граница: `orbita_operator.main` →
`queue-packet launch` → production-сборка пары. Новый процесс читает тот же
SQLite и независимое состояние синтетических сервисов. Настоящие selection,
admission, policy, clocks/budgets, parsing, completion, receiver и фабрика #21
остаются в пути. Подменены HTTP/model, runner и время.

[Процессные тесты](../../tests/deerflow/test_orbita_pair_process_recovery.py)
используют [worker](../../tests/deerflow/pair_restart_worker.py). Он завершает
процесс через `os._exit(19)` до/после claim, PR, merge, comment, close и dispatch.
Для dispatch wrapper только наблюдает вызов настоящего receiver; его доставка
и чтение остаются настоящими. Счётчики запросов и эффекты сервисов сохраняются
отдельно от журнала контроллера. Сбой до эффекта сохраняет неопределённость;
сбой после эффекта допускает подтверждение чтением, но не новую запись.

Запуск: закреплённый образ из `.scratch/deerflow-codex/image.json`, параметры
изоляции из [verification](../agents/verification.md),
`python -B -m pytest /tests/test_orbita_pair_process_recovery.py -q -p no:cacheprovider`.
На Windows исходники скопированы из read-only mounts в tmpfs контейнера:
первый прямой bind-mount прогон превысил 120 секунд до проверяемого сбоя.
Это ошибка времени исполнения стенда, не функциональный RED.
Сеть `none`, credentials и сервисные тома не монтируются.

## TDD и изменения

- RED: сохранённая supervisor stop перекрывалась кэшированным `completed`.
  GREEN: остановка проверяется перед возвратом завершённой пары.
- RED: итог не содержал отдельной audit-проекции и сохранённого IT-grant.
  GREEN: валидированный grant включён в квитанцию IT; audit содержит обе Issue,
  run/profile/candidate bindings, SHA/tree, квитанции ролей и skills, main CI,
  closeout, исходные интервалы, использованные попытки и остатки.
- RED: audit копировал тело Issue и рассчитывал 10800 секунд для журнала
  schema 1. GREEN: readback проецируется по разрешённым полям; несовпадение
  policy binding даёт неизвестный остаток (`null`), сохраняя исходный интервал.
- Audit — снимок на `observed_at` в указанном clock domain, не новый допуск.
  Повторное чтение terminal результата не пересчитывает и не продлевает сроки.
  Отсутствующие квитанции представлены `null`; текст модели и исходники не
  копируются. Счётчики production-отчёта отражают подтверждённые состояния;
  независимые счётчики запросов доступны только синтетическому стенду.

## Матрица двенадцати критериев #129

Все ссылки ниже — офлайн-доказательства с подменёнными сервисами. Они не
доказывают реальный тариф, HALTED/SELL, исполнение изменённого кода Orbita,
рабочий grant, живую модель или ночную автономность.

| № | Критерий | Проверяемые результаты и ограничения |
|---|---|---|
| 1 | Без допуска нет эффектов | [admission](../../tests/test_orbita_pair_admission.py), [штатный runtime](../../tests/deerflow/test_orbita_pair_runtime.py): отсутствующий/неверный/истёкший/отозванный допуск, выключенный пакет. Реальные credentials не используются. |
| 2 | Четыре сочетания #20/#21 | [handoff](../../tests/deerflow/test_orbita_pair_handoff.py), `test_all_outcomes_start_from_clean_journal_through_default_cli`: четыре исхода, одна production-сборка, правильная база и один dispatch. |
| 3 | Ограниченные адаптеры | [binding](../../tests/deerflow/test_orbita_pair_binding.py), [publication](../../tests/deerflow/test_orbita_pair_publication.py), [handoff](../../tests/deerflow/test_orbita_pair_handoff.py): чужие head/base/owner/tree/profile, main drift; process recovery — повреждённый admission binding. |
| 4 | Достоверные observations/history/review | [evidence #20](../../tests/deerflow/test_orbita_pair_evidence.py), [evidence #21](../../tests/deerflow/test_orbita_pair_second_evidence.py): отсутствующие, противоречивые и чужие данные, применимость истории и неизвестное ревью. Историческая приёмка #109/#112 не переоткрывается. |
| 5 | Ожидание IT переживает restart | [IT](../../tests/deerflow/test_orbita_pair_it.py), [process recovery](../../tests/deerflow/test_orbita_pair_process_recovery.py): ожидание, чужой grant/reviewer, новое окно не создаётся; IT до grant не запускается. |
| 6 | 5400/1800/10800/3600 и попытки | [IT boundaries](../../tests/deerflow/test_orbita_pair_it.py), [CI budgets](../../tests/deerflow/test_orbita_pair_publication.py), [handoff windows](../../tests/deerflow/test_orbita_pair_handoff.py), [четвёртая попытка в новом процессе](../../tests/deerflow/test_orbita_pair_restart.py), process recovery: истечение окон и смена clock domain. |
| 7 | Старые журналы и подтверждённая #20 | Process recovery: `test_new_policy_does_not_extend_legacy_journal`, `test_confirmed_first_is_read_after_its_deadline_while_second_keeps_own_window`. Старое окно не становится допуском 90/30/180; #21 получает своё окно в остатке пары. |
| 8 | Сбои и отсутствие повторов | Process recovery: 12 сочетаний before/after × claim/PR/merge/comment/close/dispatch; повторный процесс подтверждает неизменность запросов и эффектов. `test_supervisor_stop_overrides_completed_pair_after_restart` сохраняет supervisor stop. |
| 9 | Отзыв/истечение/неизвестный IT | [IT inflight](../../tests/deerflow/test_orbita_pair_it.py) и process recovery: неизвестный результат остаётся unknown, новых runner-запросов нет. Новый grant не снимает terminal stop. |
| 10 | Closeout до #21, запрет третьей | [handoff](../../tests/deerflow/test_orbita_pair_handoff.py): incomplete, неправильный CI, findings и третья задача; [closeout](../../tests/deerflow/test_orbita_pair_closeout.py): readback CLOSED/COMPLETED. Fortune и ночь не включены в пакет. |
| 11 | Итоговые доказательства | Process recovery: `test_report_retains_grants_role_receipts_and_original_budgets`; [audit projection](../../tools/orbita_pair_report.py). Контроллерские counters не выдаются за независимые сервисные счётчики. |
| 12 | Проверки, ревью и поставка | Ниже — локальные результаты и независимые ревью; точные PR head, merge SHA, PR/push-CI и readback фиксируются в квитанции PR/Issue после поставки. До этого удалённая поставка — NOT_RUN. |

## Проверки

- Host preflight и environment — PASS; host suite: 292 tests, 22 Windows skips.
- Матрица 12 процессных сбоев — PASS (406.65 s).
- Supervisor regression — RED → GREEN (1 PASS).
- Сроки/clock domain/неизвестный IT/истёкшая #20 — 7 PASS; повреждённая
  привязка и legacy journal — 2 PASS; усиленные audit/legacy проверки — 2 PASS.
- 14.12.2026 после ревью на `5d31106` — 6 PASS (оба dispatch, supervisor,
  unknown IT с новым grant, откат часов CI и поздняя #21). Срок запуска
  совпадает с концом пары. На 10899 осталось 1 с, на 10900 — 0 с при
  остатке #21 в 500 с. Причина отказа — истёкший launch permission.
  Изолированный отказ QueueWindow проверяет [host suite](../../tests/test_orbita_queue_window.py).
- На `1f3a255` — 2 PASS (отзыв и непроверенное ревью, испорченный интервал).
  Windows host suite после исправления недоступных Linux-часов — 292 tests,
  22 skips, 0 failures/errors. Статусы плана сверены с GitHub до закрытия.
  Полный локальный прогон provider после перерыва не подтверждён. Полный
  набор проверяет DeerFlow Codex offline в CI.

## Независимые ревью

Code-review на `b229736` и pre-merge-review на `5d31106` выполнены пятью
независимыми агентами. Это статические проверки. Замечания и регрессии:

- Standards — 2. Временный каталог теперь удаляет родитель после аварии.
  Аудит и контроллер используют общий расчёт CI. RED при откате часов
  показывал 1850 вместо неизвестного остатка, GREEN возвращает null.
- Spec — 3. Supervisor сохраняет квитанции прерванного IT, новый grant
  предъявлен после остановки, отдельно проверено общее окно поздней #21.
- Security — 1. Непроверенный текст IT-review исключён до допуска.
  Синтетический чувствительный маркер отсутствует во всём результате.
- Business Logic — 2. Повторный вход после отзыва сохраняет проверенный
  grant. Повреждение начала интервала не маскирует причину остановки.
- Duplication + Dead Code — 2. Исправлена та же проверка интервала,
  удалена неиспользуемая копия результата контроллера из состояния сервисов.

Повторный Spec review подтвердил исправления и обнаружил ещё один случай
повреждения окна пары (список вместо объекта). Регрессия через штатный
вход в [admission](../../tests/test_orbita_pair_admission.py) — RED AttributeError,
затем GREEN с сохраняемым отказом и неизвестным остатком. Дополнительное
ревью PR выявило непроверенный review в прежних записях waiting_it.
При чтении после supervisor stop такой ввод исключён из результата
([регрессия с маркером](../../tests/deerflow/test_orbita_pair_handoff.py)).

Основные исправления в `5d31106` и `1f3a255`. Доказательства поставки и точные
SHA сохраняются в PR и Issue, после успешного CI — в checkpoint.

## Граница поставки

Живые модель, IT, выдача действительного grant, эффекты Orbita и ночь — NOT_RUN.
Реализация #138 не закрывает живую приёмку #50. Следующий живой шаг требует
отдельного решения владельца и конкретного пакета.

Методика scoped monkeypatch проверена через Context7:
[pytest monkeypatch](https://github.com/pytest-dev/pytest/blob/main/doc/en/how-to/monkeypatch.rst).
Новых библиотек и изменений workflow нет.
