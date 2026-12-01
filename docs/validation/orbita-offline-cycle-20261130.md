# Офлайн-связка автономного цикла Orbita — 30.11.2026

Основание: [план, раздел 30.11.2026](../plans/deerflow-autonomous-cycle.md),
[CONTEXT](../../CONTEXT.md), [ADR-0001](../adr/0001-deerflow-runtime.md).
В начальной офлайн-проверке внешние публикации, живые вызовы модели, merge
и реальная очередь не запускались. Последующие отдельно разрешённые пилоты
описаны ниже; сводное состояние — [01.12.2026](project-status-20261201.md).

## Реализация

- База `fc8fcfd`; `draft.py`, `draft_github.py`, `project_gate.py`, `docker_gate.py`
  перенесены из `06f8512` без замены остального main. Добавлено чтение сохранённых
  артефактов Draft; расчёт Git tree поддерживает также mode 100755.
- `cycle_publication.publish_cycle` соединяет checkpoint DeerFlow с Draft.
  Проверяет идентичность run/repository/Issue и редакцию полной цели. Вызывающий
  контроллер обязан удерживать claim lock и предоставить проверку владения.
  Автоматической установки живых адаптеров нет.
- `Recovery` хранит неизменяемые исходные и проверенные пакеты: цель, ограничения,
  критерии, решения, файлы, Git modes и доказательства. Новый процесс восстанавливает их
  в пустой каталог. Изменение цели или дерева отзывает прежнюю проверку.
  Та же сериализованная цель передаётся native subagent DeerFlow.
- Журнал намерений Draft предшествует внешнему действию. Неоднозначное намерение
  не удаляется и автоматически не повторяется. В checkpoint сохраняется PR и
  следующий шаг либо причина остановки.
- `review_ready` проверяет независимое ревью и каждый обязательный CI именно
  актуального head; draft, старый SHA, красный или отсутствующий check запрещают
  merge. `reconcile_merge` сверяет эффект до отправки и после потери ответа.
  Живого merge-адаптера нет; его контракт требует conditional merge по head SHA.
- `finish_cycle` и транзакционная синтетическая очередь сохраняют этап,
  причину остановки, пустую очередь и однократное назначение следующей задачи.
  `dispatch_next` сверяет receipt отдельного идемпотентного получателя;
  авария после приёма не вызывает повторного запроса доставки.
  Это локальная очередь, не замена GitHub claim #29.

## Воспроизводимые доказательства

`python -B -m tools.verify_cycle_publication` запускается внутри закреплённого
DeerFlow backend из `infra/deerflow/images.json`, без внешней сети и credentials.
Используются настоящие DeerFlow factory, SQLite checkpoint и Draft/GitHubDrafts;
заменён только транспорт GitHub на loopback HTTP-сервис. Gate исполняет настоящие
fixture unittest, но его container/image identity синтетические и не являются
доказательством настоящего runner.

Для каждого сценария используются четыре новых процесса: pause (exit 73),
обрыв ответа и авария (75), resume после перезапуска (74), проверка checkpoint.

| Сценарий | POST создания | Созданных PR | Итог |
| --- | ---: | ---: | --- |
| PR создан, ответ потерян | 1 | 1 | `draft`, ссылка восстановлена, следующий шаг `review` |
| Ответ потерян, результат не найден | 1 | 0 | `write_unconfirmed`, остановка без повторной отправки |

После успешного resume отдельный чистый каталог содержит проверенную правку,
исходную полную цель и сохранённое доказательство. Повторное предложение правки
запрещено самим fixture. История чата для восстановления не используется.

`python -B -m tools.verify_cycle_completion`: пять процессов; авария после
принятого merge (76), до выбора следующей задачи (77), после назначения (78),
после приёма задания получателем (79), повторное восстановление. Результат:
**один merge-запрос, одно назначение, один запрос доставки, одно принятое задание**.
Дополнительные unittest проверяют неоднозначный merge, пустую очередь,
отзыв допуска, неполные проверки, недоступность сверки после merge и небезопасные
пути, включая `.GIT` и case-коллизии каталогов Windows.

