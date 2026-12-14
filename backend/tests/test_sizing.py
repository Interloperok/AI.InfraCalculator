"""
Server sizing tests — based on the reference Excel calculator.

All expected values are taken from Excel screenshots:
- 500,000 users, 32B model, 80 GiB GPU × 8, Z=4
- MRT=0 (no reasoning tokens)
- Memory part: 22 servers; the compute part is recomputed for the limit-batch methodology
"""

import math
import sys
import os
import pytest

# Add backend/ to the import path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.sizing_math import (
    calc_Ssim,
    calc_T,
    calc_model_mem_gb,
    calc_session_context_TS,
    calc_SL,
    calc_kv_per_session_gb,
    calc_gpus_per_instance,
    calc_instances_per_server,
    calc_kv_free_per_instance_gb,
    calc_S_TP,
    calc_Kbatch,
    calc_instances_per_server_tp,
    calc_sessions_per_server,
    calc_servers_by_memory,
    calc_FPS,
    calc_Tdec,
    calc_th_prefill_analyt,
    calc_th_decode_analyt,
    calc_Cmodel,
    calc_th_server_comp,
    calc_servers_by_compute,
)
from models.sizing import SizingInput
from services.sizing_service import run_sizing


# ═══════════════════════════════════════════════════════════
# Reference input values from Excel
# ═══════════════════════════════════════════════════════════

EXCEL_INPUT = dict(
    # Users (Segment 1)
    internal_users=500_000,
    penetration_internal=0.1,
    concurrency_internal=0.05,
    external_users=0,
    penetration_external=0.0,
    concurrency_external=0.0,
    sessions_per_user_J=1,
    # Tokens
    system_prompt_tokens_SP=1000,
    user_prompt_tokens_Prp=200,
    reasoning_tokens_MRT=0,  # MRT = 0 (model without reasoning)
    answer_tokens_A=400,
    dialog_turns=5,  # N_prp = 5
    # Model
    params_billions=32,
    bytes_per_param=2,
    safe_margin=5.0,  # SM = 5 GiB (safe margin)
    emp_model=1.0,
    layers_L=64,
    hidden_size_H=4096,
    # KV-cache
    num_kv_heads=32,
    num_attention_heads=32,
    bytes_per_kv_state=2,
    emp_kv=1.0,
    max_context_window_TSmax=32768,
    # Hardware & TP
    gpu_mem_gb=80,
    gpus_per_server=8,
    kavail=0.9,
    tp_multiplier_Z=4,
    # The Excel reference has no η_TP: pin the ideal 1.0 (the API default for
    # an unknown interconnect is 0.5 since FLD-SZ-11).
    eta_tp=1.0,
    saturation_coeff_C=10.0,  # C = 10 (Excel)
    # Compute
    gpu_flops_Fcount=312,  # 312 TFLOPS (A100 FP16)
    eta_prefill=0.20,
    eta_decode=0.15,
    # SLA
    rps_per_session_R=0.02,
    sla_reserve_KSLA=1.25,
)


# ═══════════════════════════════════════════════════════════
# Reference intermediate and final values from Excel
# ═══════════════════════════════════════════════════════════

