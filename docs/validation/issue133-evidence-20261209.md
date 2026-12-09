# #133: доказательства критериев #20, 09.12.2026

Область — [#133](https://github.com/prmAim/setupAIv2/issues/133), срез #129.
Владелец разрешил реализацию, независимые ревью, PR и CI. Merge отдельно;
к #134 не переходим. Модель, реальные IT, эффекты Orbita и ночь не запускались.

## Реализация

[Контракт отчётов и правил](../plans/orbita-evidence-reports.md) определяет
16 observations, их источники, поля и оценки. Штатный CLI/default factory
после успешных IT читает приватный подробный отчёт. Отсутствие измерения даёт
partial, чужая привязка — stop. XML/общий GREEN не превращаются в наблюдения.
Текущий runner предоставляет сводки; подробный импорт требует отдельного
фактического отчёта оператора. Эта поставка не утверждает, что такие живые
измерения уже собраны или что существующие тесты Orbita их экспортируют.

История использует прежнюю оценку применимости с дополнительной проверкой
полного множества путей. A191 и прежние ссылки сохраняются; current FAIL
приоритетен. При достаточных измерениях вызывается отдельная native роль
review-result без write/IT/publication tools. Квитанция связана с digest
доказательств, деревом и skills. Потеря процесса сохраняет неизвестность;
до её сверки не допускаются даже коррекции. Результат — evidence_ready либо
partial/stop, всегда без publication/closeout/handoff. Внешние HALTED/SELL
и реальный тариф остаются явно неподтверждёнными.

## Проверки

Согласованная граница #129: штатный вход оператора, доверенная factory,
настоящие admission, candidate, IT/evidence policies, native роли и SQLite;
подменяются внешние GitHub/model HTTP, Docker/runner и часы. Процессная проба
завершает worker через os._exit, затем использует прежнее состояние в новом
процессе. Никакого реального IT или живой модели.

RED → GREEN подтверждены для отсутствующих измерений, полного результата с
независимым reviewer, default CLI, пропущенного пути истории, сохранения evidence
при плохом reviewer и запрета коррекции после процессного сбоя reviewer.

- Целевой `tests/deerflow/test_orbita_pair_evidence.py`: 55 passed.
- Default factory и начальные evidence-регрессии: 33 passed (до добавления остальных сценариев).
- Host suite: 292 tests, OK, skipped=22 (Linux-only).
- Host prerequisites, environment, compileall, repository docs, структура плана
  и `git diff --check`: PASS.
- Полный DeerFlow offline, независимые ревью и remote CI: результаты будут
  дополнены после завершения; эти строки не являются PASS этих проверок.

Проверки контейнера выполняются в закреплённом runtime без сети/credentials,
с read-only исходниками и копиями в tmpfs. Документация Python 3.13 получена
через Context7: [JSON](https://docs.python.org/3.13/library/json.html),
[Decimal](https://docs.python.org/3.13/library/decimal.html).
