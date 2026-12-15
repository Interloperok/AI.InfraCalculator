from __future__ import annotations

from enum import Enum
from typing import Literal, Any, Dict, List, Optional, Union

from core.methodology_constants import (
    C_SAT_DEFAULT,
    CALIBRATION_FIELDS,
    CALIBRATION_PROFILES,
    ETA_CACHE_DEFAULT,
    ETA_DEC_DEFAULT,
    ETA_OCR_DEFAULT,
    ETA_MEM_DEFAULT,
    ETA_PF_DEFAULT,
    K_SPEC_DEFAULT,
    O_FIXED_DEFAULT,
    QUANTIZATION_LABELS,
    T_HANDOFF_IN_PROCESS,
    T_HANDOFF_REMOTE,
    T_OVERHEAD_DEFAULT,
    T_OVH_VLM_DEFAULT,
    calibration_profile_for,
)
from pydantic import BaseModel, ConfigDict, Field, confloat, conint, model_validator


class EngineMode(str, Enum):
    """Inference engine batching mode (§6.1)."""

    continuous = "continuous"
    static = "static"


class OCRPipeline(str, Enum):
    """OCR pipeline stage (Приложение И.3.2-И.3.3)."""

    ocr_gpu = "ocr_gpu"
    ocr_cpu = "ocr_cpu"


