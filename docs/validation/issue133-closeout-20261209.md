# Поставка #133: checkpoint 09.12.2026

Владелец разрешил merge PR #145, оба push-CI точного merge SHA, сверку
критериев, закрытие #133, обновление плана, checkpoint и локального main.
Граница сохраняется: только офлайн-проверки; **к #134 не переходить**.

## Точная поставка

- [PR #145](https://github.com/prmAim/setupAIv2/pull/145) — MERGED.
- Проверенный head: `059d034e1bb68f125a8d25d7dd189484d33abe8c`.
- Merge SHA: `93b97f2c804577087bd9294ba5843198415be9c2`.
- Diff head → merge пуст: проверенное дерево не изменилось при интеграции.
- [CI, push/main](https://github.com/prmAim/setupAIv2/actions/runs/48277295646) — SUCCESS, 292 host-теста.
- [DeerFlow Codex offline, push/main](https://github.com/prmAim/setupAIv2/actions/runs/48277295664) — SUCCESS, 639 passed.

Оба запуска прочитаны обратно: completed/success, event=push, branch=main,
headSha точно совпадает с merge SHA. Отдельная grant-проба: 1 passed;
все deadline/cleanup/broker/restart probes успешны. Локальный main обновлён
fast-forward до merge SHA при чистой рабочей копии.

## Сверка критериев

Доказательства TDD и пяти независимых осей ревью — в
[отчёте реализации](issue133-evidence-20261209.md). Замечание Standards
о числовом равенстве bool/float исправлено и проверено четырьмя регрессиями;
последующие проверки не оставили открытых замечаний.
| № | Подтверждение в merge SHA 93b97f2c804577087bd9294ba5843198415be9c2 |
|---|---|
| 1 | Контракт `docs/plans/orbita-evidence-reports.md` и `orbita_pair_observations.py` задают поля и оценки всех 16 observations трёх критериев #20. `read_measurements` проверяет producer, полный IT context (run/tree/commands/images) и digest full-stage report. |
| 2 | `test_default_cli_builds_real_github_and_model_adapters` проходит штатный CLI/default factory; тесты `test_orbita_pair_evidence.py` используют настоящие обработчики, admission, журнал и native reviewer. Подменены внешние HTTP/runner/часы; готовая оценка критерия не подставляется, реальный IT не исполняется. |
| 3 | Пустые/GREEN-only и противоречивые измерения дают partial; чужие tree/run/command/image/report/producer и duplicate observation дают stop. Четыре регрессии проверяют malformed intent отдельно от request; bool/float не проходят через числовое равенство. |
| 4 | `historical_applicability` проверяет полный набор путей без повторов и SHA-256 всех code/dependencies/tests. Пропуск даёт unknown, изменение — changed; current FAIL приоритетен. Исторические ссылки принятия, включая A191, сохраняются. |
| 5 | Отдельная native `review-result` получает файлы, исходные отчёты, историю и evidence digest; не получает write/IT/GitHub tools. Verdict проверяется по digest/tree/approved/findings. Плохой или потерянный ответ сохраняет stop и evidence; process crash проверяется до коррекции и повторного вызова модели. |
| 6 | Per-criterion remainder перечисляет отсутствующие observations; limitations всегда сохраняет неподтверждённые реальные тарифы и внешнюю квалификацию HALTED/SELL. Значения не выдумываются, fixture rate не становится реальным тарифом. |
| 7 | Результат среза — evidence_ready либо partial/stop с причиной. Publication, closeout и handoff остаются закрытыми; тесты подтверждают отсутствие эффектов кроме синтетического claim. Закрытие Orbita #20 этим этапом не выполняется. |

Все семь критериев подтверждены в согласованной офлайн-области.
[Покритериальная квитанция](https://github.com/prmAim/setupAIv2/issues/133#issuecomment-7548025280)
опубликована после успеха обоих push-CI. Отмечены только семь checkbox,
текст критериев и execution boundary сохранены. Readback: **CLOSED / COMPLETED**,
closedAt=`2026-12-09T10:28:40Z`.
[Квитанция PR](https://github.com/prmAim/setupAIv2/pull/145#issuecomment-7548039731)
содержит merge SHA, CI и сверку.

Полные локальные readback находятся в игнорируемом `.scratch/issue133/`:
`main-ci.json`, `main-deerflow-ci.json`, `closed-readback.json`.

## Продолжение и границы

Реализация #133 поставлена. Этот checkpoint и актуализация плана оформляются
отдельным документационным PR; его собственная квитанция сохраняется в PR
и не заменяет exact-SHA CI #145. Следующий шаг — ожидать отдельной команды
владельца. #134 не начата.

Импорт подробных JSON — новый контракт оператора, а не подтверждение существующего
экспортера Orbita. Maven summary не заменяет измерения. Живые модель, IT, grant,
эффекты Orbita, ночь и приёмка #50 — NOT_RUN. #129 и #50 остаются незавершёнными;
#109/#112 не переоткрываются. Этот срез не подтверждает полный автономный цикл DeerFlow.
