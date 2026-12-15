"""P9a — VLM single-pass online sizing (Приложение И.4.1) integration tests."""

from __future__ import annotations

import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from errors import ValidationAppError
from models import VLMSizingInput
from services.vlm_sizing_service import run_vlm_sizing


# ── Baseline VLM payload: 7B Qwen2.5-VL-class on H100 80GB ──
BASELINE_VLM = dict(
    lambda_online=1.0,
    c_peak=4,
    sla_page=5.0,
    w_px=1240,  # A4 @ 150 dpi
    h_px=1754,
    patch_eff=28,
    n_ch=1,
    n_prompt_txt=100,
    n_fields=20,
    tok_field=50,
    params_billions=7,
    bytes_per_param=2,
    layers_L=32,
    hidden_size_H=4096,
    num_kv_heads=32,
    num_attention_heads=32,
    bytes_per_kv_state=2,
    max_context_window_TSmax=32768,
    gpu_mem_gb=80,
    gpus_per_server=8,
    tp_multiplier_Z=1,
    gpu_flops_Fcount=312,  # H100 BF16 dense (TFLOPS)
)


class TestVLMSizingTokenProfile:
    """End-to-end token-profile values."""

    def test_v_tok_a4_at_150dpi(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        # 1240×1754 / 28² = 2774.18 → ⌈⌉ = 2775
        assert result.v_tok == 2775

    def test_sl_pf_vlm_includes_text_prompt(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        assert result.sl_pf_vlm == result.v_tok + BASELINE_VLM["n_prompt_txt"]

    def test_sl_dec_vlm_n_fields_times_tok_field(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        assert result.sl_dec_vlm == BASELINE_VLM["n_fields"] * BASELINE_VLM["tok_field"]

    def test_eta_cache_zero_keeps_eff_equal_pf(self):
        # Default eta_cache_vlm=0 → SL_pf_eff = SL_pf
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        assert result.sl_pf_vlm_eff == float(result.sl_pf_vlm)


class TestVLMSizingMemory:
    """Memory accounting (§3.1, §3.2)."""

    def test_kv_uses_full_session_length(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        # KV-cache size scales with sl_total = SL_pf + SL_dec
        # 32×4096×3775×2×1×(32/32) / 1024³ ≈ 1.84 GiB (close — small rounding)
        assert 1.5 < result.kv_per_session_gb < 2.5

    def test_model_mem_includes_safe_margin(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        # 7×10⁹×2 / 1024³ ≈ 13.04 GiB; + SM 5 = 18.04 GiB
        assert 17.5 < result.model_mem_gb < 18.5


class TestVLMSizingBSRealStar:
    """И.4.1 — BS_real* search."""

    def test_default_workload_finds_valid_bs(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        assert result.sla_pass is True
        assert result.bs_real_star >= 1
        assert result.t_page_vlm <= BASELINE_VLM["sla_page"]

    def test_strict_sla_reduces_bs_real(self):
        # Tight SLA → fewer concurrent pages survive
        loose = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        data = {**BASELINE_VLM, "sla_page": 3.0}
        strict = run_vlm_sizing(VLMSizingInput(**data))
        assert strict.bs_real_star <= loose.bs_real_star

    def test_unsatisfiable_sla_marks_failure(self):
        # SLA too tight to satisfy at any BS
        data = {**BASELINE_VLM, "sla_page": 0.05}
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.sla_pass is False
        assert result.t_page_vlm > 0.05

    def test_higher_sla_grows_bs_real(self):
        # Loose SLA → more concurrent pages can fit
        baseline = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        data = {**BASELINE_VLM, "sla_page": 30.0}
        loose = run_vlm_sizing(VLMSizingInput(**data))
        assert loose.bs_real_star >= baseline.bs_real_star


class TestVLMSizingReplicas:
    """И.4.1 — replicas, GPU and server count."""

    def test_n_repl_ceiling_of_c_peak_over_bs(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        if result.sla_pass:
            assert result.n_repl_vlm == math.ceil(BASELINE_VLM["c_peak"] / result.bs_real_star)

    def test_n_gpu_includes_tp_factor(self):
        # TP=2 doubles GPUs per replica
        data = {**BASELINE_VLM, "tp_multiplier_Z": 2}
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.n_gpu_vlm_online == result.n_repl_vlm * 2 * result.gpus_per_instance

    def test_higher_c_peak_grows_replicas(self):
        small = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        data = {**BASELINE_VLM, "c_peak": 32}
        big = run_vlm_sizing(VLMSizingInput(**data))
        if small.sla_pass and big.sla_pass:
            assert big.n_repl_vlm >= small.n_repl_vlm

    def test_n_servers_ceiling_of_gpu_per_server(self):
        data = {**BASELINE_VLM, "c_peak": 100}
        result = run_vlm_sizing(VLMSizingInput(**data))
        expected = math.ceil(result.n_gpu_vlm_online / BASELINE_VLM["gpus_per_server"])
        assert result.n_servers_vlm_online == expected


class TestVLMSizingErrors:
    """Validation paths."""

    def test_huge_image_kv_overflow_raises(self):
        # Document way too big for KV — exhausts memory before s_tp_z>0
        data = {
            **BASELINE_VLM,
            "w_px": 8000,
            "h_px": 8000,
            "patch_eff": 14,  # smaller patches → way more visual tokens
            "max_context_window_TSmax": 200000,
            "gpu_mem_gb": 24,  # smaller GPU
            "params_billions": 7,
        }
        with pytest.raises(ValidationAppError):
            run_vlm_sizing(VLMSizingInput(**data))


class TestVLMSizingEchoes:
    """Output echo fields."""

    def test_eta_vlm_pf_echo(self):
        data = {**BASELINE_VLM, "eta_vlm_pf": 0.12}
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.eta_vlm_pf_used == 0.12

    def test_c_peak_lambda_echoed(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        assert result.c_peak_used == BASELINE_VLM["c_peak"]
        assert result.lambda_online_used == BASELINE_VLM["lambda_online"]

    def test_sla_page_echo(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        assert result.sla_page_target == BASELINE_VLM["sla_page"]


class TestVLMBatchMode:
    """P9c — batch and combined-deployment sizing (Приложение И.5)."""

    def test_default_mode_is_online(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        assert result.mode_used == "online"

    def test_no_batch_inputs_leaves_batch_fields_none(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        assert result.t_page_vlm_at_bs_max is None
        assert result.x_lim_vlm is None
        assert result.bs_at_x_lim_vlm is None
        assert result.n_repl_vlm_batch is None
        assert result.n_gpu_vlm_batch is None
        assert result.window_sufficient is None
        assert result.eta_batch_used is None

    def test_online_total_equals_online_pool(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        assert result.n_gpu_vlm_total == result.n_gpu_vlm_online

    def test_batch_mode_populates_what_if(self):
        data = {
            **BASELINE_VLM,
            "mode": "batch",
            "D_pages": 1000.0,
            "W_seconds": 28800.0,
            "eta_batch": 0.9,
        }
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.t_page_vlm_at_bs_max is not None
        assert result.n_gpu_vlm_batch is not None
        assert result.n_gpu_vlm_total == result.n_gpu_vlm_batch
        assert result.window_sufficient is not None

    def test_combined_mode_picks_max(self):
        data = {
            **BASELINE_VLM,
            "mode": "combined",
            "D_pages": 100000.0,
            "W_seconds": 3600.0,
            "eta_batch": 0.9,
        }
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.n_gpu_vlm_total == max(result.n_gpu_vlm_online, result.n_gpu_vlm_batch)

    def test_t_page_at_bs_max_exceeds_t_page_at_star(self):
        # Per-session throughput drops with BS, so t_page at BS_max > t_page at BS*
        data = {**BASELINE_VLM, "mode": "combined", "D_pages": 1000.0, "W_seconds": 28800.0}
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.t_page_vlm_at_bs_max > result.t_page_vlm

    def test_window_insufficient_with_heavy_demand(self):
        data = {
            **BASELINE_VLM,
            "mode": "combined",
            "D_pages": 1_000_000.0,
            "W_seconds": 60.0,
            "eta_batch": 0.9,
        }
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.window_sufficient is False

    def test_batch_pool_counts_pages_in_flight(self):
        # 10 000 pages, 8 h, η = 0.9. Counting one page at a time gave 14 GPUs
        # and a window that looked too short. The replica finishes BS_max pages
        # per page-time, so the same load fits on the online GPU.
        data = {
            **BASELINE_VLM,
            "mode": "combined",
            "D_pages": 10_000.0,
            "W_seconds": 28800.0,
            "eta_batch": 0.9,
        }
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.t_page_vlm_at_bs_max == pytest.approx(34.1051, abs=1e-4)
        assert result.s_tp_z == 28
        assert result.x_lim_vlm == pytest.approx(0.8210, abs=1e-4)
        assert result.bs_at_x_lim_vlm == 28
        assert result.n_repl_vlm_batch == 1
        assert result.n_gpu_vlm_online == 1
        assert result.n_gpu_vlm_batch == result.n_repl_vlm_batch * result.gpus_per_instance
        assert result.n_servers_vlm_batch == 1
        assert result.n_gpu_vlm_total == 1
        assert result.n_servers_vlm_total == 1
        assert result.window_sufficient is True

    def test_larger_batch_volume_still_exceeds_online_pool(self):
        data = {
            **BASELINE_VLM,
            "mode": "combined",
            "D_pages": 100_000.0,
            "W_seconds": 28800.0,
            "eta_batch": 0.9,
        }
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.n_gpu_vlm_online == 1
        assert result.x_lim_vlm == pytest.approx(0.8210, abs=1e-4)
        assert result.bs_at_x_lim_vlm == 28
        assert result.n_repl_vlm_batch == 5
        assert result.n_gpu_vlm_batch == 5
        assert result.n_servers_vlm_batch == 1
        assert result.n_gpu_vlm_total == 5
        assert result.n_servers_vlm_total == 1
        assert result.window_sufficient is False

    def test_prefill_memory_cap_raises_batch_gpus(self):
        # Narrow memory bandwidth and a small prefill chunk: the page rate
        # at BS_max overstates throughput, so the pool is larger than
        # BS_max / t_page(BS_max) alone.
        data = {
            **BASELINE_VLM,
            "mode": "batch",
            "D_pages": 1_000_000.0,
            "W_seconds": 28800.0,
            "eta_batch": 0.9,
            "bw_gpu_gbs": 2039,
            "c_pf": 16,
            "eta_mem": 0.36,
        }
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.t_page_vlm_at_bs_max is not None
        assert result.s_tp_z == 28
        simple = math.ceil(
            1_000_000 * result.t_page_vlm_at_bs_max / (result.s_tp_z * 28800.0 * 0.9)
        )
        assert simple == 170
        assert result.bs_at_x_lim_vlm == 7
        assert result.x_lim_vlm == pytest.approx(0.1539, abs=1e-4)
        assert result.n_repl_vlm_batch == 251
        assert result.n_gpu_vlm_batch == 251

    def test_window_uses_the_prefill_cap(self):
        # Same online pool. With a small prefill chunk the replica page rate
        # is below BS_max / t_page, so the window that still fits without the
        # cap is no longer long enough.
        common = {
            **BASELINE_VLM,
            "mode": "combined",
            "D_pages": 20_000.0,
            "W_seconds": 28800.0,
            "eta_batch": 0.9,
            "bw_gpu_gbs": 2039,
            "eta_mem": 0.36,
        }
        capped = run_vlm_sizing(VLMSizingInput(**{**common, "c_pf": 16}))
        uncapped = run_vlm_sizing(VLMSizingInput(**{**common, "c_pf": 256}))
        assert capped.n_gpu_vlm_online == uncapped.n_gpu_vlm_online == 4
        assert uncapped.n_gpu_vlm_batch == 4
        assert uncapped.window_sufficient is True
        assert capped.n_gpu_vlm_batch == 6
        assert capped.window_sufficient is False

    def test_tp2_rounds_batch_gpus_by_whole_replicas(self):
        # Two GPUs per replica. Demand is chosen so the replica count is
        # 3.25: ceiling replicas first gives 4 replicas × 2 GPUs = 8.
        # Ceiling the GPU count directly would add a single GPU and stop at 7.
        probe = run_vlm_sizing(
            VLMSizingInput(
                **{
                    **BASELINE_VLM,
                    "mode": "batch",
                    "tp_multiplier_Z": 2,
                    "D_pages": 1_000_000.0,
                    "W_seconds": 28800.0,
                    "eta_batch": 0.9,
                }
            )
        )
        assert probe.gpus_per_instance == 1
        assert probe.x_lim_vlm is not None
        w_seconds, eta_batch = 28800.0, 0.9
        d_pages = 3.25 * w_seconds * eta_batch * probe.x_lim_vlm
        result = run_vlm_sizing(
            VLMSizingInput(
                **{
                    **BASELINE_VLM,
                    "mode": "batch",
                    "tp_multiplier_Z": 2,
                    "D_pages": d_pages,
                    "W_seconds": w_seconds,
                    "eta_batch": eta_batch,
                }
            )
        )
        assert result.gpus_per_instance * 2 == 2
        assert result.x_lim_vlm == probe.x_lim_vlm
        assert result.bs_at_x_lim_vlm == result.s_tp_z
        raw_replicas = d_pages / (w_seconds * eta_batch * result.x_lim_vlm)
        assert 0.2 < raw_replicas - math.floor(raw_replicas) < 0.4
        assert result.n_repl_vlm_batch == math.ceil(raw_replicas) == 4
        assert result.n_gpu_vlm_batch == result.n_repl_vlm_batch * 2 == 8
        assert math.ceil(raw_replicas * 2) == 7

    def test_unknown_mode_fails(self):
        data = {**BASELINE_VLM, "mode": "alien"}
        with pytest.raises(ValidationAppError):
            run_vlm_sizing(VLMSizingInput(**data))

    def test_d_w_eta_echoes(self):
        data = {
            **BASELINE_VLM,
            "mode": "batch",
            "D_pages": 500.0,
            "W_seconds": 3600.0,
            "eta_batch": 0.88,
        }
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.D_pages_used == 500.0
        assert result.W_seconds_used == 3600.0
        assert result.eta_batch_used == 0.88


class TestVLMMultiClass:
    """P9d — multi-class workload aggregation (Приложение И.4.2 ext)."""

    def test_no_classes_leaves_multi_fields_none(self):
        result = run_vlm_sizing(VLMSizingInput(**BASELINE_VLM))
        assert result.multi_class_used is None
        assert result.factor_per_class is None
        assert result.demand_pool_tokens_per_sec is None
        assert result.n_gpu_multiclass is None

    def test_multi_class_populates_breakdown(self):
        from models import VLMDocClass

        data = {
            **BASELINE_VLM,
            "classes": [
                VLMDocClass(
                    name="A4", lambda_online=0.6, w_px=1240, h_px=1754, n_fields=20
                ).model_dump(),
                VLMDocClass(
                    name="receipt", lambda_online=0.3, w_px=800, h_px=1200, n_fields=8
                ).model_dump(),
            ],
        }
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.multi_class_used is True
        assert result.factor_per_class is not None
        assert len(result.factor_per_class) == 2
        names = [f["name"] for f in result.factor_per_class]
        assert "A4" in names and "receipt" in names

    def test_representative_class_is_largest_sl_pf(self):
        # tech_doc has way more visual tokens → representative
        from models import VLMDocClass

        data = {
            **BASELINE_VLM,
            "classes": [
                VLMDocClass(
                    name="A4", lambda_online=0.5, w_px=1240, h_px=1754, n_fields=20
                ).model_dump(),
                VLMDocClass(
                    name="tech_doc", lambda_online=0.5, w_px=2480, h_px=3508, n_fields=50
                ).model_dump(),
            ],
        }
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.representative_class_name == "tech_doc"

    def test_demand_pool_sum_of_lambda_times_factor(self):
        from models import VLMDocClass

        cls_a = VLMDocClass(name="A", lambda_online=1.0, w_px=1000, h_px=1000, n_fields=10)
        cls_b = VLMDocClass(name="B", lambda_online=2.0, w_px=1000, h_px=1000, n_fields=10)
        data = {**BASELINE_VLM, "classes": [cls_a.model_dump(), cls_b.model_dump()]}
        result = run_vlm_sizing(VLMSizingInput(**data))
        # Both classes have identical factor (same image+fields), so demand_pool = 3·factor
        per_class = result.factor_per_class
        factor = per_class[0]["factor_tokens"]
        assert result.demand_pool_tokens_per_sec == pytest.approx(3.0 * factor, rel=1e-9)

    def test_k_sla_multi_default_125(self):
        from models import VLMDocClass

        data = {
            **BASELINE_VLM,
            "classes": [
                VLMDocClass(
                    name="A", lambda_online=1.0, w_px=1240, h_px=1754, n_fields=20
                ).model_dump(),
            ],
        }
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.K_SLA_multi_used == 1.25

    def test_higher_k_sla_grows_n_gpu_multi(self):
        from models import VLMDocClass

        cls = VLMDocClass(name="A", lambda_online=10.0, w_px=2000, h_px=2000, n_fields=30)
        loose = run_vlm_sizing(
            VLMSizingInput(**{**BASELINE_VLM, "classes": [cls.model_dump()], "K_SLA_multi": 1.0})
        )
        strict = run_vlm_sizing(
            VLMSizingInput(**{**BASELINE_VLM, "classes": [cls.model_dump()], "K_SLA_multi": 2.0})
        )
        assert strict.n_gpu_multiclass >= loose.n_gpu_multiclass

    def test_empty_classes_list_treated_as_single_class(self):
        # Empty list shouldn't trigger multi-class path
        data = {**BASELINE_VLM, "classes": []}
        result = run_vlm_sizing(VLMSizingInput(**data))
        assert result.multi_class_used is None