class SizingInput(BaseModel):
    """Входные параметры для расчета серверов (Методика v2)

    Соответствует документу: «Методика расчета количества серверов и GPU для LLM-inference решений»
    """

    # ── Section 2.1: Users & behavior ──
    internal_users: conint(ge=0) = Field(
        ..., description="Количество внутренних пользователей (Nusers)"
    )
    penetration_internal: confloat(ge=0.0, le=1.0) = Field(
        ...,
        description="Коэф. проникновения внутр. (K_pen): доля пользователей сегмента, "
        "которые пользуются продуктом (по плану внедрения или эмпирике).",
    )
    concurrency_internal: confloat(ge=0.0, le=1.0) = Field(
        ...,
        description="Коэф. одновременности внутр. (K_sim): доля пользователей, активных в "
        "пиковый период (ведут диалог). Как часто они отправляют запросы, задаётся R — "
        "не закладывайте это в K_sim (иначе одновременность учтётся дважды). "
        "Пример: 3 000 × 0,4 × 0,1 × J 2 = 240 сессий; при R = 1/30 с⁻¹ → 8 запросов/с.",
    )
    external_users: conint(ge=0) = Field(
        default=0,
        description="Количество внешних пользователей. Используют общий профиль запросов "
        "и SLA; если профиль другой — отдельный расчёт, серверы складываются.",
    )
    penetration_external: confloat(ge=0.0, le=1.0) = Field(
        default=0.0, description="Коэф. проникновения внешн. (K_pen, как для внутренних)"
    )
    concurrency_external: confloat(ge=0.0, le=1.0) = Field(
        default=0.0, description="Коэф. одновременности внешн. (K_sim, как для внутренних)"
    )
    sessions_per_user_J: confloat(gt=0) = Field(
        default=1,
        description="J — сколько диалогов одновременно ведёт один активный пользователь. "
        "Определить: из сценария использования; уточнить: журнал шлюза (сессий на "
        "пользователя в пик)." + " Значение по умолчанию — допущение методики, не данные решения.",
    )

    # ── Section 2.2: Tokens ──
    system_prompt_tokens_SP: confloat(ge=0) = Field(
        default=1000,
        description="Токены системного промпта (SP). Определить: токенизатором целевой "
        "модели по тексту промпта; уточнить: журнал шлюза или inference-сервера "
        "(prompt_tokens первого вызова)."
        + " Значение по умолчанию — допущение методики, не данные решения.",
    )
    user_prompt_tokens_Prp: confloat(ge=0) = Field(
        default=200,
        description="Токены запроса пользователя (Prp). В среднем 500 символов ≈ 200 токенов, "
        "точнее — токенизатором целевой модели по образцам запросов; уточнить: журнал "
        "шлюза (prompt_tokens минус SP и история)."
        + " Значение по умолчанию — допущение методики, не данные решения.",
    )
    reasoning_tokens_MRT: confloat(ge=0) = Field(
        default=0,
        description=(
            "Токены рассуждений на вызов (MRT), заданные напрямую. По умолчанию 0 "
            "(рассуждений нет). Игнорируется, если задан reasoning_enabled (FLD-SZ-04)."
        ),
    )
    reasoning_enabled: Optional[bool] = Field(
        default=None,
        description=(
            "h_think: рассуждения выкл/вкл (FLD-SZ-04). false → MRT = 0; true → MRT по "
            "замеру (reasoning_measured_tokens) или 50 % лимита reasoning_limit_tokens как "
            "допущение. Не задано → используется reasoning_tokens_MRT как есть."
        ),
    )
    reasoning_limit_tokens: Optional[confloat(gt=0)] = Field(
        default=None,
        description="MRT_max: лимит токенов рассуждений из конфигурации модели/движка",
    )
    reasoning_measured_tokens: Optional[confloat(ge=0)] = Field(
        default=None,
        description=(
            "Среднее фактическое число токенов рассуждений на вызов по замеру "
            "(Avg Output Tokens − A). Если задано, берётся вместо 50 % лимита"
        ),
    )
    answer_tokens_A: confloat(ge=0) = Field(
        default=400,
        description="Токены ответа модели (A). В среднем 900 символов ≈ 400 токенов, "
        "точнее — токенизатором целевой модели по формату и образцам ответа; уточнить: "
        "completion_tokens в журнале шлюза."
        + " Значение по умолчанию — допущение методики, не данные решения.",
    )
    dialog_turns: conint(gt=0) = Field(
        default=5,
        description="N_prp — сообщений пользователя в диалоге (длина сессии). Определить: "
        "из сценария; уточнить: трассировка диалогов (сообщений на сессию)."
        + " Значение по умолчанию — допущение методики, не данные решения.",
    )

    # ── Section 2.2 (P8): Agentic / RAG / tool-use overhead (Appendix В) ──
    # All optional with neutral defaults so TS_agent reduces to TS for
    # single-call workloads.
    k_calls: Optional[conint(ge=1)] = Field(
        default=1,
        description="Число LLM-вызовов на пользовательский запрос (Appendix В.4). "
        "1: single-turn / RAG (без агентного цикла). "
        "3-10: ReAct, Self-Refine. "
        "6-20: мультиагентные системы (CrewAI, LangGraph). "
        "Влияет на TS_agent (KV-кэш) и эффективную rps_per_session_R = R · K_calls.",
    )
    sp_tools: Optional[confloat(ge=0)] = Field(
        default=0,
        description="Tool definitions tokens (SP_tools, Appendix В.1). "
        "Размер описаний инструментов в системном промпте. "
        "ReAct с 10 инструментами: ~5000.",
    )
    c_rag_static: Optional[confloat(ge=0)] = Field(
        default=0,
        description="Статический RAG-контекст (C_rag_static, Appendix В.1). "
        "Загружается один раз при инициализации сессии.",
    )
    c_rag_dynamic: Optional[confloat(ge=0)] = Field(
        default=0,
        description="Динамический RAG-контекст (C_rag_dynamic, Appendix В.2). "
        "Подгружается под конкретный запрос. Типично 500-5000.",
    )
    a_tool: Optional[confloat(ge=0)] = Field(
        default=0,
        description="Дополнительные токены ответа для tool_call JSON (A_tool, Appendix В.3). "
        "Типично 50-200.",
    )
    reasoning_in_history: bool = Field(
        default=False,
        description="Сохраняются ли рассуждения прошлых ходов в истории диалога "
        "(h_reason, §2.2). False — шаблон чата вырезает reasoning (типично для "
        "reasoning-моделей); True — рассуждения остаются в контексте.",
    )

    # ── Section 3.1: Model ──
    model_name: Optional[str] = Field(
        default=None,
        description="Название модели (напр. HF id) — подпись в Excel-отчёте, в расчёте не используется.",
    )
    params_billions: confloat(gt=0) = Field(
        ..., description="Параметры модели в миллиардах (P_total)"
    )
    params_active: Optional[confloat(gt=0)] = Field(
        default=None,
        description="Активные параметры (B) — для MoE моделей. "
        "Dense: оставить None (= params_billions). "
        "DeepSeek-V3: 37; Qwen3-30B-A3B: 3; Mixtral 8x7B: 13. "
        "Используется в FPS = 2·P_active·1e9 (§6.1).",
    )
    params_dense: Optional[confloat(ge=0)] = Field(
        default=None,
        description="Плотная часть MoE модели (attention + embeddings + не-MoE слои), B. "
        "Только для MoE с детальной конфигурацией. P_total = P_dense + P_moe.",
    )
    params_moe: Optional[confloat(ge=0)] = Field(
        default=None,
        description="Сумма всех экспертов MoE модели, B. = P_total − P_dense. 0 для dense.",
    )
    n_experts: Optional[conint(ge=1)] = Field(
        default=None,
        description="Общее число экспертов в MoE-слое. "
        "DeepSeek-V3: 256; Qwen3-MoE: 128; Mixtral: 8. None для dense.",
    )
    k_experts: Optional[conint(ge=1)] = Field(
        default=None,
        description="Число активируемых экспертов на токен (top-k). "
        "DeepSeek-V3: 8; Mixtral: 2. None для dense.",
    )
    bytes_per_param: confloat(gt=0) = Field(
        ...,
        description="Байт на параметр (Bquant, §3.1): "
        + ", ".join(f"{k}→{v:g}" for k, v in QUANTIZATION_LABELS.items()),
    )
    quantization: Optional[str] = Field(
        default=None,
        description="Метка формата весов ("
        + ", ".join(QUANTIZATION_LABELS)
        + "). Необязательна; снимает неоднозначность FP16/BF16 и FP4/INT4 в отчёте. "
        "Должна соответствовать bytes_per_param.",
    )
    safe_margin: confloat(ge=0.0) = Field(
        default=5.0,
        description="Безопасный отступ по памяти (SM, GiB). Учитывает буферы фреймворка, фрагментацию, CUDA-графы и пр.",
    )
    emp_model: confloat(ge=1.0) = Field(
        default=1.0, description="Коэф. поправки на практич. память модели (EMPmodel, 1.0-1.15)"
    )
    layers_L: conint(gt=0) = Field(..., description="Число слоёв модели (L)")
    hidden_size_H: conint(gt=0) = Field(..., description="Размер скрытого состояния (H)")

    # ── Section 3.2: KV-cache ──
    num_kv_heads: Optional[conint(gt=0)] = Field(
        default=None,
        description="Количество голов KV-кэша (Nkv, config.json: num_key_value_heads; у MHA без "
        "этого поля = num_attention_heads). Для GQA/MQA < num_attention_heads. Обязательно, "
        "кроме MLA (kv_lora_rank > 0): значения по умолчанию нет — N_kv определяет KV-кэш линейно.",
    )
    num_attention_heads: conint(gt=0) = Field(
        default=32, description="Количество голов внимания трансформера (Nattention)"
    )
    bytes_per_kv_state: confloat(gt=0) = Field(
        default=2, description="Байт на значение KV (Bstate): FP8→1, FP16→2, FP32→4"
    )
    emp_kv: confloat(ge=1.0) = Field(
        default=1.0, description="Коэф. поправки на практич. KV-кэш (EMPkv, 1.0-1.2)"
    )
    max_context_window_TSmax: conint(gt=0) = Field(
        ..., description="Макс. контекстное окно модели (TSmax)"
    )
    kv_lora_rank: Optional[conint(ge=0)] = Field(
        default=None,
        description="Латентная размерность KV для Multi-Head Latent Attention (MLA, "
        "DeepSeek-V2/V3/R1). Когда задано (>0), KV-кэш считается по MLA-формуле "
        "(§3.2): MKV = L·SL·(kv_lora_rank + qk_rope_head_dim)·B_state·EMP_kv. "
        "DeepSeek-V3: 512. None или 0 для стандартных MHA/GQA/MQA — используется "
        "формула с N_kv·H.",
    )
    qk_rope_head_dim: Optional[conint(ge=0)] = Field(
        default=None,
        description="Размерность RoPE-ключа MLA. DeepSeek-V3: 64. "
        "Используется только если kv_lora_rank > 0. None для не-MLA.",
    )
    head_dim: Optional[conint(ge=0)] = Field(
        default=None,
        description="Размерность одной головы внимания (head_dim). Когда задано — "
        "используется универсальная форма KV-кэша (§3.2): "
        "M_KV = 2·L·N_kv·head_dim·SL·B_state·EMP_kv. Корректна для моделей с "
        "N_attention·head_dim ≠ H (например, MoE Qwen3-30B-A3B: H=2048, "
        "N_attn=32, head_dim=128). Когда не задано — fallback к форме через "
        "H·(N_kv/N_attention), эквивалентной только при H = N_attn·head_dim.",
    )

    # ── Section 4: Hardware & TP ──
    gpu_mem_gb: confloat(gt=0) = Field(..., description="Память GPU в GiB (GPUmemory)")
    gpu_id: Optional[str] = Field(None, description="ID выбранной GPU из каталога")
    gpu_name: Optional[str] = Field(
        default=None,
        description="Название GPU — подпись в Excel-отчёте, в расчёте не используется.",
    )
    bw_gpu_gbs: Optional[confloat(gt=0)] = Field(
        default=None,
        description="Пропускная способность памяти GPU (BW_GPU, GB/s). "
        "Если не задано — берётся из каталога по gpu_id. Обязательный физический вход (§6.1): "
        "без него memory-bound ветки не считаются и результат получает статус "
        "incomplete_data («неполные данные, не для бюджета»).",
    )
    gpus_per_server: conint(gt=0) = Field(..., description="GPU на сервере (GPUcount_server)")
    kavail: confloat(gt=0.0, le=1.0) = Field(
        default=0.9, description="Коэф. доступной памяти GPU (Kavail, рек. 0.9)"
    )
    tp_multiplier_Z: conint(ge=1) = Field(
        default=1, description="Множитель Tensor Parallelism (Z): 1,2,4…"
    )
    pp_degree: Optional[conint(ge=1)] = Field(
        default=1,
        description="Pipeline Parallelism (PP), Прил. Г.8. GPU на экземпляр = TP·PP, "
        "где TP = Z·TP_min (внутри NVLink-домена). Память под KV считается по всем "
        "TP·PP GPU экземпляра. Скорость экземпляра без замера — как у TP-группы одной "
        "стадии, без выигрыша от конвейера (консервативное допущение, указывается в "
        "parallelism_note). 1 = без PP.",
    )
    ep_degree: Optional[conint(ge=1)] = Field(
        default=1,
        description="Expert Parallelism (EP), Прил. Г.8 / Г.2. Только для MoE: "
        "распределяет экспертов внутри TP-группы (EP ≤ Z·TP_min), число GPU "
        "экземпляра не меняет. Для dense-модели EP > 1 — ошибка валидации. "
        "1 = без EP.",
    )
    eta_tp: Optional[confloat(gt=0.0, le=1.0)] = Field(
        default=None,
        description="Эффективность Tensor Parallelism (η_TP, Прил. Б.1): множитель "
        "вычислительной пропускной способности, F_count = F_GPU · GPU_экз · η_TP. "
        "Применяется только при числе GPU на экземпляр > 1 и не применяется к "
        "замеренному throughput. Не задан — по интерконнекту: NVLink 0.8, PCIe и "
        "межузловой 0.5 (по полю interconnect или по типу GPU SXM/PCIe). Если тип "
        "связи не определён — 1.0 и статус «неполные данные». Источник — в eta_tp_note.",
    )
    interconnect: Optional[str] = Field(
        default=None,
        description="Интерконнект GPU внутри экземпляра: 'nvlink', 'nvlink_sxm', "
        "'pcie4', 'pcie5', 'infiniband', 'roce'. "
        "Если коэффициент не задан: NVLink 0.8, PCIe и межузловой 0.5. "
        "Для η_TP^bw известный NVLink и межузловой берут колонку NVLink, PCIe — колонку PCIe. "
        "Если тип связи не определён и коэффициент не задан — 1.0 и статус «неполные данные».",
    )
    eta_tp_bw: Optional[confloat(gt=0.0, le=1.0)] = Field(
        default=None,
        description="η_TP^bw — эффективность масштабирования пропускной способности памяти на GPU "
        "экземпляра: BW_inst = BW_GPU · GPU_TP · η_TP^bw. Не задан — из таблицы по числу "
        "GPU стадии и типу связи; при одном GPU равна 1. Тип связи не определён — 1.0 "
        "и статус «неполные данные». Значения таблицы — ориентировочные, до калибровки на стенде.",
    )
    rho_pf_max: confloat(gt=0.0, lt=1.0) = Field(
        default=0.85,
        description="ρ_pf^max — допустимая загрузка prefill экземпляра: предельный батч не превышает "
        "значения, при котором ρ_pf достигает этого порога. Защищает от очереди на prefill.",
    )

    # ── Section Ж (P10): PD-disaggregation (split prefill/decode pools) ──
    use_pd_disagg: Optional[bool] = Field(
        default=False,
        description="Включить PD-дизагрегацию (Приложение Ж). "
        "При True расчёт возвращает раздельные пулы: Servers_pf "
        "(prefill, под TTFT SLO) + Servers_dec (decode, под BW_GPU·η_mem·BS_real). "
        "Servers_total = Servers_pf + Servers_dec. "
        "При False (по умолчанию) — классическая совмещённая топология; "
        "если PD-дизагрегация дала бы экономию >30%, выводится pd_recommendation. "
        "Применимо к движкам NVIDIA Dynamo, vLLM 0.8+, SGLang, DistServe.",
    )
    pd_eta_pf_pool: Optional[confloat(gt=0.0, le=1.0)] = Field(
        default=None,
        description="η_pf для prefill-пула (Приложение Ж.2). "
        "Калибруется по prefill-heavy прогону §Е.1.2. "
        "При None используется inp.eta_prefill (общий калибровочный коэффициент). "
        "В реальных развёртываниях prefill-пул может иметь иную эффективность "
        "из-за специализации hardware (FLOPS-tuned).",
    )
    pd_eta_mem_pool: Optional[confloat(gt=0.0, le=1.0)] = Field(
        default=None,
        description="η_mem для decode-пула (Приложение Ж.2). "
        "Калибруется по decode-heavy прогону §Е.1.1. "
        "При None используется inp.eta_mem. "
        "Decode-пул может быть hardware-специализированным под высокую "
        "пропускную способность памяти (HBM-tuned).",
    )
    saturation_coeff_C: confloat(gt=0) = Field(
        default=C_SAT_DEFAULT,
        description="Коэф. насыщения от батча (C = tfix/tlin, прикидка 4-16). "
        "Дефолт калиброван по методологии §А.",
    )

    # ── Section 6: Compute ──
    gpu_flops_Fcount: Optional[confloat(gt=0)] = Field(
        None, description="Пиковые TFLOPS одного GPU (напр. 312 для A100)"
    )
    engine_mode: Optional[EngineMode] = Field(
        default=EngineMode.continuous,
        description="Inference engine batching mode (§6.1). "
        "'continuous' (vLLM, SGLang, TGI, Triton+inflight): prefill chunked into "
        "decode steps, K_batch=1, mem-bound branch via C_pf. "
        "'static' (offline-скрипты, Triton без inflight): legacy v2 K_batch формула. "
        "По умолчанию 'continuous' — соответствует современным движкам.",
    )
    c_pf: Optional[conint(gt=0)] = Field(
        default=256,
        description="Chunked-prefill step budget (tokens/forward, §6.1). "
        "vLLM: max_num_batched_tokens минус decode-доля. Типично 32-512. "
        "Используется только в continuous engine_mode.",
    )
    eta_prefill: confloat(gt=0.0, le=1.0) = Field(
        default=ETA_PF_DEFAULT,
        description="Эффективность prefill (η_pf, 0.15-0.30). "
        "Дефолт калиброван по методологии §Е.5.",
    )
    eta_decode: confloat(gt=0.0, le=1.0) = Field(
        default=ETA_DEC_DEFAULT,
        description="Эффективность decode (η_dec, 0.10-0.25). "
        "Дефолт калиброван по методологии §Е.5.",
    )
    eta_mem: confloat(gt=0.0, le=1.0) = Field(
        default=ETA_MEM_DEFAULT,
        description="Эффективность memory-bandwidth decode (η_mem, 0.25-0.60). "
        "Используется в memory-bandwidth-bound decode (§6.1).",
    )
    o_fixed: confloat(ge=0.0) = Field(
        default=O_FIXED_DEFAULT,
        description="Per-forward memory overhead (GiB). Dense BF16=0; "
        "MoE+FP8 на H100/H200 ≈ 8-10 GiB. Используется в mem-bound decode и prefill (§6.1).",
    )
    eta_cache: confloat(ge=0.0, le=1.0) = Field(
        default=ETA_CACHE_DEFAULT,
        description="Доля prefill из prefix-cache (§3.1 H-5). "
        "Чат: 0.3-0.5; RAG: 0.1-0.3; агент: 0.5-0.8.",
    )
    k_spec: confloat(ge=1.0) = Field(
        default=K_SPEC_DEFAULT,
        description="Speculative decoding multiplier (§3.1 H-5). "
        "1.0 = выкл; EAGLE-3: 1.8-2.5; MTP: 1.5-1.8.",
    )
    th_prefill_empir: Optional[confloat(gt=0)] = Field(
        None, description="Эмпирич. throughput prefill (tokens/sec)"
    )
    th_decode_empir: Optional[confloat(gt=0)] = Field(
        None, description="Эмпирич. throughput decode (tokens/sec)"
    )

    # ── Section 6.4: SLA ──
    rps_per_session_R: confloat(gt=0) = Field(
        default=0.02,
        description="R — запросов пользователя в секунду на одну сессию, без учёта K_calls: "
        "калькулятор умножит на K_calls сам. Чат ≈ 0.017–0.033. Определить: из сценария "
        "(как часто пользователь отправляет сообщение); уточнить: журнал шлюза."
        + " Значение по умолчанию — допущение методики, не данные решения.",
    )
    sla_reserve_KSLA: confloat(gt=0) = Field(
        default=1.25,
        description="K_SLA — единственный общий запас (§6.4), применяется один раз. "
        "По умолчанию 1.25; больше — с обоснованием в sla_reserve_justification "
        "(резкие пики, пилот без данных и т. п.). Отдельные множители поверх K_SLA "
        "(вариативность K_calls, swap) не добавляйте.",
    )
    sla_reserve_justification: Optional[str] = Field(
        default=None,
        description="Обоснование K_SLA, если он больше 1.25. Попадает в отчёт.",
    )

    # ── Section 7: SLA validation (TTFT & e2eLatency targets) ──
    ttft_sla: Optional[confloat(gt=0)] = Field(
        default=None, description="Целевой TTFT по SLA (сек). Если задан — выполняется проверка"
    )
    e2e_latency_sla: Optional[confloat(gt=0)] = Field(
        default=None,
        description="Целевой e2eLatency по SLA (сек). Если задан — выполняется проверка",
    )
    e2e_sla_scope: Literal["call", "request"] = Field(
        default="request",
        description="К чему относится цель e2eLatency (§7.3): call — один LLM-вызов; "
        "request — пользовательский запрос из K_calls последовательных вызовов и времени инструментов "
        "(Прил. В.3). По умолчанию request: при K_calls = 1 и t_tools_request = 0 совпадает с call.",
    )
    wait_mode: Literal["sync", "async"] = Field(
        default="sync",
        description="Тип ожидания получателя (§7.3): sync — получатель (человек или система) блокируется до ответа, "
        "e2e_latency_sla — допустимая задержка запроса, проверяется q ≤ 1; async — запросы ставятся в очередь, "
        "e2e_latency_sla — срок готовности результата, q не проверяется (сессия не ждёт ответа).",
    )
    t_tools_request: confloat(ge=0) = Field(
        default=0.0,
        description="Время вне LLM на пользовательский запрос (сек): работа инструментов, оркестратор, сеть (§7.3). "
        "Входит в e2eLatency_request; число GPU-серверов на него не влияет. "
        "Определить: из архитектуры (вызовы инструментов и их задержки); уточнить: "
        "трассировка запросов." + " Значение по умолчанию — допущение методики, не данные решения.",
    )
    sla_fit_servers: bool = Field(
        default=True,
        description="Устарел и игнорируется: SLA учитывается всегда через предельный батч экземпляра "
        "(число серверов подбирается без перебора). Поле оставлено для совместимости запросов.",
    )
    parallel_branches_P: conint(ge=1) = Field(
        default=1,
        description="P_par — параллельные ветви одного запроса (CoT-SC, параллельные агенты; Прил. В.4.3). "
        "Каждая ветвь учитывается как сессия: S_sim · P_par в памяти и batch. K_calls — только последовательные вызовы.",
    )
    t_overhead: confloat(ge=0.0) = Field(
        default=T_OVERHEAD_DEFAULT,
        description="TTFT per-request overhead (сек, §7.1) — tokenization + proxy + admission. "
        "vLLM+LiteLLM: 0.015-0.040; in-process: 0.005-0.015. "
        "Дефолт калиброван по методологии §Е.5.",
    )

    calibration_profile: Optional[Literal["dense", "moe", "fp8"]] = Field(
        default=None,
        description="Ряд таблицы коэффициентов по умолчанию (Е.5): dense / moe / fp8. "
        "Не задан — выбирается по типу модели: 1 байт на параметр → fp8, MoE → moe, "
        "иначе dense. Из ряда берутся незаданные eta_prefill, eta_decode, eta_mem, "
        "saturation_coeff_C, t_overhead; заданные явно не меняются.",
    )

    # ── Optional: user-supplied GPU catalog (for Cost Estimate using catalog prices) ──
    custom_gpu_catalog: Optional[Union[List[Dict[str, Any]], Dict[str, Any]]] = Field(
        default=None,
        description="Пользовательский каталог GPU (массив или объект). Если задан — цена для Cost Estimate берётся из него.",
    )

    @model_validator(mode="before")
    @classmethod
    def _apply_calibration_profile(cls, data: Any) -> Any:
        """FLD-SZ-03: fill unset coefficients from the row for the model class."""
        if not isinstance(data, dict):
            return data
        profile = data.get("calibration_profile") or calibration_profile_for(data)
        row = CALIBRATION_PROFILES.get(profile)
        if row is None:
            return data
        data = dict(data)
        data["calibration_profile"] = profile
        for name in CALIBRATION_FIELDS:
            if data.get(name) is None:
                data[name] = row["values"][name]
        return data

    @model_validator(mode="after")
    def _validate_reasoning(self) -> "SizingInput":
        """FLD-SZ-04: reasoning on needs a limit or a measured average."""
        if (
            self.reasoning_enabled
            and self.reasoning_limit_tokens is None
            and self.reasoning_measured_tokens is None
        ):
            raise ValueError(
                "reasoning_enabled=true: укажите лимит рассуждений reasoning_limit_tokens "
                "(MRT_max) или замер reasoning_measured_tokens"
            )
        return self

    @model_validator(mode="after")
    def _validate_quantization_label(self) -> "SizingInput":
        if self.quantization is None:
            return self
        expected = QUANTIZATION_LABELS.get(self.quantization)
        if expected is None:
            raise ValueError(
                f"quantization={self.quantization!r} не из списка {list(QUANTIZATION_LABELS)}"
            )
        if float(expected) != float(self.bytes_per_param):
            raise ValueError(
                f"quantization={self.quantization} соответствует bytes_per_param={expected:g}, "
                f"получено {self.bytes_per_param:g}"
            )
        return self

    def is_moe_model(self) -> bool:
        """True for a Mixture-of-Experts model (FLD-SZ-10: EP is MoE-only)."""
        if self.n_experts is not None and self.n_experts > 1:
            return True
        if self.params_moe is not None and self.params_moe > 0:
            return True
        return self.params_active is not None and self.params_active < self.params_billions

    @model_validator(mode="after")
    def _validate_moe_mla_invariants(self) -> "SizingInput":
        """Cross-field invariants for MoE / MLA configurations.

        Without these, malformed input slips through and produces silently
        wrong numbers — e.g., k_experts > n_experts makes calc_p_effective
        compute (1 - k/N)^bs with a negative base, yielding alternating-sign
        garbage instead of a valid coverage probability.
        """
        if self.params_active is not None and self.params_active > self.params_billions:
            raise ValueError(
                f"params_active ({self.params_active}) cannot exceed "
                f"params_billions ({self.params_billions})"
            )
        if self.params_dense is not None and self.params_dense > self.params_billions:
            raise ValueError(
                f"params_dense ({self.params_dense}) cannot exceed "
                f"params_billions ({self.params_billions})"
            )
        if self.params_moe is not None and self.params_moe > self.params_billions:
            raise ValueError(
                f"params_moe ({self.params_moe}) cannot exceed "
                f"params_billions ({self.params_billions})"
            )
        if (
            self.k_experts is not None
            and self.n_experts is not None
            and self.k_experts > self.n_experts
        ):
            raise ValueError(
                f"k_experts ({self.k_experts}) cannot exceed n_experts ({self.n_experts})"
            )
        if (self.ep_degree or 1) > 1 and not self.is_moe_model():
            raise ValueError(
                f"ep_degree = {self.ep_degree}: Expert Parallelism применим только к MoE-модели "
                "(задайте n_experts > 1 или params_active < params_billions) "
                "либо уберите ep_degree"
            )
        if self.num_kv_heads is None and not (self.kv_lora_rank and self.kv_lora_rank > 0):
            raise ValueError(
                "num_kv_heads (N_kv) обязателен: возьмите num_key_value_heads из config.json "
                "модели (у MHA без этого поля — num_attention_heads). Значения по умолчанию нет."
            )
        if (
            self.kv_lora_rank is not None
            and self.kv_lora_rank > 0
            and (self.qk_rope_head_dim is None or self.qk_rope_head_dim <= 0)
        ):
            raise ValueError(
                "MLA requires both kv_lora_rank > 0 and qk_rope_head_dim > 0; "
                f"got kv_lora_rank={self.kv_lora_rank}, qk_rope_head_dim={self.qk_rope_head_dim}"
            )
        return self

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "internal_users": 1000,
                "penetration_internal": 0.6,
                "concurrency_internal": 0.2,
                "external_users": 0,
                "penetration_external": 0.0,
                "concurrency_external": 0.0,
                "sessions_per_user_J": 1,
                "system_prompt_tokens_SP": 1000,
                "user_prompt_tokens_Prp": 200,
                "reasoning_tokens_MRT": 0,
                "answer_tokens_A": 400,
                "dialog_turns": 5,
                "params_billions": 7,
                "bytes_per_param": 2,
                "safe_margin": 5.0,
                "emp_model": 1.0,
                "layers_L": 32,
                "hidden_size_H": 4096,
                "num_kv_heads": 32,
                "num_attention_heads": 32,
                "bytes_per_kv_state": 2,
                "emp_kv": 1.0,
                "max_context_window_TSmax": 32768,
                "gpu_mem_gb": 80,
                "gpus_per_server": 8,
                "kavail": 0.9,
                "tp_multiplier_Z": 1,
                "saturation_coeff_C": 8.0,
                "gpu_flops_Fcount": 312,
                "eta_prefill": 0.20,
                "eta_decode": 0.15,
                "rps_per_session_R": 0.02,
                "sla_reserve_KSLA": 1.25,
            }
        }
    )


