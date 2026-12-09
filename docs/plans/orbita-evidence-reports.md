# Отчёты доказательств кандидата Orbita #20

Контракт [#133](https://github.com/prmAim/setupAIv2/issues/133), часть
[#129](https://github.com/prmAim/setupAIv2/issues/129). Это обработка доказательств
до публикации и завершения Issue. Сам документ не разрешает модель, IT или пару.

## Вход и происхождение

После `it_passed` штатный `queue-packet launch` читает необязательный
`/operator/pair/evidence.json`. Это приватный вход оператора, вне дерева кандидата;
проверяются обычные owner/mode/no-symlink ограничения pair factory. Модель
не получает инструмента записи этого файла. Формат — JSON object:

| Поле | Контракт |
| --- | --- |
| `schema` | Целое `1` |
| `producer` | `orbita-simulator-postgres-v1`; операторский адаптер наблюдений имитатора и БД |
| `context` | Полная неизменённая копия `it.context` текущего результата: packet, claim/run, base/tree, команды, runner/engine images, skills и IT policy |
| `stage_report` | `fingerprint` полного отчёта последней (`full`) стадии из `it.checks.reports` |
| `reports` | Список измерений, не готовых оценок критериев |
| `history` | Объект исторических доказательств по имени observation; может быть пустым |

Каждый элемент `reports` содержит ровно `observation`, `source`, `data`, `urls`.
`source=postgresql` для сохранённых счёта/UUID; для остальных — `simulator`.
`urls` — непустой список HTTPS-ссылок на исходные доказательства. Дубликат имени,
неизвестное имя, чужой context, producer или digest стадии останавливают обработку.
Текущий допустимый IT-grant проверяется существующим маршрутом перед этой стадией.

Это новый контракт импорта подробных измерений. Существующий Maven summary
сам по себе таких измерений не экспортирует и в этот формат не преобразуется.
Доверенный операторский источник должен предоставить фактические наблюдения;
отсутствие файла либо отдельного наблюдения даёт `partial`. Тестовые JSON-измерения
не являются живыми отчётами Orbita. Формат допускает их использование только как
офлайн-доказательства работы обработчиков. Файл не является разрешением запуска.

## Поля измерений и правила

Денежные числа — целые или десятичные строки (до 18 цифр целой части и 9 дробных),
без float/NaN/Infinity. Счётчики и время сценария — неотрицательные целые,
boolean не считается числом. Неизвестное поле не заменяет обязательное измерение.
Пропуск обязательного поля, неправильный тип или противоречие дают неподтверждённое
наблюдение; модель не может заменить этот результат своим одобрением.

| Observation | Поля `data` и правило оценки |
| --- | --- |
| `resource_windows` | `assessment_at`, `resources_at`, `sent_at`, `max_age`: обе отметки не позже отправки и не старше положительного окна сценария |
| `own_settlement_cash` | `currency=RUB`, `own>=0`, `borrowed>0`, `available=own`: сценарий исключения заёмных денег |
| `fees_for_volume` | `price>0`, целые `lots>0`, `lot_size>0`, `0<rate<1`; `fee=price*lots*lot_size*rate`, точная десятичная арифметика |
| `mandatory_reserve` | `0<reserve<=cash`, `available=cash-reserve` |
| `available_securities` | Целые `0<blocked<=total`, `available=total-blocked` |
| `incomplete_stale_no_send` | `incomplete_posts=0` и `stale_posts=0`, независимые счётчики двух отрицательных сценариев |
| `no_fixture_tariff` | `origin=fixture`, `real_tariff=null`; тестовая ставка не становится реальным тарифом |
| `direction_instrument_lots_limit` | `intent` и наблюдаемый `request` равны по `direction` (BUY/SELL), `instrument`, положительным `lots` и `limit` |
| `price_step_boundary` | `step>0`; `buy_input`, `sell_input` положительны и не кратны шагу; `buy_limit` округлён вниз, `sell_limit` вверх по шагу |
| `a191_buy_sell` | `pair=CNY/RUB`, `position_source=GetPositions.money`; непустой `currency_uid=buy_uid=sell_uid`; `buy_posts=sell_posts=1` |
| `follower_read_only` | `reads>0`, `posts=cancels=0` для счёта автоследования |
| `lost_post_one_send` | `response_lost=true`, `post_count=restart_post_count=1`; второй счётчик накопительный, после восстановления |
| `saved_account_uuid_request` | `saved_account=queried_account`; `saved_uuid=queried_uuid` валидного UUID-формата; `order_id_type=ORDER_ID_TYPE_REQUEST` |
| `response_identity_stages` | `account_mismatch_accepted`, `request_mismatch_accepted`, `instrument_mismatch_accepted`, `invalid_stage_accepted` равны false; `matched_stage_accepted=true` |
| `lots_stream_units` | Положительные `stage_lots`, `lot_size>1`; `stream_units=compared_units=stage_lots*lot_size` |
| `partial_cancel_reject_unknown` | Наблюдаемые исходы `partial=partial`, `cancel=cancelled`, `reject=rejected`, `missing=unknown` |

Эти сценарии проверяет `tools/orbita_pair_observations.py`; бизнес-смысл и достаточность
наблюдений дополнительно проверяет независимая роль. Числа сценария, в частности
`max_age`, не задают новую торговую политику: источник обязан связать их с проверенным
кодом и командой, reviewer получает это дерево целиком. Общий GREEN и XML
не заполняют ни одну строку таблицы.

## История и границы заключения

Используется прежний контракт `historical_applicability`: repository, issue,
criterion, observation, tree, status, scope, urls, coverage_complete и inputs
из групп code/dependencies/tests. Для нового pair-маршрута объединение групп
должно точно покрывать **все** пути закреплённого кандидата без повторов. Это
консервативная проверка полноты: даже изменение документа может потребовать
нового доказательства. Каждый SHA-256 сравнивается с текущими байтами; пропуск,
лишний путь или неизвестность дают `unknown`, различие — `changed`.

Прежние ссылки принятия, включая A191, сохраняются независимо от применимости.
Актуальный FAIL имеет приоритет над применимой историей. Частичный результат
содержит остаток по каждому критерию. Отдельный `limitations` всегда сохраняет
неподтверждённость реального тарифа и внешней квалификации HALTED/SELL. Он остаётся
и при достаточности стендовых наблюдений; `evidence_ready` не означает живую приёмку.

## Независимый reviewer и восстановление

При достаточных observations/history создаётся отдельный native `review-result`
с активированным code-review. Он получает полные файлы кандидата, исходные отчёты,
историю, матрицу, расчёт критериев и `evidence_digest`. Инструментов изменения
кандидата, IT, GitHub и завершения у этой роли нет. Каждый HTTP-ход проходит
обычную проверку pair-разрешения; платного API fallback нет.

Ответ содержит ровно `approved` (boolean), `binding` (evidence digest), `tree`
и `findings` (пустой список для допуска). Другая привязка, неизвестный ответ,
findings или утрата ответа дают сохраняемый stop. Доказательства записываются
до обращения, намерение — до I/O. Квитанция содержит отдельный reviewer ID и
digest навыка. Новый вход читает прежнюю квитанцию; смена доказательств для уже
проверенного дерева не переносит approval и не вызывает повтор.

После потери процесса неизвестный reviewer проверяется до коррекций или модели.
Успешное состояние — `evidence_ready`, неполнота — `partial`, небезопасная
неопределённость — `stopped`. CLI возвращает 0 для `evidence_ready`, 1 для
partial/stop. Publication, closeout и handoff остаются закрытыми в любом исходе.
