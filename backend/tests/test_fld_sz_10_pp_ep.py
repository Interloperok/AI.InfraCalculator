"""FLD-SZ-10: PP / EP по Прил. Г.8.

GPU на экземпляр = TP·PP; память под KV — по всем TP·PP GPU; скорость —
как у TP-группы одной стадии (допущение в parallelism_note); EP только для
MoE, внутри TP-группы, число GPU не меняет.

Числа «до» — main 3957147 на том же сценарии.
"""

import pytest
from pydantic import ValidationError

from errors import ValidationAppError
from models import SizingInput
from services.sizing_service import run_sizing

BASE = dict(
    internal_users=800,
    penetration_internal=1.0,
    concurrency_internal=1.0,
    params_billions=32.8,
    bytes_per_param=2,
    layers_L=64,
    hidden_size_H=5120,
    num_kv_heads=8,
    num_attention_heads=40,
    head_dim=128,
    max_context_window_TSmax=32768,
    gpu_mem_gb=80,
    gpus_per_server=8,
    gpu_flops_Fcount=989,
    bw_gpu_gbs=3350,
    reasoning_tokens_MRT=0,
)
MOE = dict(
    params_billions=30.5,
    params_active=3.3125,
    params_dense=1.5,
    params_moe=29,
    n_experts=128,
    k_experts=8,
)


def _run(**kw):
    return run_sizing(SizingInput(**{**BASE, **kw}))


def test_base_unchanged():
    out = _run()
    assert out.servers_final == 17
    assert out.total_gpu_per_instance == 1
    assert out.parallelism_note is None


def test_pp2_kv_over_all_gpus():
    # До: 34 сервера, KV 5,9052 GiB (только TP-группа), BS 6.
    # После: KV по 2 GPU → 77,9052 GiB, BS 40, 5 серверов.
    out = _run(pp_degree=2)
    assert out.total_gpu_per_instance == 2
    assert out.kv_free_per_instance_tp_gb == pytest.approx(77.9052, abs=1e-4)
    assert out.instance_total_mem_gb == 160.0
    assert out.BS_real == 40
    assert out.servers_final == 5
    assert out.sizing_status == "ok"


def test_pp_speed_is_one_stage_tp_group():
    # η_TP is pinned so the comparison is the pipeline rule, not the
    # interconnect assumption. With η_TP left unset, Z=2 falls back to 0.5
    # and its compute matches the single-GPU stage.
    pp = _run(pp_degree=2, eta_tp=1.0)
    z = _run(tp_multiplier_Z=2, eta_tp=1.0)
    assert pp.Fcount_model_tflops == pytest.approx(989.0)
    assert z.Fcount_model_tflops == pytest.approx(1978.0)
    assert pp.th_prefill < z.th_prefill
    assert "без выигрыша от конвейера" in pp.parallelism_note
    assert "TP·PP = 1·2 = 2" in pp.parallelism_note


def test_pp4():
    # До: 67 серверов. После: 9.
    out = _run(pp_degree=4)
    assert out.total_gpu_per_instance == 4
    assert out.servers_final == 9


def test_ep_rejected_for_dense():
    # До: EP 2 на dense → 34 сервера (вдвое больше без эффекта).
    with pytest.raises(ValidationError, match="только к MoE"):
        SizingInput(**{**BASE, "ep_degree": 2})


def test_ep_must_fit_tp_group():
    with pytest.raises(ValidationAppError, match="TP-группы"):
        _run(**MOE, ep_degree=2)


def test_ep_does_not_change_gpu_count_for_moe():
    # До: MoE Z2 EP2 → 8 серверов, 4 GPU/экз. После: как без EP — 4 и 2.
    base = _run(**MOE, tp_multiplier_Z=2)
    ep = _run(**MOE, tp_multiplier_Z=2, ep_degree=2)
    assert ep.total_gpu_per_instance == base.total_gpu_per_instance == 2
    assert ep.servers_final == base.servers_final == 4
    assert ep.ep_degree_used == 2
    assert "число GPU экземпляра не меняется" in ep.parallelism_note


def test_report_precheck_allows_ep_but_not_pp():
    from fastapi import HTTPException

    from api.sizing_handlers import _report_precheck

    _report_precheck(SizingInput(**{**BASE, **MOE, "tp_multiplier_Z": 2, "ep_degree": 2}))
    with pytest.raises(HTTPException):
        _report_precheck(SizingInput(**{**BASE, "pp_degree": 2}))
