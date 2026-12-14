"""FLD-SZ-09 и FLD-SZ-14: неполные физические входы и чувствительность к EMP.

Базовый сценарий проверки FLD-SZ: 800 пользователей, K_pen = K_sim = 1,
dense 32,8B BF16 (L 64, H 5120, N_kv 8, heads 40, head_dim 128, окно 32768),
H100 SXM 80 ГБ ×8, 989 TFLOPS, BW 3350 ГБ/с, MRT 0 → 17 серверов, статус ok.
"""

import pytest
from pydantic import ValidationError

from models.sizing import OCRSizingInput, SizingInput, VLMSizingInput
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


def _run(**kw):
    return run_sizing(SizingInput(**{**BASE, **kw}))


# ── FLD-SZ-09: BW_GPU — обязательный физический вход ──


def test_base_scenario_complete_data_is_ok():
    r = _run()
    assert r.servers_final == 17 and r.sizing_status == "ok"
    assert r.missing_inputs == [] and r.mode_decode_bound == "memory"


def test_missing_bw_marks_incomplete_data_instead_of_ok():
    # Сценарий 2 FLD-SZ-09: SP 300, 1 ход, R 0,05, 3000 польз.
    s2 = dict(system_prompt_tokens_SP=300, dialog_turns=1, rps_per_session_R=0.05)
    full = _run(internal_users=3000, **s2)
    nobw = _run(internal_users=3000, bw_gpu_gbs=None, **s2)
    # с BW: R = 0,05 выше R_max ≈ 0,0453 — вход противоречив, серверы по вычислениям не считаются
    # (было: 174 сервера, input_inconsistent); без BW раньше — 15 серверов, «ok»
    assert full.sizing_status == "input_inconsistent"
    assert full.servers_by_compute is None and full.servers_final == full.servers_by_memory == 15
    assert full.r_max == pytest.approx(0.0453, abs=1e-4)
    assert full.state_calc is None and full.state_nom is None
    assert nobw.servers_final == 15
    assert nobw.sizing_status == "incomplete_data"
    assert nobw.missing_inputs == ["bw_gpu_gbs"]
    # The verdict is carried by status + missing_inputs, not duplicated as a warning.
    assert not any("BW_GPU" in w for w in nobw.input_warnings)


def test_missing_bw_never_reports_sla_as_passed():
    full = _run(e2e_latency_sla=10)
    nobw = _run(e2e_latency_sla=10, bw_gpu_gbs=None)
    assert full.sla_passed is False  # e2e 25,4 с > 10 с
    # раньше без BW: e2e 2,39 с, sla_passed True — ложное прохождение
    assert nobw.sla_passed is None and nobw.e2e_latency_sla_pass is None
    assert nobw.sla_check_blocked is True and nobw.sizing_status == "incomplete_data"


def test_missing_bw_failed_sla_stays_failed():
    r = _run(e2e_latency_sla=1.0, bw_gpu_gbs=None, sla_fit_servers=False)
    assert r.sla_passed is False and r.sla_check_blocked is True


def test_missing_bw_with_measured_throughput_is_complete():
    r = _run(bw_gpu_gbs=None, th_decode_empir=16.8, th_prefill_empir=2300)
    assert r.missing_inputs == [] and r.sizing_status == "ok"


def test_catalog_gpu_supplies_bw():
    r = _run(bw_gpu_gbs=None, gpu_id="nvidia-h100-gpu-accelerator-sxm-card")
    assert r.bw_gpu_gbs_used and r.missing_inputs == []


MOE = dict(
    params_billions=30.5,
    params_active=3.3,
    layers_L=48,
    hidden_size_H=2048,
    num_kv_heads=4,
    num_attention_heads=32,
    head_dim=128,
    internal_users=3000,
)


def test_moe_without_layout_uses_p_total_upper_bound():
    r = _run(**MOE)
    # было: P_eff = P_active 3,3 → Th_dec 70,0, servers_by_compute 3
    assert r.moe_upper_bound_used is True
    assert r.p_effective_used == pytest.approx(30.5)
    # th_decode — на вызов в расчётном состоянии (рабочий батч ≈ 15,5), P_eff = P_total
    assert r.th_decode == pytest.approx(17.87, abs=0.01)
    assert r.servers_by_compute == 10  # было 9 (итерация по числу серверов)
    assert r.FPS_flops_per_token == pytest.approx(2 * 3.3e9)  # compute — по P_active
    assert any("верхняя оценка P_total" in w for w in r.input_warnings)


