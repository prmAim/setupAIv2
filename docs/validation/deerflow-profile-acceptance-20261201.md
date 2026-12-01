# Сквозная офлайн-приёмка профиля — 01.12.2026

Задача [#48](https://github.com/prmAim/setupAIv2/issues/48), спецификация
[#40](https://github.com/prmAim/setupAIv2/issues/40). База поставки —
`a0284bd154996da6e0601373bc53fc8afeeea577` (#47). Точный проверенный head,
merge SHA и CI его события push фиксируются в квитанции PR и Issue после поставки.

## Граница доказательств

Исполняется native DeerFlow v2.2.0, upstream
`58fc5bd5b8e6ea46538e9481ba06ca2a46e14e2a`, Python 3.12.16,
LangChain 1.3.14. Модель и удалённые GitHub transports — синтетические.
Используется общий `ProfileCycle`, а не отдельная реализация бизнес-переходов.
Сравнивается SHA-256 содержимого всех `tools/*.py` между процессами и профилями;
Git SHA поставки дополнительно закрепляет тесты, bundle и workflow.

## Воспроизводимые проверки

Команды и ограничения контейнеров — [workflow](../../.github/workflows/deerflow-codex.yml).

- `pytest /tests`: provider, native роли и интеграционные сценарии.
  Две последовательные fixture Issues Orbita и одна Fortune проходят одно ядро,
  отдельные SQLite/claim/execution каталоги; база второй Issue равна merge SHA первой.
- `python -m tools.verify_profile_cycle`: 26 сценариев, по три новых процесса:
  авария, восстановление, повторное восстановление. Старый workspace удаляется;
  baseline или подтверждённый candidate восстанавливается из Recovery.
  Покрыты admission, claim, plan, red, implement, green, оба review, PR body,
  prepare/ref/PR, merge, main CI, criteria/comment/close/readback, assignment/dispatch,
  финальные controller/native checkpoints, неопределённые claim/model/write intents.
- `python -m tools.verify_profile_runner`: настоящий host Docker broker и отдельные
  non-root mount-free контейнеры red/green. Контроллер без Docker socket;
  runner без секретов, соседнего проекта и SQLite контроллера. Только безвредные
  маркеры; реальные credentials не читаются и не монтируются.

Каждый process report содержит runtime, fingerprint ядра, binding цели/политики,
claim, merge SHA, роли/skills/digests/head, журнал requests отдельно от effects.
В нормальном цикле каждый effect claim/prepare/ref/PR/merge/criteria/comment/close
равен одному; dispatch — один при наличии следующей задачи. Prepare может иметь
два запроса при потере ответа, но один детерминированный объект. Неопределённое
намерение claim или модели останавливает цикл, не повторяя запрос вслепую.

Роли: plan → `tdd`, implement → `implement` + `tdd`, независимые read-only
review-standards/review-spec → `code-review`, PR body → `pr`.
Bundle digest: `76f92c2ebc269878dcbdce2eab954f7f0c6fced1c141664ac90783d52fc4f26d`.

Проверяются смена владельца/цели/политики/candidate, запрещённые model tools,
права, обязательное решение человека, отсутствующий/красный main CI,
read-only closeout с сохранением подготовленного итога. Требуемый Issue ID
передаётся из durable dispatch и сверяется до claim; потерянный ответ claim
сначала сверяется с журналом, а не повторно выбирает задачу.

## Изменения, выявленные при приёмке

Восстановление рабочего дерева и human-required подключены к общей границе.
Причина `phase_unconfirmed` сохраняется, подготовленный closeout не теряется
при отозванных правах. Binding включает schema, requirements и dispatched task.

Независимое code-review: Standards 0, Spec 0. Pre-merge: Security 0;
Business Logic P2 (частичное восстановление workspace) исправлено через staging
и атомарный rename; Duplication P3 исправлено общим native probe helper.
Повторное ревью закрыло оба замечания. Дополнительно регрессия конкуренции
воспроизвела запись устаревшего checkpoint после timeout: execution lock теперь
охватывает все записи, конкурент возвращает `execution_busy` без изменения state.
Оба исправления прошли RED → GREEN; профильные тесты — 18 PASS.
Полный локальный provider/native набор после исправлений — 358 PASS;
Windows host suite — 108 tests, 15 Linux-only skipped. Preflight/environment/docs
PASS. Первый PR CI выявил отсутствие `/tests` в наследуемом PYTHONPATH новых
процессов (356 PASS, 2 import failures); путь добавлен в штатный workflow.
Итоговый CI точного head и merge SHA проверяется отдельно, ссылки — в квитанции PR.
Следующий CI подтвердил 358 tests и всю crash-матрицу; host probe выявил Linux
UID mismatch приватного TEMP. Контроллер probe теперь работает с UID/GID
владельца каталога на POSIX; права TEMP не расширяются. Этот короткий probe
перенесён перед полной матрицей для ранней диагностики окружения.

Runner проверяет manifest RepoDigest → image ID → container Image. Эти digest
могут различаться в Docker stores; `inspected_image` в evidence означает
проверенный manifest pin. Основание: [Docker Engine API](https://github.com/docker/docs/blob/main/_vendor/github.com/moby/moby/api/docs/v1.56.yaml),
`ImageSummary.Id` и `RepoDigests` (сверено через Context7 01.12.2026).

## Остаток прежних задач и живая приёмка

| Задача | Что покрывает офлайн evidence | Что остаётся |
| --- | --- | --- |
| #30 | Claim, проверенный candidate, изолированный runner, восстановление PR без дублей | Реальный CodexChatModel, GitHub публикация и сбои авторизации/квоты/сети |
| #31 | Независимые роли, привязка review к head, CI, ограничение исправлений | Живые review/CI/merge адаптеры и приёмка политики |
| #32 | Две Issues + отдельный профиль на одном ядре, durable next task | Реальная новая Issue Orbita и end-to-end приёмка |

#30/#31/#32 не закрываются этим отчётом. Старые MVP-критерии «без merge» и
«no_work без локальных записей» не объявляются выполненными: целевая спецификация
#40 предусматривает policy merge и durable checkpoints.

**NOT_RUN:** живые model/tool calls, refresh/cancel с реальным аккаунтом,
Gateway restart, реальные GitHub effects контроллера, рабочие сервисы, live
автономная ночь. Atomic conditional Issue write для реального GitHub остаётся
неподтверждённым и fail-closed (`conditional_write_unavailable`). Следующие
#49–51 требуют отдельного допуска владельца. Офлайн PASS не является этим допуском.