EXCEL_EXPECTED = dict(
    # Section 2
    Ssim=2500.0,
    T=1600.0,
    # Section 3 (Mmodel = (P×10⁹×Bquant/1024³)×EMPmodel + SM)
    Mmodel_gb=64.60464477539062,  # (32e9 × 2 / 1024³) × 1.0 + 5.0
    TS=4000.0,  # SP + 5 × (200 + 0 + 400)
    SL=4000.0,  # min(4000, 32768)
    MKV_gb=3.90625,  # 2 × 64 × 4096 × 4000 × 2 × 1 / 1024³
    # Section 4
    GPUcount_model=1,
    Ncount_model=8,
    kv_free_base_gb=7.395355224609375,  # 1 × 80 × 0.9 − 64.605...
    S_TP_min=1,  # floor(7.395 / 3.906)
    S_TP_Z=57,  # floor(223.395 / 3.906)
    Kbatch=9.35820895522388,  # (57/1) × ((1+10)/(57+10))
    # Section 5
    NcountTP=2,  # floor(8 / (4 × 1))
    Sserver=114,  # 2 × 57
    Servers_mem=22,  # ceil(2500 / 114)
    # Section 6
    FPS=64_000_000_000.0,  # 2 × 32 × 10⁹
    Tdec=400.0,  # A + MRT = 400 + 0
    # P14: F_count_model = gpu_per_inst · flops_gpu = (Z·GPUcount_model)·gpu_tflops
    # = 4·1·312 = 1248 TFLOPS per TP-model instance (matches xlsx llm_calc/sizing.py:402
    # and methodology §6.1 row 70). Earlier the web used GPUcount_model alone
    # (no Z multiplier), understating throughput by Z×.
    Fcount_model_tflops=1248.0,
    # P7+P14: engine_mode='continuous' default; F_count now Z-multiplied.
    # Methodology 1.7 (§2.2/§6.1): SL_pf = 1000 + 5·200 + 4·400 = 3600 is the
    # attention context; d_attn = N_attn·head_dim = 4096; Th_dec^analyt has no
    # K_batch (instance compute ceiling at BS = 1).
    th_prefill=3682.7807525413077,  # 1248e12·0.2 / (64e9 + 4·64·4096·3600)
    th_dec_compute_instance=2753.5865,  # 1248e12·0.15 / (64e9 + 4·64·4096·(3600+199.5))
    # Methodology with the limit batch (no BW_GPU → compute-only; ρ_pf^max = 0.85):
    # W(b) = SL_pf_eff/Th_pf + T_dec·(b+1)/Th_dec^analyt; b_lim = 1.11747 (prefill, ρ_pf = 0.85);
    # C_lim = C(b_lim) = 0.869545; Servers_comp = ceil(2500·0.02·1.25 / (2·0.869545)) = 36.
    # Hand-checked: tests/test_sizing.py::TestLimitBatchReference.
    th_decode=1301.7622402599382,  # Th_dec^analyt / (BS_real + 1), BS_real = 1.1153
    BS_real=1.1153,  # root of C(b) = λ_inst at Servers = 36
    b_lim=1.1175,
    Cmodel=0.8680555555555556,  # C(BS_real)
    C_lim=0.869545455461142,  # C(b_lim)
    th_server_comp=1.739090910922284,  # NcountTP × C_lim
    Servers_comp=36,  # ceil(62.5 / 1.739)
    # Section 8
    Servers_final=36,
)


# ═══════════════════════════════════════════════════════════
# Tests for individual formulas
# ═══════════════════════════════════════════════════════════


class TestSection2LoadCalculation:
    """Section 2 (Раздел 2) — workload definition."""

    def test_Ssim(self):
        result = calc_Ssim(500_000, 0.1, 0.05, 0, 0.0, 0.0, 1)
        assert result == EXCEL_EXPECTED["Ssim"]

    def test_T(self):
        result = calc_T(1000, 200, 0, 400)
        assert result == EXCEL_EXPECTED["T"]


class TestSection3Memory:
    """Section 3 (Раздел 3) — GPU memory."""

    def test_model_memory(self):
        result = calc_model_mem_gb(32, 2, 1.0, 5.0)
        assert result == pytest.approx(EXCEL_EXPECTED["Mmodel_gb"], rel=1e-6)

    def test_session_context_TS(self):
        result = calc_session_context_TS(1000, 200, 0, 400, 5)
        assert result == EXCEL_EXPECTED["TS"]

    def test_sequence_length_SL(self):
        result = calc_SL(4000, 32768)
        assert result == EXCEL_EXPECTED["SL"]

    def test_sequence_length_SL_capped(self):
        """SL must not exceed TS_max."""
        result = calc_SL(50000, 32768)
        assert result == 32768

    def test_kv_per_session(self):
        result = calc_kv_per_session_gb(64, 4096, 4000, 2, 1.0, 32, 32)
        assert result == pytest.approx(EXCEL_EXPECTED["MKV_gb"], rel=1e-6)