class BatchState(BaseModel):
    """Состояние экземпляра при итоговом числе серверов (расчётное или номинальное)."""

    load_label: str = Field(..., description="calc (с запасом K_SLA) | nom (номинальная нагрузка)")
    is_upper_bound: bool = Field(
        default=False,
        description="True — значения даны как верхние границы при b = ⌊b_lim⌋: число серверов "
        "определено ограничением Servers_cap, рабочий батч не искался.",
    )
    bs_real: float = Field(..., description="Рабочий батч b (или его верхняя граница)")
    calls_in_work: Optional[float] = Field(
        default=None,
        description="Вызовов в работе одновременно (b + 1); для верхней границы — не более ⌊b_lim⌋ + 1.",
    )
    th_pf: float = Field(..., description="Th_pf(b), токенов/с")
    th_dec: float = Field(..., description="Th_dec(b+1) на вызов, токенов/с")
    cmodel: float = Field(..., description="C(b) = b/W(b), вызовов/с на экземпляр")
    rho_pf: float = Field(..., description="ρ_pf(b)")
    t_wait_pf: Optional[float] = Field(default=None, description="Ожидание начала prefill, с")
    ttft: Optional[float] = Field(default=None, description="TTFT(b), с")
    e2e_load: Optional[float] = Field(default=None, description="e2eLatency_load(b) на вызов, с")
    e2e_request: Optional[float] = Field(
        default=None, description="K_calls·e2e_load + t_tools — задержка запроса, с"
    )
    q: Optional[float] = Field(
        default=None,
        description="q — доля цикла сессии под запросом. None — не применяется (async)",
    )
    note: Optional[str] = Field(default=None, description="Пояснение к состоянию")


