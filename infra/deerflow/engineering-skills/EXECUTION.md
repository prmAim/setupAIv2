# Инженерный проход — #42

[`NativeEngineeringRole`](../../../tools/deerflow_engineering.py) запускает
штатный DeerFlow `SubagentExecutor`: каталог, middleware, tool dispatcher,
message assembly и отдельный executor каждой роли. Конфигурация модели
передаётся доверенным сборщиком; новый provider или API fallback не вводится.
Тест заменяет только provider синтетической моделью.

`engineering_pass(role, goal, tools, snapshot, check)` выполняет:

```text
план по каждому критерию → наблюдаемый red
  → implement + явно активированный TDD → runner
  → Standards и Spec параллельно на одном head → pr description
```

При ошибке runner/review допускается исходная попытка плюс три исправления.
Четвёртого исправления нет. Без наблюдаемого red проход останавливается;
это ограниченный TDD-сценарий, не универсальный режим документационных задач.
Ошибка JSON/контракта или смена tested/reviewed head вызывает отказ.
Сохранение этапов и восстановление после сбоя описаны ниже (#43).

## Доверенные границы

- `goal` содержит критерии и согласованные решения; это task data, а не
  источник полномочий. Результат модели разбирается по контракту роли.
- `tools` — уже построенные доверенным кодом capabilities. Implementation
  получает `write_candidate` и опциональный `read_candidate`; reviewers,
  plan и pr получают только `read_candidate`. Произвольный shell/merge tool
  не передаётся ни одной роли. Тело `read_candidate` обязано быть read-only:
  фильтр по имени не проверяет произвольную реализацию Python callback.
  У reviewers отсутствие `read_candidate` блокирует создание модели.
- `read_file` обвязки читает только проверенные ресурсы навыков, с повторной
  проверкой bundle и manual-only. Native user-scoped catalog сверяется с
  закреплёнными физическими файлами; legacy fallback поддерживается явно.
- `snapshot()` — доверенные `head`/`tree` кандидатного коммита.
  `check()` — адаптер существующего project runner, возвращающий эти же
  идентификаторы, `status` (`success`/`failure`) и имена выполненных `checks`.
  Дополнительное `evidence` переносится в результат. Нельзя подставлять сюда
  самооценку модели. Сборщик удерживает claim lock и изолирует изменяемое дерево.
- Модель reviewer запускается отдельно от writer. Две оси не получают
  результаты друг друга. Read-only capability и повторная сверка head
  защищают проверяемый кандидат. Code-review — оценка кандидата, не разрешение
  remote merge. После публикации обязательны независимые PR checks и политика #31.

Артефакт роли содержит head, критерии, bundle digest, активированные навыки,
digest контекста и результат. PR description получает предыдущие доказательства.
Возвращаемый `next_action=publish` передаётся существующему `publish_cycle` /
`Draft` в общей сборке #47; этот модуль не делает GitHub writes и не создаёт
второй publisher. Изменение SHA при подготовке удалённого коммита требует
нового review этого SHA. Прежний кандидатный review нельзя использовать для merge.

## Проверка и документация API

Тест `tests/deerflow/test_engineering_pass.py` использует native executor и
реальный `project_gate`. Внешний Docker broker заменён fixture, который
исполняет арифметический unittest в дочернем Python внутри общего изолированного
контейнера; nested Docker не используется. Negative tool calls пытаются
записать безвредные маркеры writer/merge; маркеры остаются пустыми.
Параллельность reviewers проверена барьером; модель видит исправленный код.

Сверено через Context7 01.12.2026 и pinned upstream v2.2.0:
[subagent skills](https://github.com/bytedance/deer-flow/blob/v2.2.0/frontend/src/content/en/harness/subagents/delegation.mdx),
[skills config](https://github.com/bytedance/deer-flow/blob/v2.2.0/backend/docs/CONFIGURATION.md),
[LangChain tools](https://docs.langchain.com/oss/python/langchain/tools).
Live CodexChatModel, Gateway, сервисы, ночная работа: NOT_RUN.

## Восстановление и решения владельца — #43

[`resume_engineering`](../../../tools/engineering_resume.py) сохраняет каждый
вызов роли, snapshot и runner в существующем `Recovery.progress`. Перед действием
сохраняется intent, после — результат и readback кандидата. При новом процессе
подтверждённые результаты воспроизводятся без повторных вызовов. Неизвестный
исход останавливает работу (`phase_unconfirmed`), а не повторяет действие.
Вызывающий код удерживает существующий claim lock на весь проход.

Checkpoint связан с полной целью, редакцией проектного профиля, хешами skill
profile и manifest. Изменение отзывает допуск, сохраняя записи эффектов.
При каждом resume повторно проверяются реальные файлы и native enablement.
Версия checkpoint проверяется до изменения данных; неизвестная версия не
сбрасывается. Состояние не является разрешением на публикацию.

`prepare_planning` выбирает `grill-with-docs` (+ `grilling`, `domain-modeling`),
`to-spec` или `to-tickets` по доверенной фазе. Роли готовят артефакт без
публикации и имеют только read-only capabilities. Требуемые решения и новые
вопросы сохраняются с областью применимости. `human_required` означает ожидание,
не PASS. Ответ записывает доверенный владелец через `record_decision`; этот
метод не выдаётся модели как инструмент. После ответа подготовка продолжается.

`verify_engineering_resume` уничтожает первый процесс после подтверждённого
implementation, второй после terminal checkpoint, третий проверяет readback.
Реальны native lead factory, SQLite saver и child SubagentExecutor; provider
синтетический, внешний Docker broker — fixture. Никаких live credentials.
