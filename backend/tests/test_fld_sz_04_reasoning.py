"""FLD-SZ-04: reasoning tokens (MRT) are off by default.

Before: SizingInput.reasoning_tokens_MRT defaulted to 4096, so a model without
reasoning was sized with 4096 extra decode tokens per call. In the harness base
scenario (32.8B dense, H100 SXM, 800 sessions, R = 0.002) that gave 50 servers
with status "ok" instead of 17 — a 3x overestimate without any warning.

After: MRT = 0 unless reasoning is switched on; with reasoning on and no
measurement MRT = 50 % of the limit (an assumption written into the report);
a measured average replaces the assumption; a 25/50/100 % sensitivity note is
attached and never changes the status.
"""

import pytest
from pydantic import ValidationError

from models import AutoOptimizeInput, SizingInput
from services.report_service import ReportGenerator
from services.sizing_service import resolve_mrt, run_sizing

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
    rps_per_session_R=0.002,
)


def test_default_mrt_is_zero_not_4096() -> None:
    assert SizingInput.model_fields["reasoning_tokens_MRT"].default == 0
    assert AutoOptimizeInput.model_fields["reasoning_tokens_MRT"].default == 0
    r = run_sizing(SizingInput(**BASE))
    # before: 50 servers (MRT 4096 by default), after: 17
    assert r.servers_final == 17 and r.sizing_status == "ok"
    assert r.mrt_effective == 0 and r.mrt_source == "off"
    assert r.mrt_sensitivity is None


def test_old_default_4096_overestimated_three_times() -> None:
    old = run_sizing(SizingInput(**BASE, reasoning_tokens_MRT=4096))
    assert old.servers_final == 50 and old.sizing_status == "ok"
    assert old.mrt_source == "direct"
    assert old.mrt_note == "MRT = 4\u00a0096 (задано напрямую)"


def test_reasoning_off_ignores_direct_mrt() -> None:
    r = run_sizing(SizingInput(**BASE, reasoning_tokens_MRT=4096, reasoning_enabled=False))
    assert r.servers_final == 17
    assert r.mrt_note == "MRT = 0 (рассуждения выключены)"


def test_reasoning_on_without_measurement_takes_half_limit() -> None:
    r = run_sizing(SizingInput(**BASE, reasoning_enabled=True, reasoning_limit_tokens=4096))
    assert r.mrt_effective == 2048 and r.mrt_source == "assumption_half_limit"
    assert r.mrt_note == "MRT = 2\u00a0048 (допущение: 50 % лимита 4\u00a0096, без замера)"
    assert r.servers_final == 34 and r.sizing_status == "ok"
    # sensitivity: 25 % → 25, 50 % → 34, 100 % → 50 servers
    assert r.mrt_sensitivity == {"25": 25, "50": 34, "100": 50}
    assert r.mrt_sensitivity_status == {"25": "ok", "50": "ok", "100": "ok"}


def test_measured_average_replaces_assumption() -> None:
    r = run_sizing(
        SizingInput(
            **BASE,
            reasoning_enabled=True,
            reasoning_limit_tokens=4096,
            reasoning_measured_tokens=900,
        )
    )
    assert r.mrt_effective == 900 and r.mrt_source == "measured"
    assert r.mrt_note == "MRT = 900 (по замеру)"
    assert r.servers_final == 25
    # the sensitivity note stays relative to the limit and does not touch the status
    assert r.mrt_sensitivity == {"25": 25, "50": 34, "100": 50}
    assert r.sizing_status == "ok"


def test_measured_without_limit_has_no_sensitivity() -> None:
    r = run_sizing(SizingInput(**BASE, reasoning_enabled=True, reasoning_measured_tokens=900))
    assert r.mrt_effective == 900 and r.mrt_sensitivity is None


def test_reasoning_on_requires_limit_or_measurement() -> None:
    with pytest.raises(ValidationError, match="reasoning_limit_tokens"):
        SizingInput(**BASE, reasoning_enabled=True)


def test_resolve_mrt_direct_zero_is_off() -> None:
    assert resolve_mrt(SizingInput(**BASE))[1] == "off"


def test_report_writes_effective_mrt_and_note() -> None:
    inp = SizingInput(**BASE, reasoning_enabled=True, reasoning_limit_tokens=4096)
    buf = ReportGenerator().generate(inp)
    import openpyxl

    wb = openpyxl.load_workbook(buf)
    assert wb["Inputs"]["D18"].value == 2048
    sheet = wb["Итог API"]
    values = [
        tuple(c.value for c in row[:3]) for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row)
    ]
    assert (
        "MRT, токены",
        2048,
        "MRT = 2\u00a0048 (допущение: 50 % лимита 4\u00a0096, без замера)",
    ) in values
    assert any(v[0] == "Чувствительность к MRT" and "25 / 34 / 50" in (v[2] or "") for v in values)


def test_sensitivity_marks_points_that_miss_the_sla() -> None:
    """7B / A100 preset without BW.

    Servers at 25 / 50 / 100 % of the limit are 1 / 2 / 1. Without bandwidth
    every point is incomplete data, so none of them is shown as a bare ok count.
    """
    inp = SizingInput(
        internal_users=2000,
        penetration_internal=0.4,
        concurrency_internal=0.1,
        external_users=0,
        penetration_external=0,
        concurrency_external=0,
        sessions_per_user_J=1,
        system_prompt_tokens_SP=1000,
        user_prompt_tokens_Prp=200,
        answer_tokens_A=400,
        dialog_turns=5,
        k_calls=1,
        sp_tools=0,
        c_rag_static=0,
        c_rag_dynamic=0,
        a_tool=0,
        eta_cache=0.3,
        params_billions=7,
        bytes_per_param=2,
        safe_margin=5,
        emp_model=1,
        layers_L=32,
        hidden_size_H=4096,
        num_kv_heads=32,
        num_attention_heads=32,
        bytes_per_kv_state=2,
        emp_kv=1,
        max_context_window_TSmax=32768,
        gpu_mem_gb=80,
        gpus_per_server=8,
        kavail=0.9,
        tp_multiplier_Z=1,
        saturation_coeff_C=8,
        gpu_flops_Fcount=312,
        eta_prefill=0.2,
        eta_decode=0.15,
        rps_per_session_R=0.02,
        sla_reserve_KSLA=1.25,
        ttft_sla=1,
        e2e_latency_sla=2,
        gpu_name="NVIDIA A100 80GB PCIe",
        model_name="Llama-2 7B (FP16, L=32, H=4096)",
        reasoning_enabled=True,
        reasoning_limit_tokens=4096,
    )
    r = run_sizing(inp)
    assert r.servers_final == 2 and r.sizing_status == "incomplete_data"
    assert r.missing_inputs == ["bw_gpu_gbs"]
    assert r.mrt_sensitivity == {"25": 1, "50": 2, "100": 1}
    assert r.mrt_sensitivity_status == {
        "25": "incomplete_data",
        "50": "incomplete_data",
        "100": "incomplete_data",
    }