class SizingOutput(BaseModel):
    """Результат расчета серверов (Методика v2)"""

    # ── Section 2: Load ──
    Ssim_concurrent_sessions: float = Field(
        ..., description="Пиковое кол-во одновременных сессий (Ssim)"
    )
    T_tokens_per_request: float = Field(..., description="Токены на запрос: SP + Prp + MRT + A")

    # ── Section 3: Memory ──
    model_mem_gb: float = Field(..., description="Память модели (Mmodel, GiB)")
    TS_session_context: float = Field(
        ..., description="Прикидочная длина контекста сессии в токенах (TS)"
    )
    SL_sequence_length: float = Field(
        ..., description="Длина последовательности (SL = min(TS, TSmax))"
    )
    kv_per_session_gb: float = Field(..., description="KV-кэш на 1 сессию (MKV_s1, GiB)")
    kv_arch_mode: Optional[str] = Field(
        default=None,
        description="Архитектура KV-кэша: 'mla' (Multi-Head Latent Attention — DeepSeek-V2/V3/R1, "
        "вычислено по kv_lora_rank+qk_rope), 'mqa' (multi-query, N_kv=1), "
        "'gqa' (grouped-query, N_kv < N_attention), 'mha' (full multi-head, N_kv = N_attention). "
        "Определяется автоматически из входных параметров модели.",
    )

    # ── Section 4: GPU & TP ──
    gpus_per_instance: int = Field(..., description="GPU на 1 экземпляр модели (GPUcount_model)")
    instances_per_server: int = Field(
        ..., description="Экземпляров модели на сервер без TP (Ncount_model)"
    )
    kv_free_per_instance_gb: float = Field(
        ..., description="Свободная память для KV на 1 экземпляр (GiB)"
    )
    S_TP_base: int = Field(
        ..., description="Макс. парал. сессий при базовом TP (S_TP=GPUcount_model)"
    )
    S_TP_z: int = Field(..., description="Макс. парал. сессий при Z×TP (S_TP=Z*GPUcount_model)")
    Kbatch: float = Field(..., description="Коэф. повышения пропускной способности (Kbatch)")
    instance_total_mem_gb: float = Field(
        ..., description="Полная GPU-память на инстанс с TP (Z×GPUcount_model×GPUmem, GiB)"
    )
    total_gpu_per_instance: Optional[int] = Field(
        default=None,
        description="Общее число GPU на экземпляр (Прил. Г.8): TP_min × Z × PP. "
        "EP число GPU не меняет.",
    )
    total_gpu_count: Optional[int] = Field(
        default=None,
        description="Общее число GPU в развёртывании (servers_final × GPUcount_server).",
    )
    eta_tp_used: Optional[float] = Field(
        default=None,
        description="Применённый множитель η_TP. При Z=1 не имеет эффекта; "
        "при Z>1 снижает effective compute throughput.",
    )
    parallelism_note: Optional[str] = Field(
        default=None,
        description="Допущения по PP/EP (Прил. Г.8): при PP > 1 скорость экземпляра "
        "принята как у TP-группы одной стадии; EP распределяет экспертов внутри "
        "TP-группы. None — PP и EP не заданы.",
    )
    eta_tp_note: Optional[str] = Field(
        default=None,
        description="Откуда взято η_TP: задано / допущение по интерконнекту / не применяется "
        "при одном GPU на экземпляр.",
    )
    calibration_profile_used: Optional[str] = Field(
        default=None,
        description="Ряд таблицы коэффициентов по умолчанию (Е.5): dense / moe / fp8.",
    )
    calibration_source: Optional[str] = Field(
        default=None, description="Источник значений ряда коэффициентов."
    )
    calibration_coefficients: Optional[Dict[str, float]] = Field(
        default=None,
        description="Применённые η_pf, η_dec, η_mem, C, T_overhead.",
    )
    calibration_overrides: Optional[List[str]] = Field(
        default=None,
        description="Коэффициенты, заданные явно и отличающиеся от ряда.",
    )
    methodology_default_fields: Optional[List[str]] = Field(
        default=None,
        description="Поля профиля нагрузки, оставленные по умолчанию — допущения методики, "
        "не данные решения.",
    )
    pp_degree_used: Optional[int] = Field(
        default=None, description="Использованный pp_degree (echo, для подтверждения)."
    )
    ep_degree_used: Optional[int] = Field(
        default=None, description="Использованный ep_degree (echo)."
    )
    kv_free_per_instance_tp_gb: float = Field(
        ..., description="Свободная память для KV на инстанс с TP (GiB)"
    )

    # ── Section 5: Servers by memory ──
    instances_per_server_tp: int = Field(
        ..., description="Экземпляров модели на сервер с TP (NcountTP_model)"
    )
    sessions_per_server: int = Field(..., description="Сессий на сервер (Sserver)")
    servers_by_memory: int = Field(..., description="Серверов по памяти (Servers_mem)")

    # ── Section 6: Compute ──
    gpu_tflops_used: float = Field(
        ...,
        description="TFLOPS одного GPU (Half Precision / Tensor Core), использованные в расчёте",
    )
    Fcount_model_tflops: float = Field(
        ..., description="Суммарные TFLOPS на 1 экземпляр модели (gpu_tflops × GPUcount_model)"
    )
    FPS_flops_per_token: float = Field(..., description="FLOP на 1 токен (FPS = 2·P_active·10⁹)")
    p_active_used: Optional[float] = Field(
        default=None,
        description="Использованное число активных параметров (B). Из inp.params_active "
        "или fallback к params_billions. Используется в FPS.",
    )
    p_effective_used: Optional[float] = Field(
        default=None,
        description="P_effective(BS_real) — эффективное число параметров для memory traffic "
        "(§6.1 H-7). Вычислено при сошедшемся BS_real. Для MoE: "
        "P_dense + P_moe·[1−(1−k/N)^BS]. Для dense: = p_active_used.",
    )
    is_moe_detailed: bool = Field(
        default=False,
        description="True если все MoE-поля заданы (params_dense, params_moe, n_experts, k_experts) "
        "и применена формула P_effective(BS_real). False для dense / неполной MoE-конфигурации.",
    )
    BS_real: Optional[float] = Field(
        default=None,
        description="Рабочий батч на экземпляр в расчётном состоянии: среднее число других вызовов "
        "в работе, которые застаёт новый вызов (b). BS_real = min{b ≥ 0 : C(b) ≥ λ_inst}. "
        "None, если расчёт по вычислениям не выполнен или состояние не публикуется.",
    )
    rho_pf: Optional[float] = Field(
        default=None,
        description="Загрузка prefill ρ_pf(b) = b·(SL_pf_eff/Th_pf)/W в расчётном состоянии. "
        "Не превышает ρ_pf^max на предельном батче.",
    )
    d_attn_prefill: Optional[float] = Field(
        default=None, description="Ширина attention-члена в prefill d_attn^pf (§6.1)"
    )
    d_attn_decode: Optional[float] = Field(
        default=None, description="Ширина attention-члена в decode d_attn^dec (§6.1)"
    )
    SL_pf_raw: Optional[float] = Field(
        default=None,
        description="Вход последнего вызова до ограничения окном (SL_pf^raw, §2.2)",
    )
    context_truncated: Optional[bool] = Field(
        default=None, description="История усечена окном TS_max (SL_pf < SL_pf^raw)"
    )
    ttft_bs1: Optional[float] = Field(
        default=None,
        description="TTFT на ненагруженном экземпляре, BS = 1 (§7.1, справочно)",
    )
    th_dec_compute_per_session_at_bs: Optional[float] = Field(
        default=None,
        description="Th_dec^compute / BS_real — per-session compute-bound throughput "
        "при сошедшемся BS_real. Используется для select_th_decode при v3 итерации.",
    )
    Tdec_tokens: float = Field(..., description="Токены decode фазы (Tdec = A + A_tool + MRT)")
    th_prefill: float = Field(..., description="Throughput prefill (tokens/sec) — итоговый")
    th_pf_compute: Optional[float] = Field(
        default=None,
        description="Compute-bound предел prefill (§6.1). В continuous mode — Th_pf^cb,compute "
        "(K_batch=1); в static mode — Th_pf^analyt с K_batch.",
    )
    th_pf_mem: Optional[float] = Field(
        default=None,
        description="Memory-bandwidth-bound предел prefill (§6.1). Только для continuous mode "
        "при наличии bw_gpu_gbs. None в static mode или без bw.",
    )
    mode_prefill_bound: Optional[str] = Field(
        default=None,
        description="Что лимитирует prefill: 'static' (legacy K_batch формула, без mem-ветви), "
        "'compute' / 'memory' / 'compute_only' / 'memory_only' / 'empirical' (использован "
        "inp.th_prefill_empir) / 'none'.",
    )
    th_decode: float = Field(
        ..., description="Throughput decode (tokens/sec) — итоговый, после min(compute, mem)"
    )
    th_dec_compute: Optional[float] = Field(
        default=None,
        description="Compute-bound предел throughput decode (tokens/sec, §6.1).",
    )
    th_dec_mem: Optional[float] = Field(
        default=None,
        description="Memory-bandwidth-bound предел throughput decode (tokens/sec, §6.1 H-7). "
        "None если bw_gpu не известен (см. mode_decode_bound).",
    )
    mode_decode_bound: Optional[str] = Field(
        default=None,
        description="Что лимитирует decode: 'compute' / 'memory' / 'compute_only' "
        "(bw_gpu не задан — расчёт только compute) / 'memory_only' / 'empirical' (использован inp.th_decode_empir) / 'none'.",
    )
    bw_gpu_gbs_used: Optional[float] = Field(
        default=None,
        description="Использованная пропускная способность памяти GPU (GB/s). "
        "Из inp.bw_gpu_gbs или из каталога по gpu_id; None если недоступна.",
    )
    Cmodel_rps: float = Field(..., description="Запросов/сек на 1 экземпляр модели (Cmodel)")
    th_server_comp: float = Field(..., description="Пропускная способность сервера (req/sec)")
    servers_by_compute: Optional[int] = Field(
        default=None,
        description="Серверов по вычислениям (Servers_comp). None — не рассчитано: вход противоречив "
        "либо при асинхронном ожидании предельный батч равен нулю.",
    )

    # ── Section Ж (P10): PD-disaggregation outputs ──
    pd_disagg_used: Optional[bool] = Field(
        default=None,
        description="Применён ли расчёт PD-дизагрегации (Приложение Ж). "
        "При True servers_final учитывает Servers_pf + Servers_dec; "
        "при False классическая совмещённая топология.",
    )
    th_server_pf: Optional[float] = Field(
        default=None,
        description="Throughput сервера в prefill-пуле (req/sec, Приложение Ж.2). "
        "Th_pf^server = NcountTP × Th_pf / SL_pf^eff. "
        "Вычисляется всегда для what-if сравнения.",
    )
    th_server_dec: Optional[float] = Field(
        default=None,
        description="Throughput сервера в decode-пуле (req/sec, Приложение Ж.2). "
        "Th_dec^server = NcountTP × BS_real × Th_dec_per_session / T_dec. "
        "Вычисляется всегда для what-if сравнения.",
    )
    servers_pf: Optional[int] = Field(
        default=None,
        description="Серверы в prefill-пуле (Приложение Ж.2). "
        "Servers_pf = ⌈(Ssim · R_eff · K_SLA) / Th_pf^server⌉.",
    )
    servers_dec: Optional[int] = Field(
        default=None,
        description="Серверы в decode-пуле (Приложение Ж.2). "
        "Servers_dec = ⌈(Ssim · R_eff · K_SLA) / Th_dec^server⌉.",
    )
    servers_pd_total: Optional[int] = Field(
        default=None,
        description="Сумма обоих пулов (Приложение Ж.2): Servers_pf + Servers_dec. "
        "Сравнивается с servers_by_compute для оценки экономии.",
    )
    pd_eta_pf_pool_used: Optional[float] = Field(
        default=None,
        description="Применённый η_pf для prefill-пула (echo). "
        "Из inp.pd_eta_pf_pool или fallback к inp.eta_prefill.",
    )
    pd_eta_mem_pool_used: Optional[float] = Field(
        default=None,
        description="Применённый η_mem для decode-пула (echo). "
        "Из inp.pd_eta_mem_pool или fallback к inp.eta_mem.",
    )
    pd_recommendation: Optional[str] = Field(
        default=None,
        description="Рекомендация перейти на PD-дизагрегацию, если совмещённая топология "
        "тратит >30% compute. Заполняется только при use_pd_disagg=False.",
    )

    # ── Section 7: SLA validation ──
    SL_pf_input_length: Optional[float] = Field(
        default=None,
        description="Длина входа последнего вызова сессии с учётом окна "
        "(SL_pf = min(SL_pf^raw, TS_max − T_dec), §2.2). "
        "Контекст attention в Th_pf / Th_dec; входные токены в квотах.",
    )
    SL_pf_eff_after_cache: Optional[float] = Field(
        default=None,
        description="SL_pf после учёта prefix-cache: SL_pf · (1 − η_cache). "
        "При η_cache = 0 равно SL_pf.",
    )
    ttft_analyt: Optional[float] = Field(
        None, description="TTFT при итоговом BS_real (сек, §7.1) — проверяется по SLA"
    )
    generation_time_analyt: Optional[float] = Field(
        None, description="Расчётное время генерации (сек)"
    )
    e2e_latency_analyt: Optional[float] = Field(
        None,
        description="e2eLatency одиночного запроса на ненагруженном экземпляре "
        "(BS = 1, сек, §7.2) — справочно.",
    )
    e2e_latency_load: Optional[float] = Field(
        default=None,
        description="e2eLatency под нагрузкой (сек, §7.2): "
        "max(e2e_analyt, BS_real / C_model(BS_real)) при итоговом BS_real.",
    )
    e2e_latency_for_sla: Optional[float] = Field(
        default=None,
        description="Эффективный e2eLatency для SLA-валидации (сек). "
        "= e2e_latency_load. Используется в e2e_latency_sla_pass.",
    )
    ttft_sla_target: Optional[float] = Field(None, description="Целевой TTFT по SLA (сек)")
    e2e_latency_sla_target: Optional[float] = Field(
        None, description="Целевой e2eLatency по SLA (сек)"
    )
    ttft_sla_pass: Optional[bool] = Field(None, description="TTFT проходит SLA?")
    e2e_latency_sla_pass: Optional[bool] = Field(None, description="e2eLatency проходит SLA?")
    sla_passed: Optional[bool] = Field(None, description="Все SLA проверки пройдены?")
    e2e_sla_scope: Optional[str] = Field(None, description="Цель e2eLatency: call | request (§7.3)")
    e2e_latency_request: Optional[float] = Field(
        None,
        description="e2eLatency пользовательского запроса = K_calls · e2e_latency_load + t_tools_request (§7.3, Прил. В.3)",
    )
    parallel_branches_P: Optional[int] = Field(
        None, description="P_par — параллельные ветви (Прил. В.4.3)"
    )
    session_load_q: Optional[float] = Field(
        None,
        description="q = R · K_SLA · (K_calls · e2e_latency_load + t_tools_request) (§6.4): доля цикла сессии под запросом. "
        "При q > 1 последовательная сессия не успевает получить ответ до следующего запроса — вход противоречив.",
    )
    session_consistent: Optional[bool] = Field(
        None,
        description="q ≤ 1 в итоговом состоянии (§6.4); при wait_mode = async — не проверяется (True)",
    )
    wait_mode: Optional[str] = Field(None, description="sync | async (§7.3)")
    sizing_status: Optional[str] = Field(
        None,
        description="Главный статус результата. ok | incomplete_data (нет физического входа, например "
        "BW_GPU — «неполные данные, не для бюджета») | input_inconsistent (частота запросов недостижима "
        "для последовательной сессии, R > R_max) | low_instance_memory (b_mem ≤ 0) | sla_unreachable "
        "(SLA не достигается добавлением серверов) | frequency_margin_unreachable (запас по частоте "
        "недостижим) | result_sensitive (результат чувствителен к входам, δ < 0,1). Все применимые "
        "статусы — в status_flags.",
    )
    status_flags: List[str] = Field(
        default_factory=list,
        description="Все применимые статусы расчёта по вычислениям (см. sizing_status); совместимые "
        "статусы публикуются вместе. Пусто — расчёт без замечаний.",
    )
    b_lim: Optional[float] = Field(
        default=None,
        description="Предельный батч b_lim = min(b_mem, b_pf, b_q, b_SLA): наибольшее среднее число "
        "других вызовов в работе, при котором экземпляр укладывается во все ограничения.",
    )
    b_lim_constraint: Optional[str] = Field(
        default=None,
        description="Какое ограничение задаёт b_lim: memory | prefill | session_rate | sla.",
    )
    batch_limits: Optional[Dict[str, Optional[float]]] = Field(
        default=None,
        description="Значения четырёх ограничений батча: memory (b_mem), prefill (b_pf), "
        "session_rate (b_q, только sync), sla (b_SLA). None — ограничение не применяется или снято.",
    )
    delta: Optional[float] = Field(
        default=None,
        description="Запас δ до ограничения, задающего b_lim (session_rate или sla): относительная "
        "разница между пределом и значением при b = 0. При δ < 0,1 результат чувствителен к входам.",
    )
    servers_unconstrained: Optional[int] = Field(
        default=None,
        description="Справочно: число серверов по вычислениям без ограничения, задающего b_lim "
        "(публикуется при статусе result_sensitive).",
    )
    servers_cap: Optional[int] = Field(
        default=None,
        description="Servers_cap = ⌈S_sim·P_par/(N_TP·(⌊b_lim⌋+1))⌉ — верхняя граница числа серверов "
        "при синхронном ожидании (сессии последовательны). None при асинхронном.",
    )
    r_max: Optional[float] = Field(
        default=None,
        description="R_max = 1/(K_calls·e2eLatency(0) + t_tools) — наибольшая достижимая частота запросов "
        "сессии; публикуется при статусе input_inconsistent.",
    )
    eta_tp_bw_used: Optional[float] = Field(
        default=None,
        description="η_TP^bw, использованная в BW_inst = BW_GPU·GPU_TP·η_TP^bw (таблица по числу GPU "
        "экземпляра и связи либо входной eta_tp_bw).",
    )
    bw_inst_gbs_used: Optional[float] = Field(
        default=None, description="BW_inst — пропускная способность памяти экземпляра (GB/s)"
    )
    k_kv_used: Optional[float] = Field(
        default=None,
        description="k_KV — кратность чтения KV при репликации голов: GPU_TP/min(GPU_TP, N_kv); "
        "для MLA равна GPU_TP.",
    )
    rho_pf_max_used: Optional[float] = Field(default=None, description="Использованное ρ_pf^max")
    eta_tp_bw_sensitivity: Optional[Dict[str, Optional[int]]] = Field(
        default=None,
        description="Справочно: servers_final при η_TP^bw − 0,1 и + 0,1 (ключи minus / plus), пока "
        "значения таблицы не откалиброваны. Публикуется, если число серверов определяет ограничение "
        "по частоте сессии или SLA.",
    )
    state_calc: Optional[BatchState] = Field(
        default=None,
        description="Расчётное состояние: нагрузка Λ_K с запасом K_SLA (по нему проверяется SLA).",
    )
    state_nom: Optional[BatchState] = Field(
        default=None,
        description="Номинальное состояние: нагрузка Λ без запаса K_SLA.",
    )
    missing_inputs: List[str] = Field(
        default_factory=list,
        description="Отсутствующие физические входы, из-за которых sizing_status = incomplete_data "
        "(например, bw_gpu_gbs). Пусто, если данных достаточно.",
    )
    sla_check_blocked: bool = Field(
        default=False,
        description="True, если цель SLA задана, но проверка не засчитана из-за неполных данных: "
        "sla_passed / *_sla_pass = None вместо True (расчёт без BW_GPU оптимистичен).",
    )
    moe_upper_bound_used: bool = Field(
        default=False,
        description="MoE без детальной конфигурации (нет params_dense / params_moe / n_experts / "
        "k_experts): для чтения весов в memory-bound ветках взят P_total как верхняя оценка.",
    )
    emp_upper_check: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Проверка на верхней границе EMP (EMP_model 1,15, EMP_kv 1,2; §3.1–3.2): "
        "emp_model, emp_kv, gpus_per_instance, total_gpu_per_instance, servers_final, "
        "gpu_per_instance_changed; error — если на границе модель не размещается.",
    )
    input_warnings: List[str] = Field(
        default_factory=list,
        description="Допущения и предупреждения по входам: неполные данные, верхняя оценка MoE, "
        "чувствительность к EMP и т. п.",
    )
    sla_recommendations: Optional[List[str]] = Field(
        None, description="Рекомендации при невыполнении SLA (Приложение Б)"
    )

    # ── FLD-SZ-04: reasoning tokens (MRT) ──
    mrt_effective: Optional[float] = Field(
        default=None, description="MRT, применённый в расчёте (токены рассуждений на вызов)"
    )
    mrt_source: Optional[str] = Field(
        default=None,
        description=(
            "Источник MRT: off (рассуждения выкл) | direct (задано напрямую) | "
            "assumption_half_limit (50 % лимита, допущение) | measured (по замеру)"
        ),
    )
    mrt_note: Optional[str] = Field(default=None, description="Строка отчёта: MRT = … (источник)")
    mrt_sensitivity: Optional[Dict[str, int]] = Field(
        default=None,
        description=(
            "Справка: Servers_final при MRT = 25 %, 50 % и 100 % лимита (ключи '25', '50', "
            "'100'). На статус не влияет"
        ),
    )
    mrt_sensitivity_status: Optional[Dict[str, str]] = Field(
        default=None,
        description=(
            "sizing_status для каждой точки mrt_sensitivity: при sla_unreachable число серверов "
            "— до подбора под SLA и не сравнимо с остальными точками"
        ),
    )

    # ── Section 8: Final ──
    servers_final: int = Field(..., description="Итоговое количество серверов")

    # ── Section 9: Gateway quotas (LiteLLM / shared vLLM rate-limits) ──
    # Demand-side metrics independent of GPU choice. Use these to set
    # tpm/rpm/parallel-request limits in LiteLLM-style proxies when this
    # solution shares a vLLM cluster with other tenants.
    peak_user_rpm: Optional[float] = Field(
        default=None,
        description="Пиковые запросы пользователей в минуту = S_sim × R × K_SLA × 60, "
        "без P_par и K_calls (FLD-SZ-20). Рядом с peak_rpm (обращения к модели): "
        "например, 150 и 750 при P_par 5.",
    )
    peak_rpm: float = Field(
        ...,
        description="Пиковые обращения к модели (LLM RPM) для шлюза = "
        "S_sim × P_par × R × K_calls × K_SLA × 60 (§9). LiteLLM видит каждый "
        "LLM-вызов и каждую параллельную ветвь отдельным запросом.",
    )
    peak_tpm_input: float = Field(
        ...,
        description="Пиковый input-side tpm = peak_rpm × SL_pf (§9). Каждый из K_calls "
        "LLM-вызовов передаёт свой полный контекст; оценка сверху длиной последнего вызова.",
    )
    peak_tpm_output: float = Field(
        ..., description="Пиковый output-side tpm = peak_rpm × T_dec (§9)."
    )
    peak_tpm: float = Field(
        ..., description="Суммарный пиковый tpm = peak_tpm_input + peak_tpm_output."
    )
    sustained_rpm: float = Field(
        ..., description="Среднеустановившийся rpm = peak_rpm / K_SLA (без headroom)."
    )
    sustained_tpm: float = Field(
        ..., description="Среднеустановившийся tpm = peak_tpm / K_SLA (без headroom)."
    )
    max_parallel_requests: int = Field(
        ...,
        description="Лимит конкурентных запросов = ⌈Ssim × K_SLA⌉. "
        "Для LiteLLM max_parallel_requests / vLLM max_num_seqs.",
    )

    # ── Context ──
    gpu_id: Optional[str] = Field(None, description="ID выбранной GPU")
    gpu_mem_gb: float = Field(..., description="Память GPU (GiB)")
    gpus_per_server: int = Field(..., description="GPU на сервере (GPUcount_server)")

    # ── Cost (optional, from GPU catalog price) ──
    cost_estimate_usd: Optional[float] = Field(
        None, description="Оценка стоимости инфраструктуры (USD): серверы × GPU/сервер × цена GPU"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "Ssim_concurrent_sessions": 120.0,
                "T_tokens_per_request": 5696.0,
                "model_mem_gb": 14.99,
                "TS_session_context": 24480.0,
                "SL_sequence_length": 24480.0,
                "kv_per_session_gb": 11.95,
                "gpus_per_instance": 1,
                "instances_per_server": 8,
                "kv_free_per_instance_gb": 57.01,
                "S_TP_base": 4,
                "S_TP_z": 4,
                "Kbatch": 1.0,
                "instance_total_mem_gb": 80.0,
                "kv_free_per_instance_tp_gb": 57.01,
                "instances_per_server_tp": 8,
                "sessions_per_server": 32,
                "servers_by_memory": 4,
                "gpu_tflops_used": 312.0,
                "Fcount_model_tflops": 312.0,
                "FPS_flops_per_token": 14000000000.0,
                "Tdec_tokens": 4496.0,
                "th_prefill": 2322.0,
                "th_decode": 1670.0,
                "Cmodel_rps": 0.076,
                "th_server_comp": 0.605,
                "servers_by_compute": 5,
                "servers_final": 5,
                "gpu_mem_gb": 80,
                "gpus_per_server": 8,
            }
        }
    )