`python -B -m tools.verify_cycle_delegation`: настоящий `SubagentExecutor`,
его сборка сообщений, middleware и отдельный event loop. На границе provider
подставлена синтетическая модель; она проверяет полную цель из Recovery, а native
executor получает также acceptance criteria. PASS, один synthetic model call,
parent chat отсутствует. Базовая `verify_deerflow_resume` также повторена:
Orbita/Fortune, шесть процессов, по одному синтетическому вызову, PASS.

Локальные журналы: `.scratch/cycle-tests/publication.json`, `completion.json`,
`unittest.log`, `linux-unittest.log`, `orbita-runner.json`. Они игнорируются Git.
Сводка фактических результатов сохранена также в отслеживаемом
[JSON-доказательстве](orbita-offline-cycle-20261130.json).
Windows: 47 тестов, PASS, 15 Linux-only пропусков. Linux: 36 тестов selection,
claim, recovery и runner, PASS без пропусков; использован существующий образ
`sha256:e65461e6afdf4480c4281d717e0e67c429d577bbe58665ecd84cf988555adae7`.
Попытки общего Linux-набора в двух образах выявили отсутствие Git либо
pydantic/dotenv; это ограничения тестовых образов. Общий набор пройден на Windows,
Linux-only проверки и изменённые модули — отдельно на Linux.
Компиляция изменённых Python-модулей и `git diff --check` пройдены.
CI дополнен четырьмя офлайн-пробами; его удалённый запуск в это поручение не входил.

## Независимое ревью

Навык `code-review`: отдельные Standards и Spec reviewers. Первое ревью выявило
потерю modes, Windows case-коллизии, несохранённую остановку при ошибке сверки,
отсутствие проверки приёма следующей задачи и native delegation. Исправления
и регрессии добавлены. Повторное ревью: Standards — 0 открытых замечаний,
Spec — 0; reviewers подтвердили закрытие по коду, сами повторно тесты не
воспроизвели из-за ограничений Windows sandbox. Прогоны выше выполнены основным
исполнителем. Это ревью офлайн-реализации, не допуск реального PR Orbita к merge.

## Runner Orbita

Проверен текущий локальный чистый commit Orbita
`81414767b80be77444675872aba1c34892d69b93`, полное Git-дерево
`d0173d848ac41fd4967e4f9b44c9377498f5ec59`, 608 файлов.
`export_tree` читает blobs по SHA, сохраняет executable modes и независимо
пересчитывает Git tree. Не читает неотслеживаемые файлы или рабочий `.env`.
Отслеживаемые `.codex` содержат ссылки на переменные/команды, без credentials;
hooks в runner не запускаются.

Образ: `sha256:60339a5f03c5ac76717f8641161e4bfa7ea581af2d720824add147a03621d59e`.
Изолированный runner получает только bundle через stdin, без bind mounts,
сокета Docker и кэшей владельца; root filesystem read-only, network none,
non-root, cap-drop ALL, no-new-privileges, лимиты памяти/CPU/PID/времени.
Временный каталог имеет exec: штатные тесты запускают синтетические executables.
stdout/stderr заданий сохраняются в ограниченном tmpfs; наружу выдаётся хвост
ошибки. После запуска удаляется только созданный контейнер.

- Проверка схемы Orbita: PASS.
- Штатные `test_dev_checks.py`: PASS.
- Первый `npm ci --offline --ignore-scripts`: FAIL, `ENOTCACHED`, TypeScript 5.9.3.
  Далее существующие artifact-кэши npm/Maven сняты readonly, без npmrc/settings.xml,
  и включены в отдельный dependency image; исходные cache volumes не менялись.
- `npm ci --offline`, typecheck, build с dependency image: PASS.
- Архитектурные Java-наборы (пять классов, 95 тестов, без пропусков) с
  `spotless:check test`: PASS. Итоговый `--scope build`: PASS,
  `tracked_inputs_unchanged=true`.
- Полный Maven verify: FAIL на PostgreSQL IT: Testcontainers не имеет Docker
  environment. Этот отказ не считается ошибкой бизнес-логики Orbita или PASS тестов.
  Полный runner **не готов**: нужна изолированная инфраструктура
  PostgreSQL/Testcontainers для полного verify. Существующий
  прототип DinD не включён автоматически: он использовал общие изменяемые кэши,
  writable checkout и egress, что не соответствует текущему офлайн-поручению.

