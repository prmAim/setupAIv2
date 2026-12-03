# План реализации автономного цикла на DeerFlow

Статус: согласован владельцем 27.11.2026; 30.11 подтверждён ограниченный
model/tool/resume, полный автономный цикл ещё не принят. Актуальная сводка ниже.

## Текущий следующий шаг — после офлайн-поставки #48

01.12.2026 офлайн-задачи #41–48 завершены: [PR #59](https://github.com/prmAim/setupAIv2/pull/59),
main `67197966f64f7b66f1c977fc21f8486038b00711`, оба push-CI успешны;
[квитанция #48](https://github.com/prmAim/setupAIv2/issues/48#issuecomment-7317163859).
Общий контроллер, post-merge CI, closeout/readback, next task и инженерные
навыки уже реализованы и проверены офлайн. Повторно реализовывать их не требуется.

По решению владельца [#30](https://github.com/prmAim/setupAIv2/issues/30)
закрыта как заменённая DeerFlow + CodexChatModel и общим контроллером,
а не как успешная приёмка прежнего SIWC. Её оставшаяся живая приёмка явно
перенесена в [#49](https://github.com/prmAim/setupAIv2/issues/49).
SIWC canary, обращение в Support по прежнему маршруту и слияние всего PR #35
не являются зависимостями нового решения. Сохранённые claim/runner/publication
проверки переиспользуются; новая реализация этих компонентов не требуется.

Следующая работа — подготовка и отдельный допуск #49, затем #50–51.
Владелец согласовал [контракт завершения Issue](https://github.com/prmAim/setupAIv2/issues/40#issuecomment-7340957145):
один аккаунт, журнал намерений, один итоговый комментарий, проверки до и
после записи и остановка при конфликте. [PR #64](https://github.com/prmAim/setupAIv2/pull/64)
слит в main. Оба push-workflow прошли на точном SHA `6d27c0c`;
[квитанция и статус #49](https://github.com/prmAim/setupAIv2/issues/49#issuecomment-7343694574).
Офлайн-сборка одного пилота Orbita принята по [#70](https://github.com/prmAim/setupAIv2/issues/70#issuecomment-7373275948).
Рабочий тикет — [Orbita #64](https://github.com/prmAim/orbita/issues/64). Для живого #49
остаются рабочие зависимости и отдельный допуск.
[Пакет подготовки #49–51](deerflow-live-acceptance-49.md) перечисляет условия
допуска и оставшиеся доказательства. Живой запуск требует отдельного разрешения.
По следующему решению владельца #11 закрыта как выполненная, #1/#27/#31/#32
и PR #35 — как заменённые. История и ветка PR #35 сохранены;
[квитанция и readback](../validation/issue-closure-20261201.md).
Актуальная спецификация — #40, оставшаяся приёмка — #49 → #50 → #51.
#10 остаётся отдельным открытым benchmark, не новым блокером #49.
[Предшествующая ревизия](../validation/issue-audit-20261201.md) сохранена как история решения.

## Проверяемая область плана

Ниже перечислены только задачи текущего перехода и заменённые ими источники.
GitHub хранит фактические статусы и критерии; этот блок задаёт ожидаемые роли.
`next` — следующий этап; `active` — действующая спецификация или последующая
работа; `separate` — отдельная задача вне этой цепочки. `completed` требует
выполнения, `superseded` — закрытия как заменённой и ссылок на преемников.
Для PR замена означает закрытие без merge. Ссылки `successors` указывают,
где продолжать работу, и сами по себе не доказывают перенос всех критериев.
Порядок остаётся #49 → #50 → #51; #10 не становится его блокером.

```tracker-plan
[
  {
    "number": 40,
    "kind": "issue",
    "role": "active",
    "successors": []
  },
  {
    "number": 49,
    "kind": "issue",
    "role": "next",
    "successors": []
  },
  {
    "number": 50,
    "kind": "issue",
    "role": "active",
    "successors": []
  },
  {
    "number": 51,
    "kind": "issue",
    "role": "active",
    "successors": []
  },
  {
    "number": 10,
    "kind": "issue",
    "role": "separate",
    "successors": []
  },
  {
    "number": 11,
    "kind": "issue",
    "role": "completed",
    "successors": []
  },
  {
    "number": 1,
    "kind": "issue",
    "role": "superseded",
    "successors": [
      40
    ]
  },
  {
    "number": 27,
    "kind": "issue",
    "role": "superseded",
    "successors": [
      40
    ]
  },
  {
    "number": 30,
    "kind": "issue",
    "role": "superseded",
    "successors": [
      49
    ]
  },
  {
    "number": 31,
    "kind": "issue",
    "role": "superseded",
    "successors": [
      49
    ]
  },
  {
    "number": 32,
    "kind": "issue",
    "role": "superseded",
    "successors": [
      49,
      51
    ]
  },
  {
    "number": 35,
    "kind": "pr",
    "role": "superseded",
    "successors": [
      49
    ]
  }
]
```

Проверка и ограничения описаны в [порядке верификации](../agents/verification.md).
[Исторические этапы и точки передачи](../validation/deerflow-handoff-history-20261127.md)
сохранены отдельно. История не определяет текущую очередь или разрешения.