class WhatIfScenario(BaseModel):
    """Сценарий для анализа 'что если'"""

    name: str = Field(..., description="Название сценария")
    overrides: dict = Field(default_factory=dict, description="Переопределения параметров")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "name": "Double users",
                "overrides": {
                    "internal_users": 2000,
                },
            }
        }
    )


class WhatIfRequest(BaseModel):
    """Запрос для анализа сценариев"""

    base: SizingInput = Field(..., description="Базовые параметры")
    scenarios: List[WhatIfScenario] = Field(
        ...,
        max_length=50,
        description="Список сценариев (макс. 50 за один запрос)",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "base": {
                    "internal_users": 1000,
                    "penetration_internal": 0.6,
                    "concurrency_internal": 0.2,
                    "sessions_per_user_J": 1,
                    "system_prompt_tokens_SP": 1000,
                    "user_prompt_tokens_Prp": 200,
                    "reasoning_tokens_MRT": 0,
                    "answer_tokens_A": 400,
                    "dialog_turns": 5,
                    "params_billions": 7,
                    "bytes_per_param": 2,
                    "safe_margin": 5.0,
                    "emp_model": 1.0,
                    "layers_L": 32,
                    "hidden_size_H": 4096,
                    "bytes_per_kv_state": 2,
                    "emp_kv": 1.0,
                    "max_context_window_TSmax": 32768,
                    "gpu_mem_gb": 80,
                    "gpus_per_server": 8,
                    "kavail": 0.9,
                    "tp_multiplier_Z": 1,
                    "saturation_coeff_C": 8.0,
                    "gpu_flops_Fcount": 312,
                    "eta_prefill": 0.20,
                    "eta_decode": 0.15,
                    "rps_per_session_R": 0.02,
                    "sla_reserve_KSLA": 1.25,
                },
                "scenarios": [
                    {
                        "name": "Double users",
                        "overrides": {"internal_users": 2000},
                    },
                    {
                        "name": "Bigger model 13B",
                        "overrides": {"params_billions": 13},
                    },
                ],
            }
        }
    )


class WhatIfResponseItem(BaseModel):
    """Элемент ответа для анализа сценариев"""

    name: str = Field(..., description="Название сценария")
    output: SizingOutput = Field(..., description="Результат расчета")


# ═══════════════════════════════════════════════════════════
#  Auto-Optimize: pick the optimal configuration
# ═══════════════════════════════════════════════════════════


class OptimizationMode(str, Enum):
    """Режим оптимизации"""

    min_servers = "min_servers"
    min_cost = "min_cost"
    max_performance = "max_performance"
    best_sla = "best_sla"
    balanced = "balanced"


class AutoOptimizeInput(BaseModel):
    """Входные параметры для автоподбора конфигурации.

    Пользователь задаёт модель, нагрузку, токены и SLA.
    Система перебирает комбинации GPU, TP, gpus_per_server, квантизации
    и возвращает top-N оптимальных конфигураций.
    """

    # ── Model ──
    model_name: Optional[str] = Field(
        default=None,
        description="Название модели — подпись в Excel-отчёте, в расчёте не используется.",
    )
    params_billions: confloat(gt=0) = Field(..., description="Параметры модели в миллиардах (P)")
    layers_L: conint(gt=0) = Field(..., description="Число слоёв модели (L)")
    hidden_size_H: conint(gt=0) = Field(..., description="Размер скрытого состояния (H)")
    safe_margin: confloat(ge=0.0) = Field(
        default=5.0, description="Безопасный отступ по памяти (SM, GiB)"
    )
    emp_model: confloat(ge=1.0) = Field(default=1.0, description="Коэф. поправки на память модели")

    # ── Users & behavior ──
    internal_users: conint(ge=0) = Field(..., description="Внутренние пользователи")
    penetration_internal: confloat(ge=0.0, le=1.0) = Field(..., description="Коэф. проникновения")
    concurrency_internal: confloat(ge=0.0, le=1.0) = Field(..., description="Коэф. одновременности")
    external_users: conint(ge=0) = Field(default=0, description="Внешние пользователи")
    penetration_external: confloat(ge=0.0, le=1.0) = Field(
        default=0.0, description="Коэф. проникновения внешн."
    )
    concurrency_external: confloat(ge=0.0, le=1.0) = Field(
        default=0.0, description="Коэф. одновременности внешн."
    )
    sessions_per_user_J: confloat(gt=0) = Field(default=1, description="Сессий на пользователя")

    # ── Tokens ──
    system_prompt_tokens_SP: confloat(ge=0) = Field(default=1000, description="Системный промпт")
    user_prompt_tokens_Prp: confloat(ge=0) = Field(default=200, description="Запрос пользователя")
    reasoning_tokens_MRT: confloat(ge=0) = Field(
        default=0, description="Токены рассуждений (MRT) напрямую; по умолчанию 0"
    )
    reasoning_enabled: Optional[bool] = Field(
        default=None, description="Рассуждения выкл/вкл (FLD-SZ-04), см. SizingInput"
    )
    reasoning_limit_tokens: Optional[confloat(gt=0)] = Field(
        default=None, description="MRT_max: лимит токенов рассуждений"
    )
    reasoning_measured_tokens: Optional[confloat(ge=0)] = Field(
        default=None, description="Среднее фактическое MRT по замеру"
    )
    answer_tokens_A: confloat(ge=0) = Field(default=400, description="Ответ модели")
    dialog_turns: conint(gt=0) = Field(default=5, description="Ходов диалога")

    # ── KV-cache ──
    num_kv_heads: conint(gt=0) = Field(
        ..., description="Кол-во голов KV-кэша (Nkv, config.json: num_key_value_heads). Обязательно"
    )
    num_attention_heads: conint(gt=0) = Field(
        default=32, description="Кол-во голов внимания (Nattention)"
    )
    bytes_per_kv_state: confloat(gt=0) = Field(default=2, description="Байт на KV")
    emp_kv: confloat(ge=1.0) = Field(default=1.0, description="Поправка KV")
    max_context_window_TSmax: conint(gt=0) = Field(default=32768, description="Макс. контекст")

    # ── SLA ──
    rps_per_session_R: confloat(gt=0) = Field(default=0.02, description="req/s на сессию")
    sla_reserve_KSLA: confloat(gt=0) = Field(default=1.25, description="Запас SLA")
    ttft_sla: Optional[confloat(gt=0)] = Field(
        default=None, description="Целевой TTFT по SLA (сек)"
    )
    e2e_latency_sla: Optional[confloat(gt=0)] = Field(
        default=None, description="Целевой e2eLatency по SLA (сек)"
    )

    # ── Optional tuning ──
    kavail: confloat(gt=0.0, le=1.0) = Field(default=0.9, description="Доступная память GPU")
    eta_prefill: confloat(gt=0.0, le=1.0) = Field(default=0.20, description="Эффективность prefill")
    eta_decode: confloat(gt=0.0, le=1.0) = Field(default=0.15, description="Эффективность decode")
    saturation_coeff_C: confloat(gt=0) = Field(default=8.0, description="Коэф. насыщения")

    # ── Optimization control ──
    mode: OptimizationMode = Field(
        default=OptimizationMode.balanced, description="Режим оптимизации"
    )
    min_gpu_memory_gb: Optional[confloat(gt=0)] = Field(
        default=None, description="Мин. память GPU (фильтр)"
    )
    max_servers: Optional[conint(gt=0)] = Field(default=None, description="Макс. серверов (фильтр)")
    gpu_vendors: Optional[List[str]] = Field(
        default=None, description="Фильтр по вендорам (NVIDIA, AMD, ...)"
    )
    gpu_ids: Optional[List[str]] = Field(
        default=None, description="Конкретные ID GPU из каталога для подбора"
    )
    custom_gpu_catalog: Optional[Union[List[Dict[str, Any]], Dict[str, Any]]] = Field(
        default=None,
        description="Пользовательский каталог GPU (нормализованный JSON-массив). "
        "Если задан — используется вместо встроенного каталога.",
    )
    top_n: conint(gt=0, le=50) = Field(default=10, description="Количество лучших конфигураций")


class AutoOptimizeResult(BaseModel):
    """Одна конфигурация в результатах автоподбора"""

    rank: int = Field(..., description="Ранг конфигурации (1 = лучшая)")
    score: float = Field(..., description="Скор оптимизации (меньше = лучше)")

    # ── Selected parameters ──
    gpu_name: str = Field(..., description="Название GPU")
    gpu_id: Optional[str] = Field(None, description="ID GPU из каталога")
    gpu_mem_gb: float = Field(..., description="Память GPU (GiB)")
    gpu_tflops: float = Field(..., description="TFLOPS GPU")
    tp_multiplier_Z: int = Field(..., description="TP Degree (Z)")
    gpus_per_server: int = Field(..., description="GPU на сервер")
    bytes_per_param: float = Field(..., description="Квантизация (байт/параметр)")

    # ── Key metrics ──
    servers_final: int = Field(..., description="Итого серверов")
    total_gpus: int = Field(..., description="Итого GPU (серверов × GPU/сервер)")
    servers_by_memory: int = Field(..., description="Серверов по памяти")
    servers_by_compute: int = Field(..., description="Серверов по вычислениям")
    sessions_per_server: int = Field(..., description="Сессий на сервер")
    instances_per_server_tp: int = Field(..., description="Экземпляров на сервер с TP")
    th_server_comp: float = Field(..., description="Пропускная способность сервера (req/s)")

    # ── Cost ──
    gpu_price_usd: Optional[float] = Field(None, description="Цена одного GPU (USD)")
    cost_estimate_usd: Optional[float] = Field(
        None, description="Общая стоимость GPU (серверы × GPU/сервер × цена)"
    )

    # ── Full output for Apply ──
    sizing_input: Optional[dict] = Field(
        None, description="Полный SizingInput для подстановки в калькулятор"
    )


