# Пересчёт эталонов: батч по активным вызовам

Эталоны пересчитаны осознанно после перехода на предельный батч `b_lim`
(ограничения по памяти, prefill, частоте сессий и SLA) вместо подбора по `BS_max`.

Три исходных эталона не содержат пропускной способности памяти GPU, поэтому они остаются
в статусе `incomplete_data` и считаются только по вычислениям. Старая модель в них давала
ρ_pf = 3,7–6,0 (больше 1, то есть вход противоречив) и поднимала батч до `BS_max`.
Новая модель ограничивает батч значением ρ_pf^max = 0,85, частотой сессий и SLA.
Таблицы трёх сценариев ниже посчитаны при η_TP = 1. В зафиксированных файлах
коэффициент не задан, поэтому для TP-группы больше одного GPU берётся 0,5;
итог этого сочетания — в конце документа.

Удалены ключи: `iteration_count`, `iteration_status`, `servers_trajectory`,
`servers_before_sla_fit`, `sla_fit_status`. Добавлены: `status_flags`, `b_lim`,
`b_lim_constraint`, `batch_limits`, `delta`, `servers_unconstrained`, `servers_cap`,
`r_max`, `eta_tp_bw_used`, `state_calc`, `state_nom` и др.

## baseline_small

| Поле | Было | Стало |
|---|---|---|
| servers_by_compute | 1 | 2 |
| servers_final | 2 | 2 |
| BS_real | 50 | 0,7617 |
| b_lim | — | 1,132 |
| Cmodel_rps | 11,91 | 1,25 |
| th_server_comp | 47,63 | 7,109 |
| th_decode | 67,19 | 1907 |
| rho_pf | 5,694 | 0,5978 |
| ttft_analyt | 0,5191 | 0,8602 |
| e2e_latency_load / for_sla | 4,199 | 0,9908 |
| session_load_q | 0,105 | 0,0248 |

## high_load_enterprise

| Поле | Было | Стало |
|---|---|---|
| servers_by_compute | 6 | 36 |
| servers_final | 22 | 36 |
| BS_real | 57 | 1,115 |
| b_lim | — | 1,117 |
| Cmodel_rps | 6,157 | 0,8681 |
| th_server_comp | 12,31 | 1,739 |
| th_decode | 48,31 | 1302 |
| rho_pf | 6,019 | 0,8485 |
| ttft_analyt | 1,024 | 3,743 |
| e2e_latency_load / for_sla | 9,258 | 4,049 |
| session_load_q | 0,2314 | 0,1012 |

## long_context_compute_bound

| Поле | Было | Стало |
|---|---|---|
| servers_by_compute | 2 | 8 |
| servers_final | 2 | 8 |
| BS_real | 169 | 1,266 |
| b_lim | — | 1,38 |
| Cmodel_rps | 6,441 | 1,371 |
| th_server_comp | 12,88 | 2,934 |
| th_decode | 50,67 | 3778 |
| rho_pf | 3,732 | 0,7945 |
| ttft_analyt | 0,6252 | 1,726 |
| e2e_latency_load / for_sla | 26,24 | 2,069 |
| session_load_q | 0,8527 | 0,0673 |

Значения `th_decode` в этих трёх эталонах завышены, потому что нет данных о пропускной
способности памяти GPU (данные неполные).

## Новые эталоны `*_bw`

Те же сценарии с пропускной способностью GPU (2039 / 2039 / 3350 ГБ/с) и η_TP^bw = 0,8.
При η_TP = 1,0 это основной эталон новой методики: **2 / 38 / 34**, статус ok.
По таблице NVLink (без явного η_TP^bw, η_TP = 1,0) — **2 / 41 / 49**, статус ok.

| Эталон | Серверов при η_TP = 1 | Ограничивающий фактор |
|---|---|---|
| baseline_small_bw | 2 | prefill (b_lim 26,78) |
| high_load_enterprise_bw | 38 | prefill (b_lim 25,62; по потоку 49) |
| long_context_compute_bound_bw | 34 | частота сессий (b_lim 9,61; δ 0,2138; Servers_cap = 34) |

Во входах эталонов η_TP не задан, а `gpu_id` — `fixture-gpu` без типа связи.
Неизвестный интерконнект берёт η_TP = 1,0 и, если η_TP^bw тоже не задан, η_TP^bw = 1,0.
Результат помечается `incomplete_data`. Колонка NVLink для неизвестной связи не используется.

При η_mem = 0,50 (значение по умолчанию) и явной η_TP^bw = 0,8 число серверов
**2 / 36 / 13**, статус `incomplete_data`, потому что тип связи не задан.
Таблица NVLink при η_TP = 1,0 даёт **2 / 36 / 15**, статус ok.
Без пропускной способности памяти итог не зависит от η_mem: baseline 2, high_load 36,
long_context 8, все `incomplete_data`.
