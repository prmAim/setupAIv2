# Восстановление инженерных фаз — #43

01.12.2026. Часть [спецификации #40](https://github.com/prmAim/setupAIv2/issues/40).
Граница: native DeerFlow 2.2.0, закреплённый bundle, существующий Recovery.
Живая модель, Gateway и внешние действия контроллера: NOT_RUN.

## Поведение

- Сохранение intent и результата каждой роли, snapshot и runner; повторный resume
  использует сохранённые результаты. Неопределённый исход блокирует повтор.
- Цель, профиль, bundle, артефакты и решения сохраняются без зависимости от чата.
  Изменение допуска сохраняет прежние эффекты, но останавливает проход.
- Clarify/spec/tickets активируют закреплённые навыки и зависимости. Решения
  владельца имеют scope; отсутствующее решение сохраняется как `human_required`.
  Ожидание не выдаёт PASS и не допускает зависимую работу.
- Версия checkpoint проверяется без сброса данных; отключённый native skill
  отказывает даже при наличии ранее успешного результата.

## Проверки

TDD: отсутствие `prepare_planning` дало три ImportError; после реализации три
native planning-сценария прошли. Регрессия отключённого skill сначала принимала
сохранённый результат; повторная проверка допуска закрыла обход.

- Host preflight: PASS.
- Windows unittest: 74 tests, PASS, 15 Linux-only skips.
- Полный DeerFlow provider suite: 336 tests, PASS; после правок code-review
  затронутые native resume tests: 7 PASS.
- `verify_engineering_resume`: PASS, 3 процесса; 8 синтетических вызовов child
  model, одна запись кандидата, два runner-вызова, два чтения reviewers.
  Первый процесс уничтожен после подтверждённого implementation, второй —
  после terminal native checkpoint. Третий проверяет readback и отсутствие дублей.

Runner использует реальный project_gate, но внешний Docker broker заменён
fixture с настоящим арифметическим unittest. Это не живая приёмка проекта.
Remote CI и точный merge SHA фиксируются при поставке в PR;
незавершённые проверки не считаются PASS.

## Независимое ревью

Standards: malformed JSON теперь сохраняет диагностическую остановку;
переходы состояния инкапсулированы. Spec: все вопросы сохраняются до ожидания,
ответ на первый не снимает остальные блокировки. Обе находки закрыты.

Security: 0 находок. Business Logic: решения передаются с scope и текстом
вопроса, одноимённый ответ другой области больше не подменяет требуемый.
Duplication + Dead Code: недостижимая проверка pending удалена. Все замечания
закрыты повторным независимым просмотром. Регрессии воспроизведены RED/GREEN.

## Документация API и ограничения

Context7 и pinned upstream проверены 01.12.2026:
[DeerFlow delegation](https://github.com/bytedance/deer-flow/blob/v2.2.0/frontend/src/content/en/harness/subagents/delegation.mdx),
[LangChain custom middleware](https://docs.langchain.com/oss/python/langchain/middleware/custom).
Native lead использует before_model hook и SqliteSaver; child — SubagentExecutor.
Операционный контракт: [EXECUTION.md](../../infra/deerflow/engineering-skills/EXECUTION.md).

Сборщик удерживает claim lock; состояние не является авторизацией. Общая сборка
полного контроллера относится к #47, общий crash-набор — к #48. После #43
следует #44: merge → CI точного SHA в main. Live #49–51 требуют допуска владельца.