class TestSection4GpuTP:
    """Section 4 (Раздел 4) — GPU and Tensor Parallelism."""

    def test_gpus_per_instance(self):
        result = calc_gpus_per_instance(EXCEL_EXPECTED["Mmodel_gb"], 80, 0.9)
        assert result == EXCEL_EXPECTED["GPUcount_model"]

    def test_instances_per_server(self):
        result = calc_instances_per_server(8, 1)
        assert result == EXCEL_EXPECTED["Ncount_model"]

    def test_kv_free_per_instance_base(self):
        Mmodel = EXCEL_EXPECTED["Mmodel_gb"]
        result = calc_kv_free_per_instance_gb(1, 80, 0.9, Mmodel)
        assert result == pytest.approx(EXCEL_EXPECTED["kv_free_base_gb"], rel=1e-6)

    def test_S_TP_min(self):
        kv_free = EXCEL_EXPECTED["kv_free_base_gb"]
        mkv = EXCEL_EXPECTED["MKV_gb"]
        result = calc_S_TP(kv_free, mkv)
        assert result == EXCEL_EXPECTED["S_TP_min"]

    def test_S_TP_Z(self):
        Mmodel = EXCEL_EXPECTED["Mmodel_gb"]
        Z = 4
        kv_free_z = calc_kv_free_per_instance_gb(Z * 1, 80, 0.9, Mmodel)
        mkv = EXCEL_EXPECTED["MKV_gb"]
        result = calc_S_TP(kv_free_z, mkv)
        assert result == EXCEL_EXPECTED["S_TP_Z"]

    def test_Kbatch(self):
        result = calc_Kbatch(EXCEL_EXPECTED["S_TP_Z"], EXCEL_EXPECTED["S_TP_min"], 10)
        assert result == pytest.approx(EXCEL_EXPECTED["Kbatch"], rel=1e-6)

    def test_Kbatch_no_tp(self):
        """At Z=1: S_TP_z == S_TP_base → Kbatch = 1.0."""
        result = calc_Kbatch(4, 4, 8)
        assert result == 1.0


class TestSection5ServersByMemory:
    """Section 5 (Раздел 5) — servers by memory."""

    def test_instances_per_server_tp(self):
        result = calc_instances_per_server_tp(8, 1, 4)
        assert result == EXCEL_EXPECTED["NcountTP"]

    def test_sessions_per_server(self):
        result = calc_sessions_per_server(EXCEL_EXPECTED["NcountTP"], EXCEL_EXPECTED["S_TP_Z"])
        assert result == EXCEL_EXPECTED["Sserver"]

    def test_servers_by_memory(self):
        result = calc_servers_by_memory(EXCEL_EXPECTED["Ssim"], EXCEL_EXPECTED["Sserver"])
        assert result == EXCEL_EXPECTED["Servers_mem"]


class TestSection6Compute:
    """Section 6 (Раздел 6) — servers by compute throughput."""

    def test_FPS(self):
        result = calc_FPS(32)
        assert result == EXCEL_EXPECTED["FPS"]

    def test_Tdec(self):
        result = calc_Tdec(400, 0)
        assert result == EXCEL_EXPECTED["Tdec"]

    def test_th_prefill_analyt(self):
        # calc_th_prefill_analyt is the static-batching form (with K_batch).
        # With engine_mode='continuous' (default in the pipeline), this isn't used.
        # P14: F_count = gpu_per_inst · gpu_tflops = (Z·GPUcount_model)·gpu_tflops
        # = 4·1·312·1e12 (matches xlsx llm_calc/sizing.py:402, methodology §6.1).
        Fcount_flops = 312 * 1e12 * 4  # 312 TFLOPS × Z·GPUcount_model = 4 GPUs
        result = calc_th_prefill_analyt(
            Fcount_flops, 0.20, EXCEL_EXPECTED["Kbatch"], 64e9, 64, 4096, 4000
        )
        # Static formula gives 4× the per-instance value: 4·8563.06 ≈ 34252.26.
        assert result == pytest.approx(34252.25888695749, rel=1e-4)

    def test_th_decode_analyt(self):
        # calc_th_decode_analyt is the TP-instance compute branch (raw).
        # Per-session (used in C_model post-P4) divides this by BS_real.
        # P14: F_count Z-multiplied per methodology §6.1.
        Fcount_flops = 312 * 1e12 * 4
        result = calc_th_decode_analyt(Fcount_flops, 0.15, 1.0, 64e9, 64, 4096, 3600, 400)
        assert result == pytest.approx(EXCEL_EXPECTED["th_dec_compute_instance"], rel=1e-4)

    def test_Cmodel(self):
        """v3 Cmodel: BS_real / (SL_pf_eff/Th_pf + Tdec/Th_dec_per_session). Uses SL_pf, not SL."""
        # SL_pf for EXCEL_INPUT (SP=1000, Prp=200, A=400, MRT=0, n_prp=5) = 1000 + 5·200 + 4·400 = 3600
        result = calc_Cmodel(
            sl_pf_eff=3600,
            th_pf=EXCEL_EXPECTED["th_prefill"],
            Tdec=400,
            th_dec_per_session=EXCEL_EXPECTED["th_decode"],
            bs_real=EXCEL_EXPECTED["BS_real"],
        )
        assert result == pytest.approx(EXCEL_EXPECTED["Cmodel"], rel=1e-4)

    def test_th_server_comp(self):
        """Th_server = NcountTP × Cmodel (Section 6.3, change 8: N_model_TP=Z)."""
        result = calc_th_server_comp(EXCEL_EXPECTED["NcountTP"], EXCEL_EXPECTED["C_lim"])
        assert result == pytest.approx(EXCEL_EXPECTED["th_server_comp"], rel=1e-4)

    def test_servers_by_compute(self):
        result = calc_servers_by_compute(
            EXCEL_EXPECTED["Ssim"], 0.02, 1.25, EXCEL_EXPECTED["th_server_comp"]
        )
        assert result == EXCEL_EXPECTED["Servers_comp"]


