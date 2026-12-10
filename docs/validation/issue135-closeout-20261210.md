# Поставка #135: checkpoint 10.12.2026

Владелец разрешил merge PR #149, оба push-CI точного merge SHA, сверку и
закрытие #135 с readback, обновление плана/checkpoint и синхронизацию main.
**К #136 не переходить; живой запуск не выполнять.**

## Точная поставка

- [PR #149](https://github.com/prmAim/setupAIv2/pull/149) — MERGED.
- Проверенный head: `1f8487805833682adb72632cf7bddaf87664abda`.
- Merge SHA: `98e9c64d47b15133c6c3ef5dde16d020db2eb284`.
- Оба дерева совпадают: `d96c5ebf7085117c57905dd4f600a9ebf2fe543e`.
- [CI push/main](https://github.com/prmAim/setupAIv2/actions/runs/48477057094) — SUCCESS.
- [DeerFlow Codex offline push/main](https://github.com/prmAim/setupAIv2/actions/runs/48477057234) — SUCCESS, 687 passed (818.15 s).

Оба запуска прочитаны обратно: completed/success, event=push, branch=main,
head_sha точно равен merge SHA. Grant-проба: 1 passed; все deadline, cleanup,
host-brokered runner и process restart/publication probes успешны.
PR CI не использовался как замена post-merge CI.

## Сверка шести критериев

[Отчёт TDD и пяти независимых осей ревью](issue135-publication-20261209.md)
сохраняет исходные результаты, исправление P2 проверки head до публикации
и обновление устаревшего runtime-теста. Сверка ниже относится к слитому дереву;
оно совпадает с проверенным head. Проверки выполнялись в офлайн-области.

| № | Подтверждение в merge SHA |
| --- | --- |
| 1 | QueuePublicationProfile и GitHubDrafts/Draft используют сохранённые профиль, кандидата и базу. PairPublishedPR сверяет repo/branch/run/owner/head/tree; parent_date и SHA ответа commit проверяются до ref/PR. Тесты wrong_prepared_head и identity; reader пилота #64 не расширен. |
| 2 | Независимый review-published, общий OrbitaMergeGate и exact-head check-runs. merge_requires_current_review_identity_and_permission проверяет findings, pending CI, stale head/base, owner/tree, чужой merge и отзыв допуска. |
| 3 | reconcile_merge сохраняет intent до I/O; readback проверяет автора, два parent и tree merge. MainCI/TimedCI требуют оба push/main workflow точного SHA. pr_ci_does_not_replace_exact_main_ci проверяет неверный SHA, отсутствие и failure workflow. |
| 4 | Draft/Recovery журналируют эффекты до отправки. lost_publication_response и new_process_recovers_confirmed_effects_once проверяют PR/merge/comment/close без повторных отправок; собственный merge intent обязателен. |
| 5 | QueueWindow/PilotWindow сохраняют общий бюджет PR/main CI 1800 секунд и задачи 5400 секунд. Проверены 1799/1800, 900+899/900 и продолжение с прежним журналом. |
| 6 | Общие finish_result и GitHubIssueCloseout дают comment-report-v1 и CLOSED/COMPLETED readback. Изменённый исход хранит merge_commit, неизменённый — verified_main. Default CLI и restart используют подменённые внешние ответы; handoff #21 закрыт. |

Все шесть критериев подтверждены в согласованной офлайн-области.
[Итоговый комментарий #135](https://github.com/prmAim/setupAIv2/issues/135#issuecomment-7576209347)
опубликован после успеха обоих push-CI. Отмечены ровно шесть checkbox;
исходные формулировки и execution boundary сохранены. Readback:
**CLOSED / COMPLETED**, closedAt=`2026-12-10T05:32:55Z`.
[Квитанция PR](https://github.com/prmAim/setupAIv2/pull/149#issuecomment-7576217302)
содержит SHA, CI и ссылку на сверку.
[Родительская #129](https://github.com/prmAim/setupAIv2/issues/129#issuecomment-7576217781)
получила результат дочерней задачи и остаётся открытой.

Полные readback сохранены в игнорируемом `.scratch/issue135/`:
`push-48477057094.json`, `push-48477057234.json`, `closed-readback.json`,
`pr149-delivery-readback.json`, `parent-readback.json`.

## Продолжение и границы

Реализация #135 поставлена. Этот checkpoint и актуализация плана поставляются
отдельным документационным PR; его собственная квитанция хранится в PR и
не заменяет exact-SHA CI #149. После поставки документов локальный main
синхронизируется fast-forward, план сверяется с текущим GitHub.

Следующий шаг — ожидать отдельной команды владельца. #136 не начата.
Живые модель, IT, grant, эффекты Orbita, ночь и приёмка #50 — NOT_RUN.
Фактическая Orbita #20 этой поставкой не закрывалась. #129/#50 остаются
незавершёнными; #109/#112 не переоткрываются. Этот срез не подтверждает
полный автономный цикл DeerFlow.
