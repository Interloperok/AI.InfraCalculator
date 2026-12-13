"""Assumptions the sizing applies without a measurement, and how they are reported.

FLD-SZ-03: calibration row (Е.5) and which coefficients were set explicitly.
FLD-SZ-05: workload fields left at the methodology defaults.
FLD-SZ-11: η_TP by interconnect, applied only when an instance spans > 1 GPU.
"""

from __future__ import annotations

from typing import Optional

from core.methodology_constants import CALIBRATION_FIELDS, CALIBRATION_PROFILES
from models import SizingInput

# η_TP without a measurement — midpoints of the Б.1 ranges (FLD-SZ-11).
ETA_TP_NVLINK = 0.8
ETA_TP_PCIE = 0.5

_NVLINK_INTERCONNECTS = {"nvlink", "nvlink_sxm"}
_PCIE_INTERCONNECTS = {"pcie4", "pcie5"}
_INTERNODE_INTERCONNECTS = {"infiniband", "roce"}


def _fmt(value: float) -> str:
    return f"{value:g}".replace(".", ",")


def _close(a: float, b: float) -> bool:
    return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(b)))


def describe_calibration(inp: SizingInput) -> tuple[str, str, list[str]]:
    """Return (row, source, explicitly overridden coefficient names)."""
    profile = inp.calibration_profile or "dense"
    row = CALIBRATION_PROFILES[profile]
    overrides = [
        name for name in CALIBRATION_FIELDS if not _close(getattr(inp, name), row["values"][name])
    ]
    return profile, row["source"], overrides


def _interconnect_class(inp: SizingInput) -> Optional[str]:
    if inp.interconnect:
        key = inp.interconnect.strip().lower()
        if key in _NVLINK_INTERCONNECTS:
            return "nvlink"
        if key in _PCIE_INTERCONNECTS:
            return "pcie"
        if key in _INTERNODE_INTERCONNECTS:
            return "internode"
    hint = f"{inp.gpu_id or ''} {inp.gpu_name or ''}".lower()
    if any(tag in hint for tag in ("sxm", "nvl", "oam", "nvlink")):
        return "nvlink"
    if "pcie" in hint:
        return "pcie"
    return None


def resolve_eta_tp(inp: SizingInput, gpus_per_instance: int) -> tuple[float, str]:
    """η_TP for the compute branches and a note for the report (FLD-SZ-11).

    Not applied with one GPU per instance. Without an explicit value the
    midpoint of Б.1 for the interconnect is taken as an assumption:
    NVLink 0.8, PCIe 0.5. Inter-node links and an unknown interconnect fall
    back to the PCIe value (no separate value in the methodology).
    """
    if gpus_per_instance <= 1:
        if inp.eta_tp is not None and inp.eta_tp < 1.0:
            return 1.0, (
                f"η_TP = 1: один GPU на экземпляр, заданное значение {_fmt(inp.eta_tp)} "
                "не применяется"
            )
        return 1.0, "η_TP = 1: один GPU на экземпляр, не применяется"
    if inp.eta_tp is not None:
        return float(inp.eta_tp), f"η_TP = {_fmt(inp.eta_tp)} (задано)"
    kind = _interconnect_class(inp)
    if kind == "nvlink":
        return ETA_TP_NVLINK, (
            f"η_TP = {_fmt(ETA_TP_NVLINK)} (допущение: NVLink, середина диапазона Б.1, без замера)"
        )
    if kind == "pcie":
        return ETA_TP_PCIE, (
            f"η_TP = {_fmt(ETA_TP_PCIE)} (допущение: PCIe, середина диапазона Б.1, без замера)"
        )
    if kind == "internode":
        return ETA_TP_PCIE, (
            f"η_TP = {_fmt(ETA_TP_PCIE)} (допущение: межузловой интерконнект, значения в "
            "методике нет — взято как для PCIe; уточните замером)"
        )
    return ETA_TP_PCIE, (
        f"η_TP = {_fmt(ETA_TP_PCIE)} (допущение: интерконнект не определён, взято как для "
        "PCIe; задайте interconnect или выберите GPU из каталога)"
    )


# FLD-SZ-05: workload fields whose value is a methodology default, not data.
WORKLOAD_DEFAULT_FIELDS: tuple[tuple[str, str], ...] = (
    ("system_prompt_tokens_SP", "SP — системный промпт, токенов"),
    ("dialog_turns", "N_prp — сообщений в диалоге"),
    ("user_prompt_tokens_Prp", "Prp — запрос пользователя, токенов"),
    ("answer_tokens_A", "A — ответ модели, токенов"),
    ("sessions_per_user_J", "J — сессий на пользователя"),
    ("rps_per_session_R", "R — запросов пользователя в секунду на сессию"),
    ("t_tools_request", "t_tools — время вне LLM на запрос, с"),
)


def methodology_default_fields(inp: SizingInput) -> list[str]:
    """Workload fields left at the methodology default (FLD-SZ-05)."""
    out = []
    for name, label in WORKLOAD_DEFAULT_FIELDS:
        field = SizingInput.model_fields[name]
        default = field.default
        value = getattr(inp, name)
        if isinstance(default, (int, float)) and _close(value, default):
            out.append(f"{label} = {_fmt(value)}")
    return out
