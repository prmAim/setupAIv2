# Поставка #138 — 14.12.2026

[PR #155](https://github.com/prmAim/setupAIv2/pull/155) слит 14.12.2026. Head `e49f44346b3cbd2460b6634569e3182952cb7b0f`, merge `0227f79bed60c35714578d5475a27e980ccea241`, общее дерево `704dc5f2d5fc605b3d47fdb803ce4fe00dc293b2`.

[PR CI](https://github.com/prmAim/setupAIv2/actions/runs/49215088470) и [PR DeerFlow](https://github.com/prmAim/setupAIv2/actions/runs/49215088457) успешны. Оба push/main точного merge SHA — SUCCESS. [CI](https://github.com/prmAim/setupAIv2/actions/runs/49218261999) и [DeerFlow Codex offline](https://github.com/prmAim/setupAIv2/actions/runs/49218261908) подтвердили поставку. В DeerFlow 769 passed, отдельная grant-проба 1 passed, проверки сроков, очистки, runner и восстановления успешны.

Сверка #138 — 7/7.

1. 12 аварий до/после claim, PR, merge, comment, close и dispatch проверены в отдельных процессах. Счётчики запросов независимы от журнала.
2. Завершённая #20 читается после срока. #21 ограничена своим и общим окном. Supervisor stop сохраняет неизвестный IT.
3. Ожидание переживает restart, новый grant не снимает остановку, неизвестный IT не повторяется.
4. Проверены clock domain, сроки task/pair/CI/grant, повреждённые привязки и старые журналы. На конце общего окна также истекает launch permission.
5. Итог сохраняет обе Issue, SHA/tree/CI, роли, skills, квитанции, grants, интервалы и остатки. Непроверенный текст review исключён.
6. [Матрица 12 критериев #129, ограничения, TDD и ревью](https://github.com/prmAim/setupAIv2/blob/0227f79bed60c35714578d5475a27e980ccea241/docs/validation/issue138-process-recovery-20261210.md).
7. Независимые ревью по пяти направлениям, локальные проверки, PR и push-CI завершены. Живые модель, IT, grants, эффекты Orbita и ночь — NOT_RUN. #50 остаётся открытой.

[Итоговый комментарий #138](https://github.com/prmAim/setupAIv2/issues/138#issuecomment-7688971741)
опубликован после обоих push-CI. Readback CLOSED/COMPLETED, исходный текст
сохранён с семью отмеченными критериями.
[Квитанция PR](https://github.com/prmAim/setupAIv2/pull/155#issuecomment-7688978561)
и [запись в #129](https://github.com/prmAim/setupAIv2/issues/129#issuecomment-7688979023)
содержат границы проверки. Далее — ожидать решения владельца по #129.
Собственная квитанция поставки этого документа хранится в его PR.
