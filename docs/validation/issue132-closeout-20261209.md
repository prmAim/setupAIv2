# Поставка #132: checkpoint 09.12.2026

Владелец разрешил merge PR #143, оба push-CI точного merge SHA, сверку
критериев, закрытие #132, обновление checkpoint и локального main.
Граница сохраняется: только офлайн-проверки; **к #133 не переходить**.

## Точная поставка

- [PR #143](https://github.com/prmAim/setupAIv2/pull/143) — MERGED.
- Проверенный head: `c912a029cdef744c871711e396adcb1caacbe63d`.
- Merge SHA: `4cfbdb6bafab29019e91c30e49d3747b2bd2984d`.
- Diff head → merge пуст: проверенное дерево не изменилось при интеграции.
- [CI, push/main](https://github.com/prmAim/setupAIv2/actions/runs/48255361052) — SUCCESS, 292 host-теста.
- [DeerFlow Codex offline, push/main](https://github.com/prmAim/setupAIv2/actions/runs/48255360907) — SUCCESS.

Оба запуска прочитаны обратно: completed/success, event=push, branch=main,
headSha точно совпадает с merge SHA. Provider-suite: 580 passed; отдельная
grant-проба: 1 passed; все deadline/cleanup/broker/restart probes успешны.
Локальный main обновлён fast-forward до merge SHA при чистой рабочей копии.

## Сверка критериев

Доказательства TDD и пяти независимых осей ревью — в
[отчёте реализации](issue132-it-admission-20261209.md). Замечаний нет.

| № | Подтверждение в merge SHA |
|---|---|
| 1 | Оператор получает фактические claim/tree/changed paths/IT binding и safety review. Отдельные приватные grant/review не выдаются моделью; tests_preserved и независимость проверяются. |
| 2 | `waiting_it` сохраняется отдельно от stop и неизвестной зарезервированной стадии. Ожидание и restart не запускают зависимые эффекты. |
| 3 | Grant <=3600 и исходные окна task/pair/launch; проверены значения непосредственно до/на границах, ожидание, restart и остаток окна. |
| 4 | Чужие tree/Issue/claim/reviewer и старый grant исправления отвергаются. #21 не наследует grant #20. Отзыв, истечение и clock change останавливают исполнение. |
| 5 | Default CLI проходит настоящий broker с подменёнными Docker IO/runner. Admission перепроверяется на входе и при принятии результата; private state/credentials/host socket не передаются кандидату. |
| 6 | Targeted/full сохраняют точные tree/commands/images/stages. Ошибка или неизвестный full не стирают targeted; его отчёт возвращается оператору. |
| 7 | Потерянный ответ и process crash не повторяют IT. Неизвестность блокирует коррекцию до модели; смена grant/review не переносит квитанцию. Transport/cleanup-регрессии сохранены. |

Все семь критериев подтверждены в согласованной офлайн-области.
[Покритериальная квитанция](https://github.com/prmAim/setupAIv2/issues/132#issuecomment-7544719607)
опубликована после успеха обоих push-CI. Отмечены только семь checkbox,
текст критериев и execution boundary сохранены. Readback: **CLOSED / COMPLETED**,
closedAt=`2026-12-09T08:11:54Z`.
[Квитанция PR](https://github.com/prmAim/setupAIv2/pull/143#issuecomment-7544721448)
содержит merge SHA, CI и сверку.

Полные локальные readback находятся в игнорируемом `.scratch/issue132/`:
`main-ci.json`, `main-deerflow-ci.json`, `closed-readback.json`.

## Продолжение и границы

Реализация #132 поставлена. Этот checkpoint и актуализация плана оформляются
отдельным документационным PR; его квитанция не заменяет exact-SHA CI #143.
Следующий шаг — ожидать отдельной команды владельца. #133 не начата.

Живые модель, IT, grant, эффекты Orbita, ночь и приёмка #50 — NOT_RUN.
#129 и #50 остаются отдельными незавершёнными областями; #109/#112 не
переоткрываются. Этот срез не подтверждает полный автономный цикл DeerFlow.
