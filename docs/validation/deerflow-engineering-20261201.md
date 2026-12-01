# Инженерный проход DeerFlow — #42

Дата: 01.12.2026. База `main@c441011`.
Задача [#42](https://github.com/prmAim/setupAIv2/issues/42).
[Контракт и команда через workflow](../../infra/deerflow/engineering-skills/EXECUTION.md).

## Результат

Синтетическая задача проходит native executor DeerFlow: план по критерию,
падающий арифметический unittest, правку implement/TDD, успешный runner,
два независимых параллельных reviewer и подготовку описания через `pr`.
Каждая роль получает полный текст активированного навыка; артефакты связывают
роль, bundle digest, критерий и конкретный кандидатный SHA.

Выполняется настоящий `project_gate`; fixture заменяет внешний Docker broker,
запускает фиксированный unittest дочерним Python внутри общего offline Docker.
Native executor, middleware, tool dispatcher и сборка сообщений не подменяются.
Синтетическая модель заменяет provider. Это не оценка качества живой модели.

## Проверки

- Docker pytest: **329 passed**, включая 16 случаев #42.
- Windows unittest: **65 tests, 15 Linux-only skipped**.
- Host prerequisites, docs и diff check: PASS.
- RED→GREEN: native role, запрещённые writer/merge, инженерный проход,
  лимит исправлений, обязательные инструменты, явная активация TDD,
  две параллельные оси, новое закрепление профиля, формат плана и PR.
- Безвредные writer/merge markers при запросах reviewer остаются пустыми.
- Изменённый/отключённый навык блокирует создание модели.
- Неполный план и неверный PR template не дают `next_action=publish`.

## Независимое ревью

- Standards: 1 P2 — недостаточная валидация plan; исправлен, пять негативных
  случаев RED→GREEN. Замечание-суждение о смешении кандидатного и PR допуска
  исправлено извлечением общего `checks_ready` без фиктивного PR observation.
- Spec: 2 P2 — обязательный read capability reviewer и доказательство применения
  шаблона `pr`; исправлены, подтверждены повторным ревью.
- Security: 0 замечаний.
- Business Logic: 0 замечаний.
- Duplication + Dead Code: 0 замечаний.

Ревью статическое отдельными агентами; тесты — отдельные запуски.
Квитанция поставки, merge SHA и оба push workflow на нём публикуются в PR.

## Граница

Publisher не дублируется: результат предназначен для существующего
`publish_cycle` / `Draft`, общая сборка — #47. Кандидатный review не даёт
разрешения merge; опубликованный SHA проверяется отдельно по #31.
Checkpoint/resume и ожидание человека — следующая #43.
Live CodexChatModel/auth, Gateway, сервисы, реальные GitHub-эффекты контроллера
и ночная автономия: NOT_RUN. Допуск #49–51 остаётся отдельным.
