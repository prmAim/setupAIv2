# Закреплённые инженерные навыки

Задача [#41](https://github.com/prmAim/setupAIv2/issues/41), часть
[спецификации #40](https://github.com/prmAim/setupAIv2/issues/40).
Это граница допуска и явной активации; выполнение инженерного процесса,
checkpoint и независимые роли подключаются последующими задачами #42–48.
Наличие этих файлов не означает живую приёмку CodexChatModel.

Применение навыков в native executor: [инженерный проход #42](EXECUTION.md).

## Происхождение и обновление

Снимок выбранных Matt Pocock skills от 01.12.2026: `implement`, `tdd`,
`code-review`, `codebase-design`, `pr`, `grill-with-docs`, `grilling`,
`domain-modeling`, `to-spec`, `to-tickets` вместе с локальными Markdown-ресурсами.
[manifest.json](manifest.json) содержит URL и путь исходника, установленный
folder hash, SHA256 исходных файлов и SHA256 поставляемых байтов.
Folder hash — запись установщика, а не обещание доступного Git commit.
Проверяемым закреплённым артефактом являются vendored bytes этого репозитория.
[MIT license](LICENSE) получена из `mattpocock/skills`, blob указан в manifest;
дополнительная атрибуция `pr` сохранена в его CREDITS.md.

Адаптации: LF, перенос `disable-model-invocation` в `manual_only` manifest
(native frontmatter v2.2.0 не принимает это поле), добавленный контракт
контроллера в SKILL.md. Исходные процессные инструкции сохранены.
Для обновления необходим обычный review/PR: проверить источник, лицензию,
транзитивные ресурсы и адаптации; пересчитать file SHA256, затем SHA256
точных байтов manifest в каждом профиле. Изменение профиля означает новое
решение владельца конфигурации, а не автоматическое доверие новой версии.
`.gitattributes` сохраняет LF на Windows и Linux.

## Граница исполнения

[`SkillSession`](../../../tools/deerflow_skills.py) принимает доверенный профиль
и список реально предоставленных инструментов. Вызывать `open` **до** claim
и создания модели. Bundle и профиль должны быть доступны только для чтения;
кандидат не может их редактировать. Не монтировать пользовательскую папку
skills, auth.json или другие credentials. Профиль не принимается из ответа LLM.

Используются штатные `LocalSkillStorage`, frontmatter validator и
`resolve_slash_skill` DeerFlow **v2.2.0**, upstream
`58fc5bd5b8e6ea46538e9481ba06ca2a46e14e2a`.
Это native discovery/slash resolution с выдачей полного текста и ресурсов
контроллеру; включение в реальный model request проверяется отдельно в #42.
Хеши, точный состав каталога, зависимости и инструменты проверяются при
допуске и повторно при активации. Внешние изменения запрещены read-only mount;
проверка хеша сама по себе не заменяет изоляцию файловой системы.

`actor='controller'` задаёт доверенный контроллер; LLM получает только
ограниченную роль `actor='model'`. `manual_only` скрывается из её каталога
и запрещается при активации. `allowed-tools` остаётся metadata и не выдаёт
права. Нельзя открывать модели обходной unrestricted filesystem tool:
политика активации не является системной ACL на чтение файлов.
Минимальный профиль `activation.json` требует `read_file` для этой
границы; это не полный набор полномочий будущего implementation runner.

## Офлайн-проверка

Команда контейнера и mounts — в
[DeerFlow workflow](../../../.github/workflows/deerflow-codex.yml).
Runtime запускается с `--network none`, read-only bundle `/bundle`, tools и
tests; без credentials. Тесты проверяют активацию, ресурсы, изменение профиля,
небезопасный namespace, manual-only, потерю обязательного skill/tool,
зависимости, изменённый digest, потерянный ресурс, shadowing и frontmatter.
Общий тестовый образ закреплён существующим build manifest проекта.
