# Критерии и readback Issue — #45

01.12.2026. [#45](https://github.com/prmAim/setupAIv2/issues/45), часть #40.
Новая граница включена в существующий `finish_cycle` после успешного main CI.
Нет второго PR publisher, очереди или неявного сетевого клиента.

## Контракт

[`IssueCloseout`](../../tools/cycle_closeout.py) принимает полную исходную цель,
доказательства по каждому критерию, доверенный remote и свежую проверку
владения/политики. Expected merge должен содержать номер Issue и digest этой
цели. Evidence — результат доверенной проверки критериев, не самооценка LLM;
каждый пункт содержит met, точный SHA, ссылки и конкретный остаток при false.
Полнота структуры не доказывает достоверность фактов: за них отвечает проверка
в общей сборке #47. Один зелёный CI не создаёт evidence автоматически.

```text
green main CI → bind goal + evidence → prepare summary
  → conditional criteria update → comment → close only if all proven
  → fresh Issue readback → closeout_confirmed
```

Для каждой записи сохраняется отдельный intent; remote receipt ищется до
повторного действия. Неизвестный результат останавливает проход без blind retry.
На resume цели, evidence и SHA должны совпадать. Сдвиг main сохраняется как
observed_main и требует новой сверки. Изменение критериев отказывает.

Частичный результат отмечает только подтверждённые пункты, сохраняет остальные
отметки/текст владельца и оставляет Issue OPEN. Комментарий перечисляет остаток,
PR, merge SHA и CI/evidence. Ручное снятие отметки после нашего обновления
блокирует close; ручное переоткрытие после close не закрывается старым receipt.
Read-only/отзыв права сохраняет подготовленный итог, но блокирует запись и
следующий переход, даже когда старый closeout уже имел подтверждение.

## Условная запись и ограничение GitHub

Remote обязан подтверждать `conditional_writes` и атомарно сверять переданный
guard (repository/Issue, версия, main SHA, revision критериев, state) до записи.
Кандидат не получает этот capability. Обычная последовательность read/PATCH
не удовлетворяет контракту. При отсутствии гарантии —
`conditional_write_unavailable`, ноль записей. Caller удерживает claim lock.

Context7 01.12.2026 подтвердил:
[GitHub conditional requests](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api)
не поддерживаются для unsafe методов, если endpoint не говорит обратное;
[Issue PATCH](https://docs.github.com/en/rest/issues/issues) такой гарантии
не заявляет. Live adapter здесь **не реализован и не принят**. SQLite fixture
доказывает controller contract, а не наличие CAS у GitHub. Перед #49 нужен
подтверждённый механизм безопасной записи; отсутствие его не обходится флагом.
Главная цель полного автономного цикла не сокращается.

## Проверки

- Host preflight PASS; Windows 93 tests PASS, 15 Linux-only skips.
- `verify_cycle_closeout`: PASS, 8 отдельных процессов, 4 crash-сценария:
  после criteria/comment/close и после terminal readback. В каждом 3 requests,
  3 effects, 1 comment. Remote и controller имеют разные SQLite-хранилища.
- TDD RED/GREEN: полный closeout; сохранение отметок при частичном результате;
  отозванное право после прежнего success; снятый владельцем пункт перед close.
- Негативные сценарии: неполное evidence, changed main/criteria, lost response,
  неопределённый эффект, конкурентная правка, manual reopen, read-only и отсутствие
  conditional-write capability. Внешний эффект не повторяется при неизвестном исходе.
- Полный provider suite: 336 PASS; environment/docs checks: PASS.
- Независимые Standards, Spec, Security, Business Logic, Duplication + Dead Code:
  по 0 подтверждённых находок. Remote CI и merge SHA фиксируются в PR при поставке.

Live model/auth/Gateway/services/GitHub-контроллер: NOT_RUN. Следующий этап #46 —
выбор и dispatch только после подтверждённого closeout/readback; пока данный
переход не выбирает работу. Общая native сборка и матрица #47–48 впереди.
