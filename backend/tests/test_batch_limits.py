"""Предельный батч экземпляра и число серверов по вычислениям.

Эталон — независимая модель проверки (запас по частоте, ρ_pf^max = 0,85): для эталонных сценариев
baseline_small / high_load_enterprise / long_context_compute_bound число серверов 2 / 38 / 34
при η_TP^bw = 0,8 и 2 / 41 / 49 по таблице NVLink.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from core.sizing_math import (
    calc_b_mem,
    calc_bw_inst,
    calc_c_lim,
    calc_C_at_batch,
    calc_delta,
    calc_e2e_latency_load_at_batch,
    calc_eta_tp_bw,
    calc_k_kv,
    calc_rho_pf,
    calc_servers_cap,
    calc_service_time,
    calc_session_load_q,
    calc_t_wait_pf,
    calc_th_decode_mem,
    calc_th_prefill_cb_mem,
    calc_ttft_at_batch,
    calc_w_q,
    classify_interconnect,
    find_max_batch,
    solve_working_batch,
)
from errors import ValidationAppError
from models.sizing import SizingInput
from services.sizing_service import run_sizing

GOLDEN = Path(__file__).parent / "fixtures" / "golden"


def _inp(name: str, **kw) -> dict:
    data = json.loads((GOLDEN / f"{name}_bw.json").read_text(encoding="utf-8"))["input"]
    data = {k: v for k, v in data.items() if k != "eta_tp_bw"}
    # Published limit-batch checks pin η_TP = 1 so they do not depend on the link.
    # An unset coefficient with an unknown link is also 1.0, and the result is incomplete.
    if "eta_tp" not in kw:
        data["eta_tp"] = 1.0
    elif kw["eta_tp"] is None:
        kw = {k: v for k, v in kw.items() if k != "eta_tp"}
    return {**data, **kw}


def _run(name: str, **kw):
    return run_sizing(SizingInput(**_inp(name, **kw)))


# ── таблица η_TP^bw ──


@pytest.mark.parametrize(
    "gpu_tp, link, expected",
    [
        (1, "nvlink", 1.0),
        (2, "nvlink", 0.90),
        (4, "nvlink", 0.75),
        (8, "nvlink", 0.60),
        (2, "pcie4", 0.85),
        (4, "pcie5", 0.65),
        (8, "pcie4", 0.50),
        (16, "nvlink", 0.60),  # больше 8 — как 8
        (4, None, 0.75),  # тип связи неизвестен — колонка NVLink
        (4, "infiniband", 0.75),
    ],
)
def test_eta_tp_bw_table(gpu_tp, link, expected):
    assert calc_eta_tp_bw(gpu_tp, link) == pytest.approx(expected)


def test_eta_tp_bw_interpolates_in_log2():
    # GPU_TP = 3: log2 3 между 1 и 2 → доля (log2 3 − 1) в интервале [2; 4]
    frac = (math.log2(3) - 1.0) / 1.0
    assert calc_eta_tp_bw(3, "nvlink") == pytest.approx(0.90 + (0.75 - 0.90) * frac)
    assert calc_eta_tp_bw(6, "pcie4") == pytest.approx(
        0.65 + (0.50 - 0.65) * (math.log2(6) - 2.0) / 1.0
    )
    assert calc_eta_tp_bw(0, "nvlink") == 1.0


def test_classify_interconnect():
    assert classify_interconnect("PCIe4") == "pcie"
    assert classify_interconnect("nvlink_sxm") == "nvlink"
    assert classify_interconnect(None) == "nvlink"


def test_bw_inst_and_k_kv():
    assert calc_bw_inst(3350, 4, 0.8) == pytest.approx(3350 * 4 * 0.8)
    assert calc_k_kv(4, 8) == 1.0  # GPU_TP ≤ N_kv
    assert calc_k_kv(8, 4) == 2.0  # KV реплицируется
    assert calc_k_kv(8, 4, is_mla=True) == 8.0  # MLA: GPU_TP
    assert calc_k_kv(1, 1) == 1.0


def test_k_kv_scales_kv_terms_only():
    base = calc_th_decode_mem(1000, 0.4, 10, 2, 1.0, bs_real=4)
    twice = calc_th_decode_mem(1000, 0.4, 10, 2, 1.0, bs_real=4, k_kv=2.0)
    assert twice < base
    assert calc_th_prefill_cb_mem(256, 1000, 0.4, 10, 2, 1.0, 3, k_kv=2.0) < calc_th_prefill_cb_mem(
        256, 1000, 0.4, 10, 2, 1.0, 3
    )


# ── формулы батча ──


def test_service_time_and_flows():
    w = calc_service_time(3000.0, 6000.0, 400.0, 20.0)
    assert w == pytest.approx(0.5 + 20.0)
    assert math.isinf(calc_service_time(3000.0, 0.0, 400.0, 20.0))
    assert calc_C_at_batch(4.0, w) == pytest.approx(4.0 / w)
    assert calc_C_at_batch(0.0, w) == 0.0 and calc_C_at_batch(4.0, math.inf) == 0.0
    rho = calc_rho_pf(4.0, 3000.0, 6000.0, w)
    assert rho == pytest.approx(4 * 0.5 / w)
    assert calc_rho_pf(0.0, 3000.0, 6000.0, w) == 0.0
    assert math.isinf(calc_rho_pf(1.0, 3000.0, 0.0, w))


def test_t_wait_md1():
    assert calc_t_wait_pf(0.0, 3000.0, 6000.0) == 0.0
    # ρ/(2(1−ρ)) · SL/Th = 0.5/(2·0.5)·0.5 = 0.25
    assert calc_t_wait_pf(0.5, 3000.0, 6000.0) == pytest.approx(0.25)
    assert math.isinf(calc_t_wait_pf(1.0, 3000.0, 6000.0))
    assert math.isinf(calc_t_wait_pf(0.5, 3000.0, 0.0))


def test_latency_at_batch():
    assert calc_e2e_latency_load_at_batch(10.0, 0.25, 0.05) == pytest.approx(10.3)
    assert calc_ttft_at_batch(0.25, 3000.0, 6000.0, 20.0, 0.05) == pytest.approx(
        0.25 + 0.5 + 0.05 + 0.05
    )
    assert math.isinf(calc_ttft_at_batch(0.0, 3000.0, 0.0, 20.0, 0.0))


def test_b_mem_modes():
    assert calc_b_mem(10) == 9.0
    assert calc_b_mem(3, with_margin=True) == pytest.approx(0.0)  # 4 − 2·√4
    assert calc_b_mem(2, with_margin=True) < 0
    assert calc_b_mem(24, with_margin=True) == pytest.approx(25 - 10)


def test_q_wq_delta():
    assert calc_session_load_q(0.02, 1.25, 3, 10.0, 5.0) == pytest.approx(0.02 * 1.25 * 35)
    assert calc_w_q(0.02, 1.25, 3, 5.0) == pytest.approx((1 / 0.025 - 5.0) / 3)
    assert calc_delta(10.0, 9.0) == pytest.approx(0.1)
    assert calc_delta(0.0, 1.0) == 0.0


def test_find_max_batch_monotone_and_edges():
    assert find_max_batch(lambda b: b <= 3.3, 10.0) == pytest.approx(3.3, abs=1e-9)
    assert find_max_batch(lambda b: True, 7.0) == 7.0
    assert find_max_batch(lambda b: b <= -1, 7.0) is None
    assert find_max_batch(lambda b: True, 0.0) == 0.0


def test_find_max_batch_stops_before_first_violation_for_non_monotone():
    # допустимо [0; 2] и [6; 9]: берём батч до первого нарушения
    ok = lambda b: b <= 2.0 or 6.0 <= b <= 9.0  # noqa: E731
    assert find_max_batch(ok, 10.0) == pytest.approx(2.0, abs=1e-6)


def test_solve_working_batch():
    c = lambda b: 2.0 * b / (1.0 + 0.1 * b)  # noqa: E731
    root = solve_working_batch(c, 3.0, 50.0)
    assert c(root) == pytest.approx(3.0, rel=1e-9)
    assert solve_working_batch(c, 0.0, 50.0) == 0.0
    assert solve_working_batch(c, 100.0, 50.0) is None  # недостижимо
    assert solve_working_batch(c, 1.0, 0.0) is None


def test_c_lim_is_max_over_segment():
    peak = lambda b: b * (6.0 - b) if b <= 6 else 0.0  # noqa: E731  # максимум C в b = 3
    assert calc_c_lim(peak, 5.0) == pytest.approx(9.0, rel=1e-3)
    assert calc_c_lim(lambda b: b, 4.0) == 4.0
    assert calc_c_lim(lambda b: b, 0.0) == 0.0


def test_servers_cap():
    assert calc_servers_cap(100.0, 2, 9.61) == 5  # ⌈100/(2·10)⌉
    assert calc_servers_cap(100.0, 2, 0.0) == 50
    assert calc_servers_cap(100.0, 0, 3.0) == math.inf
    assert calc_servers_cap(100.0, 2, 4.0) == 10  # точное деление без лишнего сервера


# ── эталонные сценарии ──


@pytest.mark.parametrize(
    "name, servers_08, servers_nvlink",
    [
        ("baseline_small", 2, 2),
        ("high_load_enterprise", 38, 41),
        ("long_context_compute_bound", 34, 49),
    ],
)
def test_reference_server_counts(name, servers_08, servers_nvlink):
    flat = _run(name, eta_tp_bw=0.8)
    table = _run(name, interconnect="nvlink")
    assert flat.servers_final == servers_08 and flat.sizing_status == "ok"
    assert table.servers_final == servers_nvlink and table.sizing_status == "ok"
    assert 0.5 < table.eta_tp_bw_used <= 1.0 and flat.eta_tp_bw_used == 0.8


def test_unknown_interconnect_uses_defaults_and_is_incomplete():
    """fixture-gpu names no link. Unset η_TP and η_TP^bw are 1.0, not 0.5 and not the NVLink column.

    With η_TP^bw set to 0.8 the server counts match the reference 2 / 38 / 34, and the
    status is incomplete because η_TP itself was not set.
    """
    names = ("baseline_small", "high_load_enterprise", "long_context_compute_bound")
    at_08 = [_run(name, eta_tp=None, eta_tp_bw=0.8) for name in names]
    both = [_run(name, eta_tp=None) for name in names]
    assert [r.servers_final for r in at_08] == [2, 38, 34]
    assert all(
        r.eta_tp_used == pytest.approx(1.0)
        and r.eta_tp_bw_used == pytest.approx(0.8)
        and r.sizing_status == "incomplete_data"
        and "interconnect" in r.missing_inputs
        for r in at_08
    )
    assert all(
        r.eta_tp_bw_used == pytest.approx(1.0) and r.sizing_status == "incomplete_data"
        for r in both
    )


def test_high_load_reference_states():
    r = _run("high_load_enterprise", eta_tp_bw=0.8)
    assert r.b_lim == pytest.approx(25.62, abs=0.01) and r.b_lim_constraint == "prefill"
    assert r.servers_by_memory == 22 and r.servers_cap == 49
    c, n = r.state_calc, r.state_nom
    assert (c.bs_real, c.rho_pf, c.t_wait_pf, c.ttft, c.e2e_load, c.q) == pytest.approx(
        (25.17, 0.835, 2.57, 3.68, 33.20, 0.830), abs=0.01
    )
    assert (n.bs_real, n.rho_pf, n.t_wait_pf, n.ttft, n.e2e_load, n.q) == pytest.approx(
        (15.63, 0.643, 0.88, 1.94, 24.66, 0.493), abs=0.01
    )
    assert not c.is_upper_bound and r.session_load_q == c.q
    assert r.e2e_latency_analyt < r.e2e_latency_load  # e2e_load(0) < e2e_load(b*)
    assert r.ttft_bs1 < r.ttft_analyt


def test_long_context_is_bound_by_servers_cap():
    r = _run("long_context_compute_bound", eta_tp_bw=0.8)
    assert r.b_lim_constraint == "session_rate" and r.b_lim == pytest.approx(9.61, abs=0.01)
    assert r.delta == pytest.approx(0.214, abs=0.001) and r.status_flags == []
    assert r.servers_cap == 34 == r.servers_by_compute
    flux = math.ceil(35.02)  # поток по C_lim: 36 > Servers_cap
    assert r.servers_by_compute < flux + 1
    # при Servers_cap корень не ищется: верхние границы при ⌊b_lim⌋
    for st in (r.state_calc, r.state_nom):
        assert st.is_upper_bound and st.bs_real == 9.0 and st.calls_in_work == 10.0
        assert st.note and "не более 10" in st.note
    assert r.state_calc.e2e_load == pytest.approx(30.35, abs=0.01)
    assert r.state_calc.q == pytest.approx(0.986, abs=0.001)


def test_pcie_column_changes_result():
    nv = _run("high_load_enterprise", interconnect="nvlink")
    pcie = _run("high_load_enterprise", interconnect="pcie4")
    assert nv.eta_tp_bw_used == pytest.approx(0.75)
    assert pcie.eta_tp_bw_used == pytest.approx(0.65)
    assert pcie.servers_final == 48 and pcie.b_lim_constraint == "session_rate"
    assert pcie.b_lim == pytest.approx(24.66, abs=0.01)


def test_pcie_long_context_is_sensitive():
    r = _run("long_context_compute_bound", interconnect="pcie4")
    assert r.servers_final == 169
    assert r.sizing_status == "result_sensitive" and r.status_flags == ["result_sensitive"]
    assert r.delta < 0.1 and r.servers_unconstrained is not None
    assert r.servers_unconstrained < r.servers_final  # без ограничения по q — меньше
    assert r.eta_tp_bw_sensitivity is not None
    assert set(r.eta_tp_bw_sensitivity) == {"minus", "plus"}
    # при η − 0,1 частота сессии может стать недостижимой с запасом (b_q по номинальной частоте),
    # поэтому нижняя ветка не обязана быть монотонной; при η + 0,1 серверов меньше
    assert r.eta_tp_bw_sensitivity["plus"] < r.servers_final


def test_eta_tp_bw_override_ignored_for_single_gpu():
    r = _run("baseline_small", tp_multiplier_Z=1, eta_tp_bw=0.5)
    assert r.eta_tp_bw_used == 1.0


# ── статусы ──


def _with_q0(q0: float, **kw):
    """Сценарий long_context с q(0) = q0: частота R подбирается под e2e_load(0)."""
    base = _run("long_context_compute_bound", eta_tp_bw=0.8)
    k_calls = 1  # у фикстуры K_calls = 1, t_tools = 0
    r = q0 / (1.3 * k_calls * base.e2e_latency_analyt)
    return _run("long_context_compute_bound", eta_tp_bw=0.8, rps_per_session_R=r, **kw)


def test_status_input_inconsistent_publishes_r_max():
    base = _run("long_context_compute_bound", eta_tp_bw=0.8)
    r = _run(
        "long_context_compute_bound",
        eta_tp_bw=0.8,
        rps_per_session_R=1.05 / base.e2e_latency_analyt,
    )
    assert r.sizing_status == "input_inconsistent" and r.status_flags == ["input_inconsistent"]
    assert r.r_max == pytest.approx(1 / base.e2e_latency_analyt, rel=1e-3)
    assert r.servers_by_compute is None and r.servers_final == r.servers_by_memory
    assert r.state_calc is None and r.state_nom is None and r.b_lim is None
    assert r.sla_passed is None and r.session_consistent is False


def test_status_frequency_margin_unreachable_uses_nominal_wq_for_delta():
    r = _with_q0(1.001)
    assert r.sizing_status == "frequency_margin_unreachable"
    assert r.status_flags[0] == "frequency_margin_unreachable"
    # δ по W_q^nom: запас номинальной частоты велик (≈ 0,23), «чувствителен» не добавляется
    assert r.b_lim_constraint == "session_rate" and r.delta > 0.1
    assert "result_sensitive" not in r.status_flags
    assert r.state_calc.q > 1.0 and r.state_nom.q <= 1.0  # q > 1 в расчётном, ≤ 1 в номинальном
    assert r.session_consistent is True


def test_status_sensitive_near_the_rate_limit():
    r = _with_q0(0.999)
    assert r.sizing_status == "result_sensitive" and r.b_lim_constraint == "session_rate"
    assert r.delta == pytest.approx(0.001, abs=5e-4)
    assert r.b_lim == pytest.approx(0.036, abs=0.01)
    assert r.servers_final == r.servers_cap  # Servers_cap = 338 меньше потока
    assert r.servers_unconstrained is not None and r.servers_unconstrained < r.servers_cap


def test_status_sla_unreachable_and_sensitive_in_async():
    base = _run("long_context_compute_bound", eta_tp_bw=0.8, wait_mode="async")
    sla_call = dict(wait_mode="async", e2e_sla_scope="call", eta_tp_bw=0.8)
    e2e0 = base.e2e_latency_analyt
    near = _run("long_context_compute_bound", e2e_latency_sla=1.002 * e2e0, **sla_call)
    assert near.sizing_status == "result_sensitive" and near.b_lim_constraint == "sla"
    assert near.servers_cap is None and near.delta == pytest.approx(0.002, abs=5e-4)
    assert near.state_calc.q is None and near.session_load_q is None  # q в async не применяется
    unreachable = _run("long_context_compute_bound", e2e_latency_sla=0.99 * e2e0, **sla_call)
    assert unreachable.sizing_status == "sla_unreachable"
    assert unreachable.batch_limits["sla"] is None  # ограничение 4 снято
    assert unreachable.b_lim_constraint != "sla" and unreachable.sla_passed is False


def test_sla_delta_is_min_over_targets():
    base = _run("long_context_compute_bound", eta_tp_bw=0.8, wait_mode="async")
    r = _run(
        "long_context_compute_bound",
        eta_tp_bw=0.8,
        wait_mode="async",
        e2e_sla_scope="call",
        e2e_latency_sla=1.5 * base.e2e_latency_analyt,
        ttft_sla=1.02 * base.ttft_bs1,
    )
    assert r.b_lim_constraint == "sla" and r.delta == pytest.approx(0.02 / 1.02, abs=1e-3)


def _with_bs_max(target: int, **kw):
    """long_context при заданном BS_max (подбор размера KV-кэша сессии через EMP_kv)."""
    lo, hi = 1.0, 5000.0  # при lo S_TP_z ≥ target; при hi — меньше
    for _ in range(60):
        mid = (lo + hi) / 2
        try:
            r = _run("long_context_compute_bound", eta_tp_bw=0.8, emp_kv=mid, **kw)
            enough = r.S_TP_z >= target
        except ValidationAppError:  # ни одной сессии не помещается
            enough = False
        lo, hi = (mid, hi) if enough else (lo, mid)
    r = _run("long_context_compute_bound", eta_tp_bw=0.8, emp_kv=lo, **kw)
    assert r.S_TP_z == target
    return r


def test_low_instance_memory_sync_publishes_servers_cap():
    r = _with_bs_max(1, rps_per_session_R=0.0005)
    assert r.sizing_status == "low_instance_memory" and "low_instance_memory" in r.status_flags
    assert r.b_lim == 0.0 and r.b_lim_constraint == "memory"
    cap = math.ceil(r.Ssim_concurrent_sessions / r.instances_per_server_tp)
    assert r.servers_cap == cap == r.servers_by_compute and r.servers_final == cap
    assert r.state_calc.bs_real == 0.0 and r.state_calc.is_upper_bound


@pytest.mark.parametrize("bs_max", [1, 2, 3])
def test_low_instance_memory_async_has_no_compute_count(bs_max):
    r = _with_bs_max(bs_max, wait_mode="async")
    assert r.sizing_status == "low_instance_memory"
    assert r.servers_by_compute is None and r.servers_final == r.servers_by_memory
    assert r.state_calc is None and r.servers_cap is None


def test_async_memory_margin_with_four_calls():
    r = _with_bs_max(4, wait_mode="async")
    assert r.b_lim == pytest.approx(5 - 2 * math.sqrt(5), abs=1e-3) and r.sizing_status == "ok"
    assert r.b_lim_constraint == "memory" and r.servers_by_compute is not None


def test_low_memory_combines_with_other_statuses():
    base = _with_bs_max(1, rps_per_session_R=0.0005)
    r = _with_bs_max(
        1,
        rps_per_session_R=0.0005,
        e2e_sla_scope="call",
        e2e_latency_sla=0.5 * base.e2e_latency_analyt,
    )
    assert {"low_instance_memory", "sla_unreachable"} <= set(r.status_flags)
    assert r.sizing_status == "low_instance_memory"  # главный статус — по приоритету


# ── прочие режимы ──


def test_pd_pools_use_limit_batch():
    plain = _run("high_load_enterprise", eta_tp_bw=0.8)
    pd = _run("high_load_enterprise", eta_tp_bw=0.8, use_pd_disagg=True)
    assert pd.servers_pd_total is not None and pd.servers_pf and pd.servers_dec
    assert pd.servers_final == max(pd.servers_by_memory, pd.servers_pd_total)
    # пулы считаются по предельному батчу: пропускная способность сервера не зависит от нагрузки
    base_in = _inp("high_load_enterprise", eta_tp_bw=0.8, use_pd_disagg=True)
    double = run_sizing(SizingInput(**{**base_in, "internal_users": 2 * base_in["internal_users"]}))
    assert double.b_lim == pd.b_lim
    assert double.th_server_dec == pd.th_server_dec and double.th_server_pf == pd.th_server_pf
    assert plain.servers_pd_total is not None


def test_static_engine_has_constant_prefill():
    r = _run("high_load_enterprise", eta_tp_bw=0.8, engine_mode="static")
    assert r.state_calc.th_pf == r.state_nom.th_pf == pytest.approx(r.th_prefill, abs=1e-3)
    assert any("Статический батчинг" in w for w in r.input_warnings)


def test_empirical_decode_warns_and_is_constant():
    r = _run("high_load_enterprise", eta_tp_bw=0.8, th_decode_empir=40.0, th_prefill_empir=3000.0)
    assert r.mode_decode_bound == "empirical" and r.mode_prefill_bound == "empirical"
    assert any("одной точкой" in w for w in r.input_warnings)


def test_response_has_no_removed_iteration_fields():
    r = _run("baseline_small", eta_tp_bw=0.8).model_dump()
    for key in ("iteration_count", "iteration_status", "servers_trajectory", "sla_fit_status"):
        assert key not in r
    assert "servers_before_sla_fit" not in r


def test_rho_pf_max_is_an_input():
    strict = _run("high_load_enterprise", eta_tp_bw=0.8, rho_pf_max=0.6)
    assert strict.rho_pf_max_used == 0.6
    assert strict.batch_limits["prefill"] < _run("high_load_enterprise", eta_tp_bw=0.8).b_lim
    assert strict.servers_final > 38


def test_unknown_interconnect_does_not_use_the_nvlink_column():
    unknown = _run("high_load_enterprise", gpus_per_server=8, interconnect=None, eta_tp=None)
    explicit = _run("high_load_enterprise", gpus_per_server=8, eta_tp_bw=0.8)
    nvlink = _run("high_load_enterprise", gpus_per_server=8, interconnect="nvlink")
    assert unknown.eta_tp_bw_used == pytest.approx(1.0)
    assert unknown.sizing_status == "incomplete_data"
    assert "interconnect" in unknown.missing_inputs
    assert all("NVLink" not in w for w in unknown.input_warnings)
    assert explicit.sizing_status == "ok"
    assert nvlink.eta_tp_bw_used == pytest.approx(0.75)
    assert "interconnect" not in nvlink.missing_inputs