Итоговый dependency image:
`sha256:4b2db988d264fe94d812ab5ecc67e49b66b382fc7a3266dbc05aa606e5738fb3`.
`tools/build_orbita_runner.py` использует stopped container (`--pull=never`),
копирует только npm/m2 и делает локальный image commit. Runner копирует кэши
из immutable image в свой tmpfs, не монтирует исходные volumes. Maven получает
явный `maven.repo.local`; XML Surefire/Failsafe проверяются на наличие,
выполненные тесты, ошибки и пропуски. Изменение tracked inputs при проверке
делает результат недопустимым. `--scope build` явно отделён от полного verify.

Первоначальная попытка Docker build не состоялась: несмотря на `--network=none`,
BuildKit трактовал image ID как имя и отправил запрос метаданных registry (429).
Сборщик заменён на локальные create/cp/commit без registry resolution. Поэтому
утверждение «вообще не было сетевых попыток» для всего поручения не делается;
все исполнения тестируемого кода проходили в `network=none`.

`verify_orbita_runner` на настоящих контейнерах: успешная команда PASS,
изменение tracked source отклонено, поток stdout сверх лимита отклонён,
отсутствие одного обязательного Java-класса при успешном соседнем отклонено.
Финальное ревью runner дополнительно исправило проверку полноты классов и
зависимость повторной сборки `--snapshot` от исходных volumes. Оба замечания
закрыты reviewers; открытых замечаний Standards/Spec нет.
Эксплуатационные команды и границы: [runner](../../infra/runner/README.md).

## Результат отдельного живого пилота 30.11.2026

После отдельного разрешения владельца и его входа в выделенный том Orbita
проведена проверка embedded DeerFlow с ManagedCodexChatModel, моделью
`gpt-6-luna` и образом `sha256:4d999f205909f4422f9ccb0e7cc1bf89cd83a36456bbd9ac44cfda8f716882cc`.
Первый процесс получил от модели один вызов локального инструмента
`fixture_value` и сохранил SQLite checkpoint на прерывании. Второй процесс
прочитал checkpoint, возобновил выполнение и получил от модели ответ с
синтетическим значением `ORBITA-42`. Оба процесса завершились с кодом 0.
Зафиксированы два модельных хода и одно выполнение инструмента.
Локальные артефакты — `.scratch/orbita-live-probe/probe.py` и
`.scratch/orbita-live-probe/result.json`. Отдельная приёмка Gateway restart,
полного runner и реальной Issue остаётся открытой.

## Условия согласованного пилота

Первый живой этап: **одна ограниченная проверка native CodexChatModel в отдельном
Orbita candidate-профиле DeerFlow**, без GitHub write-инструментов.

Цель — проверить фактическую совместимость подписки, tool call и checkpoint/resume.
Действия после отдельного разрешения: проверить уже подготовленную авторизацию
штатным способом, один небольшой model/tool probe, прервать и возобновить задачу,
сохранить обезличенные результаты и остановиться. Лимит: одна синтетическая задача,
не более двух model turns, 10 минут, без API-key fallback. При auth/network error,
неожиданном tool call или несовпадении восстановленной цели — остановка.
Рабочие Gateway/Orbita, торговые данные, публикация, merge и очередь не входят.

После этого и готовности PostgreSQL/Testcontainers runner: выбрать одну актуальную небольшую
Issue Orbita, закрепить её критерии/claim/base SHA и разрешить отдельный пилот
до одного draft PR. Текущий Python-only издатель не является готовым общим
издателем Java/TypeScript-дерева: расширение публикации полного проверенного
bundle и live claim handoff остаются отдельной интеграцией до такого запуска.
Номер реальной Issue здесь намеренно не выдуман из устаревшего состояния очереди.

Полный цикл и ночной режим не приняты. Подтверждены офлайн-восстановление публикации,
контекст/артефакты и синтетические механизмы SHA/merge/очереди; живые этапы остаются
за отдельным разрешением владельца и фактическими проверками.

Документация API получена через Context7: [LangGraph persistence](https://github.com/langchain-ai/langgraph),
[Docker изоляция](https://docs.docker.com/engine/containers/run/),
[DeerFlow subagents v2.2.0](https://github.com/bytedance/deer-flow/blob/v2.2.0/frontend/src/content/en/harness/subagents/delegation.mdx),
[Maven local repository](https://github.com/apache/maven).