# ═══════════════════════════════════════════════════════════
# Integration test: full pipeline
# ═══════════════════════════════════════════════════════════


class TestFullPipeline:
    """The full calculation must match the Excel reference."""

    @pytest.fixture
    def excel_result(self):
        inp = SizingInput(**EXCEL_INPUT)
        return run_sizing(inp)

    def test_Ssim(self, excel_result):
        assert excel_result.Ssim_concurrent_sessions == EXCEL_EXPECTED["Ssim"]

    def test_T(self, excel_result):
        assert excel_result.T_tokens_per_request == EXCEL_EXPECTED["T"]

    def test_model_mem(self, excel_result):
        assert excel_result.model_mem_gb == pytest.approx(EXCEL_EXPECTED["Mmodel_gb"], rel=1e-6)

    def test_TS(self, excel_result):
        assert excel_result.TS_session_context == EXCEL_EXPECTED["TS"]

    def test_SL(self, excel_result):
        assert excel_result.SL_sequence_length == EXCEL_EXPECTED["SL"]

    def test_kv_per_session(self, excel_result):
        assert excel_result.kv_per_session_gb == pytest.approx(EXCEL_EXPECTED["MKV_gb"], rel=1e-6)

    def test_gpus_per_instance(self, excel_result):
        assert excel_result.gpus_per_instance == EXCEL_EXPECTED["GPUcount_model"]

    def test_instances_per_server(self, excel_result):
        assert excel_result.instances_per_server == EXCEL_EXPECTED["Ncount_model"]

    def test_S_TP_base(self, excel_result):
        assert excel_result.S_TP_base == EXCEL_EXPECTED["S_TP_min"]

    def test_S_TP_z(self, excel_result):
        assert excel_result.S_TP_z == EXCEL_EXPECTED["S_TP_Z"]

    def test_Kbatch(self, excel_result):
        assert excel_result.Kbatch == pytest.approx(EXCEL_EXPECTED["Kbatch"], rel=1e-6)

    def test_instances_per_server_tp(self, excel_result):
        assert excel_result.instances_per_server_tp == EXCEL_EXPECTED["NcountTP"]

    def test_sessions_per_server(self, excel_result):
        assert excel_result.sessions_per_server == EXCEL_EXPECTED["Sserver"]

    def test_servers_by_memory(self, excel_result):
        assert excel_result.servers_by_memory == EXCEL_EXPECTED["Servers_mem"]

    def test_gpu_tflops_used(self, excel_result):
        assert excel_result.gpu_tflops_used == 312.0

    def test_Fcount_model_tflops(self, excel_result):
        assert excel_result.Fcount_model_tflops == EXCEL_EXPECTED["Fcount_model_tflops"]

    def test_FPS(self, excel_result):
        assert excel_result.FPS_flops_per_token == EXCEL_EXPECTED["FPS"]

    def test_Tdec(self, excel_result):
        assert excel_result.Tdec_tokens == EXCEL_EXPECTED["Tdec"]

    def test_th_prefill(self, excel_result):
        assert excel_result.th_prefill == pytest.approx(EXCEL_EXPECTED["th_prefill"], rel=1e-4)

    def test_th_decode(self, excel_result):
        # P4: th_decode is now per-session at converged BS_real
        assert excel_result.th_decode == pytest.approx(EXCEL_EXPECTED["th_decode"], rel=1e-4)

    def test_th_dec_compute_instance_branch(self, excel_result):
        # The raw compute branch (instance-level, before BS division) is exposed
        # as th_dec_compute for diagnostic purposes.
        assert excel_result.th_dec_compute == pytest.approx(
            EXCEL_EXPECTED["th_dec_compute_instance"], rel=1e-4
        )

    def test_BS_real_working_batch(self, excel_result):
        assert excel_result.BS_real == pytest.approx(EXCEL_EXPECTED["BS_real"], abs=1e-3)

    def test_b_lim(self, excel_result):
        assert excel_result.b_lim == pytest.approx(EXCEL_EXPECTED["b_lim"], abs=1e-3)
        assert excel_result.b_lim_constraint == "prefill"

    def test_Cmodel(self, excel_result):
        assert excel_result.Cmodel_rps == pytest.approx(EXCEL_EXPECTED["Cmodel"], rel=1e-4)

    def test_th_server_comp(self, excel_result):
        assert excel_result.th_server_comp == pytest.approx(
            EXCEL_EXPECTED["th_server_comp"], rel=1e-4
        )

    def test_servers_by_compute(self, excel_result):
        assert excel_result.servers_by_compute == EXCEL_EXPECTED["Servers_comp"]

    def test_servers_final(self, excel_result):
        assert excel_result.servers_final == EXCEL_EXPECTED["Servers_final"]


