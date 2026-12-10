# Поставка #136: checkpoint 10.12.2026

Владелец разрешил merge PR #151, оба push-CI точного merge SHA, сверку и
закрытие #136 с readback, обновление плана/checkpoint и синхронизацию main.
**К #137 не переходить; живой запуск не выполнять.**

## Точная поставка

- [PR #151](https://github.com/prmAim/setupAIv2/pull/151) — MERGED.
- Проверенный head: `1e65b9f9de3b195d62af98c31e44419b010c2b74`.
- Merge SHA: `12f7cdc51e7d47418a5aa92e23c4414b57f7d5fb`.
- Оба дерева совпадают: `7a7ef958a404759c7dd3afbe5ede28b4d98fe8a8`.
- [CI push/main](https://github.com/prmAim/setupAIv2/actions/runs/48491907541) — SUCCESS.
- [DeerFlow Codex offline push/main](https://github.com/prmAim/setupAIv2/actions/runs/48491907670) — SUCCESS, 711 passed (558.74 s).

Readback обоих запусков: completed/success, event=push, branch=main,
head_sha точно равен merge SHA. Grant-проба: 1 passed; deadline, cleanup,
host-brokered runner и process restart/publication probes успешны.
PR CI не использовался как замена post-merge CI. Автоматическое закрытие
из описания PR удалено перед merge; #136 оставалась OPEN до обоих SUCCESS.

## Сверка шести критериев

[Контракт измерений](../plans/orbita-evidence-reports.md) и
[отчёт TDD/независимых ревью](issue136-evidence-20261210.md) сохранены.
Сверка относится к слитому дереву, совпадающему с проверенным head.

| № | Подтверждение в merge SHA |
| --- | --- |
| 1 | `orbita_pair_observations.py` определяет 16 измерений #21, их источники, строгие типы и проверки intent/COMMIT, состояний, независимых счётчиков, A222, пересчёта и отказа БД. |
| 2 | `test_default_cli_accepts_only_confirmed_second_inputs` проводит operator-owned JSON через настоящие CLI/default factory, admission, candidate, IT-policy, evidence и native reviewer. Подменены внешние транспорты; проверка контролируемого predecessor настоящая. |
| 3 | `test_second_entry_uses_confirmed_base_and_own_evidence_matrix` и `test_second_rejects_foreign_reports` подтверждают отдельные run/claim/tree/context/stage и отказ чужих доказательств. Проверки predecessor отвергают старые базу/tree и неподтверждённые CI/closeout/handoff. |
| 4 | `test_second_history_keeps_acceptance_but_requires_current_applicability` сохраняет принятие 21.1 и исходную историю; полный manifest сверяется с текущими code/dependencies/tests. Пропуски, изменения и current FAIL не скрываются. |
| 5 | Собственный digest evidence обязателен для независимого review-result. Отсутствие любого observation/обязательного поля даёт partial без closeout. Неверное/потерянное review и process-loss сохраняют stop до коррекций без повторов модели/IT. |
| 6 | `assess_result` выбирает матрицу текущей задачи; evaluator/history/reviewer общие с #133. Использованы прежние `task_base`, `confirmed_predecessor`, `QueueWindow`; повторной реализации handoff нет. |

Все шесть критериев подтверждены в согласованной офлайн-области.
[Итоговый комментарий #136](https://github.com/prmAim/setupAIv2/issues/136#issuecomment-7578408886)
опубликован после успеха обоих push-CI. Отмечены ровно шесть checkbox;
исходные формулировки и execution boundary сохранены. Readback:
**CLOSED / COMPLETED**, closedAt=`2026-12-10T07:17:05Z`.
[Квитанция PR](https://github.com/prmAim/setupAIv2/pull/151#issuecomment-7578422946)
содержит SHA, CI и ссылку на сверку.
[Родительская #129](https://github.com/prmAim/setupAIv2/issues/129#issuecomment-7578423797)
получила результат дочерней задачи и остаётся открытой.

Полные readback сохранены в игнорируемом `.scratch/issue136/`:
`merge-readback.json`, `push-final.json`, `closed-readback.json`,
`pr151-delivery-readback.json`, `parent-readback.json`.

## Продолжение и границы

Реализация #136 поставлена. Этот checkpoint и актуализация плана поставляются
отдельным документационным PR; его собственная квитанция хранится в PR и
не заменяет exact-SHA CI #151. После поставки документов локальный main
синхронизируется fast-forward, план сверяется с текущим GitHub.

Следующий шаг — ожидать отдельной команды владельца. #137 не начата.
Живые модель, IT, grant, эффекты Orbita, ночь и приёмка #50 — NOT_RUN.
Импорт измерений не утверждает наличие живого экспортера Orbita.
Publication/closeout/handoff #21 остаются закрытыми в этом срезе.
#129/#50 остаются незавершёнными; #109/#112 не переоткрываются.
Этот результат не подтверждает полный автономный цикл DeerFlow.
