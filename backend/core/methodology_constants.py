"""Methodology v3 calibrated coefficients — single source of truth.

Default values for sizing coefficients used by Pydantic field defaults in
``models/sizing.py`` and as fallbacks for env-driven settings in ``settings.py``.

When the methodology re-calibrates (Appendix Е runs periodically), only this
module changes — Pydantic field defaults and settings fallbacks pick up the
new values automatically.

References:
- Methodology Appendix Е.5 — typical ranges per engine × model × quantization
- Methodology Appendix Е.6 — calibration procedure (decode-heavy + prefill-heavy)
- Calibration source: vLLM FP8 fixture, 180 TTFT points + 180 TPOT points
"""

# Compute efficiency coefficients (§Е.5)
ETA_PF_DEFAULT = 0.167
ETA_DEC_DEFAULT = 0.20

# Memory bandwidth efficiency (§Е.5, decode mem-bound branch in §6.1)
ETA_MEM_DEFAULT = 0.50

# Batch saturation coefficient (§А — Tensor Parallelism derivation)
C_SAT_DEFAULT = 6.0

# TTFT per-request overhead (§7.1) — tokenization + proxy + admission
T_OVERHEAD_DEFAULT = 0.026

# ── Calibration profiles (FLD-SZ-03) ──
# One table of default coefficients per model class, shared by the API, the
# MCP schema and the web form (frontend/src/data/methodologyDefaults.json is
# generated from it by scripts/export_methodology_constants.py). The row is
# picked automatically from the model type (calibration_profile_for) unless
# the request names one. Rule: own measurement → the row for the model class.
#
# Status: the structure is final. η_mem is 0.50 (the middle of the dense
# range). The other coefficients in every row are still the values the API
# has used so far (vLLM FP8 calibration run, 180 TTFT + 180 TPOT points)
# and are not replaced by the rest of that dense midpoint (0.225 / 0.175,
# C 8, T_overhead 0.030).
CALIBRATION_VERSION = "2026-12"
CALIBRATION_FIELDS: tuple[str, ...] = (
    "eta_prefill",
    "eta_decode",
    "eta_mem",
    "saturation_coeff_C",
    "t_overhead",
)
_CURRENT_VALUES = {
    "eta_prefill": ETA_PF_DEFAULT,
    "eta_decode": ETA_DEC_DEFAULT,
    "eta_mem": ETA_MEM_DEFAULT,
    "saturation_coeff_C": C_SAT_DEFAULT,
    "t_overhead": T_OVERHEAD_DEFAULT,
}
_PENDING = "значения не утверждены: временно взяты из калибровки vLLM FP8"
CALIBRATION_PROFILES: dict[str, dict] = {
    "dense": {
        "label": "Dense",
        "values": dict(_CURRENT_VALUES),
        "source": f"Е.5, ряд dense — {_PENDING}",
    },
    "moe": {
        "label": "MoE",
        "values": dict(_CURRENT_VALUES),
        "source": f"Е.5, ряд MoE — {_PENDING}",
    },
    "fp8": {
        "label": "FP8",
        "values": dict(_CURRENT_VALUES),
        "source": "Е.5, ряд FP8 — калибровка vLLM FP8 (180 точек TTFT + 180 точек TPOT)",
    },
}


def calibration_profile_for(data: dict) -> str:
    """Pick the calibration row for a request (FLD-SZ-03).

    FP8/INT8 weights (1 byte per parameter) → ``fp8``; otherwise a MoE model
    (experts configured or P_active < P_total) → ``moe``; otherwise ``dense``.
    """
    try:
        bytes_per_param = float(data.get("bytes_per_param") or 2.0)
    except TypeError, ValueError:
        bytes_per_param = 2.0
    if bytes_per_param == 1.0:
        return "fp8"
    n_experts = data.get("n_experts") or 0
    params_moe = data.get("params_moe") or 0
    try:
        total = float(data.get("params_billions") or 0)
        active = float(data.get("params_active") or 0)
        if float(n_experts) > 1 or float(params_moe) > 0 or 0 < active < total:
            return "moe"
    except TypeError, ValueError:
        pass
    return "dense"


# VLM / OCR defaults (Прил. И, FLD-SZ-17) — midpoints of the ranges, an
# assumption until calibrated (И.7). k_spec^VLM stays as is by decision.
T_OVH_VLM_DEFAULT = 0.12  # T_ovh^VLM, 0.05–0.20 s
ETA_OCR_DEFAULT = 0.78  # η_OCR, 0.70–0.85
T_HANDOFF_IN_PROCESS = 0.0  # OCR and the LLM in one process
T_HANDOFF_REMOTE = 0.02  # separate services, typically 0.01–0.03 s

# Throughput modifiers (§3.1 H-5)
ETA_CACHE_DEFAULT = 0.0
K_SPEC_DEFAULT = 1.0

# Empirical memory corrections (§3.1, §3.2). Default 1.0 = «без поправки на
# движок»; the sizing service additionally checks the upper bound of each range
# and warns when the GPU count per instance changes there (FLD-SZ-14).
EMP_MODEL_UPPER = 1.15
EMP_KV_UPPER = 1.2

# Per-forward memory overhead (§6.2) — Dense BF16 = 0; FP8 MoE up to ~9 GB
O_FIXED_DEFAULT = 0.0

# Weight quantization formats (§3.1) — single source for the web forms
# (frontend/src/data/quantization.json is generated from this list by
# scripts/export_methodology_constants.py), the MCP/OpenAPI schema and the
# Excel Reference sheet. ``default_for_bytes`` marks the label used when only
# bytes_per_param is known (2 → FP16, 0.5 → INT4 are ambiguous otherwise).
QUANTIZATION_FORMATS: tuple[dict, ...] = (
    {
        "label": "FP32",
        "bytes_per_param": 4.0,
        "description": "Полная точность — обучение и исследование",
        "default_for_bytes": True,
    },
    {
        "label": "FP16",
        "bytes_per_param": 2.0,
        "description": "Стандарт для инференса с высокой точностью",
        "default_for_bytes": True,
    },
    {
        "label": "BF16",
        "bytes_per_param": 2.0,
        "description": "Стандарт для Qwen/Llama/DeepSeek native weights",
        "default_for_bytes": False,
    },
    {
        "label": "FP8",
        "bytes_per_param": 1.0,
        "description": "Baseline для современных инференс-движков",
        "default_for_bytes": True,
    },
    {
        "label": "INT8",
        "bytes_per_param": 1.0,
        "description": "W8A8/W8A16 (SmoothQuant, LLM.int8)",
        "default_for_bytes": False,
    },
    {
        "label": "FP4",
        "bytes_per_param": 0.5,
        "description": "NVFP4/MXFP4 на Blackwell (B200/GB200/B300)",
        "default_for_bytes": False,
    },
    {
        "label": "INT4",
        "bytes_per_param": 0.5,
        "description": "GPTQ/AWQ — агрессивная квантизация",
        "default_for_bytes": True,
    },
)

QUANTIZATION_LABELS: dict[str, float] = {
    q["label"]: q["bytes_per_param"] for q in QUANTIZATION_FORMATS
}
DEFAULT_QUANTIZATION_LABEL: dict[float, str] = {
    q["bytes_per_param"]: q["label"] for q in QUANTIZATION_FORMATS if q["default_for_bytes"]
}
