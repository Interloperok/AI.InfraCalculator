from __future__ import annotations

import math

from core.sizing_math import (
    DELTA_SENSITIVE,
    calc_C_at_batch,
    calc_FPS,
    calc_Kbatch,
    calc_Ssim,
    calc_T,
    calc_b_mem,
    calc_bw_inst,
    calc_c_lim,
    calc_delta,
    calc_e2e_latency_load_at_batch,
    calc_eta_tp_bw,
    calc_gpus_per_instance,
    calc_instances_per_server,
    calc_instances_per_server_tp,
    calc_k_kv,
    calc_kv_free_per_instance_gb,
    calc_kv_mla,
    calc_kv_per_session_gb,
    calc_model_mem_gb,
    calc_p_effective,
    calc_rho_pf,
    calc_servers_by_compute,
    calc_servers_by_memory,
    calc_servers_cap,
    calc_service_time,
    calc_session_load_q,
    calc_sessions_per_server,
    calc_th_decode_analyt,
    calc_th_decode_mem,
    calc_th_prefill_analyt,
    calc_th_prefill_cb_compute,
    calc_th_prefill_cb_mem,
    calc_th_server_comp,
    calc_th_server_dec,
    calc_th_server_pf,
    calc_ttft_at_batch,
    calc_t_wait_pf,
    calc_w_q,
    find_max_batch,
    select_th_decode,
    select_th_prefill,
    solve_working_batch,
)
from core.methodology_constants import EMP_KV_UPPER, EMP_MODEL_UPPER
from core.workload import calc_d_attn, normalize_context
from errors import ValidationAppError
from models import BatchState, SizingInput, SizingOutput
from services.sizing_assumptions import (
    describe_calibration,
    methodology_default_fields,
    resolve_eta_tp,
)
from services.gpu_catalog_service import (
    lookup_gpu_bandwidth_gbs,
    lookup_gpu_price_usd,
    lookup_gpu_tflops,
)


# Without a measurement, MRT = 50 % of the reasoning limit
# (upper end of the methodology's "20–50 % of the budget" range).
MRT_ASSUMED_SHARE_OF_LIMIT = 0.5
MRT_SENSITIVITY_SHARES = (0.25, 0.5, 1.0)

# Human-readable names of the codes in SizingOutput.missing_inputs.
MISSING_INPUT_LABELS: dict[str, str] = {
    "bw_gpu_gbs": "пропускная способность памяти GPU (BW_GPU)",
}


def _fmt_tokens(value: float) -> str:
    return f"{value:,.0f}".replace(",", "\u00a0")


def resolve_mrt(inp: SizingInput) -> tuple[float, str, str]:
    """Effective MRT, its source code and the report line."""
    if inp.reasoning_enabled is False:
        return 0.0, "off", "MRT = 0 (рассуждения выключены)"
    if inp.reasoning_enabled:
        if inp.reasoning_measured_tokens is not None:
            mrt = float(inp.reasoning_measured_tokens)
            return mrt, "measured", f"MRT = {_fmt_tokens(mrt)} (по замеру)"
        limit = float(inp.reasoning_limit_tokens or 0)
        mrt = MRT_ASSUMED_SHARE_OF_LIMIT * limit
        return (
            mrt,
            "assumption_half_limit",
            f"MRT = {_fmt_tokens(mrt)} (допущение: 50 % лимита {_fmt_tokens(limit)}, без замера)",
        )
    mrt = float(inp.reasoning_tokens_MRT)
    if mrt == 0:
        return 0.0, "off", "MRT = 0 (рассуждения не заданы)"
    return mrt, "direct", f"MRT = {_fmt_tokens(mrt)} (задано напрямую)"


# Приоритет главного статуса (sizing_status); остальные применимые — в status_flags.
_STATUS_PRIORITY = (
    "input_inconsistent",
    "low_instance_memory",
    "sla_unreachable",
    "frequency_margin_unreachable",
    "result_sensitive",
)


def _primary_status(incomplete: bool, flags: list[str]) -> str:
    if incomplete:
        return "incomplete_data"
    for status in _STATUS_PRIORITY:
        if status in flags:
            return status
    return "ok"


def _to_batch_state(st: dict | None) -> BatchState | None:
    """Состояние экземпляра для публикации (расчётное или номинальное)."""
    if st is None:
        return None

    def _r(x: float | None, nd: int = 4) -> float | None:
        return round(x, nd) if x is not None and math.isfinite(x) else None

    upper = bool(st["upper"])
    note = None
    if upper:
        note = (
            f"Число серверов определено верхней границей по сессиям: в работе одновременно не более "
            f"{int(st['b']) + 1} вызовов, показатели — верхние оценки."
        )
    return BatchState(
        load_label=st["label"],
        is_upper_bound=upper,
        bs_real=round(st["b"], 4),
        calls_in_work=round(st["b"] + 1.0, 4),
        th_pf=round(st["th_pf"], 4),
        th_dec=round(st["th_dec"], 4),
        cmodel=round(st["cmodel"], 6),
        rho_pf=round(st["rho"], 4) if math.isfinite(st["rho"]) else 1.0,
        t_wait_pf=_r(st["t_wait"]),
        ttft=_r(st["ttft"]),
        e2e_load=_r(st["e2e"]),
        e2e_request=_r(st["e2e_request"]),
        q=_r(st["q"]),
        note=note,
    )


def run_sizing(inp: SizingInput) -> SizingOutput:
    """Resolve reasoning tokens, then the limit-batch calculation.

    The EMP upper bound and the η_TP^bw sensitivity are informational and do
    not change the published server count. When a reasoning limit is known,
    a sensitivity note records Servers_final at 25 %, 50 % and 100 % of it.
    """
    mrt, source, note = resolve_mrt(inp)
    core_inp = inp.model_copy(update={"reasoning_tokens_MRT": mrt})
    out = _run_sizing_core(core_inp)
    out = _with_eta_bw_sensitivity(core_inp, out)
    out = _with_emp_upper_check(core_inp, out)
    sensitivity: dict[str, int] | None = None
    sensitivity_status: dict[str, str] | None = None
    if inp.reasoning_enabled and inp.reasoning_limit_tokens:
        sensitivity = {}
        sensitivity_status = {}
        for share in MRT_SENSITIVITY_SHARES:
            alt = inp.model_copy(
                update={"reasoning_tokens_MRT": share * float(inp.reasoning_limit_tokens)}
            )
            try:
                alt_out = _run_sizing_core(alt)
                key = str(round(share * 100))
                sensitivity[key] = alt_out.servers_final
                sensitivity_status[key] = alt_out.sizing_status or "ok"
            except ValidationAppError:
                continue
    return out.model_copy(
        update={
            "mrt_effective": mrt,
            "mrt_source": source,
            "mrt_note": note,
            "mrt_sensitivity": sensitivity,
            "mrt_sensitivity_status": sensitivity_status,
        }
    )