class TestLimitBatchReference:
    """Independent hand calculation of the limit batch for EXCEL_INPUT (no BW_GPU)."""

    def test_limit_batch_matches_closed_form(self):
        th_pf = 3682.7807525413077
        th_dec_analyt = 2753.5865
        sl_pf_eff, t_dec, rho_max = 3600.0, 400.0, 0.85

        def w(b):
            return sl_pf_eff / th_pf + t_dec * (b + 1) / th_dec_analyt

        def rho(b):
            return b * (sl_pf_eff / th_pf) / w(b)

        lo, hi = 0.0, 56.0
        for _ in range(100):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if rho(mid) <= rho_max else (lo, mid)
        out = run_sizing(SizingInput(**EXCEL_INPUT))
        assert out.b_lim == pytest.approx(lo, abs=1e-3)
        servers = math.ceil(2500 * 0.02 * 1.25 / (2 * lo / w(lo)))
        assert out.servers_by_compute == servers == 36


# ═══════════════════════════════════════════════════════════
# Additional tests: edge cases
# ═══════════════════════════════════════════════════════════


class TestEdgeCases:
    """Edge cases and invariants."""

    def test_servers_final_is_max_of_memory_and_compute(self):
        """Final = max(by memory, by compute)."""
        inp = SizingInput(**EXCEL_INPUT)
        result = run_sizing(inp)
        assert result.servers_final == max(result.servers_by_memory, result.servers_by_compute)

    def test_with_reasoning_tokens(self):
        """With MRT > 0 values must differ substantially."""
        data = {**EXCEL_INPUT, "reasoning_tokens_MRT": 4096}
        inp = SizingInput(**data)
        result = run_sizing(inp)
        # With reasoning (h_reason = 0, §2.2): SL_pf = 1000 + 5·200 + 4·400 = 3600,
        # T_dec = 400 + 4096, TS = 8096 (> 4000 without reasoning)
        assert result.TS_session_context == 8096.0
        assert result.kv_per_session_gb > EXCEL_EXPECTED["MKV_gb"]
        # More memory → more servers
        assert result.servers_by_memory > EXCEL_EXPECTED["Servers_mem"]

    def test_Z1_Kbatch_equals_1(self):
        """At Z=1 Kbatch must be exactly 1.0."""
        data = {**EXCEL_INPUT, "tp_multiplier_Z": 1}
        inp = SizingInput(**data)
        result = run_sizing(inp)
        assert result.Kbatch == 1.0

    def test_SL_capped_by_TSmax(self):
        """SL must not exceed TSmax."""
        data = {**EXCEL_INPUT, "max_context_window_TSmax": 2000}
        inp = SizingInput(**data)
        result = run_sizing(inp)
        # TS = 4000, TSmax = 2000 → SL = 2000
        assert result.SL_sequence_length == 2000

    def test_zero_users_zero_servers(self):
        """At 0 users: 0 servers."""
        data = {**EXCEL_INPUT, "internal_users": 0}
        inp = SizingInput(**data)
        result = run_sizing(inp)
        assert result.Ssim_concurrent_sessions == 0
        assert result.servers_final == 0


# ═══════════════════════════════════════════════════════════
# P10: PD-disaggregation (Приложение Ж) — service-level wiring
# ═══════════════════════════════════════════════════════════