class AutoOptimizeResponse(BaseModel):
    """Ответ автоподбора конфигурации"""

    mode: OptimizationMode = Field(..., description="Использованный режим оптимизации")
    total_evaluated: int = Field(..., description="Всего оценено комбинаций")
    total_valid: int = Field(..., description="Валидных комбинаций")
    results: List[AutoOptimizeResult] = Field(..., description="Топ конфигураций")


# ═══════════════════════════════════════════════════════════
# Section И (P9a): VLM single-pass online sizing
# ═══════════════════════════════════════════════════════════


class VLMDocClass(BaseModel):
    """P9d — Класс документов для VLM multi-class workload (Приложение И.4.2 ext).

    Каждый класс задаёт свою долю нагрузки (λ_online^c) и токенный профиль.
    Используется в `VLMSizingInput.classes` для агрегированного сайзинга
    единого пула, обслуживающего смешанную нагрузку (например, A4-формы +
    чеки + технические чертежи).
    """

    name: str = Field(..., description="Имя класса для диагностики (echo в выводе)")
    lambda_online: confloat(gt=0) = Field(
        ..., description="Доля нагрузки этого класса (λ^c, pages/s)"
    )
    w_px: conint(gt=0) = Field(..., description="Ширина изображения, px")
    h_px: conint(gt=0) = Field(..., description="Высота изображения, px")
    patch_eff: conint(gt=0) = Field(default=28, description="Patch_eff после spatial-merge")
    n_ch: conint(ge=1) = Field(default=1, description="Каналов")
    n_prompt_txt: conint(ge=0) = Field(default=100, description="Текстовый промпт, tokens")
    n_fields: conint(ge=1) = Field(..., description="Полей JSON на класс")
    tok_field: conint(ge=1) = Field(default=50, description="Tokens per field")
    eta_cache_vlm: confloat(ge=0.0, le=1.0) = Field(default=0.0, description="η_cache^c для класса")
    k_spec: confloat(ge=1.0) = Field(
        default=1.0, description="k_spec^c — speculative decoding для класса"
    )


class VLMSizingInput(BaseModel):
    """Входные параметры для расчёта VLM single-pass online сайзинга (Приложение И).

    Online-режим: каждая страница ожидает ответа в пределах SLA_page (p95).
    Single-pass VLM: одна модель обрабатывает изображение → структурированный
    JSON-ответ. Архитектурный выбор (VLM vs OCR+LLM) — Таблица И.1.
    """

    # ── И.1: Workload (online) ──
    lambda_online: confloat(gt=0) = Field(
        ..., description="Среднее число страниц в секунду (λ_online), pages/s"
    )
    c_peak: conint(gt=0) = Field(
        ...,
        description="Пиковое число одновременно обрабатываемых страниц (C_peak). "
        "Аналог S_sim из §2.1 основной методики, но измеряется в pages.",
    )
    sla_page: confloat(gt=0) = Field(
        ..., description="Целевое p95 время отклика на одну страницу (SLA_page), сек"
    )

    # ── И.3.1: Image / token profile ──
    w_px: conint(gt=0) = Field(..., description="Ширина изображения, px")
    h_px: conint(gt=0) = Field(..., description="Высота изображения, px")
    patch_eff: conint(gt=0) = Field(
        default=28,
        description="Эффективный размер патча после spatial-merge. "
        "Qwen2.5-VL ≈ 28; InternVL-2.5 ≈ 28.",
    )
    n_ch: conint(ge=1) = Field(
        default=1,
        description="Мультипликатор для цветовых каналов. 1 для grayscale-моделей "
        "и большинства VLM, где RGB свёрнут в одну patch-проекцию.",
    )
    n_prompt_txt: conint(ge=0) = Field(
        default=100,
        description="Длина текстовой инструкции (system prompt + task description), tokens",
    )
    n_fields: conint(ge=1) = Field(..., description="Число извлекаемых полей в JSON-ответе")
    tok_field: conint(ge=1) = Field(
        default=50, description="Среднее число токенов на одно поле в JSON-выводе (типично 30-100)"
    )

    # ── И.3.1 / §3.1: Model ──
    params_billions: confloat(gt=0) = Field(..., description="Параметры VLM-модели, B")
    bytes_per_param: confloat(gt=0) = Field(..., description="Байт на параметр (FP8→1, FP16→2)")
    safe_margin: confloat(ge=0.0) = Field(default=5.0, description="SM, GiB")
    emp_model: confloat(ge=1.0) = Field(default=1.0, description="EMP_model, 1.0-1.15")
    layers_L: conint(gt=0) = Field(..., description="Число слоёв (L)")
    hidden_size_H: conint(gt=0) = Field(..., description="Размер скрытого состояния (H)")

    # ── §3.2: KV-cache ──
    num_kv_heads: conint(gt=0) = Field(
        ..., description="Кол-во KV-голов (Nkv, config.json: num_key_value_heads). Обязательно"
    )
    num_attention_heads: conint(gt=0) = Field(default=32, description="Кол-во attention-голов")
    bytes_per_kv_state: confloat(gt=0) = Field(default=2, description="Байт на KV (FP16=2)")
    emp_kv: confloat(ge=1.0) = Field(default=1.0, description="EMP_kv")
    max_context_window_TSmax: conint(gt=0) = Field(
        default=32768, description="Макс. контекстное окно модели"
    )

    # ── §4: Hardware ──
    gpu_mem_gb: confloat(gt=0) = Field(..., description="Память GPU (GiB)")
    gpu_id: Optional[str] = Field(None, description="ID GPU из каталога")
    bw_gpu_gbs: Optional[confloat(gt=0)] = Field(
        None, description="Пропускная способность памяти GPU (GB/s); None → из каталога"
    )
    gpus_per_server: conint(gt=0) = Field(..., description="GPU на сервере")
    kavail: confloat(gt=0.0, le=1.0) = Field(default=0.9, description="Kavail")
    tp_multiplier_Z: conint(ge=1) = Field(default=1, description="TP degree (Z)")

    # ── §6.1 / И.7.1: Compute ──
    gpu_flops_Fcount: Optional[confloat(gt=0)] = Field(
        None, description="Пиковые TFLOPS GPU; None → из каталога"
    )
    eta_vlm_pf: confloat(gt=0.0, le=1.0) = Field(
        default=0.15,
        description="Утилизация compute на vision-prefill (η_vlm,pf, И.7.1). "
        "До калибровки 0.10-0.20.",
    )
    eta_decode: confloat(gt=0.0, le=1.0) = Field(
        default=ETA_DEC_DEFAULT, description="η_dec для decode-стадии (LLM-форма)"
    )
    eta_mem: confloat(gt=0.0, le=1.0) = Field(
        default=ETA_MEM_DEFAULT, description="η_mem для memory-bound decode/prefill"
    )
    saturation_coeff_C: confloat(gt=0) = Field(
        default=C_SAT_DEFAULT, description="C для K_batch (Z>1)"
    )
    eta_cache_vlm: confloat(ge=0.0, le=1.0) = Field(
        default=0.0,
        description="Доля prefill из prefix-cache (И.4.1). Для VLM ≈ 0 — визуальные токены "
        "уникальны для каждой страницы.",
    )
    t_ovh_vlm: confloat(ge=0.0) = Field(
        default=T_OVH_VLM_DEFAULT,
        description="Накладные расходы на страницу (предобработка, постобработка, "
        "T_ovh^VLM, И.7.1), с. По умолчанию 0.12 — середина диапазона 0.05–0.20 "
        "до калибровки (допущение, уточняется замером).",
    )
    o_fixed: confloat(ge=0.0) = Field(
        default=O_FIXED_DEFAULT, description="Per-forward memory overhead (GB)"
    )
    c_pf: Optional[conint(gt=0)] = Field(
        default=256, description="Chunked-prefill step budget (vLLM)"
    )

    # ── И.5 (P9c): Batch-mode parameters ──
    mode: Optional[str] = Field(
        default="online",
        description="Режим расчёта: 'online' — sizing по SLA_page, "
        "'batch' — sizing по окну W и η_batch, "
        "'combined' — max(N_online, N_batch) per И.5. По умолчанию 'online'.",
    )
    D_pages: Optional[confloat(ge=0)] = Field(
        default=None,
        description="Объём batch-обработки за окно (D, pages/window). "
        "Обязательно для mode='batch' или 'combined'.",
    )
    W_seconds: Optional[confloat(gt=0)] = Field(
        default=None,
        description="Длительность batch-окна (W, сек). Типично 28800 (8 ч). "
        "Обязательно для mode='batch' или 'combined'.",
    )
    eta_batch: confloat(gt=0.0, le=1.0) = Field(
        default=0.90,
        description="Утилизация в batch-режиме (η_batch, И.5). 0.85-0.95.",
    )

    # ── И.4.2 ext (P9d): Multi-class workloads ──
    classes: Optional[List[VLMDocClass]] = Field(
        default=None,
        description="Многоклассовая нагрузка: список классов документов с своей "
        "λ^c и токенным профилем. При наличии перекрывает single-class fields. "
        "Сайзинг: Demand_pool = Σ λ^c · factor[c], N_GPU = ⌈Demand · K_SLA / Th_pool⌉.",
    )
    K_SLA_multi: confloat(gt=0) = Field(
        default=1.25,
        description="K_SLA для multi-class сайзинга (Приложение И.4.2 ext). "
        "Коэф. запаса по аналогии с §6.4. По умолчанию 1.25.",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "lambda_online": 1.0,
                "c_peak": 4,
                "sla_page": 5.0,
                "w_px": 1240,
                "h_px": 1754,
                "patch_eff": 28,
                "n_ch": 1,
                "n_prompt_txt": 200,
                "n_fields": 20,
                "tok_field": 50,
                "params_billions": 7,
                "bytes_per_param": 2,
                "layers_L": 32,
                "hidden_size_H": 4096,
                "num_kv_heads": 32,
                "num_attention_heads": 32,
                "bytes_per_kv_state": 2,
                "max_context_window_TSmax": 32768,
                "gpu_mem_gb": 80,
                "gpus_per_server": 8,
                "tp_multiplier_Z": 1,
                "gpu_flops_Fcount": 312,
            }
        }
    )