def _with_eta_bw_sensitivity(inp: SizingInput, out: SizingOutput) -> SizingOutput:
    """Справочно: число серверов при η_TP^bw ± 0,1.

    Значения η_TP^bw из таблицы ориентировочные. Если число серверов задаёт ограничение
    по частоте сессии или SLA, публикуются результаты при сдвиге η_TP^bw; итог не меняется.
    """
    if out.b_lim_constraint not in ("session_rate", "sla") or out.eta_tp_bw_used is None:
        return out
    if (out.gpus_per_instance or 1) * inp.tp_multiplier_Z <= 1:
        return out
    sens: dict[str, int | None] = {}
    for key, shift in (("minus", -0.1), ("plus", 0.1)):
        eta = min(1.0, max(0.01, out.eta_tp_bw_used + shift))
        try:
            sens[key] = _run_sizing_core(inp.model_copy(update={"eta_tp_bw": eta})).servers_final
        except ValidationAppError:
            sens[key] = None
    return out.model_copy(update={"eta_tp_bw_sensitivity": sens})


def _ru(x: float) -> str:
    """Number for Russian-language notes: 1.15 → «1,15»."""
    return f"{x:g}".replace(".", ",")


def _with_emp_upper_check(inp: SizingInput, out: SizingOutput) -> SizingOutput:
    """Re-run at the upper EMP bound and flag a change in GPUs per instance.

    Informational: it does not change ``servers_final`` or ``sizing_status``.
    """
    emp_model_up = max(float(inp.emp_model), EMP_MODEL_UPPER)
    emp_kv_up = max(float(inp.emp_kv), EMP_KV_UPPER)
    if emp_model_up == float(inp.emp_model) and emp_kv_up == float(inp.emp_kv):
        return out
    check: dict = {"emp_model": emp_model_up, "emp_kv": emp_kv_up}
    warnings = list(out.input_warnings)
    try:
        up = _run_sizing_core(
            inp.model_copy(update={"emp_model": emp_model_up, "emp_kv": emp_kv_up})
        )
    except ValidationAppError as exc:
        check.update(error=str(exc), gpu_per_instance_changed=None)
        warnings.append(
            f"На верхней границе EMP (EMP_model {_ru(emp_model_up)}, EMP_kv {_ru(emp_kv_up)}) "
            "расчёт не выполняется: модель не размещается. Уточните EMP замером памяти."
        )
        return out.model_copy(update={"emp_upper_check": check, "input_warnings": warnings})
    changed = up.total_gpu_per_instance != out.total_gpu_per_instance
    check.update(
        gpus_per_instance=up.gpus_per_instance,
        total_gpu_per_instance=up.total_gpu_per_instance,
        servers_final=up.servers_final,
        gpu_per_instance_changed=changed,
    )
    if changed:
        warnings.append(
            "Результат чувствителен к EMP, уточните замером памяти: при EMP_model "
            f"{_ru(emp_model_up)} и EMP_kv {_ru(emp_kv_up)} число GPU на экземпляр "
            f"{out.total_gpu_per_instance} → {up.total_gpu_per_instance}, "
            f"серверов {out.servers_final} → {up.servers_final}."
        )
    return out.model_copy(update={"emp_upper_check": check, "input_warnings": warnings})


