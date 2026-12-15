"""Export methodology constants shared with the frontend.

Usage: python backend/scripts/export_methodology_constants.py
Writes frontend/src/data/quantization.json and
frontend/src/data/methodologyDefaults.json from core.methodology_constants.
tests/test_single_source_catalogs.py fails if the committed file is stale.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from core.methodology_constants import (  # noqa: E402
    CALIBRATION_FIELDS,
    CALIBRATION_PROFILES,
    CALIBRATION_VERSION,
    QUANTIZATION_FORMATS,
)

DATA = BACKEND.parent / "frontend" / "src" / "data"
TARGET = DATA / "quantization.json"
DEFAULTS_TARGET = DATA / "methodologyDefaults.json"


def render() -> str:
    return json.dumps(list(QUANTIZATION_FORMATS), ensure_ascii=False, indent=2) + "\n"


def render_defaults() -> str:
    payload = {
        "version": CALIBRATION_VERSION,
        "fields": list(CALIBRATION_FIELDS),
        "profiles": CALIBRATION_PROFILES,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


if __name__ == "__main__":
    TARGET.write_text(render(), encoding="utf-8")
    DEFAULTS_TARGET.write_text(render_defaults(), encoding="utf-8")
    print(f"wrote {TARGET} and {DEFAULTS_TARGET}")
