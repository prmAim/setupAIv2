# Единый запуск профиля — #47

Статус: локальная офлайн-проверка PASS; удалённые CI и merge-квитанция —
в связанном PR задачи #47. Это не допуск живого запуска.

[`ProfileCycle.run`](../../tools/profile_cycle.py) собирает существующие claim,
`resume_engineering`, `publish_cycle`/`Draft`, `review_ready`, `finish_cycle`,
`IssueCloseout` и `NextWork`. `profile_agent` подключает контроллер к native
DeerFlow lead через middleware; инженерные роли остаются native subagents.
Импорт не создаёт credential transport и не включает сервисы.

Контроллер запускается на Linux под отдельным execution lock; claim journal
сохраняет собственный lock. Каталоги принадлежат оператору, отдельны от рабочего
дерева кандидата. В `Recovery` связаны профиль, policy, owner, goal, manifest и
skill profile, claim comment ID, инженерные результаты и counters, публикация,
актуальные approvals, merge, main CI и closeout. Кандидатные файлы сохраняются
как immutable recovery packages по tree. Проверка владения после публикации
переиспользует исходное доказательство claim, не требует снова свободной Issue
и не предоставляет разрешения на запись.

Project capabilities передаются доверенным сборщиком: роль/инструменты,
snapshot/files/runner, исходное дерево, существующий Draft, наблюдение PR,
merge, main CI, criteria evidence, условные Issue writes и receiver. Это не
конфигурация для произвольного model-produced объекта. `candidate_runner=False`
останавливает запуск до claim; флаг не является доказательством изоляции.
Нужен отдельно принятый runner для произвольного candidate. Существующий
Orbita reviewed-tree runner не получает такого статуса от этой сборки.

Каждая публикация проверяет ownership/policy. Model tools и запуск фаз также
проверяют разрешение. PR review привязан к опубликованному SHA: SHA локального
кандидата не используется как remote approval. Запрет merge сохраняет
`wait_merge`; отсутствие актуального review — `wait_review`. Неизвестные
эффекты обрабатываются исходными журналами без слепой повторной записи.
Publisher получает сохранённые bytes/evidence/tree/PR body из инженерного
прохода, без второго proposal. Его binding включает эти данные; наблюдение PR
проверяет фактическое описание. Полнота policy и обязательные навыки
проверяются до claim. Повтор после сбоя чтения очереди разрешён только при
доказанном отсутствии durable claim intent.

## Проверки

TDD через согласованную публичную границу контроллера: native integration
с синтетическим provider и fixture удалённых эффектов; реальный project gate
с broker fixture запускает unittest в дочернем Python. Это не проверка
изоляции произвольного недоверенного кода.

Проверены ownership на закрытой Issue, изменённый/удалённый/дублированный
маркер, нестабильное чтение, runner admission, потеря обязательных tools/skill,
полнота policy, восстановление selection до intent, запрещённый merge,
смена head, отсутствие повторного proposal, PR body и переход к следующей Issue.

- Windows suite: 107 tests, 15 ожидаемых Linux-only skips; prerequisites,
  environment и repository docs PASS.
- Полный provider/native набор на `d18ab3e`: 342 PASS. После `556d672`
  дополнительные две регрессии policy/selection: 2 PASS; итоговый полный
  набор из 344 тестов проверяет CI PR (результат смотреть по точному head).
- Linux claim: 15 PASS после `556d672`. Первый локальный запуск этого
  целевого набора не имел mount `claim.py`; исправленная команда сохранила
  изолированный launcher, код ради ошибки окружения не менялся.
- Прежний publication process probe: PASS (lost response и ambiguous effect,
  по одному POST без дублей); engineering resume: 3 процесса PASS,
  8 synthetic model calls, 1 candidate write, 2 runner calls.
- Standards: 2 замечания исправлены; Spec: 3 исправлены, включая повторное
  замечание о составе обязательных skills. Security: 0; Business Logic:
  2 исправлены; Duplication: 1 исправлено. Все исправления прочитаны повторно
  независимыми reviewers. Открытых замечаний нет.

Матрица crash/clean workspace/two profiles — #48.

## Источники и ограничения

Context7, 01.12.2026, документация DeerFlow v2.2.0:
[middleware customization](https://github.com/bytedance/deer-flow/blob/v2.2.0/backend/CONTRIBUTING.md).
Фактический pinned factory проверяется native тестом: `middleware`, full
`state_schema` и SQLite checkpointer. Для схем guarded tools сверена
[документация LangChain](https://docs.langchain.com/oss/python/langchain/tools).

Live CodexChatModel, авторизация, Gateway, настоящие эффекты тестируемого
контроллера и ночная работа: **NOT_RUN**. Условная Issue-запись требует
реального атомарного guard; GitHub REST PATCH сам по себе его не доказывает.
Старые #30/#31/#32 не закрываются этой проверкой.
