"""Unit and integration tests for v0.2.0 deterministic FDM & mechanical verification gates."""

from __future__ import annotations

import math
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from cad_mcp_app.dfm_profiles import MAX_RULES_BYTES, list_profile_names, resolve_dfm_profile
from cad_mcp_app.verify_runner import _build_worker_env, run_verification_op


def test_dfm_profiles_builtin_yaml_and_nozzle_scaling(tmp_path: Path) -> None:
    names = list_profile_names()
    assert {"generic_fdm_04", "petg_hf", "tpu_68d", "tpu_95a", "pla", "pla_cf"} <= set(names)

    petg = resolve_dfm_profile("petg-hf")
    assert petg.name == "petg_hf"
    assert petg.min_wall_mm == 0.85
    assert petg.max_overhang_deg == 50.0

    # Nozzle override scales min_erosion_mm and min_wall_mm when not explicitly overridden
    petg_08 = resolve_dfm_profile("petg_hf", overrides={"nozzle_mm": 0.8})
    assert petg_08.nozzle_mm == 0.8
    assert petg_08.min_erosion_mm == pytest.approx(0.80, abs=1e-3)
    assert petg_08.min_wall_mm == pytest.approx(1.70, abs=1e-3)

    # Explicit YAML min_wall_mm wins over nozzle auto-scaling
    rules = tmp_path / "dfm_rules.yaml"
    rules.write_text(
        "defaults:\n"
        "  layer_height_mm: 0.16\n"
        "profiles:\n"
        "  petg_hf:\n"
        "    min_wall_mm: 1.05\n"
        "    max_overhang_deg: 45.0\n",
        encoding="utf-8",
    )
    overridden = resolve_dfm_profile("petg_hf", rules_path=rules, overrides={"nozzle_mm": 0.6})
    assert overridden.layer_height_mm == 0.16
    assert overridden.min_wall_mm == 1.05
    assert overridden.min_erosion_mm == pytest.approx(0.60, abs=1e-3)
    assert overridden.max_overhang_deg == 45.0
    assert overridden.nozzle_mm == 0.6

    # Reject unknown profile and oversized rules file
    with pytest.raises(ValueError, match="Unknown DFM profile"):
        resolve_dfm_profile("unobtainium")

    huge_rules = tmp_path / "huge.yaml"
    huge_rules.write_bytes(b"a" * (MAX_RULES_BYTES + 16))
    with pytest.raises(ValueError, match="exceeding limit"):
        resolve_dfm_profile("petg_hf", rules_path=huge_rules)


