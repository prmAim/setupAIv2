# Следующая работа после closeout — #46

01.12.2026, [#46](https://github.com/prmAim/setupAIv2/issues/46), часть #40.

## Переход и сохранение

[`NextWork`](../../tools/cycle_next.py) вызывается существующим `finish_cycle`
только после успешного CI и подтверждённого closeout/readback. Selector —
существующий `select_issue.select`, привязанный сборщиком к доверенному профилю
и транспорту. Eligibility, зависимости и доверенные авторы не реализуются заново.
Список кандидатов из ответа модели не является входом этой границы.

```text
closeout_confirmed → authorize → select → save selection
  → Recovery.next_task transaction → save dispatch → observe receipt
  → authorize → durable intent → deliver → readback receipt
```

Выбор, локальное назначение и dispatch имеют устойчивую связь с run.
`Recovery.handoff` различает отсутствие выбора и подтверждённую пустую очередь.
После crash сохраняется прежний task/run_id и operation identity. Подтверждённая
отправка не повторяется; при неизвестном исходе — `dispatch_unconfirmed`.
Receiver обязан durably deduplicate operation; enqueue receipt не означает,
что следующая задача уже реализована. Следующий native запуск связывается в #47.

`dispatch_next` проверяет completion evidence, readback Issue и соответствие
task сохранённому assignment. Один `next_action=dispatch` не даёт допуска.
Право проверяется до наблюдения, после него перед отправкой и перед фиксацией
подтверждённой доставки. Caller удерживает существующий claim lock; authorize
проверяет актуальное владение и политику. Состояние не заменяет полномочия.

Частичный closeout по умолчанию даёт `partial_remaining`. Явная доверенная
политика `allow_partial` может разрешить только другую доступную задачу;
текущая Issue не выбирается повторно. Остаток остаётся в checkpoint и Issue.
Изменение политики отказывает старому run. Проверенное отсутствие работы —
`no_work/queue_empty`; ошибка чтения — `queue_observation_failed`, без доставки.
Пустой результат в завершённом run не опрашивается снова как новая итерация.
Для новой очереди нужен новый запуск профиля. Бюджет проверяется до следующей работы.

## Проверки

- RED/GREEN: dispatch marker без CI/closeout раньше отправлял задачу; теперь
  остановка. Отзыв права при observation раньше допускал send; теперь отказ.
  Чужой/неподтверждённый assignment также блокируется.
- Проверены partial policy, запрет повтора текущей Issue, missing CI/budget,
  no_work против ошибки чтения и неизвестный receipt без повторного send.
- Две fixture Issue: существующий selector учитывает зависимость; receiver
  автоматически вызывает completion второй задачи, обе закрываются и после
  второй получается no_work. По одному комментарию и одна доставка.
- `verify_cycle_completion`: PASS, шесть отдельных процессов, crash после
  merge, waiting CI, closeout, assignment и delivery. Один merge, одно назначение,
  один delivery request и один accepted task. Теперь весь переход идёт через
  completion controller; отдельная legacy delivery fixture заменена этим путём.
- Windows: 103 tests PASS, 15 Linux-only skips. Provider: 336 PASS.
  Host preflight, environment и docs: PASS.
- Code-review Standards: 0 находок; Spec: ошибка запуска selector теперь
  сохраняет queue_observation_failed (RED/GREEN, независимая перепроверка закрыла
  замечание). Security, Business Logic, Duplication + Dead Code: по 0 находок.
  Remote CI и merge SHA фиксируются в PR при поставке.

Никаких live adapters/import side effects. Live model/auth/GitHub/Gateway:
NOT_RUN. Назначение здесь — существующая локальная транзакция Recovery;
реальный claim #29 подключается общей сборкой #47. Ограничение безопасной записи
Issue из [#45](deerflow-issue-closeout-20261201.md) сохраняется.
