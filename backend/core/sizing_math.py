from __future__ import annotations

import math

# Capacity sizing module for LLM deployment (Methodology v2)
#
# Sizing methodology is based on the document:
# "Methodology for calculating the number of servers and GPUs for LLM-inference solutions"
#
# Sizing is performed under two independent constraints:
# 1. GPU memory (model weights and KV-cache) — sections 3-5 (разделы 3-5)
# 2. Compute throughput (tokens/sec, requests/sec) — section 6 (раздел 6)
# Final server count = max(servers_by_memory, servers_by_compute)


# ═══════════════════════════════════════════════════════════
# Section 2: workload definition (Раздел 2)
# ═══════════════════════════════════════════════════════════


def calc_Ssim(iu, pin, cin, eu, pex, cex, J):
    """
    Section 2.1 (Раздел 2.1) — peak number of concurrent sessions.

    Ssim = Nusers × Kpen × Ksim × J  (per segment, then summed)

    Parameters:
    - iu, pin, cin: internal users, penetration, concurrency
    - eu, pex, cex: external users, penetration, concurrency
    - J: number of concurrent sessions per user
    """
    return iu * pin * cin * J + eu * pex * cex * J


def calc_T(SP, Prp, MRT, A):
    """
    Section 2.2 (Раздел 2.2) — average total request+response length in tokens.

    T = SP + Prp + MRT + A
    """
    return SP + Prp + MRT + A


# ═══════════════════════════════════════════════════════════
# Section 3: GPU memory (Раздел 3)
# ═══════════════════════════════════════════════════════════


def calc_model_mem_gb(params_b, bytes_per_param, emp_model, safe_margin):
    """
    Section 3.1 (Раздел 3.1) — memory required for model weights (GiB).

    Mmodel = (P × 10⁹ × Bquant / 1024³) × EMPmodel + SM
    """
    return (params_b * 1e9 * bytes_per_param / (1024**3)) * emp_model + safe_margin


def calc_session_context_TS(SP, Prp, MRT, A, dialog_turns):
    """
    Section 3.2 (Раздел 3.2) — rough session context length (used for KV-cache).

    TS_prp5_s1 = SP + dialog_turns × (Prp + MRT + A)

    Assumes a dialog of dialog_turns messages (default 5).
    """
    return SP + dialog_turns * (Prp + MRT + A)


def calc_sl_pf(SP, Prp, MRT, dialog_turns):
    """
    Section 7.1 (Раздел 7.1) — input sequence length for the prefill phase.

    SL_pf = SP + N_prp × Prp + (N_prp − 1) × MRT

    Unlike SL (full session length used for KV-cache), SL_pf counts only
    the tokens that hit prefill: the system prompt, all user requests in
    the session (N_prp of them), and reasoning tokens of previous turns
    (N_prp − 1, excluding the last one which has not been generated yet).
    Used in TTFT and Th_pf.
    """
    n_prp = dialog_turns
    return SP + n_prp * Prp + max(0, n_prp - 1) * MRT


def calc_ts_agent(
    SP,
    SP_tools,
    C_rag_static,
    Prp,
    C_rag_dynamic,
    MRT,
    A,
    A_tool,
    n_prp,
    k_calls,
):
    """
    Appendix В.4 (Приложение В.4) — TS for agentic architectures (multi-call workloads).

    TS_agent = SP_eff + N_prp × K_calls × (Prp_eff + MRT + A_eff)

    Where (В.1-В.3):
      SP_eff = SP + SP_tools + C_rag_static
      Prp_eff = Prp + C_rag_dynamic
      A_eff = A + A_tool

    With K_calls = 1 and zero add-ons (SP_tools = C_rag_* = A_tool = 0)
    the formula reduces to (2.2) from ``calc_session_context_TS`` —
    backward compatible.

    Used in the KV-cache formula (instead of TS) for agentic scenarios:
    ReAct, Self-Refine, Multi-agent (CrewAI / LangGraph), Function calling.
    """
    SP_eff = SP + SP_tools + C_rag_static
    Prp_eff = Prp + C_rag_dynamic
    A_eff = A + A_tool
    return SP_eff + n_prp * k_calls * (Prp_eff + MRT + A_eff)


def calc_sl_pf_agent(
    SP,
    SP_tools,
    C_rag_static,
    Prp,
    C_rag_dynamic,
    MRT,
    n_prp,
    k_calls,
):
    """
    Appendix В.4 (Приложение В.4) derived — SL_pf for agentic architectures.

    SL_pf_agent = SP_eff + (N_prp × K_calls) × Prp_eff + (N_prp × K_calls − 1) × MRT

    Input-only length for a peak agentic session. With K_calls = 1 and
    zero add-ons it is equivalent to ``calc_sl_pf``. Does not include
    A / A_tool — consistent with the convention in ``calc_sl_pf``
    (previous answers are not counted as prefill).
    """
    SP_eff = SP + SP_tools + C_rag_static
    Prp_eff = Prp + C_rag_dynamic
    total_calls = n_prp * k_calls
    return SP_eff + total_calls * Prp_eff + max(0, total_calls - 1) * MRT


def calc_SL(TS, TSmax):
    """
    Section 3.2 (Раздел 3.2) — context window sequence length.

    SL = min(TS, TSmax)
    """
    return min(TS, TSmax)


def calc_kv_per_session_gb(
    L,
    H,
    SL,
    bytes_state,
    emp_kv,
    num_kv_heads=32,
    num_attention_heads=32,
    head_dim=None,
):
    """
    Section 3.2 (Раздел 3.2) — KV-cache per session for MHA/GQA/MQA (GiB).

    Universal form (preferred, methodology §3.2):
        M_KV = 2 · L · N_kv · head_dim · SL · B_state · EMP_kv / 1024³

    Applies to MHA/GQA/MQA for ANY ratio of H, N_attention, head_dim.
    Correct for non-standard models (e.g. MoE Qwen3-30B-A3B, where
    N_attention · head_dim ≠ H). Activated when head_dim > 0.

    Fallback form (via H · N_kv/N_attention):
        M_KV = 2 · L · H · SL · B_state · EMP_kv · (N_kv/N_attention) / 1024³

    Used when head_dim is not provided. Equivalent to the universal form
    only when H = N_attention · head_dim (standard dense transformers).
    """
    if head_dim is not None and head_dim > 0 and num_kv_heads > 0:
        # Universal form via head_dim — methodology-preferred.
        return (2 * L * num_kv_heads * head_dim * SL * bytes_state * emp_kv) / (1024**3)

    # Fallback: H-based form (assumes H = N_attention · head_dim).
    kv_ratio = num_kv_heads / num_attention_heads if num_attention_heads > 0 else 1.0
    return (2 * L * H * SL * bytes_state * emp_kv * kv_ratio) / (1024**3)