def test_moe_with_layout_is_not_upper_bound():
    r = _run(**MOE, params_dense=1.5, params_moe=29.0, n_experts=128, k_experts=8)
    assert r.moe_upper_bound_used is False and r.is_moe_detailed is True


def test_dense_is_not_moe_upper_bound():
    assert _run().moe_upper_bound_used is False


# ── FLD-SZ-14: N_kv без молчаливого дефолта 32, EMP на верхней границе ──


def test_num_kv_heads_is_required():
    data = {k: v for k, v in BASE.items() if k != "num_kv_heads"}
    with pytest.raises(ValidationError, match="num_kv_heads"):
        SizingInput(**data)


def test_num_kv_heads_not_required_for_mla():
    data = {k: v for k, v in BASE.items() if k != "num_kv_heads"}
    inp = SizingInput(**data, kv_lora_rank=512, qk_rope_head_dim=64)
    assert run_sizing(inp).kv_arch_mode == "mla"


def test_old_silent_default_32_vs_real_8():
    # N_kv 32 (старый молчаливый дефолт) вместо 8 → 100 серверов вместо 17
    assert _run(num_kv_heads=32).servers_final == 100
    assert _run().servers_final == 17


@pytest.mark.parametrize("cls", [VLMSizingInput, OCRSizingInput])
def test_num_kv_heads_has_no_default_in_vlm_ocr(cls):
    assert cls.model_fields["num_kv_heads"].is_required()


def test_emp_upper_bound_warns_when_gpu_per_instance_changes():
    r = _run()
    chk = r.emp_upper_check
    assert chk["emp_model"] == 1.15 and chk["emp_kv"] == 1.2
    # EMP 1,0 → 1 GPU на экземпляр, 17 серверов; EMP_model 1,15 → 2 GPU, 5 серверов
    assert chk["gpu_per_instance_changed"] is True
    assert chk["total_gpu_per_instance"] == 2 and chk["servers_final"] == 5
    assert any("чувствителен к EMP" in w for w in r.input_warnings)
    # проверка информационная: итог и статус не меняются
    assert r.servers_final == 17 and r.sizing_status == "ok"


def test_emp_upper_bound_no_warning_when_stable():
    r = _run(params_billions=7, layers_L=32, hidden_size_H=4096, num_attention_heads=32)
    assert r.emp_upper_check["gpu_per_instance_changed"] is False
    assert not any("EMP" in w for w in r.input_warnings)


def test_emp_upper_bound_skipped_when_already_at_bound():
    assert _run(emp_model=1.15, emp_kv=1.2).emp_upper_check is None


def test_emp_upper_bound_reports_unfit_model():
    # 1 GPU на сервер: при EMP 1,0 модель помещается, на верхней границе — нет
    r = _run(gpus_per_server=1)
    assert r.servers_final > 0
    assert "error" in r.emp_upper_check
    assert any("не размещается" in w for w in r.input_warnings)


def test_auto_optimize_takes_bw_from_catalog_row() -> None:
    """FLD-SZ-09: auto mode passes the catalog BW_GPU to every candidate, so a
    GPU with known bandwidth is not reported as incomplete_data."""
    from models import AutoOptimizeInput
    from services.auto_optimize_service import auto_optimize

    def run(bw):
        row = {
            "id": "test-h100",
            "vendor": "NVIDIA",
            "model_name": "H100 80GB",
            "memory_gb": 80,
            "tflops_fp16": 989,
            "launch_date": "2022-03-22",
        }
        if bw is not None:
            row["memory_bandwidth_gbs"] = bw
        inp = AutoOptimizeInput(
            model_name="Qwen/Qwen3-8B",
            params_billions=8,
            layers_L=36,
            hidden_size_H=4096,
            num_kv_heads=8,
            internal_users=100,
            penetration_internal=0.5,
            concurrency_internal=0.1,
            custom_gpu_catalog=[row],
            top_n=1,
        )
        return auto_optimize(inp).results[0].sizing_input

    with_bw = run(3350)
    without_bw = run(None)
    assert with_bw is not None and without_bw is not None
    assert with_bw["bw_gpu_gbs"] == 3350
    assert without_bw["bw_gpu_gbs"] is None
