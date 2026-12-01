# Merge → CI точного SHA — #44

01.12.2026, [#44](https://github.com/prmAim/setupAIv2/issues/44),
часть [спецификации #40](https://github.com/prmAim/setupAIv2/issues/40).

## Контракт

Существующий `finish_cycle` больше не назначает следующую задачу после одного
факта merge. `reconcile_merge` сохраняет readback с expected repository/PR/head/base,
целью/деревом и фактическим merge commit. Потеря ответа сверяется без повторного merge.

[`MainCI`](../../tools/cycle_ci.py) получает доверенные repository, workflow IDs
и пути, а также явно предоставленный read-only transport. Импорт не создаёт
клиентов, не читает credentials и не выполняет сеть. Адаптер запрашивает runs
по точным SHA/branch/event, проверяет полноту списка, затем читает каждый run
повторно для текущего `run_attempt`. Отчёт фиксирует IDs, попытки, URL и результаты.
Неполная первая страница (более 100 runs) безопасно останавливает наблюдение;
скрытого выбора из обрезанного списка нет.

```text
merge/readback → save merge SHA → observe push CI
  success → reconcile_criteria (следующий этап #45)
  queued/running → wait_main_ci с сохранённым deadline
  missing/red/ambiguous/foreign → stop
```

Workflow с чужим SHA/event/branch/repository/path, дубликат нужного workflow,
регрессия попытки и malformed ответ закрывают допуск. Истёкший deadline не
продлевается перезапуском и не снимается поздним green. Изменённый expected
или CI policy отзывает прежнее состояние. Исключения транспорта записываются
стабильным кодом, без произвольного текста ответа.

`candidates` сохранён в сигнатуре для совместимости вызовов; до #45–46
контроллер не использует его для назначения. Старый process probe сохраняет
проверку delivery-примитива как отдельную явно отмеченную fixture; она не
считается допуском перехода полного контроллера после CI.

## Проверки

- TDD: без CI прежний контроллер выбирал следующую задачу — RED; новый gate GREEN.
- RED/GREEN: поздний green после истечения deadline; старая успешная попытка
  после нового queued rerun; бесконечный timeout; malformed repository;
  непроверенный текст исключения транспорта.
- Windows host preflight PASS; 83 unittest, PASS, 15 Linux-only skips.
- `verify_cycle_completion`: PASS, 5 отдельных процессов, один merge; deadline
  и merge SHA восстановлены, после green только `reconcile_criteria`.
- Provider suite: 336 PASS. Environment/docs checks: PASS.
- Независимые Standards, Spec, Security, Business Logic, Duplication + Dead Code:
  по 0 находок. Remote CI и точный merge SHA фиксируются в PR при поставке;
  незавершённые проверки не означают PASS.

## Источники и границы

Context7 проверен 01.12.2026:
[workflow runs](https://docs.github.com/en/rest/actions/workflow-runs),
[pull requests и merge_commit_sha](https://docs.github.com/en/rest/pulls/pulls).
До merge поле merge_commit_sha может обозначать test merge; принимается только
наблюдение с merged=true. Текущая попытка читается по run ID, а не по сохранённому
успеху прошлой попытки. Политика обязательных workflows — доверенный вход.

Все новые сценарии используют fixture transport. Live GitHub из контроллера,
модель, auth, сервисы и Gateway: NOT_RUN. Зелёный CI не закрывает Issue; критерии
и readback реализуются следующим этапом #45. Общая приёмка #47–48 впереди.