class VLMSizingOutput(BaseModel):
    """Результат VLM single-pass online сайзинга (Приложение И.4.1)."""

    # ── И.3.1: Token profile ──
    v_tok: int = Field(..., description="Число визуальных токенов (V_tok)")
    sl_pf_vlm: int = Field(..., description="Длина prefill VLM (SL_pf^VLM = V_tok + N_prompt^txt)")
    sl_pf_vlm_eff: float = Field(
        ..., description="SL_pf^VLM,eff после prefix-cache: SL_pf · (1 − η_cache^VLM)"
    )
    sl_dec_vlm: int = Field(..., description="Число decode-токенов на страницу (SL_dec^VLM)")

    # ── §3: Memory ──
    model_mem_gb: float = Field(..., description="Память модели VLM (GiB)")
    kv_per_session_gb: float = Field(..., description="KV-кэш на 1 страницу (M_KV^VLM, GiB)")

    # ── §4: GPU & TP ──
    gpus_per_instance: int = Field(..., description="GPU на 1 инстанс модели")
    s_tp_z: int = Field(..., description="Макс. одновременных сессий на инстанс при заданном TP")
    instance_total_mem_gb: float = Field(..., description="GPU-память на инстанс (GiB)")

    # ── §6.1: Throughput ──
    gpu_tflops_used: float = Field(..., description="TFLOPS GPU")
    th_pf_vlm: float = Field(..., description="Throughput prefill VLM при BS=BS_real* (tokens/s)")
    th_dec_vlm: float = Field(..., description="Throughput decode VLM при BS=BS_real* (tokens/s)")

    # ── И.4.1: Per-page latency & BS_real* ──
    t_page_vlm: float = Field(..., description="t_page^VLM при найденном BS_real* (сек)")
    bs_real_star: int = Field(
        ...,
        description="Максимальный BS_real, удовлетворяющий SLA_page. "
        "0 если даже BS=1 нарушает SLA (sla_pass=False).",
    )
    sla_pass: bool = Field(..., description="t_page^VLM ≤ SLA_page при BS_real*")
    sla_page_target: float = Field(..., description="SLA_page (echo)")

    # ── И.4.1: Replicas & GPUs ──
    n_repl_vlm: int = Field(..., description="Реплики VLM-инстансов: ⌈C_peak / BS_real*⌉")
    n_gpu_vlm_online: int = Field(
        ..., description="Всего GPU в online-пуле: N_repl_VLM · Z_TP · gpus_per_instance"
    )
    n_servers_vlm_online: int = Field(
        ..., description="Серверы в online-пуле: ⌈N_GPU_online / gpus_per_server⌉"
    )

    # ── И.5 (P9c): Batch-mode outputs ──
    mode_used: Optional[str] = Field(
        default=None, description="Режим расчёта (echo): 'online', 'batch', 'combined'"
    )
    t_page_vlm_at_bs_max: Optional[float] = Field(
        default=None,
        description="Время одной страницы, пока реплика ведёт BS_max страниц одновременно "
        "(без ограничения SLA), сек. Это не скорость, по которой считается batch-пул: "
        "размер пула берётся из x_lim_vlm. Может быть больше SLA_page.",
    )
    x_lim_vlm: Optional[float] = Field(
        default=None,
        description="Страницы в секунду одной реплики, по которым считается batch-пул. "
        "Максимум по размеру батча от минимума скорости страниц и потолка prefill. "
        "None, если D или W не заданы.",
    )
    bs_at_x_lim_vlm: Optional[int] = Field(
        default=None,
        description="Размер батча, на котором достигнут x_lim_vlm. "
        "При равенстве берётся меньший батч.",
    )
    n_repl_vlm_batch: Optional[int] = Field(
        default=None,
        description="Реплики в batch-пуле. GPU добавляются целыми репликами: "
        "n_gpu_vlm_batch = n_repl_vlm_batch · GPU на реплику.",
    )
    n_gpu_vlm_batch: Optional[int] = Field(
        default=None,
        description="GPU в batch-пуле. Реплика одновременно ведёт до BS_max страниц, "
        "GPU добавляются целыми репликами: "
        "N_GPU = GPU_на_реплику · ⌈D / (W · η_batch · X)⌉. "
        "X — страницы в секунду одной реплики: максимум по размеру батча от минимума "
        "скорости страниц и потолка prefill. Без упора prefill в память "
        "X = BS_max / t_page(BS_max). None, если D или W не заданы.",
    )
    n_servers_vlm_batch: Optional[int] = Field(default=None, description="Серверы в batch-пуле")
    n_gpu_vlm_total: Optional[int] = Field(
        default=None,
        description="Combined deployment: max(N_GPU_online, N_GPU_batch) per И.5. "
        "Совпадает с n_gpu_vlm_online при mode='online'.",
    )
    n_servers_vlm_total: Optional[int] = Field(
        default=None, description="Серверы для combined deployment"
    )
    window_sufficient: Optional[bool] = Field(
        default=None,
        description="Хватает ли окна W, чтобы online-пул обработал D страниц "
        "при той же скорости реплики X и утилизации η_batch: "
        "W ≥ D · GPU_на_реплику / (N_GPU_online · X · η_batch). "
        "None, если D или W не заданы.",
    )
    eta_batch_used: Optional[float] = Field(default=None, description="η_batch (echo)")
    D_pages_used: Optional[float] = Field(default=None, description="D (echo)")
    W_seconds_used: Optional[float] = Field(default=None, description="W (echo)")

    # ── И.4.2 ext (P9d): Multi-class outputs ──
    multi_class_used: Optional[bool] = Field(
        default=None,
        description="Применён ли multi-class сайзинг (когда передан непустой classes список).",
    )
    factor_per_class: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Per-class breakdown: [{name, lambda, sl_pf, sl_dec, factor_tokens, "
        "tokens_per_sec_demand}, ...].",
    )
    demand_pool_tokens_per_sec: Optional[float] = Field(
        default=None,
        description="Demand_pool = Σ λ^c · factor[c] (tokens/sec, агрегат всех классов).",
    )
    representative_class_name: Optional[str] = Field(
        default=None,
        description="Класс, выбранный для memory/throughput-сайзинга — обычно с "
        "самым большим SL_pf (наихудший по KV).",
    )
    representative_class_note: Optional[str] = Field(
        default=None,
        description="Какой класс документов взят за образец для Th_pool^eff и почему "
        "(Прил. И.8, FLD-SZ-21). None — один класс.",
    )
    th_pool_eff_tokens_per_sec_per_gpu: Optional[float] = Field(
        default=None,
        description="Th_pool^eff: эффективная пропускная способность пула, "
        "tokens/sec/GPU. Резолвится из per-instance результатов "
        "представительного класса при BS = BS_real*.",
    )
    n_gpu_multiclass: Optional[int] = Field(
        default=None,
        description="N_GPU^pool = ⌈ Demand_pool · K_SLA / Th_pool^eff ⌉ (И.4.2 ext).",
    )
    n_servers_multiclass: Optional[int] = Field(
        default=None, description="Серверы для multi-class пула"
    )
    K_SLA_multi_used: Optional[float] = Field(
        default=None, description="K_SLA, использованный в multi-class формуле"
    )

    # ── Echoes ──
    eta_vlm_pf_used: float = Field(..., description="η_vlm,pf, использованный в расчёте")
    c_peak_used: int = Field(..., description="C_peak (echo)")
    lambda_online_used: float = Field(..., description="λ_online (echo)")

    # ── Section 9: Gateway quotas (LiteLLM / shared vLLM rate-limits) ──
    # VLM: each "request" is one page processed. Tokens-per-page split
    # into vision+text input (sl_pf_vlm) and structured JSON output (sl_dec_vlm).
    peak_rpm: float = Field(
        ...,
        description="Peak gateway RPM (pages/min) = λ_online × K_SLA_multi × 60.",
    )
    peak_tpm_input: float = Field(..., description="Peak input-side TPM = peak_rpm × sl_pf_vlm.")
    peak_tpm_output: float = Field(..., description="Peak output-side TPM = peak_rpm × sl_dec_vlm.")
    peak_tpm: float = Field(..., description="peak_tpm_input + peak_tpm_output.")
    sustained_rpm: float = Field(
        ..., description="Sustained RPM = peak_rpm / K_SLA_multi (no headroom)."
    )
    sustained_tpm: float = Field(..., description="Sustained TPM = peak_tpm / K_SLA_multi.")
    max_parallel_requests: int = Field(
        ..., description="Concurrent in-flight pages = c_peak. For LiteLLM max_parallel_requests."
    )

    # ── Context ──
    gpu_id: Optional[str] = Field(None, description="ID GPU")
    gpu_mem_gb: float = Field(..., description="Память GPU (GiB)")
    gpus_per_server: int = Field(..., description="GPU на сервере")


# ═══════════════════════════════════════════════════════════
# Section И (P9b): OCR + LLM two-pass online sizing
# ═══════════════════════════════════════════════════════════


class OCRDocClass(BaseModel):
    """P9d — Класс документов для OCR+LLM multi-class workload (Приложение И.4.2 ext).

    Каждый класс задаёт свою долю нагрузки и текстовый профиль (chars_page,
    n_fields). LLM-стадия использует L_text = chars_page / c_token; OCR-стадия
    масштабируется по `t_OCR · λ^c` (BS-независима).
    """

    name: str = Field(..., description="Имя класса (echo в выводе)")
    lambda_online: confloat(gt=0) = Field(
        ..., description="Доля нагрузки этого класса (λ^c, pages/s)"
    )
    chars_page: conint(gt=0) = Field(..., description="Распознаваемых символов на странице")
    c_token: confloat(gt=0) = Field(default=3.5, description="Символов на токен")
    n_prompt_sys: conint(ge=0) = Field(default=1000, description="Системный промпт LLM")
    n_fields: conint(ge=1) = Field(..., description="Полей JSON")
    tok_field: conint(ge=1) = Field(default=50, description="Tokens per field")
    eta_cache: confloat(ge=0.0, le=1.0) = Field(
        default=0.0, description="η_cache^c — prefix-cache для класса"
    )
    k_spec: confloat(ge=1.0) = Field(default=1.0, description="k_spec^c — speculative decoding")


class OCRSizingInput(BaseModel):
    """Входные параметры для OCR + LLM two-pass online сайзинга (Приложение И.4.2).

    Pipeline режимы:
      - 'ocr_gpu': OCR на GPU (PaddleOCR-GPU, EasyOCR) + LLM на GPU,
        двухпуловая модель N_GPU = N_OCR + N_LLM.
      - 'ocr_cpu': OCR на CPU (Tesseract) + LLM на GPU; OCR не входит в
        GPU-сайзинг (N_GPU^OCR = 0), LLM-стадия получает уменьшенный
        latency-бюджет t_LLM^target = SLA_page − t_OCR^CPU.
    """

    # ── И.1: Workload ──
    lambda_online: confloat(gt=0) = Field(
        ..., description="Среднее число страниц в секунду (λ_online), pages/s"
    )
    c_peak: conint(gt=0) = Field(..., description="Пиковое число одновременных страниц")
    sla_page: confloat(gt=0) = Field(..., description="p95 SLA на одну страницу (SLA_page), сек")

    # ── И.3.2-И.3.3: Pipeline mode ──
    pipeline: OCRPipeline = Field(
        default=OCRPipeline.ocr_gpu,
        description="Pipeline OCR-стадии: "
        "'ocr_gpu' — OCR на GPU (PaddleOCR-GPU, EasyOCR-GPU); "
        "'ocr_cpu' — OCR на CPU (Tesseract), не входит в GPU-сайзинг.",
    )
    r_ocr_gpu: Optional[confloat(gt=0)] = Field(
        default=None,
        description="Throughput OCR-движка на GPU (R_OCR^GPU, pages/s/GPU). "
        "Эмпирическое; калибровка И.7.2. Обязательно для pipeline='ocr_gpu'.",
    )
    eta_ocr: confloat(gt=0.0, le=1.0) = Field(
        default=ETA_OCR_DEFAULT,
        description="Утилизация OCR-парка (η_OCR, И.4.2). Диапазон 0.70–0.85; "
        "по умолчанию 0.78 — середина диапазона (допущение до замера).",
    )
    r_ocr_core: Optional[confloat(gt=0)] = Field(
        default=None,
        description="Throughput OCR на одно ядро CPU (R_OCR^core, pages/s). "
        "Обязательно для pipeline='ocr_cpu'.",
    )
    n_ocr_cores: Optional[conint(ge=1)] = Field(
        default=None,
        description="Количество CPU-ядер для OCR-стадии (n_cores). "
        "Обязательно для pipeline='ocr_cpu'.",
    )
    ocr_same_process: bool = Field(
        default=False,
        description="OCR и LLM работают в одном процессе. Задаёт T_handoff по умолчанию: "
        "0 в одном процессе, иначе 0.02 с.",
    )
    t_handoff: confloat(ge=0.0) = Field(
        default=T_HANDOFF_REMOTE,
        description="Передача вывода OCR в LLM (T_handoff, И.4.2), с. Типично 0.01–0.03 с "
        "при раздельных сервисах (сеть, сериализация), 0 — в одном процессе. "
        "Не задан — 0.02 с, либо 0 при ocr_same_process=true (допущение до замера).",
    )

    # ── И.3.4: OCR output → LLM input ──
    chars_page: conint(gt=0) = Field(
        ..., description="Среднее число распознанных символов на страницу"
    )
    c_token: confloat(gt=0) = Field(
        default=3.5,
        description="Символов на токен (c_token, И.3.4). "
        "3.5 — смешанный текст; 4.0 — английский; 2.8 — кириллица.",
    )
    n_prompt_sys: conint(ge=0) = Field(
        default=1000,
        description="Длина системного промпта для LLM-стадии (N_prompt^sys), tokens",
    )

    # ── LLM output (parallel to VLM) ──
    n_fields: conint(ge=1) = Field(..., description="Число извлекаемых полей в JSON-ответе")
    tok_field: conint(ge=1) = Field(default=50, description="Среднее число токенов на поле")

    # ── §3.1: LLM model ──
    params_billions: confloat(gt=0) = Field(..., description="Параметры LLM модели, B")
    bytes_per_param: confloat(gt=0) = Field(..., description="Байт на параметр")
    safe_margin: confloat(ge=0.0) = Field(default=5.0, description="SM, GiB")
    emp_model: confloat(ge=1.0) = Field(default=1.0, description="EMP_model")
    layers_L: conint(gt=0) = Field(..., description="Число слоёв (L)")
    hidden_size_H: conint(gt=0) = Field(..., description="Размер скрытого состояния (H)")

    # ── §3.2: KV-cache ──
    num_kv_heads: conint(gt=0) = Field(
        ..., description="Кол-во KV-голов (Nkv, config.json: num_key_value_heads). Обязательно"
    )
    num_attention_heads: conint(gt=0) = Field(default=32, description="Кол-во attention-голов")
    bytes_per_kv_state: confloat(gt=0) = Field(default=2, description="Байт на KV")
    emp_kv: confloat(ge=1.0) = Field(default=1.0, description="EMP_kv")
    max_context_window_TSmax: conint(gt=0) = Field(
        default=32768, description="Макс. контекстное окно"
    )

    # ── §4: Hardware ──
    gpu_mem_gb: confloat(gt=0) = Field(..., description="Память GPU (GiB)")
    gpu_id: Optional[str] = Field(None, description="ID GPU")
    bw_gpu_gbs: Optional[confloat(gt=0)] = Field(None, description="BW GPU (GB/s)")
    gpus_per_server: conint(gt=0) = Field(..., description="GPU на сервере")
    kavail: confloat(gt=0.0, le=1.0) = Field(default=0.9, description="Kavail")
    tp_multiplier_Z: conint(ge=1) = Field(default=1, description="TP degree (Z)")

    # ── §6.1: Compute (LLM stage) ──
    gpu_flops_Fcount: Optional[confloat(gt=0)] = Field(None, description="TFLOPS GPU")
    eta_prefill: confloat(gt=0.0, le=1.0) = Field(
        default=ETA_PF_DEFAULT, description="η_pf для LLM-стадии prefill"
    )
    eta_decode: confloat(gt=0.0, le=1.0) = Field(
        default=ETA_DEC_DEFAULT, description="η_dec для LLM-стадии decode"
    )
    eta_mem: confloat(gt=0.0, le=1.0) = Field(
        default=ETA_MEM_DEFAULT, description="η_mem для memory-bound branches"
    )
    saturation_coeff_C: confloat(gt=0) = Field(
        default=C_SAT_DEFAULT, description="C для K_batch (Z>1)"
    )
    eta_cache: confloat(ge=0.0, le=1.0) = Field(
        default=ETA_CACHE_DEFAULT,
        description="Доля prefill из prefix-cache (system prompt одинаков → выгода значимая)",
    )
    t_overhead_llm: confloat(ge=0.0) = Field(
        default=T_OVERHEAD_DEFAULT,
        description="Per-request LLM overhead (T_ovh^LLM)",
    )
    o_fixed: confloat(ge=0.0) = Field(
        default=O_FIXED_DEFAULT, description="Per-forward memory overhead (GB)"
    )
    c_pf: Optional[conint(gt=0)] = Field(default=256, description="Chunked-prefill budget")

    # ── И.5 (P9c): Batch-mode parameters ──
    mode: Optional[str] = Field(
        default="online",
        description="Режим: 'online' (sizing по SLA_page), "
        "'batch' (sizing по окну W), 'combined' (max обоих per И.5).",
    )
    D_pages: Optional[confloat(ge=0)] = Field(
        default=None,
        description="Объём batch-обработки за окно (D, pages/window). "
        "Обязательно для mode='batch' / 'combined'.",
    )
    W_seconds: Optional[confloat(gt=0)] = Field(
        default=None,
        description="Длительность batch-окна (W, сек). Типично 28800 (8 ч).",
    )
    eta_batch: confloat(gt=0.0, le=1.0) = Field(
        default=0.90, description="Утилизация в batch-режиме (η_batch). 0.85-0.95."
    )

    # ── И.4.2 ext (P9d): Multi-class workloads ──
    classes: Optional[List[OCRDocClass]] = Field(
        default=None,
        description="Многоклассовая нагрузка: список OCR-классов. При наличии "
        "перекрывает single-class fields. Demand_pool = Σ λ^c · factor[c] для "
        "LLM-стадии; OCR-стадия суммирует λ^c · t_OCR.",
    )
    K_SLA_multi: confloat(gt=0) = Field(
        default=1.25,
        description="K_SLA для multi-class сайзинга. По умолчанию 1.25.",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "lambda_online": 1.0,
                "c_peak": 4,
                "sla_page": 5.0,
                "pipeline": "ocr_gpu",
                "r_ocr_gpu": 8.0,
                "eta_ocr": 0.78,
                "chars_page": 3000,
                "c_token": 3.5,
                "n_prompt_sys": 1000,
                "n_fields": 20,
                "tok_field": 50,
                "params_billions": 7,
                "bytes_per_param": 2,
                "layers_L": 32,
                "hidden_size_H": 4096,
                "gpu_mem_gb": 80,
                "gpus_per_server": 8,
                "gpu_flops_Fcount": 312,
            }
        }
    )

    @model_validator(mode="before")
    @classmethod
    def _default_t_handoff(cls, data: Any) -> Any:
        """FLD-SZ-17: T_handoff 0 in one process, otherwise 0.02 s."""
        if isinstance(data, dict) and data.get("t_handoff") is None:
            data = dict(data)
            data["t_handoff"] = (
                T_HANDOFF_IN_PROCESS if data.get("ocr_same_process") else T_HANDOFF_REMOTE
            )
        return data


