"""Regressions found by the MCP smoke check on 2026-12-13."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from mcp import Client

from errors import ValidationAppError
from mcp_server import calculator_mcp
from models import AutoOptimizeInput, OCRSizingInput, SizingInput, VLMSizingInput
from services.auto_optimize_service import auto_optimize
from services.gpu_catalog_service import load_gpu_catalog_for_optimize
from services.ocr_sizing_service import run_ocr_sizing
from services.sizing_service import run_sizing
from services.vlm_sizing_service import run_vlm_sizing

# 7B FP16 on an H100-class GPU, 1000 output tokens per page, SLA 5 s.
# Memory-bound decode at BS=1 is ~85 tok/s, so the SLA cannot be met.
_COMMON = dict(
    lambda_online=2,
    c_peak=8,
    sla_page=5,
    n_fields=20,
    params_billions=7,
    bytes_per_param=2,
    layers_L=28,
    hidden_size_H=3584,
    num_kv_heads=4,
    num_attention_heads=28,
    gpu_mem_gb=80,
    bw_gpu_gbs=3350,
    gpu_flops_Fcount=989,
    gpus_per_server=8,
)


def test_vlm_failure_diagnostic_uses_memory_bound_decode() -> None:
    out = run_vlm_sizing(VLMSizingInput(**_COMMON, w_px=1240, h_px=1754))
    assert out.sla_pass is False
    # Reported t_page must explain the failure, not the compute-only branch.
    assert out.t_page_vlm > out.sla_page_target


def test_ocr_failure_diagnostic_uses_memory_bound_decode() -> None:
    out = run_ocr_sizing(
        OCRSizingInput(**_COMMON, pipeline="ocr_gpu", r_ocr_gpu=10, chars_page=3000)
    )
    assert out.sla_pass is False
    assert out.t_page_llm > out.t_llm_target
    assert "t_page^LLM(BS=1)" in (out.sla_failure_reason or "")


def test_optimize_catalog_keeps_fractional_memory() -> None:
    gpus = load_gpu_catalog_for_optimize()
    assert gpus
    assert all(gpu["memory_gb"] > 0 for gpu in gpus)


def test_auto_optimize_whole_catalog_does_not_crash() -> None:
    result = auto_optimize(
        AutoOptimizeInput(
            params_billions=32,
            layers_L=64,
            hidden_size_H=5120,
            num_kv_heads=8,
            num_attention_heads=64,
            internal_users=5000,
            penetration_internal=0.3,
            concurrency_internal=0.1,
            ttft_sla=2,
            max_context_window_TSmax=40960,
        )
    )
    assert result.total_evaluated > 0


def test_unknown_tflops_has_explicit_message() -> None:
    payload = json.loads((Path(__file__).parent / "payload.json").read_text(encoding="utf-8"))
    payload.pop("gpu_flops_Fcount", None)
    payload["gpu_id"] = "__no_such_gpu__"
    with pytest.raises(ValidationAppError, match="нет TFLOPS"):
        run_sizing(SizingInput(**payload))


def test_mcp_returns_handler_error_text() -> None:
    payload = json.loads((Path(__file__).parent / "payload.json").read_text(encoding="utf-8"))
    payload.pop("gpu_flops_Fcount", None)
    payload["gpu_id"] = "__no_such_gpu__"

    async def _check() -> None:
        async with Client(calculator_mcp) as client:
            failed = await client.call_tool("size_llm", {"workload": payload})
            assert failed.is_error is True
            text = " ".join(getattr(item, "text", "") for item in failed.content)
            assert "нет TFLOPS" in text

            missing = await client.call_tool("get_llm", {"name": "__missing__"})
            assert missing.is_error is True
            text = " ".join(getattr(item, "text", "") for item in missing.content)
            assert "LLM not found" in text

    asyncio.run(_check())