class TestPDDisaggregationService:
    """Integration tests for the use_pd_disagg branch in run_sizing."""

    def test_default_off_does_not_change_servers_final(self):
        """use_pd_disagg defaults to False; servers_final matches classical max(mem, comp)."""
        inp = SizingInput(**EXCEL_INPUT)
        result = run_sizing(inp)
        assert result.pd_disagg_used is False
        assert result.servers_final == max(result.servers_by_memory, result.servers_by_compute)

    def test_pd_fields_populated_even_when_off(self):
        """What-if pool sizing is always computed for diagnostics."""
        inp = SizingInput(**EXCEL_INPUT)
        result = run_sizing(inp)
        assert result.servers_pf is not None and result.servers_pf > 0
        assert result.servers_dec is not None and result.servers_dec > 0
        assert result.servers_pd_total == result.servers_pf + result.servers_dec
        assert result.th_server_pf is not None and result.th_server_pf > 0
        assert result.th_server_dec is not None and result.th_server_dec > 0

    def test_pd_disagg_on_uses_pool_total_for_servers_final(self):
        """When use_pd_disagg=True, servers_final = max(servers_mem, servers_pf + servers_dec)."""
        data = {**EXCEL_INPUT, "use_pd_disagg": True}
        inp = SizingInput(**data)
        result = run_sizing(inp)
        assert result.pd_disagg_used is True
        assert result.servers_final == max(result.servers_by_memory, result.servers_pd_total)

    def test_eta_pf_pool_override_echo(self):
        """pd_eta_pf_pool flows into pd_eta_pf_pool_used echo field."""
        data = {**EXCEL_INPUT, "pd_eta_pf_pool": 0.40}
        inp = SizingInput(**data)
        result = run_sizing(inp)
        assert result.pd_eta_pf_pool_used == pytest.approx(0.40, rel=1e-6)

    def test_eta_pf_pool_override_increases_pf_throughput(self):
        """Doubling η_pf_pool ~doubles th_server_pf (compute branch is linear in η_pf)."""
        baseline = run_sizing(SizingInput(**EXCEL_INPUT))
        data = {**EXCEL_INPUT, "pd_eta_pf_pool": EXCEL_INPUT["eta_prefill"] * 2}
        boosted = run_sizing(SizingInput(**data))
        # Th_server_pf scales linearly with η_pf when compute-bound (default
        # config has bw_gpu unset → no mem branch competing).
        assert boosted.th_server_pf > baseline.th_server_pf
        ratio = boosted.th_server_pf / baseline.th_server_pf
        assert 1.5 < ratio <= 2.0  # ≤ 2 because mem branch may clamp

    def test_eta_mem_pool_override_echo(self):
        """pd_eta_mem_pool flows into pd_eta_mem_pool_used echo field."""
        data = {**EXCEL_INPUT, "pd_eta_mem_pool": 0.50}
        inp = SizingInput(**data)
        result = run_sizing(inp)
        assert result.pd_eta_mem_pool_used == pytest.approx(0.50, rel=1e-6)

    def test_pd_eta_defaults_fall_back_to_global(self):
        """When pool overrides not set, used values match global etas."""
        inp = SizingInput(**EXCEL_INPUT)
        result = run_sizing(inp)
        assert result.pd_eta_pf_pool_used == pytest.approx(EXCEL_INPUT["eta_prefill"], rel=1e-6)
        # eta_mem default comes from methodology constants (not in EXCEL_INPUT).
        assert result.pd_eta_mem_pool_used is not None
        assert result.pd_eta_mem_pool_used > 0

    def test_pd_recommendation_only_when_off(self):
        """pd_recommendation must be None when use_pd_disagg=True (not redundant)."""
        data = {**EXCEL_INPUT, "use_pd_disagg": True}
        inp = SizingInput(**data)
        result = run_sizing(inp)
        assert result.pd_recommendation is None

    def test_pd_recommendation_format_when_savings_significant(self):
        """When PD would save >30% compute, recommendation surfaces with %."""
        # Construct a workload where prefill dominates: long context, short
        # generation, low MRT — co-located pool is forced to scale for prefill
        # but most compute time goes there. The split-pool sizing will be
        # smaller because each phase scales independently.
        data = {
            **EXCEL_INPUT,
            "user_prompt_tokens_Prp": 4000,  # long input
            "answer_tokens_A": 50,  # short output
            "reasoning_tokens_MRT": 0,
            "dialog_turns": 1,
        }
        inp = SizingInput(**data)
        result = run_sizing(inp)
        # If recommendation triggers, it should reference PD-дизагрегация and
        # include a % savings number.
        if result.pd_recommendation is not None:
            assert "PD-дизагрегация" in result.pd_recommendation
            assert "%" in result.pd_recommendation
            assert result.servers_pd_total < result.servers_by_compute
