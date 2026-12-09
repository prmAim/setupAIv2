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

Результаты полного набора проверок и независимых ревью будут добавлены перед PR.
