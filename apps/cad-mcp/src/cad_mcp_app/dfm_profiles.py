"""Deterministic FDM material & printer DFM verification profiles."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

MAX_RULES_BYTES = 256 * 1024  # 256 KiB cap for dfm_rules.yaml
MAX_STATIC_OBSTACLES = 16  # Shared lightweight constant (avoids importing trimesh/shapely in server.py)


class DfmProfile(BaseModel):
    """Physical printability and dimensional constraints for an FDM material profile."""

    name: str
    nozzle_mm: float = Field(default=0.40, gt=0.1, le=2.0)
    layer_height_mm: float = Field(default=0.20, gt=0.04, le=1.0)
    min_wall_mm: float = Field(default=0.80, gt=0.2, le=10.0)
    min_erosion_mm: float = Field(default=0.40, gt=0.1, le=5.0)
    max_overhang_deg: float = Field(default=50.0, gt=5.0, le=85.0)
    max_bridge_span_mm: float = Field(default=10.0, ge=0.0, le=100.0)
    max_unsupported_area_mm2: float = Field(default=0.05, ge=0.0, le=500.0)
    min_clearance_mm: float = Field(default=0.20, ge=0.0, le=5.0)
    min_bed_contact_mm2: float = Field(default=12.0, ge=0.0, le=10000.0)
    part_xy_tol_mm: float = Field(default=0.10, ge=0.0, le=2.0)

    def max_layer_stepout_mm(self) -> float:
        """Return maximum horizontal overhang step-out per layer derived from max_overhang_deg."""
        return float(self.layer_height_mm * math.tan(math.radians(self.max_overhang_deg)))


BUILTIN_PROFILES: dict[str, DfmProfile] = {
    "generic_fdm_04": DfmProfile(
        name="generic_fdm_04",
        nozzle_mm=0.40,
        layer_height_mm=0.20,
        min_wall_mm=0.80,
        min_erosion_mm=0.40,
        max_overhang_deg=50.0,
        max_bridge_span_mm=10.0,
        max_unsupported_area_mm2=0.05,
        min_clearance_mm=0.20,
        min_bed_contact_mm2=12.0,
        part_xy_tol_mm=0.10,
    ),
    "pla": DfmProfile(
        name="pla",
        nozzle_mm=0.40,
        layer_height_mm=0.20,
        min_wall_mm=0.80,
        min_erosion_mm=0.40,
        max_overhang_deg=55.0,
        max_bridge_span_mm=15.0,
        max_unsupported_area_mm2=0.05,
        min_clearance_mm=0.18,
        min_bed_contact_mm2=12.0,
        part_xy_tol_mm=0.08,
    ),
    "pla_matte": DfmProfile(
        name="pla_matte",
        nozzle_mm=0.40,
        layer_height_mm=0.20,
        min_wall_mm=0.80,
        min_erosion_mm=0.40,
        max_overhang_deg=52.0,
        max_bridge_span_mm=12.0,
        max_unsupported_area_mm2=0.05,
        min_clearance_mm=0.18,
        min_bed_contact_mm2=12.0,
        part_xy_tol_mm=0.09,
    ),
    "pla_cf": DfmProfile(
        name="pla_cf",
        nozzle_mm=0.40,
        layer_height_mm=0.20,
        min_wall_mm=1.00,
        min_erosion_mm=0.45,
        max_overhang_deg=50.0,
        max_bridge_span_mm=10.0,
        max_unsupported_area_mm2=0.05,
        min_clearance_mm=0.20,
        min_bed_contact_mm2=15.0,
        part_xy_tol_mm=0.10,
    ),
    "petg": DfmProfile(
        name="petg",
        nozzle_mm=0.40,
        layer_height_mm=0.20,
        min_wall_mm=0.85,
        min_erosion_mm=0.40,
        max_overhang_deg=50.0,
        max_bridge_span_mm=8.0,
        max_unsupported_area_mm2=0.05,
        min_clearance_mm=0.22,
        min_bed_contact_mm2=12.0,
        part_xy_tol_mm=0.10,
    ),
    "petg_hf": DfmProfile(
        name="petg_hf",
        nozzle_mm=0.40,
        layer_height_mm=0.20,
        min_wall_mm=0.85,
        min_erosion_mm=0.40,
        max_overhang_deg=50.0,
        max_bridge_span_mm=8.0,
        max_unsupported_area_mm2=0.05,
        min_clearance_mm=0.22,
        min_bed_contact_mm2=12.0,
        part_xy_tol_mm=0.10,
    ),
    "tpu_68d": DfmProfile(
        name="tpu_68d",
        nozzle_mm=0.40,
        layer_height_mm=0.20,
        min_wall_mm=0.80,
        min_erosion_mm=0.40,
        max_overhang_deg=45.0,
        max_bridge_span_mm=4.0,
        max_unsupported_area_mm2=0.04,
        min_clearance_mm=0.25,
        min_bed_contact_mm2=12.0,
        part_xy_tol_mm=0.12,
    ),
    "tpu_95a": DfmProfile(
        name="tpu_95a",
        nozzle_mm=0.40,
        layer_height_mm=0.20,
        min_wall_mm=1.00,
        min_erosion_mm=0.45,
        max_overhang_deg=40.0,
        max_bridge_span_mm=3.0,
        max_unsupported_area_mm2=0.03,
        min_clearance_mm=0.30,
        min_bed_contact_mm2=15.0,
        part_xy_tol_mm=0.15,
    ),
    "asa": DfmProfile(
        name="asa",
        nozzle_mm=0.40,
        layer_height_mm=0.20,
        min_wall_mm=0.90,
        min_erosion_mm=0.42,
        max_overhang_deg=48.0,
        max_bridge_span_mm=8.0,
        max_unsupported_area_mm2=0.05,
        min_clearance_mm=0.22,
        min_bed_contact_mm2=15.0,
        part_xy_tol_mm=0.12,
    ),
    "abs": DfmProfile(
        name="abs",
        nozzle_mm=0.40,
        layer_height_mm=0.20,
        min_wall_mm=0.90,
        min_erosion_mm=0.42,
        max_overhang_deg=48.0,
        max_bridge_span_mm=8.0,
        max_unsupported_area_mm2=0.05,
        min_clearance_mm=0.22,
        min_bed_contact_mm2=15.0,
        part_xy_tol_mm=0.12,
    ),
}


def list_profile_names() -> list[str]:
    """Return sorted built-in FDM DFM profile identifiers."""
    return sorted(BUILTIN_PROFILES.keys())


def _read_bounded_rules_yaml(rules_path: Path) -> dict[str, Any]:
    if not rules_path.is_file():
        raise ValueError(f"DFM rules file not found: {rules_path}")
    size = rules_path.stat().st_size
    if size > MAX_RULES_BYTES:
        raise ValueError(
            f"DFM rules file '{rules_path.name}' is {size} bytes, exceeding limit ({MAX_RULES_BYTES})."
        )
    with open(rules_path, "rb") as handle:
        raw_bytes = handle.read(MAX_RULES_BYTES + 1)
    if len(raw_bytes) > MAX_RULES_BYTES:
        raise ValueError(
            f"DFM rules file '{rules_path.name}' exceeds limit ({MAX_RULES_BYTES} bytes)."
        )
    raw_yaml = yaml.safe_load(raw_bytes.decode("utf-8"))
    if raw_yaml is None:
        return {}
    if not isinstance(raw_yaml, dict):
        raise ValueError(f"DFM rules file must contain a YAML mapping: {rules_path}")
    return raw_yaml


def resolve_dfm_profile(
    profile_name: str = "generic_fdm_04",
    rules_path: Path | None = None,
    overrides: dict[str, Any] | None = None,
) -> DfmProfile:
    """Resolve a DfmProfile from built-ins, optional bounded YAML rules file, and explicit overrides.

    When ``nozzle_mm`` is overridden without explicit ``min_erosion_mm`` / ``min_wall_mm`` overrides,
    the erosion and wall limits scale proportionally from the profile's baseline nozzle width.
    """
    key = profile_name.strip().lower().replace("-", "_") or "generic_fdm_04"
    if key not in BUILTIN_PROFILES:
        valid = ", ".join(list_profile_names())
        raise ValueError(f"Unknown DFM profile '{profile_name}'. Valid profiles: {valid}")

    base = BUILTIN_PROFILES[key]
    merged: dict[str, Any] = base.model_dump()
    explicit_keys: set[str] = set()

    if rules_path is not None:
        raw_yaml = _read_bounded_rules_yaml(rules_path)
        if isinstance(raw_yaml.get("defaults"), dict):
            for k, v in raw_yaml["defaults"].items():
                if k in merged and v is not None:
                    merged[k] = v
                    explicit_keys.add(k)
        profiles_block = raw_yaml.get("profiles")
        if isinstance(profiles_block, dict):
            prof_overrides = profiles_block.get(key) or profiles_block.get(profile_name)
            if isinstance(prof_overrides, dict):
                for k, v in prof_overrides.items():
                    if k in merged and v is not None:
                        merged[k] = v
                        explicit_keys.add(k)

    if overrides:
        for k, v in overrides.items():
            if k in merged and v is not None:
                merged[k] = v
                explicit_keys.add(k)

    # Validate finite numbers before scaling
    for k, v in merged.items():
        if isinstance(v, (int, float)) and not math.isfinite(float(v)):
            raise ValueError(f"DFM profile field '{k}' must be finite, got {v!r}.")

    # Derive effective erosion & minimum wall thickness from nozzle_mm when not explicitly set
    if "nozzle_mm" in explicit_keys:
        nozzle = float(merged["nozzle_mm"])
        if not math.isfinite(nozzle) or nozzle <= 0.1 or nozzle > 2.0:
            raise ValueError(f"nozzle_mm must be between 0.1 and 2.0, got {nozzle!r}.")
        scale = nozzle / base.nozzle_mm
        if "min_erosion_mm" not in explicit_keys:
            merged["min_erosion_mm"] = round(max(nozzle, base.min_erosion_mm * scale), 4)
        if "min_wall_mm" not in explicit_keys:
            merged["min_wall_mm"] = round(max(2.0 * nozzle, base.min_wall_mm * scale), 4)

    merged["name"] = key
    return DfmProfile.model_validate(merged)
