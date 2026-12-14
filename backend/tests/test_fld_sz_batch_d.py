"""PR-D: FLD-SZ-01/03/05/06/07/08/11/15/17/19/20/21.

Each test states the behaviour before the change in a comment.
"""

from __future__ import annotations

import os
import sys

import openpyxl
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.methodology_constants import (  # noqa: E402
    CALIBRATION_FIELDS,
    CALIBRATION_PROFILES,
    calibration_profile_for,
)
from models import OCRSizingInput, SizingInput, VLMSizingInput  # noqa: E402
from services.ocr_sizing_service import run_ocr_sizing  # noqa: E402
from services.report_service import ReportGenerator  # noqa: E402
from services.sizing_service import run_sizing  # noqa: E402
from tests.test_ocr_sizing import BASELINE_OCR_GPU  # noqa: E402
from tests.test_sizing import EXCEL_INPUT  # noqa: E402
from tests.test_vlm_sizing import BASELINE_VLM  # noqa: E402


def _base(**kw):
    data = {k: v for k, v in EXCEL_INPUT.items() if k != "eta_tp"}
    data.update(kw)
    return data


# ── FLD-SZ-03: one calibration source, rows dense / MoE / FP8 ──


class TestCalibrationProfiles:
    def test_rows_hold_current_api_values(self):
        # dense / MoE numbers are not approved: all rows keep the current values
        for row in CALIBRATION_PROFILES.values():
            assert row["values"] == {
                "eta_prefill": 0.167,
                "eta_decode": 0.2,
                "eta_mem": 0.50,
                "saturation_coeff_C": 6.0,
                "t_overhead": 0.026,
            }
        assert "не утверждены" in CALIBRATION_PROFILES["dense"]["source"]
        assert "не утверждены" in CALIBRATION_PROFILES["moe"]["source"]

    @pytest.mark.parametrize(
        "data, expected",
        [
            ({"bytes_per_param": 2}, "dense"),
            ({"bytes_per_param": 1}, "fp8"),
            ({"bytes_per_param": 2, "n_experts": 64, "k_experts": 8}, "moe"),
        ],
    )
    def test_profile_selection(self, data, expected):
        assert calibration_profile_for(data) == expected

    def test_unset_coefficients_come_from_row(self):
        data = _base()
        for name in CALIBRATION_FIELDS:
            data.pop(name, None)
        r = run_sizing(SizingInput(**data))
        assert r.calibration_profile_used == "dense"
        assert r.calibration_overrides == []
        assert r.calibration_coefficients["eta_prefill"] == pytest.approx(0.167)

    def test_explicit_coefficients_are_listed_as_overrides(self):
        # EXCEL_INPUT sets η_pf 0.20, η_dec 0.15, C 10 explicitly
        r = run_sizing(SizingInput(**_base()))
        assert set(r.calibration_overrides) == {"eta_prefill", "eta_decode", "saturation_coeff_C"}


# ── FLD-SZ-11: η_TP by interconnect, only when TP group > 1 GPU ──


class TestEtaTp:
    def test_single_gpu_not_applied(self):
        r = run_sizing(SizingInput(**_base(tp_multiplier_Z=1, eta_tp=0.5)))
        assert r.eta_tp_used == 1.0
        assert "не применяется" in r.eta_tp_note

    def test_nvlink_08(self):
        r = run_sizing(SizingInput(**_base(interconnect="nvlink")))
        assert r.eta_tp_used == pytest.approx(0.8)
        assert "NVLink" in r.eta_tp_note

    def test_pcie_05(self):
        r = run_sizing(SizingInput(**_base(interconnect="pcie5")))
        assert r.eta_tp_used == pytest.approx(0.5)

    def test_unknown_interconnect_is_default_and_incomplete(self):
        r = run_sizing(SizingInput(**_base()))
        assert r.eta_tp_used == pytest.approx(1.0)
        assert "по умолчанию" in r.eta_tp_note
        assert r.sizing_status == "incomplete_data"
        assert "interconnect" in r.missing_inputs

    def test_explicit_value_kept(self):
        r = run_sizing(SizingInput(**_base(eta_tp=0.9)))
        assert r.eta_tp_used == pytest.approx(0.9)
        assert "задано" in r.eta_tp_note

    def test_explicit_below_one_no_longer_rejected(self):
        # before: precheck rejected η_TP < 1 as a "methodology" violation
        r = run_sizing(SizingInput(**_base(eta_tp=0.7)))
        assert r.eta_tp_used == pytest.approx(0.7)

    def test_eta_tp_lowers_prefill_throughput(self):
        ideal = run_sizing(SizingInput(**_base(eta_tp=1.0)))
        nvlink = run_sizing(SizingInput(**_base(interconnect="nvlink")))
        assert nvlink.th_prefill == pytest.approx(ideal.th_prefill * 0.8, rel=1e-6)


