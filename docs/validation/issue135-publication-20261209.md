# #135: публикация и завершение изменённой #20

Область: [#135](https://github.com/prmAim/setupAIv2/issues/135), часть
[согласованной спецификации #129](https://github.com/prmAim/setupAIv2/issues/129).
Разрешены реализация, офлайн-проверки, независимые ревью и PR/CI setupAIv2.
Merge требует отдельного решения владельца. Живые модель, IT, grant, эффекты
Orbita и ночь — NOT_RUN и не разрешены.

## Реализация

Штатный вход пары передаёт изменённую #20 в существующие QueuePublicationProfile,
GitHubDrafts и Draft. Профиль ограничивает файлы и исходную базу; publisher
проверяет дерево, родителей и детерминированный head кандидата. Намерения
создания ветки/PR сохраняются до отправки. Подтверждённая публикация хранится
отдельно от кандидата, поэтому restart не требует повторной модели или IT.

Отдельный PairPublishedPR проверяет repository, Issue, run/branch, автора,
head/tree и base. Он использует общий OrbitaMergeGate и новую независимую
роль review-published. Старый PublishedOrbitaPR остаётся ограниченным #64.
Findings, незавершённые обсуждения, неверный CI, изменение базы и отзыв
допуска блокируют merge. После собственного intent readback проверяет
автора merge, двух родителей и точное проверенное дерево.

MainCI/TimedCI проверяют оба обязательных push-workflow точного merge SHA.
Общее окно PR/main CI — 1800 секунд, окно задачи — 5400 секунд; журнал
сохраняет расход при восстановлении. Общий closeout из #134 записывает
comment-report-v1 и подтверждает CLOSED/COMPLETED. Исход `merged` сохраняет
`merge_commit`; `no_changes` сохраняет `verified_main`. Handoff #21 закрыт.

## TDD и граница проверки

Согласованный seam #129: штатный оператор/CLI, настоящие admission, профили,
native роли, journal, publisher, PR gate, CI и closeout. Подменены только
внешние HTTP/model transports, runner и часы. Процессные пробы завершают
процесс после внешней записи и восстанавливаются с тем же SQLite и состоянием
синтетического сервиса.

RED → GREEN: отсутствующий вызов publisher; `evidence_ready` вместо завершения
изменённой задачи; отсутствие publication transport в default CLI factory.
Все контейнерные тесты используют закреплённый локальный образ, сеть none,
read-only архив исходников и tmpfs, без credentials и рабочего состояния сервисов.

Контракт условного merge сверён через Context7 с
[GitHub REST API](https://docs.github.com/en/rest/pulls/pulls): запрос передаёт
точный `sha` и `merge_method=merge`, затем выполняется независимый readback.

Дополнительные RED → GREEN: потерянный ответ close после merge; неверный
`parent_date` базового коммита; неверный SHA ответа создания commit.
Последние два сценария запрещают даже попытку create-ref/create-PR.
Процессные пробы PR/merge/comment/close подтвердили отсутствие повторных эффектов.
Проверены 1799/1800 секунд CI, общий расход PR 900 + main 899/900 секунд,
5400 секунд задачи, неверный post-merge SHA, отсутствующий/упавший workflow.

Host suite: 292 tests, OK, skipped=22 (Linux-only). Prerequisites и environment
прошли после штатного разрешённого запуска: исходный sandbox не позволил
дочерний Python/TEMP. Repository docs, структура плана и неатомарный GitHub
readback — PASS. Полный Linux provider suite и CI точного PR head записываются
в квитанцию PR; локальные пробы не заменяют remote CI и живую приёмку.

Новый набор публикации на коде 8559c60: 27 passed. Полный локальный набор
выявил устаревшее ожидание существующего runtime-теста: он требовал остановку
при полных доказательствах, которую заменяет #135. Его admission/broker-сценарий
сохраняет проверки partial evidence, отзыва допуска и restart; полный переход
по-прежнему проверяет новый default CLI test. После обновления runtime suite:
7 passed. Общий GitHub closeout adapter: 6 tests, OK.

## Standards

Независимое read-only ревью 8e1c7ed: 0 findings. Общие publisher/gate/closeout
переиспользованы, модули и тесты размещены по принятым границам.

## Spec

Независимое read-only ревью 8e1c7ed и delta 8559c60: 0 открытых findings
по шести критериям #135. Handoff остаётся отдельной стадией.

## Security

Независимое read-only ревью 8e1c7ed и delta 8559c60: 0 findings.
Проверены scope маршрутов, повторный допуск, PR/merge identity и журнал intent.

## Business Logic

Ревью 8e1c7ed нашло P2: равенство head кандидата проверялось после публикации.
В 8559c60 предсказанный head проверяется по дате родителя до создания Git objects,
SHA ответа commit — до создания ref/PR. Два регрессионных теста: RED → GREEN,
2 passed. Повторное независимое ревью подтвердило закрытие P2, новых findings нет.

## Duplication + Dead Code

Независимое read-only ревью 8e1c7ed: 0 findings. Все новые интерфейсы имеют
вызывающий код; отдельный читатель пары сохраняет фиксированную область #64.

Все пять осей проверены отдельными агентами; их собственные тесты — NOT_RUN.
Результаты исполнения выше получены основным агентом. Merge и закрытие #135
этим отчётом не заявлены.