def test_fdm_audit_passes_clean_part_stl_step_and_3mf(tmp_path: Path) -> None:
    b123d = pytest.importorskip("build123d")
    pytest.importorskip("trimesh")
    pytest.importorskip("shapely")
    from cad_mcp_app.dfm_audit import audit_fdm_printability_impl

    with b123d.BuildPart() as bp:
        b123d.Box(24, 24, 10, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        b123d.Cylinder(
            radius=3.0,
            height=12,
            align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
            mode=b123d.Mode.SUBTRACT,
        )

    stl_path = tmp_path / "clean_block.stl"
    step_path = tmp_path / "clean_block.step"
    threemf_path = tmp_path / "clean_block.3mf"
    b123d.export_stl(bp.part, str(stl_path))
    b123d.export_step(bp.part, str(step_path))
    mesher = b123d.Mesher()
    mesher.add_shape(bp.part)
    mesher.write(str(threemf_path))

    for part_path in (stl_path, step_path, threemf_path):
        res = audit_fdm_printability_impl(part_path, profile_name="petg_hf")
        assert res["status"] == "pass", f"{part_path.name} unexpectedly failed: {res}"
        m = res["metrics"]
        assert m["watertight"] is True
        assert m["body_count"] == 1
        assert m["floating_island_count"] == 0
        assert m["worst_overhang_deg"] <= 5.0
        assert m["min_hole_wall_mm"] is not None and m["min_hole_wall_mm"] >= 8.5

    # Thick solid with custom min_wall_mm > 3.0 must NOT false-positive THIN_LOCAL_WALL
    thick_res = audit_fdm_printability_impl(stl_path, profile_name="petg_hf", min_wall_mm=4.0)
    assert thick_res["status"] == "pass", thick_res
    assert thick_res["metrics"]["min_local_wall_is_lower_bound"] is True
    assert thick_res["metrics"]["min_local_wall_mm"] >= 4.5


def test_fdm_audit_catches_overhang_floating_island_thin_hole_and_attached_fin(tmp_path: Path) -> None:
    b123d = pytest.importorskip("build123d")
    pytest.importorskip("trimesh")
    pytest.importorskip("shapely")
    from cad_mcp_app.dfm_audit import audit_fdm_printability_impl

    # 1. 90-deg T-overhang cantilever (unprintable without supports)
    with b123d.BuildPart() as bp_ov:
        b123d.Box(8, 8, 6, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((0, 0, 6)):
            b123d.Box(26, 8, 3, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    ov_stl = tmp_path / "overhang.stl"
    b123d.export_stl(bp_ov.part, str(ov_stl))
    ov_res = audit_fdm_printability_impl(ov_stl, profile_name="petg_hf")
    ov_codes = {f["code"] for f in ov_res["findings"]}
    assert ov_res["status"] == "fail"
    assert "OVERHANG_EXCEEDS_LIMIT" in ov_codes

    # 2. Disconnected floating island above base
    base = b123d.Box(14, 14, 3, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    floater = b123d.Box(6, 6, 3, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN)).moved(
        b123d.Location((0, 0, 6))
    )
    comp = b123d.Compound(children=[base, floater])
    flt_stl = tmp_path / "floating.stl"
    b123d.export_stl(comp, str(flt_stl))
    flt_res = audit_fdm_printability_impl(flt_stl, profile_name="petg_hf")
    flt_codes = {f["code"] for f in flt_res["findings"]}
    assert flt_res["status"] == "fail"
    assert "FLOATING_ISLAND" in flt_codes
    assert "MULTIPLE_DISCONNECTED_BODIES" in flt_codes

    # 3. Thin hole wall (0.50 mm < 0.85 mm PETG HF min_wall_mm)
    with b123d.BuildPart() as bp_thin:
        b123d.Box(20, 20, 6, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((6.5, 0, 0)):
            b123d.Cylinder(
                radius=3.0,
                height=8,
                align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
                mode=b123d.Mode.SUBTRACT,
            )
    thin_stl = tmp_path / "thin_wall.stl"
    b123d.export_stl(bp_thin.part, str(thin_stl))
    thin_res = audit_fdm_printability_impl(thin_stl, profile_name="petg_hf")
    thin_codes = {f["code"] for f in thin_res["findings"]}
    assert thin_res["status"] == "fail"
    assert "THIN_HOLE_WALL" in thin_codes
    assert 0.40 <= thin_res["metrics"]["min_hole_wall_mm"] <= 0.60

    # 4. Thin attached fin (0.30 mm wide on 20x20 block) caught by mitre morphological opening
    with b123d.BuildPart() as bp_fin:
        b123d.Box(20, 20, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((12.0, 0, 0)):
            b123d.Box(4.0, 0.30, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    fin_stl = tmp_path / "thin_fin.stl"
    b123d.export_stl(bp_fin.part, str(fin_stl))
    fin_res = audit_fdm_printability_impl(fin_stl, profile_name="petg_hf")
    assert fin_res["status"] == "fail"
    assert "THIN_FEATURE_BELOW_NOZZLE_WIDTH" in {f["code"] for f in fin_res["findings"]}

    # 5. 0.65 mm attached rib passes 0.40 mm nozzle erosion but FAILS 0.80 mm nozzle override
    with b123d.BuildPart() as bp_rib:
        b123d.Box(20, 20, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((12.0, 0, 0)):
            b123d.Box(4.0, 0.65, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    rib_stl = tmp_path / "rib_065.stl"
    b123d.export_stl(bp_rib.part, str(rib_stl))
    res_04 = audit_fdm_printability_impl(rib_stl, profile_name="petg_hf", nozzle_mm=0.4)
    res_08 = audit_fdm_printability_impl(rib_stl, profile_name="petg_hf", nozzle_mm=0.8)
    assert "THIN_FEATURE_BELOW_NOZZLE_WIDTH" not in {f["code"] for f in res_04["findings"]}
    assert "THIN_FEATURE_BELOW_NOZZLE_WIDTH" in {f["code"] for f in res_08["findings"]}


def test_fdm_audit_bridge_classification_and_layer_cap_and_top_layer(tmp_path: Path) -> None:
    b123d = pytest.importorskip("build123d")
    pytest.importorskip("trimesh")
    pytest.importorskip("shapely")
    from cad_mcp_app.dfm_audit import audit_fdm_printability_impl

    # 1. Anchored short bridge (5.0 mm span < 8.0 mm PETG HF max_bridge_span_mm) -> WARN, NOT fail!
    with b123d.BuildPart() as bp_short_br:
        with b123d.Locations((-5.5, 0, 0), (5.5, 0, 0)):
            b123d.Box(6, 10, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((0, 0, 4)):
            b123d.Box(17, 10, 2, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    short_br = tmp_path / "short_bridge.stl"
    b123d.export_stl(bp_short_br.part, str(short_br))
    sb_res = audit_fdm_printability_impl(short_br, profile_name="petg_hf")
    sb_codes = {f["code"] for f in sb_res["findings"]}
    assert sb_res["status"] == "warn", sb_res
    assert "BRIDGE_WITHIN_LIMIT" in sb_codes
    assert "OVERHANG_EXCEEDS_LIMIT" not in sb_codes
    assert "BRIDGE_SPAN_EXCEEDS_LIMIT" not in sb_codes
    assert 4.0 <= sb_res["metrics"]["worst_bridge_span_mm"] <= 5.5

    # 2. Anchored wide bridge (14.0 mm span > 8.0 mm PETG HF max_bridge_span_mm) -> FAIL
    with b123d.BuildPart() as bp_wide_br:
        with b123d.Locations((-10.0, 0, 0), (10.0, 0, 0)):
            b123d.Box(6, 10, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((0, 0, 4)):
            b123d.Box(26, 10, 2, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    wide_br = tmp_path / "wide_bridge.stl"
    b123d.export_stl(bp_wide_br.part, str(wide_br))
    wb_res = audit_fdm_printability_impl(wide_br, profile_name="petg_hf")
    assert wb_res["status"] == "fail", wb_res
    assert "BRIDGE_SPAN_EXCEEDS_LIMIT" in {f["code"] for f in wb_res["findings"]}
    assert wb_res["metrics"]["worst_bridge_span_mm"] >= 12.0

    # 3. Non-integral heights: both < 0.05*dz (4.005 mm -> 21 layers) and 0.15 mm top overhangs caught!
    for lip_h, expected_layers in ((0.005, 21), (0.08, 21), (0.15, 21)):
        with b123d.BuildPart() as bp_top:
            b123d.Box(10, 10, 4.0, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
            with b123d.Locations((0, 0, 4.0)):
                b123d.Box(
                    24, 10, lip_h, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN)
                )
        top_stl = tmp_path / f"non_integral_top_{lip_h}.stl"
        b123d.export_stl(bp_top.part, str(top_stl))
        top_res = audit_fdm_printability_impl(top_stl, profile_name="petg_hf", layer_height_mm=0.20)
        assert top_res["metrics"]["layers_audited"] == expected_layers
        assert top_res["status"] == "fail", top_res
        assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in top_res["findings"]}

    # 4. Coplanar horizontal step at Z = 1.50 mm (exact odd multiple of dz/2 = 0.10 mm) must slice cleanly
    with b123d.BuildPart() as bp_step:
        b123d.Box(16, 16, 1.5, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((0, 0, 1.5)):
            b123d.Box(10, 10, 2.5, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    step_stl = tmp_path / "step_150.stl"
    b123d.export_stl(bp_step.part, str(step_stl))
    step_res = audit_fdm_printability_impl(step_stl, profile_name="petg_hf", layer_height_mm=0.20)
    assert step_res["status"] == "pass", step_res
    assert "EMPTY_LAYER_SLICES" not in {f["code"] for f in step_res["findings"]}

    # 5. Layer cap must reject explicitly instead of silently decimating layers
    with pytest.raises(ValueError, match="exceeding max_layers"):
        audit_fdm_printability_impl(short_br, profile_name="petg_hf", layer_height_mm=0.20, max_layers=10)

    # 6. Regression OpenAI R4-03 & R5-02: Nominal 256.2 mm float32 STL -> 1281 layers (no ghost 1282nd),
    # AND 4.005 mm top-lip STL translated to Z = 10000.0 mm -> still 21 layers + OVERHANG_EXCEEDS_LIMIT!
    trimesh_mod = pytest.importorskip("trimesh")
    tall_box = trimesh_mod.creation.box(extents=[10.0, 10.0, 256.2])
    tall_box.apply_translation([0.0, 0.0, 128.1])
    tall_stl = tmp_path / "tall_256_2.stl"
    tall_box.export(str(tall_stl))
    tall_res = audit_fdm_printability_impl(
        tall_stl, profile_name="petg_hf", layer_height_mm=0.20, check_support_free=False
    )
    assert tall_res["metrics"]["layers_audited"] == 1281, tall_res["metrics"]

    with b123d.BuildPart() as bp_high_z:
        with b123d.Locations((0, 0, 10000.0)):
            b123d.Box(10, 10, 4.0, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((0, 0, 10004.0)):
            b123d.Box(24, 10, 0.005, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    high_z_stl = tmp_path / "high_z_4005.stl"
    b123d.export_stl(bp_high_z.part, str(high_z_stl))
    high_z_res = audit_fdm_printability_impl(high_z_stl, profile_name="petg_hf", layer_height_mm=0.20)
    assert high_z_res["metrics"]["layers_audited"] == 21, high_z_res["metrics"]
    assert high_z_res["status"] == "fail", high_z_res
    assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in high_z_res["findings"]}


def test_fdm_audit_cantilever_regressions_and_041_rib_warn_only(tmp_path: Path) -> None:
    b123d = pytest.importorskip("build123d")
    pytest.importorskip("trimesh")
    pytest.importorskip("shapely")
    from cad_mcp_app.dfm_audit import audit_fdm_printability_impl

    # 1. Regression OpenAI R1-06: Two same-side rear posts + projecting 3 mm front shelf -> MUST FAIL cantilever!
    with b123d.BuildPart() as bp_shelf:
        with b123d.Locations((-5.0, 0, 0), (5.0, 0, 0)):
            b123d.Box(4, 4, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((0, 1.5, 4)):
            # Rear edge aligned with posts (Y=-2..+5 -> projects 3.0 mm forward as a free cantilever!)
            b123d.Box(14, 7, 2, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    shelf_stl = tmp_path / "two_post_shelf.stl"
    b123d.export_stl(bp_shelf.part, str(shelf_stl))
    shelf_res = audit_fdm_printability_impl(shelf_stl, profile_name="petg_hf")
    assert shelf_res["status"] == "fail", shelf_res
    assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in shelf_res["findings"]}

    # 2. Regression Claude R2-01: 17x14 plate overhanging two 6x10 towers laterally in Y -> MUST FAIL cantilever!
    with b123d.BuildPart() as bp_flange:
        with b123d.Locations((-5.5, 0, 0), (5.5, 0, 0)):
            b123d.Box(6, 10, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((0, 0, 4)):
            b123d.Box(17, 14, 2, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    flange_stl = tmp_path / "two_tower_flange.stl"
    b123d.export_stl(bp_flange.part, str(flange_stl))
    flange_res = audit_fdm_printability_impl(flange_stl, profile_name="petg_hf")
    assert flange_res["status"] == "fail", flange_res
    assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in flange_res["findings"]}

    # 3. Regression Claude R2-02: 55-deg flared cone against 50-deg limit -> MUST FAIL cantilever (not bridge)!
    h_cone = 6.0
    r_bot = 6.0
    r_top = r_bot + h_cone * math.tan(math.radians(55.0))
    cone = b123d.Cone(
        bottom_radius=r_bot,
        top_radius=r_top,
        height=h_cone,
        align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
    )
    cone_stl = tmp_path / "flare_55deg.stl"
    b123d.export_stl(cone, str(cone_stl))
    cone_res = audit_fdm_printability_impl(cone_stl, profile_name="petg_hf", max_overhang_deg=50.0)
    assert cone_res["status"] == "fail", cone_res
    assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in cone_res["findings"]}

    # 4. Regression OpenAI R1-05: 0.41 mm rib with 0.40 mm nozzle -> warns THIN_LOCAL_WALL without failing!
    with b123d.BuildPart() as bp_rib41:
        b123d.Box(20, 20, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((12.0, 0, 0)):
            b123d.Box(4.0, 0.41, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    rib41_stl = tmp_path / "rib_041.stl"
    b123d.export_stl(bp_rib41.part, str(rib41_stl))
    rib41_res = audit_fdm_printability_impl(rib41_stl, profile_name="generic_fdm_04", nozzle_mm=0.40)
    codes_sev = {f["code"]: f["severity"] for f in rib41_res["findings"]}
    assert "THIN_FEATURE_BELOW_NOZZLE_WIDTH" not in codes_sev
    assert codes_sev.get("THIN_LOCAL_WALL") == "warn"
    assert rib41_res["status"] == "warn", rib41_res

    # 5. Regression OpenAI/Claude R3-01a: Partial 3 mm inward snap ledge on ONE inner wall of a hollow box
    with b123d.BuildPart() as bp_in_ledge:
        b123d.Box(24, 24, 8, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        b123d.Box(
            18,
            18,
            10,
            align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
            mode=b123d.Mode.SUBTRACT,
        )
        # Inner wall is at X = -9; add a 3 mm inward ledge (X in [-9, -6], Y in [-2.5, +2.5]) at Z=4..6
        with b123d.Locations((-7.5, 0, 4)):
            b123d.Box(3.0, 5.0, 2.0, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    in_ledge_stl = tmp_path / "interior_ledge.stl"
    b123d.export_stl(bp_in_ledge.part, str(in_ledge_stl))
    in_ledge_res = audit_fdm_printability_impl(in_ledge_stl, profile_name="petg_hf")
    assert in_ledge_res["status"] == "fail", in_ledge_res
    assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in in_ledge_res["findings"]}

    # 6. Regression Claude R3-01b: 55-deg inward-closing cone inside a small bore (R=4 -> R=1.5) -> MUST FAIL!
    h_in = 1.75
    r_in_bot = 4.0
    r_in_top = r_in_bot - h_in * math.tan(math.radians(55.0))  # ~1.50 mm open central hole
    with b123d.BuildPart() as bp_in_cone:
        b123d.Cylinder(
            radius=8.0,
            height=4.0 + h_in,
            align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
        )
        b123d.Cylinder(
            radius=r_in_bot,
            height=4.0,
            align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
            mode=b123d.Mode.SUBTRACT,
        )
        with b123d.Locations((0, 0, 4.0)):
            b123d.Cone(
                bottom_radius=r_in_bot,
                top_radius=r_in_top,
                height=h_in,
                align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
                mode=b123d.Mode.SUBTRACT,
            )
    in_cone_stl = tmp_path / "interior_cone_55deg.stl"
    b123d.export_stl(bp_in_cone.part, str(in_cone_stl))
    in_cone_res = audit_fdm_printability_impl(in_cone_stl, profile_name="petg_hf", max_overhang_deg=50.0)
    assert in_cone_res["status"] == "fail", in_cone_res
    assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in in_cone_res["findings"]}

    # 7. Regression OpenAI R3-01c: Fully closed roof over an enclosed Ø6 mm bore -> BRIDGE_WITHIN_LIMIT (warn)!
    with b123d.BuildPart() as bp_roof:
        b123d.Box(20, 20, 6, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        b123d.Cylinder(
            radius=3.0,
            height=4.0,
            align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
            mode=b123d.Mode.SUBTRACT,
        )
    roof_stl = tmp_path / "closed_bore_roof.stl"
    b123d.export_stl(bp_roof.part, str(roof_stl))
    roof_res = audit_fdm_printability_impl(roof_stl, profile_name="petg_hf")
    roof_codes = {f["code"] for f in roof_res["findings"]}
    assert roof_res["status"] == "warn", roof_res
    assert "BRIDGE_WITHIN_LIMIT" in roof_codes
    assert "OVERHANG_EXCEEDS_LIMIT" not in roof_codes

    # 8. Regression OpenAI R3-02: Two-tower lateral lip (0.35 mm, between 1x and 2x max_step_allowed=0.238 mm)
    with b123d.BuildPart() as bp_lip035:
        with b123d.Locations((-5.5, 0, 0), (5.5, 0, 0)):
            b123d.Box(6, 10, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        with b123d.Locations((0, 0, 4)):
            # Y width = 10.70 mm -> projects 0.35 mm laterally past Y=±5.0 (> 0.238 mm allowed step!)
            b123d.Box(17, 10.70, 2, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    lip035_stl = tmp_path / "two_tower_lip_035.stl"
    b123d.export_stl(bp_lip035.part, str(lip035_stl))
    lip035_res = audit_fdm_printability_impl(lip035_stl, profile_name="petg_hf", layer_height_mm=0.20)
    assert lip035_res["status"] == "fail", lip035_res
    assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in lip035_res["findings"]}

    # 9. Regression OpenAI/Claude R4-01a: Subtle 0.26 mm inward ledge (only 0.022 mm over 0.238 mm allowance!)
    with b123d.BuildPart() as bp_ledge026:
        b123d.Box(24, 24, 8, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        b123d.Box(
            18,
            18,
            10,
            align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
            mode=b123d.Mode.SUBTRACT,
        )
        # Inner wall at X = -9; 0.26 mm inward ledge -> X in [-9.0, -8.74], Y in [-4, +4] at Z=4..6
        with b123d.Locations((-8.87, 0, 4)):
            b123d.Box(0.26, 8.0, 2.0, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
    ledge026_stl = tmp_path / "interior_ledge_026.stl"
    b123d.export_stl(bp_ledge026.part, str(ledge026_stl))
    ledge026_res = audit_fdm_printability_impl(ledge026_stl, profile_name="petg_hf", layer_height_mm=0.20)
    assert ledge026_res["status"] == "fail", ledge026_res
    assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in ledge026_res["findings"]}

    # 10. Regression OpenAI/Claude R4-01b: 52-deg inward cone at dz=0.20 AND 55-deg inward cone at dz=0.10 -> MUST FAIL!
    h_in52 = 1.8
    r_in52_bot = 4.0
    r_in52_top = r_in52_bot - h_in52 * math.tan(math.radians(52.0))
    with b123d.BuildPart() as bp_in_cone52:
        b123d.Cylinder(
            radius=8.0,
            height=4.0 + h_in52,
            align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
        )
        b123d.Cylinder(
            radius=r_in52_bot,
            height=4.0,
            align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
            mode=b123d.Mode.SUBTRACT,
        )
        with b123d.Locations((0, 0, 4.0)):
            b123d.Cone(
                bottom_radius=r_in52_bot,
                top_radius=r_in52_top,
                height=h_in52,
                align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
                mode=b123d.Mode.SUBTRACT,
            )
    in_cone52_stl = tmp_path / "interior_cone_52deg.stl"
    b123d.export_stl(bp_in_cone52.part, str(in_cone52_stl))
    in_cone52_res = audit_fdm_printability_impl(
        in_cone52_stl, profile_name="petg_hf", layer_height_mm=0.20, max_overhang_deg=50.0
    )
    assert in_cone52_res["status"] == "fail", in_cone52_res
    assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in in_cone52_res["findings"]}

    in_cone55_dz010_res = audit_fdm_printability_impl(
        in_cone_stl, profile_name="petg_hf", layer_height_mm=0.10, max_overhang_deg=50.0
    )
    assert in_cone55_dz010_res["status"] == "fail", in_cone55_dz010_res
    assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in in_cone55_dz010_res["findings"]}

    # 11. Regression OpenAI R5-01/R6-01 & Claude R6-01: Cantilever shelf anchored on tower A stopping
    # 0.26 mm OR 0.28 mm short of tower B (both outside tight closed_zone=0.239 mm) -> MUST FAIL!
    for gap_mm in (0.26, 0.28):
        with b123d.BuildPart() as bp_nearmiss:
            with b123d.Locations((-5.5, 0, 0), (5.5, 0, 0)):
                # Tower A: X in [-8.5, -2.5], Tower B: X in [+2.5, +8.5]
                b123d.Box(6, 10, 4, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
            shelf_end = 2.5 - gap_mm
            shelf_w = shelf_end - (-8.5)
            shelf_cx = 0.5 * (-8.5 + shelf_end)
            with b123d.Locations((shelf_cx, 0, 4)):
                b123d.Box(shelf_w, 10, 2, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        nearmiss_stl = tmp_path / f"nearmiss_shelf_{gap_mm}.stl"
        b123d.export_stl(bp_nearmiss.part, str(nearmiss_stl))
        nearmiss_res = audit_fdm_printability_impl(nearmiss_stl, profile_name="petg_hf", layer_height_mm=0.20)
        assert nearmiss_res["status"] == "fail", nearmiss_res
        assert "OVERHANG_EXCEEDS_LIMIT" in {f["code"] for f in nearmiss_res["findings"]}


def test_swept_interference_linear_rotational_coincident_and_crossing(tmp_path: Path) -> None:
    b123d = pytest.importorskip("build123d")
    pytest.importorskip("trimesh")
    from cad_mcp_app.dfm_audit import check_swept_interference_impl

    # Static housing with a 14x14 mm through-pocket centered at origin
    with b123d.BuildPart() as bp_hsg:
        b123d.Box(24, 24, 15, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN))
        b123d.Box(
            14,
            14,
            18,
            align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN),
            mode=b123d.Mode.SUBTRACT,
        )

    peg_clear = b123d.Box(
        10, 10, 10, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN)
    ).moved(b123d.Location((0, 0, 20)))
    peg_hit = peg_clear.moved(b123d.Location((6, 0, 0)))

    hsg_step, clear_step, hit_step = (
        tmp_path / "hsg.step",
        tmp_path / "clear.step",
        tmp_path / "hit.step",
    )
    hsg_stl, clear_stl, hit_stl = (
        tmp_path / "hsg.stl",
        tmp_path / "clear.stl",
        tmp_path / "hit.stl",
    )
    b123d.export_step(bp_hsg.part, str(hsg_step))
    b123d.export_step(peg_clear, str(clear_step))
    b123d.export_step(peg_hit, str(hit_step))
    b123d.export_stl(bp_hsg.part, str(hsg_stl))
    b123d.export_stl(peg_clear, str(clear_stl))
    b123d.export_stl(peg_hit, str(hit_stl))

    # STEP exact OCCT B-Rep certifies 2.0 mm clearance against 1.5 mm limit with 0.0 uncertainty
    ok_step = check_swept_interference_impl(
        moving_path=clear_step,
        static_paths=[hsg_step],
        motion_type="translate",
        axis="z",
        start=0.0,
        end=-20.0,
        steps=8,
        min_clearance_mm=1.5,
    )
    assert ok_step["engine"] == "occt_brep_sampled_poses"
    assert ok_step["status"] == "pass", ok_step
    assert ok_step["metrics"]["collision_steps"] == 0
    assert ok_step["metrics"]["worst_clearance_mm"] >= 1.8
    assert ok_step["metrics"]["clearance_uncertainty_mm"] == 0.0

    # STL mesh engine certifies 2.0 mm clearance vs 1.5 mm limit (tight min(r_m, r_s) covering radius ~0.34 mm)
    # and warns CLEARANCE_WITHIN_SAMPLING_UNCERTAINTY when margin falls inside the covering radius (1.85 mm).
    ok_stl = check_swept_interference_impl(
        moving_path=clear_stl,
        static_paths=[hsg_stl],
        motion_type="translate",
        axis="z",
        start=0.0,
        end=-20.0,
        steps=8,
        min_clearance_mm=1.5,
    )
    assert ok_stl["engine"] == "trimesh_sampled_proximity"
    assert ok_stl["status"] == "pass", ok_stl
    assert ok_stl["metrics"]["collision_steps"] == 0
    assert ok_stl["metrics"]["worst_clearance_mm"] >= 1.8

    warn_stl = check_swept_interference_impl(
        moving_path=clear_stl,
        static_paths=[hsg_stl],
        motion_type="translate",
        axis="z",
        start=0.0,
        end=-20.0,
        steps=8,
        min_clearance_mm=1.85,
    )
    assert warn_stl["status"] == "warn", warn_stl
    assert "CLEARANCE_WITHIN_SAMPLING_UNCERTAINTY" in {f["code"] for f in warn_stl["findings"]}

    for m_p, s_p in ((hit_step, hsg_step), (hit_stl, hsg_stl)):
        fail_res = check_swept_interference_impl(
            moving_path=m_p,
            static_paths=[s_p],
            motion_type="translate",
            axis="z",
            start=0.0,
            end=-20.0,
            steps=8,
        )
        assert fail_res["status"] == "fail"
        assert fail_res["metrics"]["collision_steps"] > 0
        assert fail_res["metrics"]["worst_clearance_mm"] == 0.0

    # Regression R1-02: Identical coincident watertight STL meshes MUST collide even at min_clearance_mm=0
    cube_a = tmp_path / "cube_a.stl"
    b123d.export_stl(b123d.Box(10, 10, 10), str(cube_a))
    coinc_res = check_swept_interference_impl(
        moving_path=cube_a,
        static_paths=[cube_a],
        motion_type="translate",
        axis="z",
        start=0.0,
        end=0.0,
        steps=1,
        min_clearance_mm=0.0,
    )
    assert coinc_res["status"] == "fail", coinc_res
    assert coinc_res["metrics"]["collision_steps"] == 2

    # Face-to-face touching solids (X in [-5, 5] vs [5, 15]) must NOT false-positive collide
    cube_adj = tmp_path / "cube_adj.stl"
    b123d.export_stl(b123d.Box(10, 10, 10).moved(b123d.Location((10, 0, 0))), str(cube_adj))
    touch_res = check_swept_interference_impl(
        moving_path=cube_a,
        static_paths=[cube_adj],
        motion_type="translate",
        axis="z",
        start=0.0,
        end=0.0,
        steps=1,
        min_clearance_mm=0.0,
    )
    assert touch_res["status"] == "pass", touch_res
    assert touch_res["metrics"]["collision_steps"] == 0

    # Crossing thin blades with ZERO vertices inside each other MUST collide
    blade_x = tmp_path / "blade_x.stl"
    blade_y = tmp_path / "blade_y.stl"
    b123d.export_stl(b123d.Box(20, 1.0, 2.0), str(blade_x))
    b123d.export_stl(b123d.Box(1.0, 20, 2.0), str(blade_y))
    cross_res = check_swept_interference_impl(
        moving_path=blade_x,
        static_paths=[blade_y],
        motion_type="translate",
        axis="z",
        start=0.0,
        end=0.0,
        steps=1,
        min_clearance_mm=0.0,
    )
    assert cross_res["status"] == "fail", cross_res
    assert cross_res["metrics"]["collision_steps"] > 0

    # Rotational cam/arm sweep into a stop post at (0, 9, 0)
    arm = b123d.Box(12, 3, 5, align=(b123d.Align.MIN, b123d.Align.CENTER, b123d.Align.MIN))
    post = b123d.Cylinder(
        radius=2.0, height=6, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN)
    ).moved(b123d.Location((0, 9, 0)))
    arm_step, post_step = tmp_path / "arm.step", tmp_path / "post.step"
    b123d.export_step(arm, str(arm_step))
    b123d.export_step(post, str(post_step))

    rot_fail = check_swept_interference_impl(
        moving_path=arm_step,
        static_paths=[post_step],
        motion_type="rotate",
        axis="z",
        start=0.0,
        end=90.0,
        steps=9,
        pivot_xy=(0.0, 0.0),
    )
    assert rot_fail["status"] == "fail"
    assert rot_fail["metrics"]["collision_steps"] > 0


def test_tolerance_stackup_mmc_pass_and_fail(tmp_path: Path) -> None:
    b123d = pytest.importorskip("build123d")
    pytest.importorskip("trimesh")
    from cad_mcp_app.dfm_audit import check_tolerance_stackup_impl

    cyl_ok = b123d.Cylinder(radius=8.0, height=20.0)
    ok_stl = tmp_path / "cyl_ok.stl"
    b123d.export_stl(cyl_ok, str(ok_stl))

    res_ok = check_tolerance_stackup_impl(
        part_path=ok_stl,
        target_bore_nominal_mm=16.80,
        target_bore_tol_mm=0.15,
        part_xy_tol_mm=0.10,
        min_clearance_mm=0.10,
        max_play_mm=1.20,
    )
    assert res_ok["status"] == "pass", res_ok
    assert 0.40 <= res_ok["endpoints"]["tightest_mmc_clearance_mm"] <= 0.50

    cyl_big = b123d.Cylinder(radius=8.30, height=20.0)
    big_stl = tmp_path / "cyl_big.stl"
    b123d.export_stl(cyl_big, str(big_stl))

    res_fail = check_tolerance_stackup_impl(
        part_path=big_stl,
        target_bore_nominal_mm=16.80,
        target_bore_tol_mm=0.15,
        part_xy_tol_mm=0.10,
        min_clearance_mm=0.10,
    )
    assert res_fail["status"] == "fail"
    assert any(f["code"] == "MMC_BORE_INTERFERENCE" for f in res_fail["findings"])

    # Reject NaN / non-finite numeric input
    with pytest.raises(ValueError, match="finite"):
        check_tolerance_stackup_impl(part_path=ok_stl, target_bore_nominal_mm=math.nan)


def test_input_and_resource_bounds_and_worker_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("trimesh")
    from cad_mcp_app.dfm_audit import (
        audit_fdm_printability_impl,
        check_swept_interference_impl,
        run_mechanical_verification_impl,
    )

    # 1. Reject unsupported .obj format (prevents mtllib side-reads)
    obj_file = tmp_path / "evil.obj"
    obj_file.write_text("mtllib /etc/passwd\nv 0 0 0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported CAD format"):
        audit_fdm_printability_impl(obj_file)

    # 2. Reject oversized .3mf zip bomb before trimesh.load
    bomb_3mf = tmp_path / "bomb.3mf"
    with zipfile.ZipFile(bomb_3mf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", b"A" * (2 * 1024 * 1024))
    monkeypatch.setenv("CAD_MCP_MAX_AUDIT_BYTES", str(512 * 1024))
    with pytest.raises(ValueError, match="expands to"):
        audit_fdm_printability_impl(bomb_3mf)
    monkeypatch.delenv("CAD_MCP_MAX_AUDIT_BYTES", raising=False)

    # 3. Reject >16 static_paths in both standalone and unified pipeline
    dummy = tmp_path / "dummy.stl"
    dummy.write_bytes(b"solid a\nendsolid a\n")
    with pytest.raises(ValueError, match="between 1 and 16"):
        check_swept_interference_impl(moving_path=dummy, static_paths=[dummy] * 17)
    with pytest.raises(ValueError, match="list of 1..16"):
        run_mechanical_verification_impl(
            parts=[],
            sweeps=[{"moving_path": str(dummy), "static_paths": [str(dummy)] * 17}],
        )

    # 4. Worker env allowlist strips bearer & HA supervisor tokens
    monkeypatch.setenv("CAD_MCP_BEARER_TOKEN", "secret-bearer")
    monkeypatch.setenv("SUPERVISOR_TOKEN", "secret-sup")
    monkeypatch.setenv("HASSIO_TOKEN", "secret-ha")
    monkeypatch.setenv("CAD_MCP_MAX_AUDIT_LAYERS", "1200")
    worker_env = _build_worker_env()
    assert "CAD_MCP_BEARER_TOKEN" not in worker_env
    assert "SUPERVISOR_TOKEN" not in worker_env
    assert "HASSIO_TOKEN" not in worker_env
    assert worker_env.get("CAD_MCP_MAX_AUDIT_LAYERS") == "1200"

    # 5. timeout_s=0 passes timeout=None; positive timeout_s=2 passes 2.0; stderr keeps tail!
    class _FakeProc:
        returncode = 0
        stdout = '__CAD_MCP_VERIFY_JSON__:{"ok": true}\n'
        stderr = ""

    class _FakeFailProc:
        returncode = 1
        stdout = ""
        stderr = ("NOISY_WARNING\n" * 200) + "ValueError: real_root_cause_at_tail"

    with patch("cad_mcp_app.verify_runner.subprocess.run", return_value=_FakeProc()) as mock_run:
        assert run_verification_op("noop", {}, timeout_s=0, memory_limit_mb=0) == {"ok": True}
        assert mock_run.call_args.kwargs["timeout"] is None
        assert run_verification_op("noop", {}, timeout_s=2, memory_limit_mb=0) == {"ok": True}
        assert mock_run.call_args.kwargs["timeout"] == 2.0

    with patch("cad_mcp_app.verify_runner.subprocess.run", return_value=_FakeFailProc()):
        with pytest.raises(RuntimeError, match="real_root_cause_at_tail"):
            run_verification_op("noop", {}, timeout_s=10, memory_limit_mb=0)


def test_gateway_import_does_not_load_verification_geometry_stack() -> None:
    """Regression OpenAI R2-01: importing server.py must not eagerly load trimesh/shapely/numpy."""
    import subprocess
    import sys

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, cad_mcp_app.server; "
                "loaded = [m for m in ('trimesh', 'shapely', 'numpy') if m in sys.modules]; "
                "assert not loaded, f'Unexpected heavy imports in parent gateway: {loaded}'"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_dense_mesh_crossing_no_edge_decimation_and_clearance_uncertainty(tmp_path: Path) -> None:
    """Regression OpenAI R1-02 & Claude R2-03: dense >12k-edge crossing caught + uncertainty warning."""
    trimesh = pytest.importorskip("trimesh")
    from cad_mcp_app.dfm_audit import check_swept_interference_impl

    # Create a dense >12k-edge mesh (>6000 overlapping edges) crossed by a thin perpendicular blade
    dense_bar = trimesh.creation.box(extents=[20.0, 2.0, 2.0]).subdivide_to_size(max_edge=0.35)
    assert len(dense_bar.edges_unique) > 12_000
    thin_blade = trimesh.creation.box(extents=[0.5, 20.0, 0.5])
    bar_stl = tmp_path / "dense_bar.stl"
    blade_stl = tmp_path / "thin_blade.stl"
    dense_bar.export(str(bar_stl))
    thin_blade.export(str(blade_stl))

    dense_res = check_swept_interference_impl(
        moving_path=bar_stl,
        static_paths=[blade_stl],
        motion_type="translate",
        axis="z",
        start=0.0,
        end=0.0,
        steps=1,
        min_clearance_mm=0.0,
    )
    assert dense_res["status"] == "fail", dense_res
    assert dense_res["metrics"]["collision_steps"] == 2

    # Large flat boxes separated by 1.0 mm with min_clearance_mm=0.95 -> within sampling uncertainty warn
    big_a = trimesh.creation.box(extents=[120.0, 120.0, 60.0])
    big_b = trimesh.creation.box(extents=[120.0, 120.0, 60.0])
    big_b.apply_translation([121.0, 0.0, 0.0])  # exact 1.0 mm gap
    big_a_stl = tmp_path / "big_a.stl"
    big_b_stl = tmp_path / "big_b.stl"
    big_a.export(str(big_a_stl))
    big_b.export(str(big_b_stl))

    unc_res = check_swept_interference_impl(
        moving_path=big_a_stl,
        static_paths=[big_b_stl],
        motion_type="translate",
        axis="z",
        start=0.0,
        end=0.0,
        steps=1,
        min_clearance_mm=0.95,
    )
    assert unc_res["metrics"]["clearance_uncertainty_mm"] > 0.5
    assert "CLEARANCE_WITHIN_SAMPLING_UNCERTAINTY" in {f["code"] for f in unc_res["findings"]}
    assert unc_res["status"] == "warn", unc_res

    # Regression OpenAI R3-03: Distant huge obstacle must NOT pollute a close small obstacle's uncertainty!
    small_a = trimesh.creation.box(extents=[6.0, 6.0, 6.0])
    small_b = trimesh.creation.box(extents=[6.0, 6.0, 6.0])
    small_b.apply_translation([8.0, 0.0, 0.0])  # exact 2.0 mm clearance
    far_giant = trimesh.creation.box(extents=[300.0, 300.0, 150.0])
    far_giant.apply_translation([500.0, 0.0, 0.0])  # 347 mm away
    sa_stl, sb_stl, fg_stl = (
        tmp_path / "small_a.stl",
        tmp_path / "small_b.stl",
        tmp_path / "far_giant.stl",
    )
    small_a.export(str(sa_stl))
    small_b.export(str(sb_stl))
    far_giant.export(str(fg_stl))

    multi_res = check_swept_interference_impl(
        moving_path=sa_stl,
        static_paths=[sb_stl, fg_stl],
        motion_type="translate",
        axis="z",
        start=0.0,
        end=0.0,
        steps=1,
        min_clearance_mm=1.0,
    )
    assert multi_res["status"] == "pass", multi_res
    assert "CLEARANCE_WITHIN_SAMPLING_UNCERTAINTY" not in {f["code"] for f in multi_res["findings"]}

    # Regression OpenAI R4-02: Elongated 100x1x1 bar whose closest approach occurs along its long mid-face
    # against a small pin at true clearance 0.40 mm (< min_clearance_mm=0.50 mm) MUST NOT return pass!
    long_bar = trimesh.creation.box(extents=[100.0, 1.0, 1.0])
    mid_pin = trimesh.creation.box(extents=[0.5, 0.5, 0.5])
    mid_pin.apply_translation([0.0, 1.15, 0.0])  # bar Y max = 0.5, pin Y min = 0.90 -> true gap = 0.40 mm!
    long_stl, pin_stl = tmp_path / "long_bar.stl", tmp_path / "mid_pin.stl"
    long_bar.export(str(long_stl))
    mid_pin.export(str(pin_stl))

    long_res = check_swept_interference_impl(
        moving_path=long_stl,
        static_paths=[pin_stl],
        motion_type="translate",
        axis="z",
        start=0.0,
        end=0.0,
        steps=1,
        min_clearance_mm=0.50,
    )
    assert long_res["status"] == "fail", long_res
    assert "SWEPT_CLEARANCE_BELOW_MIN" in {f["code"] for f in long_res["findings"]}
    assert long_res["metrics"]["worst_clearance_mm"] <= 0.45

    # Regression OpenAI R6-02 / Gemini/Claude R6-NIT: Mixed STEP + native STL keeps STEP chord error
    # additive OUTSIDE min(r_stl, r_step) so a small finely-meshed STL cannot hide STEP deflection!
    b123d = pytest.importorskip("build123d")
    tiny_stl_mesh = trimesh.creation.box(extents=[0.4, 0.4, 0.4]).subdivide_to_size(max_edge=0.10)
    tiny_stl = tmp_path / "tiny_fine.stl"
    tiny_stl_mesh.export(str(tiny_stl))
    # Large STEP box (diag ~250 mm -> linear_deflection ~0.125 mm) placed 1.00 mm away along +X
    step_block = b123d.Box(200.0, 100.0, 100.0).moved(b123d.Location((101.20, 0.0, 0.0)))
    big_step = tmp_path / "big_obs.step"
    b123d.export_step(step_block, str(big_step))

    # True gap = 1.00 mm; tiny_stl covering radius <= 0.06 mm; STEP chord_err ~0.122 mm -> total unc ~0.18 mm!
    # At min_clearance_mm = 0.90 mm (margin 0.10 mm > 0.06 mm STL radius, but < 0.18 mm combined bound), MUST WARN!
    mixed_res = check_swept_interference_impl(
        moving_path=tiny_stl,
        static_paths=[big_step],
        motion_type="translate",
        axis="z",
        start=0.0,
        end=0.0,
        steps=1,
        min_clearance_mm=0.90,
    )
    assert mixed_res["metrics"]["clearance_uncertainty_mm"] >= 0.14, mixed_res["metrics"]
    assert mixed_res["status"] == "warn", mixed_res
    assert "CLEARANCE_WITHIN_SAMPLING_UNCERTAINTY" in {f["code"] for f in mixed_res["findings"]}


def test_verify_runner_subprocess_unified_pipeline(tmp_path: Path) -> None:
    b123d = pytest.importorskip("build123d")
    pytest.importorskip("trimesh")
    pytest.importorskip("shapely")

    cyl = b123d.Cylinder(
        radius=8.0, height=12.0, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN)
    )
    cyl_stl = tmp_path / "carrier.stl"
    b123d.export_stl(cyl, str(cyl_stl))

    result = run_verification_op(
        "run_mechanical_verification",
        {
            "parts": [{"path": str(cyl_stl), "profile": "petg_hf"}],
            "default_profile": "petg_hf",
            "bore_checks": [
                {
                    "part_path": str(cyl_stl),
                    "target_bore_nominal_mm": 16.80,
                    "target_bore_tol_mm": 0.15,
                    "min_clearance_mm": 0.10,
                    "max_play_mm": 1.20,
                }
            ],
        },
        timeout_s=60,
        memory_limit_mb=0,
    )
    assert result["pipeline"] == "mechanical_verification"
    assert result["status"] == "pass", result
    assert result["summary"]["parts_checked"] == 1
    assert result["summary"]["bore_checks"] == 1
    assert result["summary"]["fail_count"] == 0


def test_occt_step_compound_rotation_around_non_origin_pivot(tmp_path: Path) -> None:
    """Regression: STEP single-solid and multi-solid Compounds rotated around a non-origin pivot
    must not drop Compound.location during OCCT intersect() (build123d TopLoc_Location bug)."""
    b123d = pytest.importorskip("build123d")
    from cad_mcp_app.dfm_audit import check_swept_interference_impl

    pivot = (-3.0, -0.5)
    # 1. Single-solid Compound: cam cylinder + lobe centered at pivot, inside a matching bore with +0.5 mm clearance
    lobe = (
        b123d.Cylinder(radius=2.0, height=6.0)
        + b123d.Box(3.0, 1.2, 6.0).translate((1.5, 0.0, 0.0))
    ).translate((pivot[0], pivot[1], 3.0))
    housing = (
        b123d.Box(14.0, 14.0, 6.0).translate((pivot[0], pivot[1], 3.0))
        - b123d.Cylinder(radius=3.8, height=8.0).translate((pivot[0], pivot[1], 3.0))
    )
    single_cmp_step = tmp_path / "single_cmp.step"
    housing_step = tmp_path / "housing_bore.step"
    b123d.export_step(b123d.Compound(children=[lobe]), str(single_cmp_step))
    b123d.export_step(housing, str(housing_step))

    res_single = check_swept_interference_impl(
        moving_path=single_cmp_step,
        static_paths=[housing_step],
        motion_type="rotate",
        axis="z",
        start=0.0,
        end=-90.0,
        steps=9,
        pivot_xy=pivot,
        min_clearance_mm=0.2,
    )
    assert res_single["engine"] == "occt_brep_sampled_poses"
    assert res_single["status"] == "pass", res_single
    assert res_single["metrics"]["collision_steps"] == 0
    assert res_single["metrics"]["max_intersection_volume_mm3"] == 0.0
    assert res_single["metrics"]["worst_clearance_mm"] >= 0.45

    # 2. Multi-solid Compound rotated around a non-origin pivot: exact clearance and zero false collision
    pin_a = b123d.Cylinder(radius=1.0, height=4.0).translate((pivot[0] + 1.5, pivot[1], 2.0))
    pin_b = b123d.Cylinder(radius=0.8, height=4.0).translate((pivot[0] - 1.5, pivot[1], 2.0))
    multi_cmp_step = tmp_path / "multi_cmp.step"
    b123d.export_step(b123d.Compound(children=[pin_a, pin_b]), str(multi_cmp_step))

    res_multi = check_swept_interference_impl(
        moving_path=multi_cmp_step,
        static_paths=[housing_step],
        motion_type="rotate",
        axis="z",
        start=0.0,
        end=-75.0,
        steps=5,
        pivot_xy=pivot,
        min_clearance_mm=0.5,
    )
    assert res_multi["status"] == "pass", res_multi
    assert res_multi["metrics"]["collision_steps"] == 0
    assert res_multi["metrics"]["worst_clearance_mm"] >= 1.20