# ── FLD-SZ-20: user RPM and LLM RPM are separate ──


class TestPeakRpm:
    def test_user_rpm_excludes_branches_and_calls(self):
        r = run_sizing(SizingInput(**_base(parallel_branches_P=5, k_calls=1)))
        # before: only peak_rpm, which already includes P_par
        assert r.peak_rpm == pytest.approx(5 * r.peak_user_rpm, rel=1e-6)

    def test_user_rpm_value(self):
        r = run_sizing(SizingInput(**_base()))
        # S_sim = 500000·0.1·0.05·1 = 2500; 2500·0.02·1.25·60 = 3750
        assert r.peak_user_rpm == pytest.approx(3750, rel=1e-6)


# ── FLD-SZ-05: workload fields left at the default are listed ──


class TestDefaultFields:
    def test_defaults_listed(self):
        data = _base()
        for name in ("system_prompt_tokens_SP", "answer_tokens_A", "dialog_turns"):
            data.pop(name)
        r = run_sizing(SizingInput(**data))
        names = " ".join(r.methodology_default_fields)
        assert "SP" in names and "A —" in names and "N_prp" in names

    def test_explicit_values_not_listed(self):
        r = run_sizing(SizingInput(**_base(system_prompt_tokens_SP=1234)))
        assert not any(f.startswith("SP") for f in r.methodology_default_fields)


# ── FLD-SZ-17 / FLD-SZ-21: VLM / OCR defaults and the representative class ──


class TestVlmOcrDefaults:
    def test_vlm_t_ovh_default(self):
        # before: T_ovh 0.026 s (LLM value); now 0.12 s for VLM
        data = {k: v for k, v in BASELINE_VLM.items() if k != "t_ovh_vlm"}
        assert VLMSizingInput(**data).t_ovh_vlm == pytest.approx(0.12)

    def test_ocr_eta_default(self):
        # before: η_OCR 0.85; now 0.78
        data = {k: v for k, v in BASELINE_OCR_GPU.items() if k != "eta_ocr"}
        assert OCRSizingInput(**data).eta_ocr == pytest.approx(0.78)

    def test_t_handoff_by_process_layout(self):
        data = {k: v for k, v in BASELINE_OCR_GPU.items() if k != "t_handoff"}
        assert run_ocr_sizing(OCRSizingInput(**data)).t_handoff_used == pytest.approx(0.02)
        same = run_ocr_sizing(OCRSizingInput(**{**data, "ocr_same_process": True}))
        assert same.t_handoff_used == 0.0


# ── Report: «Допущения расчёта» block (SZ-07/08/11/19/20/05) ──


def _api_sheet(data):
    wb = openpyxl.load_workbook(ReportGenerator().generate(SizingInput(**data)))
    ws = wb["Итог API"]
    return {
        ws.cell(row=i, column=1).value: (
            ws.cell(row=i, column=2).value,
            ws.cell(row=i, column=3).value,
        )
        for i in range(1, ws.max_row + 1)
        if ws.cell(row=i, column=1).value
    }


class TestReportAssumptions:
    def test_rows_present(self):
        rows = _api_sheet(_base())
        for label in (
            "Допущения расчёта",
            "Цель SLA",
            "K_SLA",
            "Ряд коэффициентов (Е.5)",
            "η_TP",
            "Запросы пользователей, RPM",
            "Обращения к модели, LLM RPM",
            "Поля по умолчанию",
        ):
            assert label in rows, label
        assert rows["η_TP"][0] == pytest.approx(1.0)
        assert "запасом" in rows["Рабочий батч, расчётное состояние"][1]

    def test_no_sla_target_stated(self):
        rows = _api_sheet(_base())
        value, note = rows["Цель SLA"]
        assert value == "не задана" and "не выполнялась" in note

    def test_ksla_above_125_needs_reason(self):
        rows = _api_sheet(_base(sla_reserve_KSLA=1.5))
        assert "без обоснования" in rows["K_SLA"][1]
        rows = _api_sheet(_base(sla_reserve_KSLA=1.5, sla_reserve_justification="пилот"))
        assert rows["K_SLA"][1] == "Обоснование: пилот"


def test_eta_tp_not_applied_to_measured_throughput():
    r = run_sizing(
        SizingInput(**_base(interconnect="pcie5", th_prefill_empir=5000, th_decode_empir=40))
    )
    assert "не применяется" in r.eta_tp_note
    assert r.th_prefill == pytest.approx(5000)