def calc_kv_mla(L, SL, kv_lora_rank, qk_rope_head_dim, bytes_state, emp_kv):
    """
    Section 3.2 (Раздел 3.2) MLA branch — KV-cache for Multi-Head Latent Attention (GiB).

    MKV_MLA_s1 = L × SL × (kv_lora_rank + qk_rope_head_dim) × Bstate × EMPkv / 1024³

    Multi-Head Latent Attention (MLA, DeepSeek V2/V3/R1) compresses K and V
    into a shared latent representation + a small RoPE component, and stores
    one vector per token per layer (not two). Hence the absence of the factor 2.

    Architecture parameters:
      DeepSeek-V3 / R1:  kv_lora_rank=512, qk_rope_head_dim=64
      DeepSeek-V2:       kv_lora_rank=512, qk_rope_head_dim=64

    Returns 0.0 if both parameters are <= 0 (unavailable — caller must
    fall back to the standard formula).
    """
    if kv_lora_rank <= 0 and qk_rope_head_dim <= 0:
        return 0.0
    return L * SL * (kv_lora_rank + qk_rope_head_dim) * bytes_state * emp_kv / (1024**3)


# ═══════════════════════════════════════════════════════════
# Section 4: GPU and Tensor Parallelism (Раздел 4)
# ═══════════════════════════════════════════════════════════


def calc_gpus_per_instance(model_mem_gb, gpu_mem_gb, kavail):
    """
    Section 4.1 (Раздел 4.1) — minimum GPUs per model instance.

    GPUcount_model = ⌈ Mmodel / (GPUmemory × Kavail) ⌉
    """
    return max(1, math.ceil(model_mem_gb / (gpu_mem_gb * kavail)))