def _run_sizing_core(inp: SizingInput) -> SizingOutput:
    """
    Main sizing pipeline — Methodology v2.

    Sizing runs under two independent constraints:
    - GPU memory (sections 3-5)
    - compute throughput (section 6)
    Final: max(servers_by_memory, servers_by_compute)
    """

    # ── Section 2.1: Ssim — peak concurrent sessions ──
    Ssim = calc_Ssim(
        inp.internal_users,
        inp.penetration_internal,
        inp.concurrency_internal,
        inp.external_users,
        inp.penetration_external,
        inp.concurrency_external,
        inp.sessions_per_user_J,
    )
    # Прил. В.4.3: параллельные ветви одного запроса учитываются как сессии
    # (память и batch); K_calls остаётся числом последовательных вызовов.
    Ssim_users = Ssim  # user sessions, before P_par (FLD-SZ-20: user RPM)
    Ssim = Ssim * inp.parallel_branches_P

    # ── Section 2.2: T — total request+response length in tokens ──
    T = calc_T(
        inp.system_prompt_tokens_SP,
        inp.user_prompt_tokens_Prp,
        inp.reasoning_tokens_MRT,
        inp.answer_tokens_A,
    )

    # ── Section 3.1: Mmodel — memory for model weights ──
    Mmodel = calc_model_mem_gb(
        inp.params_billions,
        inp.bytes_per_param,
        inp.emp_model,
        inp.safe_margin,
    )

    # ── Section 2.2 / Appendix В.3: context lengths (single source: core.workload) ──
    # SL_pf  — input of the last (longest) LLM call, window-limited;
    # T_dec  — tokens generated by one call (A + A_tool + MRT);
    # SL     — SL_pf + T_dec, used for the KV-cache;
    # SL_pf_eff — recomputed prefill tokens after the prefix cache.
    ctx = normalize_context(
        SP=inp.system_prompt_tokens_SP,
        Prp=inp.user_prompt_tokens_Prp,
        MRT=inp.reasoning_tokens_MRT,
        A=inp.answer_tokens_A,
        n_prp=inp.dialog_turns,
        ts_max=inp.max_context_window_TSmax,
        k_calls=inp.k_calls,
        sp_tools=inp.sp_tools,
        c_rag_static=inp.c_rag_static,
        c_rag_dynamic=inp.c_rag_dynamic,
        a_tool=inp.a_tool,
        reasoning_in_history=inp.reasoning_in_history,
        eta_cache=inp.eta_cache,
    )
    k_calls = ctx.k_calls
    TS = ctx.ts
    SL = ctx.sl
    SL_pf = ctx.sl_pf
    SL_pf_eff = ctx.sl_pf_eff
    Tdec = ctx.t_dec

    # §6.1: attention width (N_attn·d_head; MLA — separate prefill / decode widths)
    d_attn_pf, d_attn_dec = calc_d_attn(
        hidden_size=inp.hidden_size_H,
        num_attention_heads=inp.num_attention_heads,
        head_dim=inp.head_dim,
        kv_lora_rank=inp.kv_lora_rank,
        qk_rope_head_dim=inp.qk_rope_head_dim,
    )

    # ── Section 3.2: KV-cache per session ──
    # P5: branch on Multi-Head Latent Attention (MLA, DeepSeek-V2/V3/R1).
    # When kv_lora_rank > 0, the model uses MLA — different formula. For
    # standard MHA/GQA/MQA, fall back to the v2 formula and detect arch
    # from N_kv vs N_attention ratio.
    is_mla = bool(inp.kv_lora_rank and inp.kv_lora_rank > 0)
    if is_mla:
        MKV = calc_kv_mla(
            L=inp.layers_L,
            SL=SL,
            kv_lora_rank=int(inp.kv_lora_rank or 0),
            qk_rope_head_dim=int(inp.qk_rope_head_dim or 0),
            bytes_state=inp.bytes_per_kv_state,
            emp_kv=inp.emp_kv,
        )
        kv_arch_mode = "mla"
    else:
        MKV = calc_kv_per_session_gb(
            inp.layers_L,
            inp.hidden_size_H,
            SL,
            inp.bytes_per_kv_state,
            inp.emp_kv,
            inp.num_kv_heads,
            inp.num_attention_heads,
            head_dim=int(inp.head_dim) if inp.head_dim else None,
        )
        if inp.num_kv_heads == 1:
            kv_arch_mode = "mqa"
        elif inp.num_kv_heads < inp.num_attention_heads:
            kv_arch_mode = "gqa"
        else:
            kv_arch_mode = "mha"

    # ── Section 4.1: GPUs per model instance ──
    GPUcount_model = calc_gpus_per_instance(Mmodel, inp.gpu_mem_gb, inp.kavail)

    # ── Section 4.2: instances per server (no TP factor) ──
    Ncount_model = calc_instances_per_server(inp.gpus_per_server, GPUcount_model)

    # ── Section 4.3: free memory for KV at the base TP ──
    kv_free_base = calc_kv_free_per_instance_gb(
        GPUcount_model,
        inp.gpu_mem_gb,
        inp.kavail,
        Mmodel,
    )

    # ── Section 4.4: concurrent sessions and Kbatch ──
    # KV-cache sharding under TP — methodology §4.4 H-6:
    #   - MLA (DeepSeek V2/V3/R1): latent c_t^KV replicated on every TP rank,
    #     so per-instance session memory = M_KV · GPUcount_inst.
    #     S_TP = floor(kv_free_inst / (GPUcount_inst · M_KV))
    #   - MHA/GQA/MQA: K/V sharded by min(GPUcount_inst, N_kv) heads,
    #     remaining ranks replicate. Per-instance session memory =
    #     M_KV · GPUcount_inst / min(GPUcount_inst, N_kv).
    #     S_TP = floor(kv_free_inst · min(GPUcount_inst, N_kv) / (M_KV · GPUcount_inst))
    # When GPUcount_inst ≤ N_kv (typical) the standard form reduces to
    # floor(kv_free / M_KV) — matches the legacy calc_S_TP. The replication
    # penalty kicks in for high-TP configurations or low-N_kv models.

    def _s_tp(kv_free_gb: float, gpu_count_inst: int) -> int:
        if MKV <= 0 or gpu_count_inst <= 0:
            return 0
        if is_mla:
            # MLA: latent replicated unconditionally.
            denom = gpu_count_inst * MKV
            return int(kv_free_gb // denom) if denom > 0 else 0
        # Standard: shard by min(GPUcount_inst, N_kv).
        n_kv = max(1, int(inp.num_kv_heads or 1))
        shard = min(gpu_count_inst, n_kv)
        return int((kv_free_gb * shard) // (MKV * gpu_count_inst))

    S_TP_base = _s_tp(kv_free_base, GPUcount_model)

    # ── Прил. Г.8 (FLD-SZ-10): PP / EP ──
    # GPU на экземпляр = TP·PP, TP = Z·TP_min. При PP > 1 веса делятся по
    # стадиям, поэтому память под KV — по суммарной памяти всех TP·PP GPU;
    # KV тоже делится по слоям, шардинг/репликация по головам остаётся
    # только на TP-измерении (_s_tp с числом GPU TP-группы). EP — только MoE,
    # эксперты распределяются внутри TP-группы, число GPU не меняется.
    Z = inp.tp_multiplier_Z
    pp_deg = int(inp.pp_degree or 1)
    ep_deg = int(inp.ep_degree or 1)
    GPUcount_z = Z * GPUcount_model  # TP-группа одной стадии
    if ep_deg > GPUcount_z:
        raise ValidationAppError(
            f"ep_degree = {ep_deg} больше числа GPU TP-группы ({GPUcount_z}): "
            "EP распределяет экспертов внутри TP-группы (Прил. Г.2, Г.8). "
            "Уменьшите ep_degree или увеличьте tp_multiplier_Z."
        )
    GPUcount_inst = GPUcount_z * pp_deg  # все GPU экземпляра
    kv_free_z = calc_kv_free_per_instance_gb(
        GPUcount_inst,
        inp.gpu_mem_gb,
        inp.kavail,
        Mmodel,
    )
    S_TP_z = _s_tp(kv_free_z, GPUcount_z)

    Kbatch = calc_Kbatch(S_TP_z, S_TP_base, inp.saturation_coeff_C)

    # η_TP scales the TP group's compute. One GPU in the group → 1.
    # Unset value: NVLink 0.8, PCIe 0.5, unknown or inter-node → 0.5.
    # EP does not add GPUs, so instances per server follow TP·PP only.
    eta_tp_used, eta_tp_note = resolve_eta_tp(inp, GPUcount_z)
    if eta_tp_used < 1.0 and (inp.th_prefill_empir or inp.th_decode_empir):
        eta_tp_note += "; к замеренной скорости (Th_empir) не применяется"
    NcountTP = calc_instances_per_server_tp(inp.gpus_per_server, GPUcount_model, Z * pp_deg)
    parallelism_notes = []
    if pp_deg > 1:
        parallelism_notes.append(
            f"PP = {pp_deg}: GPU на экземпляр = TP·PP = {GPUcount_z}·{pp_deg} = "
            f"{GPUcount_inst}; память под KV — по всем {GPUcount_inst} GPU; скорость "
            "экземпляра принята как у TP-группы одной стадии, без выигрыша от конвейера "
            "(допущение, уточняется замером с фактической топологией)"
        )
    if ep_deg > 1:
        parallelism_notes.append(
            f"EP = {ep_deg}: эксперты распределены внутри TP-группы из {GPUcount_z} GPU, "
            "число GPU экземпляра не меняется"
        )
    parallelism_note = "; ".join(parallelism_notes) or None
    Sserver = calc_sessions_per_server(NcountTP, S_TP_z)

    # ── Section 5.2: Servers by memory ──
    servers_mem = calc_servers_by_memory(Ssim, Sserver)
    if servers_mem is math.inf:
        raise ValidationAppError(
            "Невозможно разместить сессии по памяти. "
            "Увеличьте память GPU, уменьшите контекст или уменьшите KV/сессию."
        )

    # ── Section 6.1: Throughput per instance ──
    # P3 — MoE accounting: resolve P_active (for FPS, BS-independent).
    # P_effective is BS-dependent and lives in the §6.4 iteration loop.
    p_active = float(inp.params_active) if inp.params_active else float(inp.params_billions)
    is_moe_detailed = (
        inp.params_dense is not None
        and inp.params_moe is not None
        and inp.params_moe > 0
        and inp.n_experts is not None
        and inp.n_experts > 0
        and inp.k_experts is not None
        and inp.k_experts > 0
    )

    # FLD-SZ-09: MoE known only by P_total / P_active (no expert layout) — the
    # weights actually read per decode step are unknown, so the memory-bound
    # branches use P_total as an upper bound. FPS (compute) still uses P_active.
    is_moe = (
        inp.params_active is not None and float(inp.params_active) < float(inp.params_billions)
    ) or (inp.n_experts is not None and inp.n_experts > 1)
    moe_upper_bound = is_moe and not is_moe_detailed

    FPS = calc_FPS(p_active)

    # Determine Fcount_model — peak FLOPS per TP-model instance (methodology §6.1
    # row 70 "пиковая производительность GPU с учётом их количества на 1
    # экземпляр модели"). Per the xlsx (llm_calc/sizing.py:402) and the
    # reference Python implementation, this is `gpu_per_inst · flops_gpu`
    # where `gpu_per_inst = Z · GPUcount_model`. Earlier the web used
    # just `GPUcount_model` (per-instance pre-TP) — that understated
    # throughput by Z× for TP>1 deployments.
    gpu_tflops = inp.gpu_flops_Fcount
    if gpu_tflops is None:
        gpu_tflops = lookup_gpu_tflops(inp.gpu_id, inp.gpu_mem_gb)
        if gpu_tflops <= 0:
            raise ValidationAppError(
                f"Для GPU {inp.gpu_id or f'с памятью {inp.gpu_mem_gb} GB'} в каталоге нет TFLOPS. "
                "Передайте gpu_flops_Fcount (dense FP16/BF16 TFLOPS) или выберите GPU "
                "из каталога с заполненным tflops."
            )
    Fcount_model_flops = gpu_tflops * 1e12 * GPUcount_z if gpu_tflops > 0 else 0.0

    # Analytical throughput
    # P7: Engine mode determines prefill compute branch.
    #   - 'static' (offline / Triton w/o inflight): K_batch boost, uses SL.
    #   - 'continuous' (vLLM/SGLang/TGI default): K_batch=1, uses SL_pf_eff,
    #     and a separate mem-bound branch (computed inside iteration since
    #     it depends on BS_real and P_effective(BS_real+1)).
    engine_mode = inp.engine_mode or "continuous"

    # §6.1: Th_dec^analyt is the instance-level compute ceiling at BS = 1
    # (no K_batch); attention over the input context SL_pf plus half of the
    # generated tokens. Per-session value at BS_real = Th_dec^analyt / BS_real.
    th_dec_analyt = calc_th_decode_analyt(
        Fcount_model_flops,
        inp.eta_decode,
        1.0,
        FPS,
        inp.layers_L,
        d_attn_dec,
        SL_pf,
        Tdec,
    )

    # ── §Г (P11): Apply η_TP to nominal compute throughput branches ──
    # Communication overhead reduces effective throughput at TP > 1.
    # η_TP = 1 with one GPU per instance (FLD-SZ-11). Measured Th_empir
    # replaces the analytical branch, so η_TP never touches it. Scales the per-instance
    # compute branch for decode (th_dec_analyt). Prefill compute branch
    # (th_pf_compute_branch) is scaled later, after engine_mode resolves
    # the compute formula in §6.1 H-8/H-9.
    th_dec_analyt = th_dec_analyt * eta_tp_used

    # ── §6.1 H-7: Memory-bandwidth-bound decode (P1) — resolve bw_gpu ──
    bw_gpu = inp.bw_gpu_gbs
    if bw_gpu is None and inp.gpu_id:
        catalog_bw = lookup_gpu_bandwidth_gbs(inp.gpu_id)
        bw_gpu = catalog_bw if catalog_bw > 0 else None

    # ── §6.1 (P7): Prefill compute branch — BS-independent, computed once ──
    if engine_mode == "static":
        th_pf_compute_branch = calc_th_prefill_analyt(
            Fcount_model_flops,
            inp.eta_prefill,
            Kbatch,
            FPS,
            inp.layers_L,
            d_attn_pf,
            SL_pf,
        )
    else:
        # 'continuous' — K_batch = 1. Attention context is the full SL_pf
        # (cached prefix is still attended to); the prefix cache only reduces
        # the number of recomputed tokens SL_pf_eff used in C_model / TTFT.
        th_pf_compute_branch = calc_th_prefill_cb_compute(
            Fcount_model_flops,
            inp.eta_prefill,
            FPS,
            inp.layers_L,
            d_attn_pf,
            SL_pf,
        )
    # P11: η_TP scaling on prefill compute branch
    th_pf_compute_branch = th_pf_compute_branch * eta_tp_used

    # ── §6.1–6.4: рабочий батч экземпляра и предельный батч b_lim ──
    # Батч b — среднее число других вызовов, которые застаёт новый вызов; в работе
    # одновременно n = b + 1 вызовов. Все показатели — функции b; число серверов
    # получается из предельного батча без перебора по Servers.
    effective_R = inp.rps_per_session_R * k_calls
    R_session = float(inp.rps_per_session_R)
    K_SLA = float(inp.sla_reserve_KSLA)
    is_sync = inp.wait_mode != "async"
    t_tools = float(inp.t_tools_request)
    bw_value = bw_gpu if bw_gpu is not None else 0.0

    # Е.5б: BW экземпляра = BW_GPU · GPU_TP · η_TP^bw; GPU_TP — TP-группа одной стадии.
    gpu_tp = max(1, int(GPUcount_z))
    if gpu_tp <= 1:
        eta_tp_bw_used = 1.0
    elif inp.eta_tp_bw is not None:
        eta_tp_bw_used = float(inp.eta_tp_bw)
    else:
        eta_tp_bw_used = calc_eta_tp_bw(gpu_tp, inp.interconnect)
    bw_inst = calc_bw_inst(bw_value, gpu_tp, eta_tp_bw_used)
    k_kv = calc_k_kv(gpu_tp, int(inp.num_kv_heads or 1), is_mla=is_mla)
    rho_pf_max = float(inp.rho_pf_max)
    BS_max = int(S_TP_z)
    b_hi = float(max(BS_max - 1, 0))

    def _p_eff(bs: float) -> float:
        if is_moe_detailed:
            return calc_p_effective(
                p_dense=float(inp.params_dense or 0),
                p_moe=float(inp.params_moe or 0),
                n_experts=int(inp.n_experts or 1),
                k_experts=int(inp.k_experts or 1),
                bs_real=bs,
            )
        if moe_upper_bound:
            return float(inp.params_billions)
        return p_active

    def _inst(b: float) -> dict:
        """Состояние экземпляра при батче b (§6.1–6.2, §7.1–7.2)."""
        n = b + 1.0
        if inp.th_prefill_empir:
            th_pf_mem_local = 0.0
            th_pf_local = float(inp.th_prefill_empir)
            pf_mode = "empirical"
        elif engine_mode == "continuous":
            th_pf_mem_local = calc_th_prefill_cb_mem(
                c_pf=int(inp.c_pf or 256),
                bw_gpu_gbs=bw_inst,
                eta_mem=inp.eta_mem,
                p_effective_at_bs_plus_1=_p_eff(n),
                b_quant=inp.bytes_per_param,
                mkv_gb=MKV,
                bs_real=b,
                o_fixed_gb=inp.o_fixed,
                k_kv=k_kv,
            )
            th_pf_local, pf_mode = select_th_prefill(th_pf_compute_branch, th_pf_mem_local)
        else:
            th_pf_mem_local = 0.0
            th_pf_local = th_pf_compute_branch
            pf_mode = "static"
        p_eff_local = _p_eff(n)
        th_dec_cmp = th_dec_analyt / n
        th_dec_mem_local = calc_th_decode_mem(
            bw_gpu_gbs=bw_inst,
            eta_mem=inp.eta_mem,
            params_billions=p_eff_local,
            b_quant=inp.bytes_per_param,
            mkv_gb=MKV,
            bs_real=n,
            o_fixed_gb=inp.o_fixed,
            k_kv=k_kv,
        )
        if inp.th_decode_empir:
            dec_sel = float(inp.th_decode_empir)
            dec_mode = "empirical"
        else:
            dec_sel, dec_mode = select_th_decode(th_dec_cmp, th_dec_mem_local)
        th_dec_local = dec_sel * inp.k_spec
        w = calc_service_time(SL_pf_eff, th_pf_local, Tdec, th_dec_local)
        c = calc_C_at_batch(b, w)
        rho = calc_rho_pf(b, SL_pf_eff, th_pf_local, w)
        t_wait = calc_t_wait_pf(rho, SL_pf_eff, th_pf_local)
        e2e = calc_e2e_latency_load_at_batch(w, t_wait, inp.t_overhead)
        ttft = calc_ttft_at_batch(t_wait, SL_pf_eff, th_pf_local, th_dec_local, inp.t_overhead)
        return {
            "b": b,
            "p_effective": p_eff_local,
            "th_dec_compute_per_session": th_dec_cmp,
            "th_dec_mem": th_dec_mem_local,
            "th_dec": th_dec_local,
            "mode_decode_bound": dec_mode,
            "th_pf_compute": th_pf_compute_branch,
            "th_pf_mem": th_pf_mem_local,
            "th_pf": th_pf_local,
            "mode_prefill_bound": pf_mode,
            "w": w,
            "cmodel": c,
            "rho": rho,
            "t_wait": t_wait,
            "e2e": e2e,
            "ttft": ttft,
        }

    def _e2e_request(e2e_call: float) -> float:
        return e2e_call * k_calls + t_tools

    def _sla_value(st: dict) -> float:
        return _e2e_request(st["e2e"]) if inp.e2e_sla_scope == "request" else st["e2e"]

    def _sla_ok(b: float) -> bool:
        st = _inst(b)
        if inp.ttft_sla is not None and not st["ttft"] <= inp.ttft_sla:
            return False
        if inp.e2e_latency_sla is not None and not _sla_value(st) <= inp.e2e_latency_sla:
            return False
        return True

    st0 = _inst(0.0)
    if not math.isfinite(st0["w"]):
        raise ValidationAppError(
            "Пропускная способность сервера = 0. "
            "Проверьте TFLOPS GPU, throughput или кол-во экземпляров на сервер."
        )
    e2e0 = st0["e2e"]
    has_sla = inp.ttft_sla is not None or inp.e2e_latency_sla is not None

    def _c_of_b(b: float) -> float:
        return _inst(b)["cmodel"]

    def _servers_for(b_lim_val: float) -> tuple[int | None, int | None, int | None]:
        """(по потоку, Servers_cap, Servers_comp) при предельном батче b_lim_val (§6.4)."""
        cap_val: int | None = None
        if is_sync:
            cap_calc = calc_servers_cap(Ssim, NcountTP, max(b_lim_val, 0.0))
            cap_val = None if cap_calc is math.inf else int(cap_calc)
        if b_lim_val <= 0:
            return None, cap_val, cap_val
        c_lim_val = calc_c_lim(_c_of_b, b_lim_val)
        th_srv = calc_th_server_comp(NcountTP, c_lim_val)
        flux_calc = calc_servers_by_compute(Ssim, effective_R, K_SLA, th_srv)
        if flux_calc is math.inf:
            raise ValidationAppError(
                "Пропускная способность сервера = 0. "
                "Проверьте TFLOPS GPU, throughput или кол-во экземпляров на сервер."
            )
        flux_val = int(flux_calc)
        comp_val = min(flux_val, cap_val) if cap_val is not None else flux_val
        return flux_val, cap_val, comp_val

    # ── Статусы и ограничения предельного батча (§6.4) ──
    status_flags: list[str] = []
    r_max: float | None = None
    w_q_used: float | None = None
    b_mem = calc_b_mem(BS_max, with_margin=not is_sync)
    low_memory = b_mem <= 0
    q0_nom = R_session * (k_calls * e2e0 + t_tools)
    inconsistent = is_sync and q0_nom > 1.0 + 1e-12
    freq_margin = is_sync and not inconsistent and K_SLA * q0_nom > 1.0 + 1e-12
    sla_unreach = False

    batch_limits: dict[str, float | None] = {
        "memory": max(b_mem, 0.0),
        "prefill": None,
        "session_rate": None,
        "sla": None,
    }
    b_lim: float | None = None
    b_lim_constraint: str | None = None
    delta: float | None = None
    servers_unconstrained: int | None = None
    flux_servers: int | None = None
    servers_cap: int | None = None
    servers_comp: int | None = None

    if inconsistent:
        # R > R_max: последовательная сессия не может подать запросы с такой частотой.
        r_max = 1.0 / (k_calls * e2e0 + t_tools)
        status_flags.append("input_inconsistent")
        if low_memory:
            status_flags.append("low_instance_memory")
    else:
        if has_sla and not _sla_ok(0.0):
            sla_unreach = True
        if not low_memory:
            b_pf = find_max_batch(lambda b: _inst(b)["rho"] <= rho_pf_max, b_hi)
            batch_limits["prefill"] = b_pf
            if is_sync:
                w_q_used = calc_w_q(R_session, 1.0 if freq_margin else K_SLA, k_calls, t_tools)
                batch_limits["session_rate"] = find_max_batch(
                    lambda b: _inst(b)["e2e"] <= w_q_used, b_pf
                )
            if has_sla and not sla_unreach:
                batch_limits["sla"] = find_max_batch(_sla_ok, b_pf)
        order = ("memory", "prefill", "session_rate", "sla")
        if low_memory:
            b_lim, b_lim_constraint = 0.0, "memory"
        else:
            b_lim, b_lim_constraint = None, None
            for key in order:
                val = batch_limits[key]
                if val is not None and (b_lim is None or val < b_lim):
                    b_lim, b_lim_constraint = val, key
        if low_memory:
            status_flags.append("low_instance_memory")
        if sla_unreach:
            status_flags.append("sla_unreachable")
        if freq_margin:
            status_flags.append("frequency_margin_unreachable")

        # δ — запас до ограничения, задающего b_lim.
        if b_lim_constraint == "session_rate" and w_q_used:
            delta = calc_delta(w_q_used, e2e0)
        elif b_lim_constraint == "sla":
            margins = []
            if inp.ttft_sla is not None:
                margins.append(calc_delta(inp.ttft_sla, st0["ttft"]))
            if inp.e2e_latency_sla is not None:
                margins.append(calc_delta(inp.e2e_latency_sla, _sla_value(st0)))
            delta = min(margins) if margins else None
        flux_servers, servers_cap, servers_comp = _servers_for(b_lim or 0.0)
        if delta is not None and delta < DELTA_SENSITIVE:
            status_flags.append("result_sensitive")
            rest = [v for k, v in batch_limits.items() if v is not None and k != b_lim_constraint]
            _, _, servers_unconstrained = _servers_for(min(rest) if rest else 0.0)
        # Асинхронное ожидание при b_lim = 0: расчёт по вычислениям не выполняется.

    servers_colo = max(servers_mem, servers_comp) if servers_comp is not None else servers_mem

    # ── Два состояния при итоговом числе серверов (§6.2, §8) ──
    capped = bool(
        servers_comp is not None
        and servers_cap is not None
        and servers_comp == servers_cap
        and servers_colo == servers_cap
        and (flux_servers is None or servers_cap <= flux_servers)
    )

    def _make_state(label: str, lam_total: float) -> dict | None:
        if servers_comp is None or b_lim is None:
            return None
        k_state = K_SLA if label == "calc" else 1.0
        if capped:
            b_val = float(math.floor(b_lim))
            upper = True
        else:
            lam_inst = lam_total / (NcountTP * servers_colo)
            root = solve_working_batch(_c_of_b, lam_inst, b_hi)
            upper = root is None
            b_val = float(math.floor(b_lim)) if root is None else root
        st = _inst(b_val)
        st["label"] = label
        st["upper"] = upper
        st["q"] = (
            None
            if not is_sync
            else calc_session_load_q(R_session, k_state, k_calls, st["e2e"], t_tools)
        )
        st["e2e_request"] = _e2e_request(st["e2e"])
        return st

    lam_nom = Ssim * effective_R
    state_calc_d = _make_state("calc", lam_nom * K_SLA)
    state_nom_d = _make_state("nom", lam_nom)

    # FLD-SZ-09: BW_GPU is a physical input. Without it the memory-bound
    # branches are skipped and the result is optimistic (compute-only); it is
    # kept as a preliminary estimate but marked "incomplete data, not for budget".
    bw_missing = bw_gpu is None
    pf_needs_bw = not inp.th_prefill_empir and engine_mode == "continuous"
    dec_needs_bw = not inp.th_decode_empir
    missing_inputs: list[str] = []
    if bw_missing and (pf_needs_bw or dec_needs_bw):
        missing_inputs.append("bw_gpu_gbs")
    incomplete = bool(missing_inputs)
    input_warnings: list[str] = []
    # The incomplete-data verdict itself travels in sizing_status +
    # missing_inputs; input_warnings keeps only assumptions (no duplicate text).
    if moe_upper_bound:
        input_warnings.append(
            "Устройство MoE не задано (params_dense, params_moe, n_experts, k_experts): "
            "для чтения весов взята верхняя оценка P_total."
        )
    if inp.th_decode_empir:
        input_warnings.append(
            "Скорость decode задана одной точкой: она не зависит от батча, "
            "рост нагрузки на экземпляр не снижает её в расчёте."
        )
    if engine_mode == "static" and not inp.th_prefill_empir:
        input_warnings.append(
            "Статический батчинг: prefill принят не зависящим от батча (оценка), "
            "ограничение по загрузке prefill действует через время обслуживания."
        )

    if gpu_tp > 1 and inp.eta_tp_bw is None:
        ic = (inp.interconnect or "").strip().lower()
        if not ic.startswith(("nvlink", "pcie", "infiniband", "roce")):
            input_warnings.append("Тип интерконнекта не задан, η_TP^bw по NVLink.")

    # Состояние для публикации: расчётное; без него — ненагруженный экземпляр (b = 0).
    state = state_calc_d if state_calc_d is not None else st0
    BS_real = state_calc_d["b"] if state_calc_d is not None else None
    p_effective = state["p_effective"]
    th_dec_compute_per_session = state["th_dec_compute_per_session"]
    th_dec_mem = state["th_dec_mem"]
    th_dec = state["th_dec"]
    mode_decode_bound = state["mode_decode_bound"]
    th_pf_compute = state["th_pf_compute"]
    th_pf_mem = state["th_pf_mem"]
    th_pf = state["th_pf"]
    mode_prefill_bound = state["mode_prefill_bound"]
    Cmodel = state["cmodel"]
    c_lim_pub = calc_c_lim(_c_of_b, b_lim) if b_lim else 0.0
    th_server = calc_th_server_comp(NcountTP, c_lim_pub)
    rho_pf = state["rho"] if math.isfinite(state["rho"]) else None

    # ── Section 7: TTFT and e2eLatency ──
    # SLA проверяется в расчётном состоянии; TTFT(0) / e2e_analyt = e2e_load(0) —
    # нижние оценки ненагруженного экземпляра.
    ttft_bs1 = st0["ttft"]
    e2e_latency_analyt = e2e0
    gen_time_analyt = Tdec / st0["th_dec"] if st0["th_dec"] > 0 else float("inf")
    ttft_analyt = state["ttft"]
    e2e_latency_load = state["e2e"]
    e2e_latency_request = _e2e_request(e2e_latency_load)
    e2e_latency_for_sla = (
        e2e_latency_request if inp.e2e_sla_scope == "request" else e2e_latency_load
    )
    session_load_q = (
        state_calc_d["q"]
        if state_calc_d is not None
        else (calc_session_load_q(R_session, K_SLA, k_calls, e2e0, t_tools) if is_sync else None)
    )
    session_consistent = not inconsistent

    ttft_sla_pass = None
    e2e_latency_sla_pass = None
    sla_passed = None

    if not inconsistent:
        if inp.ttft_sla is not None:
            ttft_sla_pass = inp.ttft_sla >= ttft_analyt
        if inp.e2e_latency_sla is not None:
            e2e_latency_sla_pass = inp.e2e_latency_sla >= e2e_latency_for_sla

    checks = [value for value in (ttft_sla_pass, e2e_latency_sla_pass) if value is not None]
    if checks:
        feasible = th_pf > 0 and th_dec > 0 and NcountTP > 0
        sla_passed = all(checks) and feasible

    # FLD-SZ-09: with incomplete data a "pass" is not reliable (the estimate is
    # optimistic) — do not report it as passed. A failure stays a failure.
    sla_check_blocked = False
    if incomplete and checks:
        sla_check_blocked = True
        if ttft_sla_pass is True:
            ttft_sla_pass = None
        if e2e_latency_sla_pass is True:
            e2e_latency_sla_pass = None
        if sla_passed is True:
            sla_passed = None

    # ── Appendix Б (Приложение Б): recommendations when SLA fails ──
    sla_recommendations = None
    if sla_passed is False:
        sla_recommendations = []
        ttft_fail = ttft_sla_pass is False
        e2e_fail = e2e_latency_sla_pass is False

        if ttft_fail and e2e_fail:
            sla_recommendations.extend(
                [
                    "1. Увеличить TP-множитель (Z) — штатный механизм, повышает Th_pf и Th_dec",
                    "2. Применить более агрессивную квантизацию (FP16→FP8/INT4)",
                    "5. Сменить на модель с меньшим числом параметров или MoE",
                    "6. Использовать более производительное оборудование (GPU с большей bandwidth)",
                ]
            )
        elif ttft_fail:
            sla_recommendations.extend(
                [
                    "3. Сократить длину контекста (SL): уменьшить системный промпт, глубину диалога, применить суммаризацию",
                    "1. Увеличить TP-множитель (Z) — повышает Th_pf",
                    "2. Применить более агрессивную квантизацию",
                ]
            )
        elif e2e_fail:
            sla_recommendations.extend(
                [
                    "4. Сократить объём генерации (T_out): ограничить max_tokens, уменьшить MRT",
                    "1. Увеличить TP-множитель (Z) — повышает Th_dec",
                    "2. Применить более агрессивную квантизацию",
                ]
            )

        sla_recommendations.append(
            "7. Пересмотреть целевые значения SLA, если техническая стоимость несоразмерна бизнес-ценности"
        )

    # ── Section Ж (P10): PD-disaggregation pool sizing ──
    # Methodology Ж.2: Servers_total = Servers_pf + Servers_dec, where each
    # pool is sized independently per §6 with its own dominant coefficient.
    # Per-pool eta overrides (pd_eta_pf_pool, pd_eta_mem_pool) reflect that
    # a phase-specialized pool may have different calibration coefficients
    # than a co-located deployment (§E.1.1 decode-heavy / §E.1.2 prefill-heavy).
    eta_pf_pool_used = (
        float(inp.pd_eta_pf_pool) if inp.pd_eta_pf_pool is not None else float(inp.eta_prefill)
    )
    eta_mem_pool_used = (
        float(inp.pd_eta_mem_pool) if inp.pd_eta_mem_pool is not None else float(inp.eta_mem)
    )

    # Пулы считаются по предельному батчу b_lim (§6.4): пропускная способность
    # одного экземпляра не зависит от числа серверов. Нет b_lim > 0 — пулы не считаются.
    pd_state = _inst(b_lim) if b_lim is not None and b_lim > 0 else None
    pd_b = pd_state["b"] if pd_state is not None else 0.0
    pd_th_pf_compute = pd_state["th_pf_compute"] if pd_state is not None else 0.0
    pd_th_pf_mem = pd_state["th_pf_mem"] if pd_state is not None else 0.0
    pd_th_dec_mem = pd_state["th_dec_mem"] if pd_state is not None else 0.0
    pd_th_dec_cmp = pd_state["th_dec_compute_per_session"] if pd_state is not None else 0.0
    pd_th_dec = pd_state["th_dec"] if pd_state is not None else 0.0

    # Pool-specific prefill throughput. Compute branch is linear in η_pf;
    # mem branch is independent of η_pf. Empirical override (when set) is a
    # measured value that bypasses analytical scaling.
    if inp.th_prefill_empir:
        th_pf_pool = float(inp.th_prefill_empir)
    else:
        pf_scale = eta_pf_pool_used / inp.eta_prefill if inp.eta_prefill > 0 else 1.0
        th_pf_compute_scaled = pd_th_pf_compute * pf_scale if pd_th_pf_compute > 0 else 0.0
        if engine_mode == "continuous" and pd_th_pf_mem > 0 and th_pf_compute_scaled > 0:
            th_pf_pool = min(th_pf_compute_scaled, pd_th_pf_mem)
        elif th_pf_compute_scaled > 0:
            th_pf_pool = th_pf_compute_scaled
        else:
            th_pf_pool = pd_th_pf_mem if engine_mode == "continuous" else 0.0

    # Pool-specific decode per-session throughput. Mem branch is linear in
    # η_mem; compute branch (per session) is independent of η_mem.
    if inp.th_decode_empir:
        th_dec_session_pool = float(pd_th_dec)
    else:
        mem_scale = eta_mem_pool_used / inp.eta_mem if inp.eta_mem > 0 else 1.0
        th_dec_mem_scaled = pd_th_dec_mem * mem_scale if pd_th_dec_mem > 0 else 0.0
        if th_dec_mem_scaled > 0 and pd_th_dec_cmp > 0:
            sel = min(pd_th_dec_cmp, th_dec_mem_scaled)
        elif th_dec_mem_scaled > 0:
            sel = th_dec_mem_scaled
        elif pd_th_dec_cmp > 0:
            sel = pd_th_dec_cmp
        else:
            sel = 0.0
        th_dec_session_pool = sel * inp.k_spec

    # Per-server pool throughput (req/sec).
    th_server_pf_val = calc_th_server_pf(NcountTP, th_pf_pool, SL_pf_eff)
    th_server_dec_val = calc_th_server_dec(NcountTP, th_dec_session_pool, pd_b, Tdec)

    # Per-pool server counts. Reuse §6.4 K_SLA framework with effective_R
    # (P8 amplification by K_calls).
    servers_pf_count = calc_servers_by_compute(
        Ssim, effective_R, inp.sla_reserve_KSLA, th_server_pf_val
    )
    servers_dec_count = calc_servers_by_compute(
        Ssim, effective_R, inp.sla_reserve_KSLA, th_server_dec_val
    )

    if servers_pf_count is math.inf or servers_dec_count is math.inf:
        servers_pf_int = None
        servers_dec_int = None
        servers_pd_total = None
    else:
        servers_pf_int = int(servers_pf_count)
        servers_dec_int = int(servers_dec_count)
        servers_pd_total = servers_pf_int + servers_dec_int

    # Recommendation surface: when classical co-located sizing wastes >30%,
    # tell the operator that PD-disaggregation could save servers.
    pd_recommendation = None
    if (
        not inp.use_pd_disagg
        and servers_pd_total is not None
        and servers_comp
        and servers_pd_total < 0.7 * servers_comp
    ):
        savings_pct = round((1 - servers_pd_total / servers_comp) * 100)
        pd_recommendation = (
            f"PD-дизагрегация (Приложение Ж) могла бы сократить compute-серверы "
            f"на ~{savings_pct}% ({servers_comp} → {servers_pd_total}). "
            f"Установите use_pd_disagg=true для расчёта с раздельными пулами."
        )

    # ── Section 8: final server count ──
    if inp.use_pd_disagg and servers_pd_total is not None:
        servers_final = max(servers_mem, servers_pd_total)
    else:
        servers_final = servers_colo

    # ── Cost estimate (from GPU catalog price: custom catalog or gpu_data.json) ──
    custom_catalog_list = None
    if getattr(inp, "custom_gpu_catalog", None) is not None:
        raw_catalog = inp.custom_gpu_catalog
        if isinstance(raw_catalog, list):
            custom_catalog_list = raw_catalog
        elif isinstance(raw_catalog, dict):
            custom_catalog_list = list(raw_catalog.values())

    price_per_gpu = lookup_gpu_price_usd(inp.gpu_id, inp.gpu_mem_gb, custom_catalog_list)
    cost_estimate_usd = (
        round(servers_final * inp.gpus_per_server * price_per_gpu, 2)
        if price_per_gpu is not None and price_per_gpu > 0
        else None
    )

    # ── Section 9: Gateway quotas (LiteLLM / shared vLLM rate-limits) ──
    # Pure demand-side: independent of GPU/server count. Values are conservative
    # upper bounds suitable for setting tpm/rpm caps on a shared vLLM pool.
    # See models.SizingOutput field docstrings for formula details.
    # Methodology §9: every LLM call (K_calls per user request) carries the
    # input SL_pf (conservative per-call peak) and generates T_dec tokens.
    # FLD-SZ-20: user requests vs LLM calls. Ssim already includes P_par, so
    # Ssim·R·K_SLA·60 is the rate of parallel branches (first-wave LLM calls),
    # not of user requests; the user rate is taken before P_par.
    peak_user_rpm_val = Ssim_users * inp.rps_per_session_R * inp.sla_reserve_KSLA * 60.0
    branch_rate_per_min = Ssim * inp.rps_per_session_R * inp.sla_reserve_KSLA * 60.0
    peak_rpm_val = branch_rate_per_min * k_calls
    peak_tpm_input_val = peak_rpm_val * SL_pf
    peak_tpm_output_val = peak_rpm_val * Tdec
    peak_tpm_val = peak_tpm_input_val + peak_tpm_output_val
    k_sla = float(inp.sla_reserve_KSLA) if inp.sla_reserve_KSLA > 0 else 1.0
    sustained_rpm_val = peak_rpm_val / k_sla
    sustained_tpm_val = peak_tpm_val / k_sla
    max_parallel_requests_val = math.ceil(Ssim * k_sla)

    calibration_profile, calibration_source, calibration_overrides = describe_calibration(inp)

    return SizingOutput(
        # Section 2
        Ssim_concurrent_sessions=Ssim,
        T_tokens_per_request=T,
        # Section 3
        model_mem_gb=Mmodel,
        TS_session_context=TS,
        SL_sequence_length=SL,
        kv_per_session_gb=MKV,
        kv_arch_mode=kv_arch_mode,
        # Section 4
        gpus_per_instance=GPUcount_model,
        instances_per_server=Ncount_model,
        kv_free_per_instance_gb=kv_free_base,
        S_TP_base=S_TP_base,
        S_TP_z=S_TP_z,
        Kbatch=Kbatch,
        instance_total_mem_gb=round(GPUcount_inst * inp.gpu_mem_gb, 2),
        total_gpu_per_instance=GPUcount_inst,
        parallelism_note=parallelism_note,
        total_gpu_count=servers_final * inp.gpus_per_server,
        eta_tp_used=eta_tp_used,
        eta_tp_note=eta_tp_note,
        calibration_profile_used=calibration_profile,
        calibration_source=calibration_source,
        calibration_coefficients={
            "eta_prefill": inp.eta_prefill,
            "eta_decode": inp.eta_decode,
            "eta_mem": inp.eta_mem,
            "saturation_coeff_C": inp.saturation_coeff_C,
            "t_overhead": inp.t_overhead,
        },
        calibration_overrides=calibration_overrides,
        methodology_default_fields=methodology_default_fields(inp),
        pp_degree_used=pp_deg,
        ep_degree_used=ep_deg,
        kv_free_per_instance_tp_gb=round(kv_free_z, 4),
        # Section 5
        instances_per_server_tp=NcountTP,
        sessions_per_server=Sserver,
        servers_by_memory=servers_mem,
        # Section 6
        gpu_tflops_used=gpu_tflops,
        Fcount_model_tflops=gpu_tflops * GPUcount_z if gpu_tflops > 0 else 0.0,
        FPS_flops_per_token=FPS,
        p_active_used=p_active,
        p_effective_used=round(p_effective, 4),
        is_moe_detailed=is_moe_detailed,
        BS_real=round(BS_real, 4) if BS_real is not None else None,
        rho_pf=round(rho_pf, 4) if rho_pf is not None else None,
        d_attn_prefill=d_attn_pf,
        d_attn_decode=d_attn_dec,
        SL_pf_raw=ctx.sl_pf_raw,
        context_truncated=ctx.truncated,
        ttft_bs1=round(ttft_bs1, 4) if ttft_bs1 != float("inf") else None,
        th_dec_compute_per_session_at_bs=round(th_dec_compute_per_session, 4)
        if th_dec_compute_per_session > 0
        else None,
        Tdec_tokens=Tdec,
        th_prefill=th_pf,
        th_pf_compute=round(th_pf_compute, 4) if th_pf_compute > 0 else None,
        th_pf_mem=round(th_pf_mem, 4) if th_pf_mem > 0 else None,
        mode_prefill_bound=mode_prefill_bound,
        th_decode=th_dec,
        th_dec_compute=round(th_dec_analyt, 4) if th_dec_analyt > 0 else None,
        th_dec_mem=round(th_dec_mem, 4) if th_dec_mem > 0 else None,
        mode_decode_bound=mode_decode_bound,
        bw_gpu_gbs_used=round(bw_gpu, 2) if bw_gpu else None,
        Cmodel_rps=Cmodel,
        th_server_comp=th_server,
        servers_by_compute=servers_comp,
        b_lim=round(b_lim, 4) if b_lim is not None else None,
        b_lim_constraint=b_lim_constraint,
        batch_limits={k: (round(v, 4) if v is not None else None) for k, v in batch_limits.items()}
        if not inconsistent
        else None,
        delta=round(delta, 4) if delta is not None else None,
        servers_unconstrained=servers_unconstrained,
        servers_cap=servers_cap,
        r_max=round(r_max, 6) if r_max is not None else None,
        eta_tp_bw_used=round(eta_tp_bw_used, 4),
        bw_inst_gbs_used=round(bw_inst, 2) if bw_inst > 0 else None,
        k_kv_used=round(k_kv, 4),
        rho_pf_max_used=rho_pf_max,
        state_calc=_to_batch_state(state_calc_d),
        state_nom=_to_batch_state(state_nom_d),
        status_flags=status_flags,
        # Section Ж (P10): PD-disaggregation
        pd_disagg_used=bool(inp.use_pd_disagg),
        th_server_pf=round(th_server_pf_val, 4) if th_server_pf_val > 0 else None,
        th_server_dec=round(th_server_dec_val, 4) if th_server_dec_val > 0 else None,
        servers_pf=servers_pf_int,
        servers_dec=servers_dec_int,
        servers_pd_total=servers_pd_total,
        pd_eta_pf_pool_used=round(eta_pf_pool_used, 4),
        pd_eta_mem_pool_used=round(eta_mem_pool_used, 4),
        pd_recommendation=pd_recommendation,
        # Section 7: SLA validation
        SL_pf_input_length=SL_pf,
        SL_pf_eff_after_cache=round(SL_pf_eff, 4),
        ttft_analyt=round(ttft_analyt, 4) if ttft_analyt != float("inf") else None,
        generation_time_analyt=round(gen_time_analyt, 4)
        if gen_time_analyt != float("inf")
        else None,
        e2e_latency_analyt=round(e2e_latency_analyt, 4)
        if e2e_latency_analyt != float("inf")
        else None,
        e2e_latency_load=round(e2e_latency_load, 4) if e2e_latency_load != float("inf") else None,
        e2e_latency_for_sla=round(e2e_latency_for_sla, 4)
        if e2e_latency_for_sla != float("inf")
        else None,
        ttft_sla_target=inp.ttft_sla,
        e2e_latency_sla_target=inp.e2e_latency_sla,
        ttft_sla_pass=ttft_sla_pass,
        e2e_latency_sla_pass=e2e_latency_sla_pass,
        sla_passed=sla_passed,
        e2e_sla_scope=inp.e2e_sla_scope,
        wait_mode=inp.wait_mode,
        e2e_latency_request=round(e2e_latency_request, 4),
        parallel_branches_P=inp.parallel_branches_P,
        session_load_q=round(session_load_q, 4) if session_load_q is not None else None,
        session_consistent=session_consistent,
        sizing_status=_primary_status(incomplete, status_flags),
        sla_recommendations=sla_recommendations,
        missing_inputs=missing_inputs,
        sla_check_blocked=sla_check_blocked,
        moe_upper_bound_used=moe_upper_bound,
        input_warnings=input_warnings,
        # Section 8
        servers_final=servers_final,
        # Section 9: Gateway quotas
        peak_user_rpm=round(peak_user_rpm_val, 2),
        peak_rpm=round(peak_rpm_val, 2),
        peak_tpm_input=round(peak_tpm_input_val, 2),
        peak_tpm_output=round(peak_tpm_output_val, 2),
        peak_tpm=round(peak_tpm_val, 2),
        sustained_rpm=round(sustained_rpm_val, 2),
        sustained_tpm=round(sustained_tpm_val, 2),
        max_parallel_requests=max_parallel_requests_val,
        # Context
        gpu_id=inp.gpu_id,
        gpu_mem_gb=inp.gpu_mem_gb,
        gpus_per_server=inp.gpus_per_server,
        cost_estimate_usd=cost_estimate_usd,
    )