class OCRSizingOutput(BaseModel):
    """Результат OCR + LLM two-pass online сайзинга (Приложение И.4.2)."""

    pipeline_used: str = Field(..., description="Использованный pipeline: 'ocr_gpu' или 'ocr_cpu'")

    # ── OCR stage ──
    t_ocr: float = Field(..., description="Время OCR на страницу (сек)")
    eta_ocr_used: Optional[float] = Field(
        default=None, description="η_OCR (echo, только для ocr_gpu)"
    )
    r_ocr_used: Optional[float] = Field(
        default=None, description="R_OCR^GPU или R_OCR^core·n_cores (echo)"
    )
    n_ocr_cores_used: Optional[int] = Field(
        default=None, description="CPU-ядра OCR (только для ocr_cpu)"
    )
    n_gpu_ocr_online: int = Field(
        ..., description="GPU в OCR-пуле: ⌈C_peak·t_OCR/η_OCR⌉. 0 для ocr_cpu."
    )

    # ── LLM stage tokens ──
    l_text: float = Field(..., description="L_text = chars_page / c_token (tokens)")
    sl_pf_llm: float = Field(..., description="SL_pf^LLM = L_text + N_prompt^sys")
    sl_pf_llm_eff: float = Field(..., description="SL_pf^LLM,eff = SL_pf · (1 − η_cache)")
    sl_dec_llm: int = Field(..., description="SL_dec^LLM = N_fields · tok_field")

    # ── SLA budget split ──
    t_llm_target: float = Field(
        ..., description="t_LLM^target = SLA_page − t_OCR − T_handoff (сек)"
    )
    t_handoff_used: float = Field(..., description="T_handoff (echo)")

    # ── LLM memory & throughput ──
    model_mem_gb: float = Field(..., description="Память LLM модели")
    kv_per_session_gb: float = Field(..., description="KV-кэш на 1 страницу")
    gpus_per_instance: int = Field(..., description="GPU на инстанс LLM")
    s_tp_z: int = Field(..., description="Макс. сессий на инстанс при TP")
    instance_total_mem_gb: float = Field(..., description="GPU-память на инстанс (GiB)")
    gpu_tflops_used: float = Field(..., description="TFLOPS GPU")
    th_pf_llm: float = Field(..., description="Th_pf^LLM при BS_real* (tok/s)")
    th_dec_llm: float = Field(..., description="Th_dec^LLM при BS_real* (tok/s)")

    # ── Per-page latency ──
    t_page_llm: float = Field(..., description="Per-page LLM-stage time при BS_real* (сек)")
    bs_real_star: int = Field(
        ..., description="Макс. BS, удовлетворяющий t_page_llm ≤ t_LLM^target"
    )
    sla_pass: bool = Field(..., description="Все условия SLA выполнены")
    sla_failure_reason: Optional[str] = Field(
        default=None, description="Причина SLA-fail (для диагностики)"
    )

    # ── Replicas and totals ──
    n_repl_llm: int = Field(..., description="Реплики LLM: ⌈C_peak / BS_real*⌉")
    n_gpu_llm_online: int = Field(..., description="GPU в LLM-пуле")
    n_servers_llm_online: int = Field(..., description="Серверы для LLM-пула")

    n_gpu_total_online: int = Field(..., description="Всего GPU: N_OCR + N_LLM")
    n_servers_total_online: int = Field(
        ..., description="Всего серверов: ⌈N_GPU_total / gpus_per_server⌉"
    )

    # ── И.5 (P9c): Batch-mode outputs ──
    mode_used: Optional[str] = Field(
        default=None, description="Режим расчёта (echo): 'online', 'batch', 'combined'"
    )
    t_page_llm_at_bs_max: Optional[float] = Field(
        default=None,
        description="Время одной страницы на LLM-стадии, пока реплика ведёт BS_max страниц "
        "одновременно (без ограничения SLA), сек. Это не скорость, по которой считается "
        "LLM batch-пул: размер пула берётся из x_lim_llm.",
    )
    x_lim_llm: Optional[float] = Field(
        default=None,
        description="Страницы в секунду одной LLM-реплики, по которым считается LLM batch-пул. "
        "Максимум по размеру батча от минимума скорости страниц и потолка prefill. "
        "None, если D или W не заданы.",
    )
    bs_at_x_lim_llm: Optional[int] = Field(
        default=None,
        description="Размер батча LLM-стадии, на котором достигнут x_lim_llm. "
        "При равенстве берётся меньший батч.",
    )
    n_repl_llm_batch: Optional[int] = Field(
        default=None,
        description="Реплики в LLM batch-пуле. GPU добавляются целыми репликами: "
        "n_gpu_llm_batch = n_repl_llm_batch · GPU на реплику.",
    )
    n_gpu_ocr_batch: Optional[int] = Field(
        default=None,
        description="GPU в OCR batch-пуле: ⌈D · t_OCR / (W · η_batch)⌉. "
        "0 для pipeline='ocr_cpu'. None если D/W не заданы.",
    )
    n_gpu_llm_batch: Optional[int] = Field(
        default=None,
        description="GPU в LLM batch-пуле. Реплика одновременно ведёт до BS_max страниц, "
        "GPU добавляются целыми репликами: "
        "N_GPU = GPU_на_реплику · ⌈D / (W · η_batch · X)⌉. "
        "X — страницы в секунду одной реплики, с потолком по prefill. "
        "Без этого потолка X = BS_max / t_page(BS_max).",
    )
    n_gpu_total_batch: Optional[int] = Field(
        default=None,
        description="Всего batch GPU: N_OCR_batch + N_LLM_batch.",
    )
    n_gpu_ocr_combined: Optional[int] = Field(
        default=None,
        description="Combined OCR-пул: max(N_OCR_online, N_OCR_batch) per И.5.",
    )
    n_gpu_llm_combined: Optional[int] = Field(
        default=None,
        description="Combined LLM-пул: max(N_LLM_online, N_LLM_batch).",
    )
    n_gpu_total_combined: Optional[int] = Field(
        default=None,
        description="Combined deployment: N_OCR_combined + N_LLM_combined. "
        "Совпадает с n_gpu_total_online при mode='online'.",
    )
    n_servers_total_combined: Optional[int] = Field(
        default=None, description="Серверы для combined deployment"
    )
    window_sufficient: Optional[bool] = Field(
        default=None,
        description="Хватает ли окна W, чтобы online-пул LLM-стадии обработал D страниц "
        "при скорости реплики X и утилизации η_batch: "
        "W ≥ D · GPU_на_реплику / (N_GPU_online · X · η_batch). "
        "Проверка по LLM-стадии — она доминирует во времени.",
    )
    eta_batch_used: Optional[float] = Field(default=None, description="η_batch (echo)")
    D_pages_used: Optional[float] = Field(default=None, description="D (echo)")
    W_seconds_used: Optional[float] = Field(default=None, description="W (echo)")

    # ── И.4.2 ext (P9d): Multi-class outputs ──
    multi_class_used: Optional[bool] = Field(
        default=None,
        description="Применён ли multi-class сайзинг (когда передан непустой classes список).",
    )
    factor_per_class: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Per-class breakdown для LLM-стадии: [{name, lambda, l_text, "
        "sl_pf_llm, sl_dec, factor_tokens, tokens_per_sec_demand}, ...].",
    )
    demand_pool_tokens_per_sec: Optional[float] = Field(
        default=None,
        description="Demand_pool = Σ λ^c · factor[c] для LLM-стадии (tokens/sec).",
    )
    representative_class_name: Optional[str] = Field(
        default=None,
        description="Класс с наибольшим SL_pf — определяет KV / throughput-сайзинг.",
    )
    representative_class_note: Optional[str] = Field(
        default=None,
        description="Какой класс документов взят за образец для Th_pool^eff и почему "
        "(Прил. И.8, FLD-SZ-21). None — один класс.",
    )
    th_pool_eff_tokens_per_sec_per_gpu: Optional[float] = Field(
        default=None,
        description="Th_pool^eff: эффективная LLM-throughput пула, tokens/sec/GPU.",
    )
    n_gpu_ocr_multiclass: Optional[int] = Field(
        default=None,
        description="GPU в OCR-пуле для multi-class: ⌈ Σ λ^c · t_OCR / η_OCR ⌉. "
        "0 для pipeline='ocr_cpu'.",
    )
    n_gpu_llm_multiclass: Optional[int] = Field(
        default=None,
        description="GPU в LLM-пуле для multi-class: ⌈ Demand_pool · K_SLA / Th_pool^eff ⌉.",
    )
    n_gpu_total_multiclass: Optional[int] = Field(
        default=None, description="N_OCR + N_LLM для multi-class"
    )
    n_servers_total_multiclass: Optional[int] = Field(
        default=None, description="Серверы для multi-class пула"
    )
    K_SLA_multi_used: Optional[float] = Field(
        default=None, description="K_SLA, использованный в multi-class"
    )

    # ── Echoes ──
    sla_page_target: float = Field(..., description="SLA_page (echo)")
    c_peak_used: int = Field(..., description="C_peak (echo)")
    lambda_online_used: float = Field(..., description="λ_online (echo)")

    # ── Section 9: Gateway quotas ──
    # OCR is two-pool: a separate page-rate metric for the OCR pool (no LLM
    # tokens) and a TPM split for the LLM pool. The gateway can rate-limit
    # each upstream independently (e.g. PaddleOCR-API vs vLLM).
    ocr_peak_rpm: float = Field(
        ...,
        description="OCR-pool peak RPM (pages/min) = λ_online × K_SLA × 60. "
        "0 for pipeline='ocr_cpu' (CPU stage doesn't hit a GPU gateway).",
    )
    llm_peak_rpm: float = Field(
        ..., description="LLM-pool peak RPM (calls/min) = λ_online × K_SLA × 60."
    )
    llm_peak_tpm_input: float = Field(..., description="LLM input TPM = llm_peak_rpm × sl_pf_llm.")
    llm_peak_tpm_output: float = Field(
        ..., description="LLM output TPM = llm_peak_rpm × sl_dec_llm."
    )
    llm_peak_tpm: float = Field(..., description="LLM total peak TPM (input + output).")
    llm_sustained_rpm: float = Field(..., description="LLM sustained RPM = peak / K_SLA.")
    llm_sustained_tpm: float = Field(..., description="LLM sustained TPM = peak / K_SLA.")
    max_parallel_requests: int = Field(..., description="Concurrent in-flight pages = c_peak.")

    # ── Context ──
    gpu_id: Optional[str] = Field(None, description="ID GPU")
    gpu_mem_gb: float = Field(..., description="Память GPU (GiB)")
    gpus_per_server: int = Field(..., description="GPU на сервере")
