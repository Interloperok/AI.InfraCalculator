"""Модель сессия / запрос / вызов (методика §6.4, §7.3, §8; Прил. В.3, В.4.3).

Профиль — агентный кредитный анализ МСБ (Qwen3-235B FP8, H100, K_calls = 6), из
каталога аналитической модели ai-standards/_model.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from models.sizing import SizingInput  # noqa: E402
from services.sizing_service import run_sizing  # noqa: E402

AGENT = {
    "model_name": "Qwen3-235B-A22B-Instruct-2507",
    "params_billions": 235,
    "params_active": 22,
    "layers_L": 94,
    "hidden_size_H": 4096,
    "num_attention_heads": 64,
    "num_kv_heads": 4,
    "head_dim": 128,
    "max_context_window_TSmax": 262144,
    "k_experts": 8,
    "n_experts": 128,
    # FLD-SZ-09: без устройства MoE калькулятор берёт P_total как верхнюю оценку
    # чтения весов. Профиль задан детально, как форма выводит из config.json:
    # P_moe = 128 · 94 · 3 · 4096 · 1536 = 227,1 B, P_dense = 235 − 227,1.
    "params_moe": 227.1,
    "params_dense": 7.9,
    "bytes_per_param": 1,
    "quantization": "FP8",
    "bytes_per_kv_state": 2,
    "tp_multiplier_Z": 1,
    "gpu_id": "nvidia-h100-gpu-accelerator-sxm-card",
    "gpu_name": "NVIDIA H100 SXM",
    "gpu_mem_gb": 80,
    "gpu_flops_Fcount": 989.4,
    "bw_gpu_gbs": 3352,
    "gpus_per_server": 8,
    "sla_reserve_KSLA": 1.25,
    "internal_users": 250,
    "penetration_internal": 0.9,
    "concurrency_internal": 0.3,
    "sessions_per_user_J": 1,
    "system_prompt_tokens_SP": 2500,
    "user_prompt_tokens_Prp": 400,
    "answer_tokens_A": 600,
    "reasoning_tokens_MRT": 1500,
    "dialog_turns": 1,
    "k_calls": 6,
    "sp_tools": 1500,
    "c_rag_dynamic": 6000,
    "a_tool": 150,
    "eta_cache": 0.5,
    "rps_per_session_R": 0.0003,  # FLD-SZ-09: было 0.0006 (q > 1 при P_eff(BS))
    "e2e_latency_sla": 90.0,
}


def _run(**kw):
    # объект SLA задаётся явно; sla_fit_servers не влияет на расчёт (поле устарело)
    return run_sizing(SizingInput(**{**AGENT, "e2e_sla_scope": "call", **kw}))


def test_consistent_profile_q_below_one():
    r = _run()
    assert r.servers_final == 5 and r.session_consistent is True
    assert r.sizing_status == "ok" and r.status_flags == []
    assert r.session_load_q == pytest.approx(0.0003 * 6 * 1.25 * r.e2e_latency_load, rel=1e-3)


@pytest.mark.parametrize("R, servers", [(0.002, 12), (0.004, 34)])
def test_high_rate_is_served_by_limit_batch(R, servers):
    # Было: итерация по числу серверов давала 28 / 66 серверов и статус «вход противоречив»
    # (q > 1 при батче памяти). Теперь частота ограничивает батч (q ≤ 1), серверов — по предельному батчу.
    r = _run(rps_per_session_R=R)
    assert r.servers_final == servers == r.servers_by_compute
    assert r.b_lim_constraint == "session_rate" and r.session_consistent is True
    assert r.sizing_status == "ok"
    assert r.state_calc.q <= 1.0 + 1e-9


def test_rate_above_r_max_is_inconsistent():
    # e2e(0) = 26,05 с, K_calls = 6: R_max = 1/(6·26,05) ≈ 0,0064
    r = _run(rps_per_session_R=0.01)
    assert r.sizing_status == "input_inconsistent" and r.session_consistent is False
    assert r.r_max == pytest.approx(1 / (6 * r.e2e_latency_analyt), rel=1e-3)
    assert r.servers_by_compute is None and r.servers_final == r.servers_by_memory
    assert r.state_calc is None and r.state_nom is None


def test_request_scope_latency():
    r = _run(e2e_sla_scope="request")
    assert r.e2e_latency_request == pytest.approx(6 * r.e2e_latency_load, abs=1e-3)
    assert r.sla_passed is False


def test_sla_unreachable_request_scope():
    # Запрос из 6 вызовов не укладывается в 90 с даже на ненагруженном экземпляре
    r = _run(e2e_sla_scope="request")
    assert r.sizing_status == "sla_unreachable" and "sla_unreachable" in r.status_flags
    assert r.batch_limits["sla"] is None
    assert r.servers_final == 5


def test_defaults_request_scope():
    r = run_sizing(SizingInput(**AGENT))
    assert r.e2e_sla_scope == "request"
    assert r.sizing_status == "sla_unreachable"


def test_sla_limits_batch_and_is_met():
    # e2e вызова ≤ 90 с: SLA ограничивает батч (δ = 0,71), расчёт укладывается в SLA
    r = _run()
    assert r.batch_limits["sla"] == pytest.approx(4.7309, abs=1e-3)
    assert r.sla_passed is True and r.e2e_latency_for_sla <= 90.0


def test_parallel_branches_scale_sessions():
    base, par = _run(), _run(parallel_branches_P=5)
    assert par.Ssim_concurrent_sessions == pytest.approx(5 * base.Ssim_concurrent_sessions)
    assert par.servers_by_memory >= base.servers_by_memory


def test_tools_time_in_request_latency():
    a, b = _run(e2e_sla_scope="request"), _run(e2e_sla_scope="request", t_tools_request=30.0)
    assert b.e2e_latency_request == pytest.approx(a.e2e_latency_request + 30.0, abs=1e-3)
    assert b.servers_final == a.servers_final  # время инструментов не зависит от числа серверов


def test_tools_time_makes_sla_unreachable():
    # запрос с SLA 90 с: инструменты 30 с + 1 вызов — достижимо; 90 с инструментов — нет
    base = _run(k_calls=1, e2e_sla_scope="request")
    r = _run(k_calls=1, e2e_sla_scope="request", t_tools_request=90.0)
    assert base.sizing_status == "ok" and base.sla_passed is True
    assert r.sizing_status == "sla_unreachable" and r.servers_final == r.servers_by_memory


def test_deprecated_sla_fit_flag_has_no_effect():
    assert _run(sla_fit_servers=False).servers_final == _run(sla_fit_servers=True).servers_final


def test_async_skips_q_and_uses_deadline():
    sync = _run(rps_per_session_R=0.01)
    asy = _run(
        rps_per_session_R=0.01,
        wait_mode="async",
        e2e_sla_scope="request",
        e2e_latency_sla=900.0,
    )
    assert sync.session_consistent is False
    assert asy.session_consistent is True and asy.sizing_status == "ok" and asy.sla_passed is True
    assert asy.session_load_q is None and asy.state_calc.q is None
    assert asy.servers_cap is None and asy.b_lim_constraint == "memory"