def calc_instances_per_server(gpus_per_server, gpus_per_instance):
    """
    Section 4.2 (Раздел 4.2) — model instances per server (without TP factor).

    Ncount_model = ⌊ GPUcount_server / GPUcount_model ⌋
    """
    return max(0, gpus_per_server // gpus_per_instance)


def calc_kv_free_per_instance_gb(gpus_per_instance, gpu_mem_gb, kavail, model_mem_gb):
    """
    Section 4.3 (Раздел 4.3) — free GPU memory available for KV-cache per model instance (GiB).

    GPUmemoryForKV_model = GPUcount_model × GPUmemory × Kavail − Mmodel
    """
    return max(0.0, gpus_per_instance * gpu_mem_gb * kavail - model_mem_gb)


def calc_S_TP(kv_free_gb, kv_per_session_gb):
    """
    Section 4.4 (Раздел 4.4) — max theoretical concurrent sessions at given TP.

    S_TP=n = ⌊ GPUmemoryForKV_model / MKV_s1 ⌋
    """
    if kv_per_session_gb <= 0:
        return 0
    return int(kv_free_gb // kv_per_session_gb)


def calc_Kbatch(S_TP_z, S_TP_base, C):
    """
    Section 4.4 (Раздел 4.4) — throughput uplift factor from TP and Batch Size.

    Kbatch = (S_TP_z / S_TP_base) × ((S_TP_base + C) / (S_TP_z + C))

    With Z=1 → S_TP_z == S_TP_base → Kbatch = 1.0
    """
    if S_TP_base <= 0 or S_TP_z <= 0:
        return 1.0
    return (S_TP_z / S_TP_base) * ((S_TP_base + C) / (S_TP_z + C))


# ═══════════════════════════════════════════════════════════
# Section 5: servers by memory (Раздел 5)
# ═══════════════════════════════════════════════════════════


def calc_instances_per_server_tp(gpus_per_server, gpus_per_instance, Z):
    """
    Section 5.1 (Раздел 5.1) — model instances per server with TP factored in.

    NcountTP_model = ⌊ GPUcount_server / (Z × GPUcount_model) ⌋
    """
    total_gpus_per_instance_tp = Z * gpus_per_instance
    if total_gpus_per_instance_tp <= 0:
        return 0
    return gpus_per_server // total_gpus_per_instance_tp


def calc_sessions_per_server(NcountTP, S_TP_z):
    """
    Section 5.1 (Раздел 5.1) — concurrent sessions supported per server.

    Sserver = NcountTP_model × S_TP_z
    """
    return NcountTP * S_TP_z


def calc_servers_by_memory(Ssim, Sserver):
    """
    Section 5.2 (Раздел 5.2) — number of servers by memory.

    Servers_mem = ⌈ Ssim / Sserver ⌉
    """
    if Sserver <= 0:
        return math.inf
    return math.ceil(Ssim / Sserver)


# ═══════════════════════════════════════════════════════════
# Section 6: servers by compute throughput (Раздел 6)
# ═══════════════════════════════════════════════════════════


def calc_FPS(params_billions):
    """
    Section 6.1 (Раздел 6.1) — FLOP per token (baseline estimate).

    FPS = 2 × P × 10⁹

    Accepts either P_total (for dense) or P_active (for MoE — only
    active parameters participate in the forward pass per token).
    """
    return 2 * params_billions * 1e9


def calc_p_effective(p_dense, p_moe, n_experts, k_experts, bs_real=1):
    """
    Section 6.1 (Раздел 6.1) — effective parameter count read from HBM per decode step.

    P_effective(BS_real) = P_dense + P_moe × [1 − (1 − k/N_experts)^BS_real]

    For dense models (P_moe = 0) the formula degenerates to P_dense.
    For MoE at BS = 1 about k/N_experts experts are covered; for large
    BS the statistical coverage approaches the full sum (P_dense + P_moe).

    Used in the memory-bandwidth-bound decode formula (§6.1 H-7) —
    reflects the actual weight volume read from memory per forward
    pass of a batch.
    """
    if p_moe <= 0 or n_experts <= 0 or k_experts <= 0:
        return p_dense
    coverage = 1.0 - (1.0 - k_experts / n_experts) ** bs_real
    return p_dense + p_moe * coverage


def calc_Tdec(A, MRT):
    """
    Section 6.1 (Раздел 6.1) — tokens generated in the decode phase per request.

    Tdec = A + MRT
    """
    return A + MRT


def calc_th_prefill_analyt(Fcount_model_flops, eta_pf, Kbatch, FPS, L, H, SL):
    """
    Section 6.1 (Раздел 6.1) — analytical prefill throughput for static batching (tokens/sec).

    Th_pf_analyt ≈ (Fcount_model × η_pf × Kbatch) / (FPS + 4 × L × H × SL)

    Applies to engines with static batching (offline scripts,
    Triton without inflight, research harnesses): all batch requests
    start simultaneously, prefill parallelizes across the batch — hence
    the K_batch uplift.

    For continuous batching (vLLM, SGLang, TGI, Triton+inflight) use
    ``calc_th_prefill_cb_compute`` (without K_batch) and
    ``calc_th_prefill_cb_mem``, taking ``min(compute, mem)``.
    """
    denominator = FPS + 4 * L * H * SL
    if denominator <= 0 or Fcount_model_flops <= 0:
        return 0.0
    return (Fcount_model_flops * eta_pf * Kbatch) / denominator


def calc_th_prefill_cb_compute(Fcount_model_flops, eta_pf, FPS, L, H, sl_pf_eff):
    """
    Section 6.1 (Раздел 6.1) — compute-bound prefill ceiling in continuous batching (tokens/sec).

    Th_pf^cb,compute(SL_pf) = F_count × η_pf / (FPS + 4 × L × H × SL_pf)

    Same shape as ``calc_th_prefill_analyt`` with K_batch = 1 — in
    continuous batching all prefill tokens are processed in one slice
    without static-batch uplift.
    """
    denominator = FPS + 4 * L * H * sl_pf_eff
    if denominator <= 0 or Fcount_model_flops <= 0:
        return 0.0
    return Fcount_model_flops * eta_pf / denominator


def calc_th_prefill_cb_mem(
    c_pf,
    bw_gpu_gbs,
    eta_mem,
    p_effective_at_bs_plus_1,
    b_quant,
    mkv_gb,
    bs_real,
    o_fixed_gb=0.0,
    k_kv=1.0,
):
    """
    Section 6.1 (Раздел 6.1) — memory-bandwidth-bound prefill ceiling in continuous batching (tokens/sec).

    Th_pf^cb,mem = (C_pf × BW_inst × 10⁹ × η_mem)
                 / (P_eff(b + 1) × 10⁹ × B_quant
                    + b × M_KV × k_KV × 1024³
                    + O_fixed × 1024³)

    ``bw_gpu_gbs`` is the memory bandwidth of the whole instance
    (BW_inst = BW_GPU · GPU_TP · η_TP^bw, ``calc_bw_inst``); ``bs_real`` is the
    number of other calls the new call finds in work (b, may be fractional);
    ``k_kv`` is the KV read multiplicity (``calc_k_kv``).

    C_pf — chunked-prefill step budget (vLLM max_num_batched_tokens minus
    the decode share). Typically 32-512 tokens. Dominates for BS_real ≥ 4
    on MoE with typical C_pf.

    Returns 0.0 if bw_gpu_gbs <= 0 or c_pf <= 0.
    """
    if bw_gpu_gbs is None or bw_gpu_gbs <= 0 or c_pf <= 0:
        return 0.0
    numerator = c_pf * bw_gpu_gbs * 1e9 * eta_mem
    denominator = (
        p_effective_at_bs_plus_1 * 1e9 * b_quant
        + bs_real * mkv_gb * k_kv * (1024**3)
        + o_fixed_gb * (1024**3)
    )
    if denominator <= 0:
        return 0.0
    return numerator / denominator


def select_th_prefill(th_compute, th_mem):
    """
    Section 6.1 (Раздел 6.1) — pick the binding prefill throughput in continuous batching.

    Th_pf^cb = min(Th_pf^cb,compute, Th_pf^cb,mem)

    Returns (value, mode), where mode ∈ {"compute", "memory", "compute_only",
    "memory_only", "none"} — analogous to ``select_th_decode``.
    """
    if th_compute <= 0 and th_mem <= 0:
        return 0.0, "none"
    if th_mem <= 0:
        return th_compute, "compute_only"
    if th_compute <= 0:
        return th_mem, "memory_only"
    if th_mem < th_compute:
        return th_mem, "memory"
    return th_compute, "compute"


def calc_th_decode_analyt(Fcount_model_flops, eta_dec, Kbatch, FPS, L, H, SL, Tdec):
    """
    Section 6.1 (Раздел 6.1) — analytical compute-bound decode throughput (tokens/sec).

    Th_dec_analyt ≈ (Fcount_model × η_dec × Kbatch) / (FPS + 4 × L × H × (SL + (Tdec−1)/2))
    """
    denominator = FPS + 4 * L * H * (SL + (Tdec - 1) / 2)
    if denominator <= 0 or Fcount_model_flops <= 0:
        return 0.0
    return (Fcount_model_flops * eta_dec * Kbatch) / denominator


def calc_th_decode_mem(
    bw_gpu_gbs,
    eta_mem,
    params_billions,
    b_quant,
    mkv_gb,
    bs_real=1,
    o_fixed_gb=0.0,
    k_kv=1.0,
):
    """
    Section 6.1 (Раздел 6.1) H-7 — memory-bandwidth-bound decode throughput (tokens/sec).

    Th_dec_mem(n) = (BW_inst × 10⁹ × η_mem)
                  / (P_eff(n) × 10⁹ × B_quant
                     + n × M_KV × k_KV × 1024³
                     + O_fixed × 1024³)

    ``bw_gpu_gbs`` is BW_inst of the whole instance (``calc_bw_inst``); ``bs_real``
    is n, the number of calls in work (b + 1 in the working-batch model).

    For P1: P_eff = params_billions (treated as P_active until P3 adds MoE
    accounting); BS_real = 1 (until P4 adds iterative coupling).

    Returns 0.0 if bw_gpu_gbs is not provided — in that case the mem branch
    is skipped and th_dec stays compute-bound.
    """
    if bw_gpu_gbs is None or bw_gpu_gbs <= 0:
        return 0.0
    numerator = bw_gpu_gbs * 1e9 * eta_mem
    denominator = (
        params_billions * 1e9 * b_quant
        + bs_real * mkv_gb * k_kv * (1024**3)
        + o_fixed_gb * (1024**3)
    )
    if denominator <= 0:
        return 0.0
    return numerator / denominator


def select_th_decode(th_compute, th_mem):
    """
    Section 6.1 (Раздел 6.1) — pick the binding decode throughput.

    Th_dec = min(Th_dec^compute, Th_dec^mem) when both are defined;
    otherwise the only available value.

    Returns (value, mode), where mode ∈ {"compute", "memory", "compute_only",
    "memory_only", "none"}:
      - "compute"      — both branches computed, compute < mem (compute-bound)
      - "memory"       — both branches computed, mem < compute (memory-bound)
      - "compute_only" — bw_gpu not provided, only compute is computed
      - "memory_only"  — compute = 0 (degenerate case)
      - "none"         — both = 0 (error / invalid input)
    """
    if th_compute <= 0 and th_mem <= 0:
        return 0.0, "none"
    if th_mem <= 0:
        return th_compute, "compute_only"
    if th_compute <= 0:
        return th_mem, "memory_only"
    if th_mem < th_compute:
        return th_mem, "memory"
    return th_compute, "compute"


def calc_Cmodel(sl_pf_eff, th_pf, Tdec, th_dec_per_session, bs_real=1):
    """
    Section 6.2 (Раздел 6.2) — average requests/sec per model instance (v3).

    C_model(BS_real) = BS_real / (SL_pf^eff / Th_pf + T_dec / Th_dec_per_session)

    With BS_real = 1 this is equivalent to the prior v2 formula
    (1 / time_per_request). Th_dec_per_session is the per-session decode
    throughput at the given BS_real (after dividing the compute branch
    by BS_real and applying K_spec). See iter §6.4.
    """
    if th_pf <= 0 or th_dec_per_session <= 0 or bs_real <= 0:
        return 0.0
    time_per_request = sl_pf_eff / th_pf + Tdec / th_dec_per_session
    if time_per_request <= 0:
        return 0.0
    return bs_real / time_per_request


def calc_bs_real(ssim, ncount_per_server, servers, bs_max=None):
    """
    Section 6.2 / 6.4 (Раздел 6.2 / 6.4) — actual batch size per model instance.

    BS_real = min(BS_max, ⌈Ssim / (Ncount·Servers)⌉)

    BS_max — memory ceiling (S_TP_z). If not provided, no ceiling is applied.
    Minimum is always 1 (degenerate case — 0 requests).
    """
    if servers <= 0 or ncount_per_server <= 0:
        return 1
    raw = math.ceil(ssim / (ncount_per_server * servers))
    capped = max(1, raw)
    if bs_max is not None and bs_max > 0:
        return min(int(bs_max), capped)
    return capped


def calc_th_server_comp(Ncount_model, Cmodel):
    """
    Section 6.3 (Раздел 6.3) — per-server throughput (req/sec).

    Th_server_comp = Ncount_model × Cmodel
    """
    return Ncount_model * Cmodel


def calc_ttft(sl_pf_eff, th_pf, th_dec, t_overhead=0.0):
    """
    Section 7.1 (Раздел 7.1) — Time To First Token (TTFT).

    TTFT_analyt = SL_pf^eff / Th_pf + 1 / Th_dec + T_overhead

    Where SL_pf^eff = SL_pf · (1 − η_cache) — effective prefill length
    after prefix-caching. Resolved by the caller (sizing_service).
    T_overhead is constant per-request overhead (tokenization, proxy,
    admission), §7.1 / §Е.5.

    P2 change: replaces SL with SL_pf and adds T_overhead. Behavior with
    sl_pf_eff = SL and t_overhead = 0 matches the prior formula —
    migration is backward compatible for callers passing positional args.
    """
    if th_pf <= 0 or th_dec <= 0:
        return float("inf")
    return sl_pf_eff / th_pf + 1.0 / th_dec + t_overhead


def calc_generation_time(T_out, th_dec):
    """
    Section 7.2 (Раздел 7.2) — total generation time across all tokens.

    GenerationTime_analyt = T_out / Th_dec
    """
    if th_dec <= 0:
        return float("inf")
    return T_out / th_dec


def calc_e2e_latency(ttft, generation_time):
    """
    Section 7.2 (Раздел 7.2) — end-to-end latency (per-request, BS-aware via th_dec_per_session).

    e2eLatency_analyt = TTFT_analyt + GenerationTime_analyt
    """
    return ttft + generation_time


def calc_e2e_latency_load(bs_real, cmodel_rps):
    """
    Section 7.2 (Раздел 7.2) — end-to-end latency under sustained load (Little's law).

    e2eLatency_load(BS_real) = BS_real / C_model(BS_real)

    Average request residence time in the system at steady-state load.
    Grows with BS (queue waiting), whereas e2eLatency_analyt grows
    sub-linearly via the per-session th_dec.

    For SLA validation we use max(analyt, load) — to catch
    "load-induced" violations invisible in the single-request formula.
    """
    if cmodel_rps <= 0:
        return float("inf")
    return bs_real / cmodel_rps


def calc_servers_by_compute(Ssim, R, KSLA, th_server_comp):
    """
    Section 6.4 (Раздел 6.4) — number of servers by throughput.

    Servers_comp = ⌈ (Ssim × R × KSLA) / Th_server_comp ⌉
    """
    if th_server_comp <= 0:
        return math.inf
    return math.ceil((Ssim * R * KSLA) / th_server_comp)


# ═══════════════════════════════════════════════════════════
# Sections 6.1–6.4, 7.1–7.2: instance batch by active LLM calls
# (Разделы 6.1–6.4, 7.1–7.2: батч по активным вызовам, предельный батч)
# ═══════════════════════════════════════════════════════════

# Таблица Е.5б (черновик): η_TP^bw — эффективность масштабирования BW по GPU экземпляра.
ETA_TP_BW_NVLINK: dict[int, float] = {1: 1.00, 2: 0.90, 4: 0.75, 8: 0.60}
ETA_TP_BW_PCIE: dict[int, float] = {1: 1.00, 2: 0.85, 4: 0.65, 8: 0.50}

# Допустимая загрузка prefill по умолчанию (ρ_pf^max, §6.2).
RHO_PF_MAX_DEFAULT = 0.85
# Порог запаса δ для статуса «результат чувствителен к входам» (§6.4).
DELTA_SENSITIVE = 0.1


def classify_interconnect(interconnect):
    """
    Table Е.5б column for an interconnect label: ``"pcie"`` for PCIe,
    ``"nvlink"`` otherwise. An unknown (or unset) interconnect uses the
    NVLink column (Е.5б).
    """
    if isinstance(interconnect, str) and interconnect.strip().lower().startswith("pcie"):
        return "pcie"
    return "nvlink"


def calc_eta_tp_bw(gpu_tp, interconnect="nvlink"):
    """
    Table Е.5б — η_TP^bw for ``gpu_tp`` GPUs in the TP group of one stage.

    1 → 1.0; 2/4/8 from the table (NVLink or PCIe column); other values are
    interpolated linearly in log2(GPU_TP); GPU_TP > 8 takes the row for 8.
    """
    table = ETA_TP_BW_PCIE if classify_interconnect(interconnect) == "pcie" else ETA_TP_BW_NVLINK
    if gpu_tp <= 1:
        return table[1]
    if gpu_tp >= 8:
        return table[8]
    keys = sorted(table)
    for lo, hi in zip(keys, keys[1:]):
        if lo <= gpu_tp <= hi:
            frac = (math.log2(gpu_tp) - math.log2(lo)) / (math.log2(hi) - math.log2(lo))
            return table[lo] + (table[hi] - table[lo]) * frac
    return table[8]  # pragma: no cover - keys cover [1, 8]


def calc_bw_inst(bw_gpu_gbs, gpu_tp, eta_tp_bw):
    """
    Section 6.1 — memory bandwidth of one model instance (GB/s).

    BW_inst = BW_GPU · GPU_TP · η_TP^bw
    """
    return bw_gpu_gbs * gpu_tp * eta_tp_bw


def calc_k_kv(gpu_tp, n_kv, is_mla=False):
    """
    Section 6.1 — KV read multiplicity under replicated KV heads.

    k_KV = GPU_TP / min(GPU_TP, N_kv); for MLA the latent lives on every card,
    so k_KV = GPU_TP.
    """
    if gpu_tp <= 1:
        return 1.0
    if is_mla:
        return float(gpu_tp)
    return gpu_tp / min(gpu_tp, max(1, n_kv))


def calc_service_time(sl_pf_eff, th_pf, t_dec, th_dec):
    """
    Section 6.2 — time one LLM call spends in the engine at batch b.

    W(b) = SL_pf^eff / Th_pf(b) + T_dec / Th_dec(b + 1)

    ``th_pf`` is taken at b, ``th_dec`` at b + 1. Returns ``inf`` if any
    throughput is not positive.
    """
    if th_pf <= 0 or th_dec <= 0:
        return float("inf")
    return sl_pf_eff / th_pf + t_dec / th_dec


def calc_C_at_batch(b, w):
    """Section 6.2 — C^model(b) = b / W(b) (calls/sec per instance); 0 if W is not finite."""
    if b <= 0 or w <= 0 or math.isinf(w):
        return 0.0
    return b / w


def calc_rho_pf(b, sl_pf_eff, th_pf, w):
    """
    Section 6.2 — prefill utilisation ρ_pf(b) = C(b) · SL_pf^eff / Th_pf(b).

    Mean number of calls in prefill at the same moment.
    """
    if b <= 0:
        return 0.0
    if th_pf <= 0 or w <= 0 or math.isinf(w):
        return float("inf")
    return b * (sl_pf_eff / th_pf) / w


def calc_t_wait_pf(rho_pf, sl_pf_eff, th_pf):
    """
    Section 6.2 — mean wait for the start of prefill, M/D/1 (Pollaczek–Khinchine).

    T_wait^pf = ρ / (2 (1 − ρ)) · SL_pf^eff / Th_pf; ∞ at ρ ≥ 1; 0 at ρ = 0.
    """
    if rho_pf <= 0:
        return 0.0
    if rho_pf >= 1 or th_pf <= 0:
        return float("inf")
    return rho_pf / (2.0 * (1.0 - rho_pf)) * sl_pf_eff / th_pf


def calc_e2e_latency_load_at_batch(w, t_wait_pf, t_overhead):
    """Section 7.2 — e2eLatency_load(b) = W(b) + T_wait^pf(b) + T_overhead."""
    return w + t_wait_pf + t_overhead


def calc_ttft_at_batch(t_wait_pf, sl_pf_eff, th_pf, th_dec, t_overhead):
    """
    Section 7.1 — TTFT(b) = T_wait^pf(b) + SL_pf^eff / Th_pf(b) + 1 / Th_dec(b + 1) + T_overhead.
    """
    if th_pf <= 0 or th_dec <= 0:
        return float("inf")
    return t_wait_pf + sl_pf_eff / th_pf + 1.0 / th_dec + t_overhead


def calc_b_mem(bs_max, with_margin=False):
    """
    Section 6.4, constraint 1 — largest mean batch allowed by KV memory.

    Default (KV for all open sessions, sync wait): b_mem = BS_max − 1.
    With a margin for batch fluctuations (async wait): b + 1 + 2·√(b + 1) ≤ BS_max,
    i.e. b_mem = BS_max + 1 − 2·√(BS_max + 1). May be ≤ 0 (BS_max ≤ 3).
    """
    if with_margin:
        return bs_max + 1 - 2.0 * math.sqrt(bs_max + 1)
    return float(bs_max - 1)


def calc_session_load_q(r, k_sla, k_calls, e2e_load, t_tools):
    """Section 6.4, constraint 3 — q = R · K_SLA · (K_calls · e2eLatency_load + t_tools)."""
    return r * k_sla * (k_calls * e2e_load + t_tools)


def calc_w_q(r, k_sla, k_calls, t_tools):
    """
    Section 6.4 — largest call latency keeping q ≤ 1.

    W_q = (1 / (R · K_SLA) − t_tools) / K_calls; with K_SLA = 1 it is W_q^nom.
    """
    return (1.0 / (r * k_sla) - t_tools) / k_calls


def calc_delta(limit, value_at_zero):
    """Section 6.4 — relative margin δ = (limit − value at b = 0) / limit."""
    if limit <= 0:
        return 0.0
    return (limit - value_at_zero) / limit


def find_max_batch(ok, hi, grid=512):
    """
    Section 6.4 — largest b ∈ [0; hi] at which the predicate ``ok`` holds.

    ``None`` if ``ok(0)`` is false. The scale is scanned on a grid up to the
    first violation and refined by bisection in the last interval, so a
    non-monotone empirical table yields the batch before the first violation.
    """
    hi = float(hi)
    if not ok(0.0):
        return None
    if hi <= 0:
        return 0.0
    prev = 0.0
    bad = None
    for i in range(1, grid + 1):
        x = hi * i / grid
        if not ok(x):
            bad = x
            break
        prev = x
    if bad is None:
        return hi
    lo, up = prev, bad
    for _ in range(60):
        mid = (lo + up) / 2.0
        if ok(mid):
            lo = mid
        else:
            up = mid
    return lo


def calc_c_lim(c_of_b, b_lim, grid=64):
    """
    Section 6.4 — C_lim = max over 0 < b ≤ b_lim of C^model(b).

    The maximum over a segment (not the value at b_lim) covers non-monotone
    empirical tables; for analytic formulas C_lim = C(b_lim).
    """
    if b_lim <= 0:
        return 0.0
    best = c_of_b(b_lim)
    for i in range(1, grid):
        best = max(best, c_of_b(b_lim * i / grid))
    return best


def solve_working_batch(c_of_b, lam_inst, hi, grid=512):
    """
    Section 6.2 — BS_real = min{b ≥ 0 : C^model(b) ≥ λ_inst}, b ∈ [0; hi].

    ``None`` if there is no root up to ``hi``. Found on a grid and refined by
    bisection (the smallest root is the stable state).
    """
    if lam_inst <= 0:
        return 0.0
    hi = float(hi)
    if hi <= 0:
        return None
    prev = 0.0
    found = None
    for i in range(1, grid + 1):
        x = hi * i / grid
        if c_of_b(x) >= lam_inst:
            found = x
            break
        prev = x
    if found is None:
        return None
    lo, up = prev, found
    for _ in range(60):
        mid = (lo + up) / 2.0
        if c_of_b(mid) >= lam_inst:
            up = mid
        else:
            lo = mid
    return up


def calc_servers_cap(ssim_branches, n_instances, b_lim):
    """
    Section 6.4 — upper bound on servers under sync wait.

    Servers_cap = ⌈S_sim · P_par / (N_TP · (⌊b_lim⌋ + 1))⌉: calls of one session
    are sequential, so an instance with ≤ ⌊b_lim⌋ + 1 sessions never exceeds b_lim.
    """
    if n_instances <= 0:
        return math.inf
    return math.ceil(ssim_branches / (n_instances * (math.floor(b_lim) + 1)) - 1e-9)


# ═══════════════════════════════════════════════════════════
# Section Ж: PD-disaggregation (split prefill / decode pools)
# ═══════════════════════════════════════════════════════════


def calc_th_server_pf(NcountTP, th_pf, sl_pf_eff):
    """
    Appendix Ж.2 (Приложение Ж.2) — server throughput in the prefill pool (req/sec).

    Th_pf^server = NcountTP × Th_pf / SL_pf^eff

    In a PD-disaggregated topology the prefill pool runs only the prefill
    phase (TTFT-bounded), and per-request time per instance =
    SL_pf^eff / Th_pf. Hence C_model_pf = Th_pf / SL_pf^eff (req/sec per
    instance), and a server with NcountTP instances produces
    NcountTP × C_model_pf req/sec.
    """
    if sl_pf_eff <= 0 or th_pf <= 0 or NcountTP <= 0:
        return 0.0
    return NcountTP * th_pf / sl_pf_eff


def calc_th_server_dec(NcountTP, th_dec_per_session, bs_real, Tdec):
    """
    Appendix Ж.2 (Приложение Ж.2) — server throughput in the decode pool (req/sec).

    Th_dec^server = NcountTP × BS_real × Th_dec_per_session / T_dec

    In a PD-disaggregated topology the decode pool serves BS_real
    concurrent decode sessions per instance; each session yields
    Th_dec_per_session tokens/sec, and a request needs T_dec tokens.
    Hence C_model_dec = BS_real × Th_dec_per_session / T_dec (req/sec per
    instance), and Th_dec^server = NcountTP × C_model_dec.
    """
    if Tdec <= 0 or th_dec_per_session <= 0 or bs_real <= 0 or NcountTP <= 0:
        return 0.0
    return NcountTP * bs_real * th_dec_per_session / Tdec


# ═══════════════════════════════════════════════════════════
# Section И: VLM / OCR pipeline (P9a — VLM single-pass online)
# ═══════════════════════════════════════════════════════════


def calc_v_tok(w_px, h_px, patch_eff, n_ch=1):
    """
    Appendix И.3.1 (Приложение И.3.1) — visual token count after the vision encoder.

    V_tok = ⌈(W_px · H_px) / patch_eff²⌉ · n_ch

    The vision encoder splits the image into patches (after spatial-merge for
    Qwen2.5-VL / InternVL-2.5 the effective patch size patch_eff ≈ 28). Each
    patch → one embedding → one visual token in the LLM decoder.
    The n_ch multiplier handles grayscale models (1) or multi-stream RGB
    (rarely > 1).
    """
    if w_px <= 0 or h_px <= 0 or patch_eff <= 0 or n_ch <= 0:
        return 0
    return math.ceil((w_px * h_px) / (patch_eff * patch_eff)) * n_ch


def calc_sl_pf_vlm(v_tok, n_prompt_txt):
    """
    Appendix И.3.1 (Приложение И.3.1) — VLM prefill length (visual + text tokens).

    SL_pf^VLM = V_tok + N_prompt^txt

    All visual tokens hit prefill together with the text instruction
    (system prompt + task description). The decode side generates only
    the output JSON (see ``calc_sl_dec_vlm``).
    """
    if v_tok < 0 or n_prompt_txt < 0:
        return 0
    return v_tok + n_prompt_txt


def calc_sl_dec_vlm(n_fields, tok_field):
    """
    Appendix И.3.1 (Приложение И.3.1) — output tokens per page (decode).

    SL_dec^VLM = N_fields · tok_field

    N_fields — number of fields extracted into the JSON response.
    tok_field — average tokens per field (typically 30-100).
    """
    if n_fields <= 0 or tok_field <= 0:
        return 0
    return n_fields * tok_field


def calc_t_page_vlm(sl_pf_vlm_eff, th_pf_vlm, sl_dec_vlm, th_dec_vlm, t_ovh_vlm=0.0):
    """
    Appendix И.4.1 (Приложение И.4.1) — VLM single-pass per-page latency (sec).

    t_page^VLM(BS_real) = SL_pf^VLM,eff / Th_pf^VLM(BS_real)
                       + SL_dec^VLM / Th_dec^VLM(BS_real)
                       + T_ovh^VLM

    Where SL_pf^VLM,eff = SL_pf^VLM · (1 − η_cache^VLM); for VLM
    η_cache ≈ 0 (visual tokens are unique per page, prefix cache is not
    applicable). T_ovh — per-page overhead (preprocessing, postprocessing).

    Throughput Th_pf^VLM and Th_dec^VLM depend on BS_real (number of
    concurrent pages per instance) — resolved by the caller
    (vlm_sizing_service). Returns inf if any throughput value is zero.
    """
    if th_pf_vlm <= 0 or th_dec_vlm <= 0:
        return float("inf")
    return sl_pf_vlm_eff / th_pf_vlm + sl_dec_vlm / th_dec_vlm + t_ovh_vlm


# ── P9b: OCR + LLM two-pass online (Приложение И.3.2-И.3.4, И.4.2) ──


def calc_t_ocr_gpu(r_ocr_gpu):
    """
    Appendix И.3.2 (Приложение И.3.2) — OCR per-page time on a single GPU (sec).

    t_OCR^GPU = 1 / R_OCR^GPU(engine, dpi)

    R_OCR^GPU is calibrated (see И.7.2): pages/sec on one GPU at a given
    OCR engine (PaddleOCR-GPU, EasyOCR, Tesseract-GPU) and document DPI.
    DPI dependency is roughly quadratic: 300 → 600 DPI → ×4 time.
    """
    if r_ocr_gpu <= 0:
        return float("inf")
    return 1.0 / r_ocr_gpu


def calc_t_ocr_cpu(r_ocr_core, n_cores):
    """
    Appendix И.3.3 (Приложение И.3.3) — OCR time on CPU (sec).

    t_OCR^CPU = 1 / (R_OCR^core · n_cores)

    Tesseract-class engines. CPU-OCR is not part of GPU sizing
    (N_GPU^OCR=0): the CPU pool is sized separately, and only the LLM
    stage carries over to the GPU pool with a reduced latency budget.
    """
    if r_ocr_core <= 0 or n_cores <= 0:
        return float("inf")
    return 1.0 / (r_ocr_core * n_cores)


def calc_l_text(chars_page, c_token):
    """
    Appendix И.3.4 (Приложение И.3.4) — recognized text length in tokens.

    L_text = chars_page / c_token

    c_token — characters per token:
      3.5 — mixed Russian/English text
      4.0 — pure English
      2.8 — Cyrillic
    """
    if chars_page <= 0 or c_token <= 0:
        return 0.0
    return chars_page / c_token


def calc_sl_pf_llm_after_ocr(l_text, n_prompt_sys):
    """
    Appendix И.3.4 (Приложение И.3.4) — LLM-stage prefill length after OCR.

    SL_pf^LLM = L_text + N_prompt^sys

    L_text — tokens of recognized text (see ``calc_l_text``).
    N_prompt^sys — system prompt for field extraction.
    """
    if l_text < 0 or n_prompt_sys < 0:
        return 0.0
    return l_text + n_prompt_sys


def calc_n_gpu_ocr_online(c_peak, t_ocr_gpu, eta_ocr):
    """
    Appendix И.4.2 (Приложение И.4.2) — GPUs in the OCR pool for online load.

    N_GPU^OCR,online = ⌈C_peak · t_OCR^GPU / η_OCR⌉

    Each GPU processes 1/t_OCR pages/s; for a peak load of C_peak
    concurrent pages we need C_peak · t_OCR / η_OCR GPUs. η_OCR (0.7-0.85,
    И.4.2) accounts for pool idle time on batching and data loading.
    """
    if t_ocr_gpu == float("inf") or t_ocr_gpu <= 0 or eta_ocr <= 0:
        return math.inf
    return math.ceil(c_peak * t_ocr_gpu / eta_ocr)


def calc_t_llm_target(sla_page, t_ocr, t_handoff=0.0):
    """
    Appendix И.4.2 (Приложение И.4.2) — SLA budget for the LLM stage after OCR (sec).

    t_LLM^target = SLA_page − t_OCR − T_handoff

    T_handoff — overhead for handing OCR output to the LLM (network,
    serialization); typically 0 for in-process pipelines.

    May return ≤ 0 if OCR + handoff exceeds the SLA — caller must detect
    the infeasible scenario.
    """
    return sla_page - t_ocr - t_handoff


# ── P9c: Batch-mode sizing ──


def calc_replica_page_rate(n, t_page, th_pf_instance, sl_pf_eff):
    """
    Pages per second of one replica at concurrency ``n``.

    min(n / t_page(n), Th_pf(n − 1) / SL_pf_eff)

    ``t_page(n)`` is the time until one page finishes while the replica
    keeps ``n`` pages in flight, so the replica completes ``n`` pages in
    that time. ``th_pf_instance`` is the instance-level prefill throughput
    already evaluated at concurrency ``n − 1`` (tokens/s, not divided by
    the number of calls). The second term is the ceiling when prefill is
    limited by memory. It does not apply when there is no prefill work
    (``sl_pf_eff <= 0``).

    Returns 0 when this concurrency cannot be served.
    """
    if n <= 0 or not math.isfinite(t_page) or t_page <= 0:
        return 0.0
    session_rate = n / t_page
    if sl_pf_eff <= 0:
        return session_rate
    if not math.isfinite(th_pf_instance) or th_pf_instance <= 0:
        return 0.0
    return min(session_rate, th_pf_instance / sl_pf_eff)


def calc_batch_x_lim(page_rates):
    """
    Best pages/s of one replica over the concurrency grid.

    X_lim = max over 1 ≤ n ≤ BS_max of ``calc_replica_page_rate``.
    Returns 0 when no concurrency can be served.
    """
    best, _n = calc_batch_x_lim_at((i + 1, rate) for i, rate in enumerate(page_rates))
    return best


def calc_batch_x_lim_at(indexed_rates):
    """
    Best pages/s of one replica and the concurrency where it is reached.

    Accepts ``(n, page_rate)`` pairs. On a tie the smaller concurrency is kept.
    Returns ``(0.0, None)`` when no concurrency can be served.
    """
    best = 0.0
    best_n = None
    for n, rate in indexed_rates:
        if rate is None or not math.isfinite(rate) or rate <= best:
            continue
        best = rate
        best_n = n
    return best, best_n


def _batch_pages_per_replica(t_page_at_bs_max, bs_max, pages_per_sec_per_replica):
    """
    Pages/s of one replica.

    General form: the caller passes ``pages_per_sec_per_replica`` (X_lim).
    Simple form, used when that argument is omitted: X = BS_max / t_page(BS_max).
    That is exact when the page rate does not fall as the batch grows and the
    prefill ceiling does not bind, so the maximum is at BS_max.

    Returns None when the rate is unusable.
    """
    if pages_per_sec_per_replica is not None:
        rate = pages_per_sec_per_replica
    else:
        if bs_max <= 0 or not math.isfinite(t_page_at_bs_max) or t_page_at_bs_max <= 0:
            return None
        rate = bs_max / t_page_at_bs_max
    if not math.isfinite(rate) or rate <= 0:
        return None
    return rate


def calc_n_gpu_batch(
    d_pages,
    t_page_at_bs_max,
    w_seconds,
    eta_batch,
    bs_max,
    gpus_per_replica,
    pages_per_sec_per_replica=None,
):
    """
    GPUs in a batch pool that must finish ``d_pages`` inside the window.

    N_GPU = gpus_per_replica · ⌈ D / (W · η_batch · X) ⌉

    ``bs_max`` and ``gpus_per_replica`` are required. There is no default
    that would size the pool as one page on one GPU.

    X is pages per second of one replica (see ``_batch_pages_per_replica``).
    GPUs are added in whole replicas: the ceiling is on the replica count,
    then multiplied by the GPUs of one replica.

    The simple form is the same expression with X = BS_max / t_page(BS_max):

    N_GPU = gpus_per_replica · ⌈ D · t_page(BS_max) / (BS_max · W · η_batch) ⌉

    A caller that really has one page on one GPU (the OCR pool, where
    ``t_page`` is already seconds per page per GPU) passes ``bs_max=1``
    and ``gpus_per_replica=1`` itself.

    Returns math.inf on invalid inputs (caller must detect) and 0 when
    there are no pages to process.
    """
    if w_seconds <= 0 or eta_batch <= 0 or gpus_per_replica <= 0 or bs_max <= 0:
        return math.inf
    pages_per_sec = _batch_pages_per_replica(t_page_at_bs_max, bs_max, pages_per_sec_per_replica)
    if pages_per_sec is None:
        return math.inf
    if d_pages <= 0:
        return 0
    replicas = math.ceil(d_pages / (w_seconds * eta_batch * pages_per_sec))
    return int(gpus_per_replica) * replicas


def calc_window_sufficient(
    w_seconds,
    d_pages,
    t_page_at_bs_max,
    n_gpu_online,
    eta_batch,
    bs_max,
    gpus_per_replica,
    pages_per_sec_per_replica=None,
):
    """
    Whether window W is long enough for the batch load on the online pool.

    W ≥ D · gpus_per_replica / (N_GPU_online · X · η_batch)

    ``bs_max`` and ``gpus_per_replica`` are required, same as
    ``calc_n_gpu_batch``. X is the same pages/s per replica. With the
    simple form X = BS_max / t_page(BS_max) this is

    W ≥ D · t_page(BS_max) · gpus_per_replica / (BS_max · N_GPU_online · η_batch)

    True when the online pool finishes D pages inside the window. False when
    the pool, the rate, or the window is unusable.
    """
    if (
        n_gpu_online <= 0
        or eta_batch <= 0
        or w_seconds <= 0
        or gpus_per_replica <= 0
        or bs_max <= 0
    ):
        return False
    pages_per_sec = _batch_pages_per_replica(t_page_at_bs_max, bs_max, pages_per_sec_per_replica)
    if pages_per_sec is None:
        return False
    if d_pages <= 0:
        return True
    replicas_online = n_gpu_online / gpus_per_replica
    required_w = d_pages / (replicas_online * pages_per_sec * eta_batch)
    return w_seconds >= required_w


# ── P9d: Multi-class workload aggregation (Приложение И.4.2 ext) ──


def calc_factor_class(sl_pf, sl_dec, eta_cache=0.0, k_spec=1.0):
    """
    Appendix И.4.2 multi-class — effective per-page "cost" for a class.

    factor[c] = SL_pf^c · (1 − η_cache^c) + SL_dec^c / k_spec^c

    Tokens/page for class c, accounting for:
      - prefix-cache hit rate (η_cache: SL_pf is effectively reduced)
      - speculative decoding (k_spec: SL_dec is effectively reduced)

    Used in `Demand_pool = Σ_c λ^c · factor[c]` to aggregate load from
    several document classes onto a single GPU pool.
    """
    if sl_pf < 0 or sl_dec < 0:
        return 0.0
    eta = max(0.0, min(1.0, eta_cache))
    spec = max(1.0, k_spec)
    return sl_pf * (1.0 - eta) + sl_dec / spec


def calc_demand_pool(class_factors_with_lambda):
    """
    Appendix И.4.2 multi-class — aggregated pool demand, tokens/sec.

    Demand_pool = Σ_{c ∈ classes} λ_online^c · factor[c]

    Accepts a list of tuples [(λ_c, factor_c), ...]. Returns the total
    token throughput per second — the basis for sizing a single pool
    serving mixed load from several document classes.
    """
    if not class_factors_with_lambda:
        return 0.0
    total = 0.0
    for lam, factor in class_factors_with_lambda:
        if lam <= 0 or factor <= 0:
            continue
        total += lam * factor
    return total


def calc_n_gpu_multiclass(demand_pool_tps, th_pool_eff_tps_per_gpu, k_sla=1.25):
    """
    Appendix И.4.2 multi-class — pool size for mixed load.

    N_GPU^pool = ⌈ Demand_pool · K_SLA / Th_pool^eff ⌉

    Demand_pool — tokens/sec for the pool (see ``calc_demand_pool``).
    Th_pool^eff — effective pool throughput, tokens/sec/GPU (resolved by
    the caller from per-instance results of one class).
    K_SLA — SLA safety factor (default 1.25).

    Returns math.inf on invalid inputs.
    """
    if th_pool_eff_tps_per_gpu <= 0:
        return math.inf
    if demand_pool_tps <= 0:
        return 0
    return math.ceil(demand_pool_tps * k_sla / th_pool_eff_tps_per_gpu)
