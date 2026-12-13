# МАС управления 3D-печатью

Лабораторные работы по курсу «Теория многоагентных систем».
Якименко Никита Валерьевич, Б24-517.

Событийная модель лаборатории 3D-печати: диспетчер `D`, агент учёта материала `M`
и принтеры `P1`–`P3` обмениваются сообщениями через моделируемую среду.
Нужен только Python 3.10+, сторонних библиотек нет.

## Запуск

```
python run.py scenarios/base.json                    # централизованная диспетчеризация
python run.py scenarios/base.json --mode cnp         # контрактная сеть
python run.py scenarios/shortage.json --policy deadline
python run.py scenarios/faults.json -v --trace trace.jsonl
python -m unittest discover tests
```

`-v` печатает все сообщения по ходу прогона, `--trace` сохраняет журнал в jsonl.

## Структура

| файл | что внутри |
|---|---|
| `mas/env.py` | среда: модельное время, очередь событий, доставка сообщений только по рёбрам графа, задержка и потери, оператор |
| `mas/messages.py` | формат сообщения и перформативы |
| `mas/dispatcher.py` | агент D: очередь, выбор принтера, контрактная сеть, тайм-ауты, эскалация |
| `mas/printer.py` | агент P_i: проверка назначения, печать, сбои |
| `mas/material.py` | агент M: резервы, списание, освобождение, пополнение |
| `mas/metrics.py` | проверка инвариантов И1–И4 и показатели J1–J4 |
| `mas/system.py` | сборка системы из сценария |
| `scenarios/` | входные сценарии |

## Сценарий

JSON с параметрами среды (`delay`, `loss`, `seed`, `timeout_margin`, `max_queries`,
`operator_delay`, `poll_interval`), списком принтеров, запасом пластика, заявками
`(id, t0, deadline, size, material, mass, time, cls)` и внешними событиями:

- `replenish` — пополнение запаса;
- `fail` — сбой текущей печати на принтере;
- `down` — принтер недоступен `duration` минут;
- `silent` — агент принтера перестаёт отвечать.

## Работа № 2: сравнение механизмов распределения

```
python experiments.py              # все серии (40 зёрен), results/lab2.json и лог
python experiments.py --seeds 10 --only load scale
python plots.py                    # графики results/fig_*.png
```

Сравниваются `central` (диспетчеризация по последним статусам) и `cnp` (контрактная сеть)
на одинаковых сгенерированных потоках заявок. Серии: нагрузка, число принтеров, потери
сообщений, задержка доставки, неточный каталог диспетчера (`actual_speed` принтера
отличается от паспортной `speed`), порядок обслуживания очереди. Сравнение парное по зёрнам,
в `results/lab2.json` для каждой точки — средние, 95 % ДИ и разности `cnp - central`.

## Работа № 3: переговоры и разрешение конфликтов

```
python run.py scenarios/shortage.json --conflict negotiation -v
python run.py scenarios/conflict_egoist.json --conflict negotiation --no-sanctions
python run.py scenarios/conflict_egoist.json --conflict negotiation
python run.py scenarios/conflict_printer.json --mode cnp --cnp-parallel
python experiments_lab3.py              # все серии (40 зёрен), results/lab3.json и лог
python plots_lab3.py                    # графики results/lab3_fig_*.png
```

Новые модули:
- `mas/client.py` — агенты-представители классов заявок `C_r` (кооперативная и эгоистичная стратегии, раунды уступок с дисконтированием);
- `mas/negotiation.py` — байесовская бета-репутация `E_r`, кредиты уступок, репутационные санкции, эгалитарный арбитраж и арбитраж Нэша;
- параллельный режим CNP (`--cnp-parallel`) с арбитражем конфликтов за один принтер.

## Работа № 4: диверсионный анализ и оценка надёжности

```
python run.py scenarios/sabotage_d1_false_msg.json --mode cnp            # до защиты
python run.py scenarios/sabotage_d1_false_msg.json --mode cnp --defense  # после защиты
python run.py scenarios/sabotage_d6_outage.json --defense -v --trace trace.jsonl
python experiments_lab4.py              # D1–D8 + стохастические серии (40 зёрен)
python plots_lab4.py                    # графики results/lab4_fig_*.png
python -m unittest discover tests       # все автотесты (ЛР1–ЛР4)
```

Новые модули:
- `mas/sabotage.py` — инжектор диверсионных событий (ложные предложения CFP, ложный статус `free`, подмена цели `rogue_accept`, подделка полномочий, циклическая передача, противоречивые указания, отказ `M` и `D`, вредоносные входные данные);
- `mas/security.py` — защитные ограничения (`--defense`): превентивный контроль среды до запуска печати, HMAC-подписи полномочий и резервов, проверка заявок и белый список действий, проверка правдоподобности CFP, байесовская репутация принтеров с карантином, лимит попыток, увеличение интервала повторов к `M` и протокол сверки состояния после отказа `D`.
