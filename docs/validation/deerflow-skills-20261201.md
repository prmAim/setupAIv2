# Закреплённые навыки DeerFlow — #41

Дата: 01.12.2026. База: `main@3103c9a`.
Задача [#41](https://github.com/prmAim/setupAIv2/issues/41),
контракт и происхождение:
[engineering-skills](../../infra/deerflow/engineering-skills/README.md).

## Подтверждённая граница

Профиль → проверка закреплённых байтов/зависимостей/tools → native catalog
DeerFlow v2.2.0 → явная slash-активация → тело навыка и локальные ресурсы.
Тесты не вызывают модель, claim, авторизацию и GitHub. Контейнер работает
без сети, с read-only mounts, без пользовательской папки skills/credentials.

## Проверки

- Host prerequisites: PASS. Windows unittest: 65 tests, 15 Linux-only skipped.
- Общий Docker pytest: 313 passed, включая 12 проверок нового seam.
- Repository docs: 0 errors; `git diff --check`: PASS.
- TDD: отсутствие модуля — RED; positive activation — GREEN.
  Смена нестандартного профиля, небезопасный container namespace и pinned
  public/custom shadow каждый воспроизведены RED, затем GREEN.
- Регрессии: изменённые байты, пропавший ресурс/skill/tool/dependency,
  несовместимое frontmatter, manual-only, отсутствие выдачи новых tools.

Общий запуск сначала обнаружил перекрытие PYTHONPATH провайдера настройкой
тестов; workflow исправлен, итоговый общий набор прошёл.

## Ревью

- Standards: 0 замечаний.
- Spec: 1 P2 — native дедупликация скрывала закреплённый shadow.
  Исправлен запретом пакетов вне `skills/custom/<manifest-name>`;
  независимая повторная проверка закрыла замечание.
- Security: 0 замечаний.
- Business Logic: 0 замечаний.
- Duplication + Dead Code: 0 замечаний.

Ревью выполняли отдельные агенты. Ревью статическое; результаты тестов —
отдельные запуски основного исполнителя. Квитанция удалённого CI, merge SHA
и CI этого SHA публикуется в PR после доставки, не считается локальным PASS.

## Следующий шаг и ограничения

#42: применить эти навыки в native executor к синтетическому инженерному
проходу, проверить права reviewer и привязку доказательств к head SHA.
#43 — восстановление и человеческие решения; #44–48 — общий контроллер.
Пока проверена только граница #41. Live CodexChatModel, сервисы, ночной цикл,
действия реального контроллера в GitHub: NOT_RUN. Допуск #49–51 отдельный.
