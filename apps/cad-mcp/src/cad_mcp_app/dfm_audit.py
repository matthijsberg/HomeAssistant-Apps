"""Deterministic mechanical & FDM DFM verification algorithms (trimesh + shapely + build123d)."""

from __future__ import annotations

import math
import os
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from scipy.spatial import cKDTree
from shapely.geometry import MultiPolygon, Point
from shapely.geometry import Polygon as ShapelyPolygon
from shapely.ops import unary_union

from .dfm_profiles import MAX_STATIC_OBSTACLES, DfmProfile, resolve_dfm_profile

DEFAULT_MAX_AUDIT_BYTES = 100 * 1024 * 1024  # 100 MiB
DEFAULT_MAX_AUDIT_TRIANGLES = 500_000
DEFAULT_MAX_AUDIT_LAYERS = 1500
DEFAULT_MAX_ARCHIVE_ENTRIES = 10_000

_STEP_EXTS = frozenset({".step", ".stp"})
_MESH_EXTS = frozenset({".stl", ".3mf"})


def _require_finite(value: Any, name: str) -> float:
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"Parameter '{name}' must be finite, got {value!r}.")
    return val


def _require_2d_pair(value: Any, name: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"Parameter '{name}' must be a 2-element [x, y] sequence.")
    return (_require_finite(value[0], f"{name}[0]"), _require_finite(value[1], f"{name}[1]"))


def _check_file_bounds(path: Path) -> None:
    if not path.is_file():
        raise ValueError(f"CAD file not found: {path}")
    max_bytes = int(os.environ.get("CAD_MCP_MAX_AUDIT_BYTES", DEFAULT_MAX_AUDIT_BYTES))
    size = path.stat().st_size
    if size > max_bytes:
        raise ValueError(
            f"CAD file '{path.name}' is {size} bytes, exceeding CAD_MCP_MAX_AUDIT_BYTES ({max_bytes})."
        )
    # Guard .3mf ZIP containers against zip-bomb expansion before loading into trimesh
    if path.suffix.lower() == ".3mf":
        max_entries = int(os.environ.get("CAD_MCP_MAX_ARCHIVE_ENTRIES", DEFAULT_MAX_ARCHIVE_ENTRIES))
        try:
            with zipfile.ZipFile(path, "r") as zf:
                infos = zf.infolist()
        except (OSError, zipfile.BadZipFile) as exc:
            raise ValueError(f"Invalid 3MF archive '{path.name}': {exc}") from exc
        if len(infos) > max_entries:
            raise ValueError(
                f"3MF archive '{path.name}' contains {len(infos)} entries, exceeding limit ({max_entries})."
            )
        expanded = sum(info.file_size for info in infos)
        if expanded > max_bytes:
            raise ValueError(
                f"3MF archive '{path.name}' expands to {expanded} bytes, exceeding "
                f"CAD_MCP_MAX_AUDIT_BYTES ({max_bytes})."
            )


def _normalize_occt_shape(shape: Any) -> Any:
    """
    Unwrap single-solid Compounds and flatten multi-solid Compounds to identity-location wrappers.
    Prevents build123d's Compound.rotate()/moved() + intersect() from dropping a non-identity
    Compound TopLoc_Location on STEP assemblies rotated around a non-origin pivot.
    """
    if hasattr(shape, "solids"):
        solids = list(shape.solids())
        if len(solids) == 1:
            return solids[0]
        if len(solids) > 1:
            from build123d import Compound

            return Compound(children=solids)
    return shape


def _transform_occt_shape(shape: Any, motion_key: str, ax_vec: tuple[float, float, float], occt_axis: Any, value: float) -> Any:
    """Transform an OCCT Solid or Compound per-solid so the outer wrapper keeps identity location."""
    from build123d import Compound, Location, Vector

    solids = list(shape.solids()) if hasattr(shape, "solids") else []
    targets = solids if solids else [shape]
    if motion_key == "translate":
        loc = Location(Vector(ax_vec[0] * value, ax_vec[1] * value, ax_vec[2] * value))
        moved_items = [item.moved(loc) for item in targets]
    else:
        moved_items = [item.rotate(occt_axis, value) for item in targets]
    if len(moved_items) == 1:
        return moved_items[0]
    return Compound(children=moved_items)


def _load_occt_shape(path: Path) -> Any:
    _check_file_bounds(path)
    from build123d import import_step

    shape = import_step(str(path))
    if shape is None:
        raise ValueError(f"Failed to import STEP geometry from '{path}'.")
    return _normalize_occt_shape(shape)


def _shape_to_trimesh(shape: Any, linear_deflection: float | None = None) -> trimesh.Trimesh:
    # Scale deflection conservatively for very large STEP assemblies to avoid runaway tessellation
    if linear_deflection is None:
        bbox = shape.bounding_box()
        diag = math.sqrt(bbox.size.X**2 + bbox.size.Y**2 + bbox.size.Z**2)
        linear_deflection = max(0.05, diag / 2000.0)
    verts, tris = shape.tessellate(linear_deflection)
    if not verts or not tris:
        raise ValueError("STEP shape tessellated to an empty mesh.")
    v_arr = np.asarray([(v.X, v.Y, v.Z) for v in verts], dtype=np.float64)
    f_arr = np.asarray(tris, dtype=np.int64)
    return trimesh.Trimesh(vertices=v_arr, faces=f_arr, process=True)


def _load_trimesh_with_deflection(
    path: Path,
    linear_deflection: float | None = None,
) -> tuple[trimesh.Trimesh, float]:
    """Load mesh and return ``(mesh, tessellation_chord_error_mm)`` (0.0 for native STL/3MF)."""
    _check_file_bounds(path)
    ext = path.suffix.lower()
    chord_err = 0.0
    if ext in _STEP_EXTS:
        shape = _load_occt_shape(path)
        if linear_deflection is None:
            bbox = shape.bounding_box()
            diag = math.sqrt(bbox.size.X**2 + bbox.size.Y**2 + bbox.size.Z**2)
            linear_deflection = max(0.05, diag / 2000.0)
        chord_err = float(linear_deflection)
        mesh = _shape_to_trimesh(shape, linear_deflection=linear_deflection)
    elif ext in _MESH_EXTS:
        loaded = trimesh.load(str(path), force="mesh")
        if isinstance(loaded, trimesh.Scene):
            geoms = [g for g in loaded.geometry.values() if isinstance(g, trimesh.Trimesh)]
            if not geoms:
                raise ValueError(f"No mesh geometry found in '{path}'.")
            mesh = trimesh.util.concatenate(geoms)
        elif isinstance(loaded, trimesh.Trimesh):
            mesh = loaded
        else:
            raise ValueError(f"Unsupported geometry loaded from '{path}': {type(loaded).__name__}")
    else:
        supported = ", ".join(sorted(_STEP_EXTS | _MESH_EXTS))
        raise ValueError(f"Unsupported CAD format '{ext}' for '{path.name}'. Supported: {supported}")

    max_tris = int(os.environ.get("CAD_MCP_MAX_AUDIT_TRIANGLES", DEFAULT_MAX_AUDIT_TRIANGLES))
    if len(mesh.faces) > max_tris:
        raise ValueError(
            f"Mesh '{path.name}' has {len(mesh.faces)} triangles, exceeding "
            f"CAD_MCP_MAX_AUDIT_TRIANGLES ({max_tris})."
        )
    if len(mesh.faces) == 0:
        raise ValueError(f"Mesh '{path.name}' contains zero triangles.")
    if not np.all(np.isfinite(mesh.vertices)):
        raise ValueError(f"Mesh '{path.name}' contains non-finite vertex coordinates.")
    return mesh, chord_err


def _load_trimesh(path: Path, linear_deflection: float | None = None) -> trimesh.Trimesh:
    mesh, _ = _load_trimesh_with_deflection(path, linear_deflection=linear_deflection)
    return mesh


def _as_polys(geom: Any) -> list[ShapelyPolygon]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, ShapelyPolygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return list(geom.geoms)
    if hasattr(geom, "geoms"):
        return [g for g in geom.geoms if isinstance(g, ShapelyPolygon)]
    return []


def _slice_poly_world(mesh: trimesh.Trimesh, z: float) -> Any:
    """Slice a Trimesh at world height z and reconstruct an exact XY Shapely polygon with holes."""
    sec = mesh.section(plane_origin=[0.0, 0.0, z], plane_normal=[0.0, 0.0, 1.0])
    if sec is None:
        return ShapelyPolygon()
    p2d, to3d = sec.to_2D()
    polys: list[ShapelyPolygon] = []
    for poly in p2d.polygons_closed:
        if poly is None or poly.area <= 1e-5:
            continue
        if not poly.is_valid:
            poly = poly.buffer(0)
        for sub in _as_polys(poly):
            if sub.area <= 1e-5:
                continue
            ext_xy = np.column_stack([*sub.exterior.xy, np.zeros(len(sub.exterior.xy[0]))])
            ext = trimesh.transformations.transform_points(ext_xy, to3d)[:, :2]
            holes = []
            for h in sub.interiors:
                h_xyz = np.column_stack([*h.xy, np.zeros(len(h.xy[0]))])
                holes.append(trimesh.transformations.transform_points(h_xyz, to3d)[:, :2])
            cand = ShapelyPolygon(ext, holes)
            if not cand.is_valid:
                cand = cand.buffer(0)
            for valid_sub in _as_polys(cand):
                if valid_sub.area > 1e-5:
                    polys.append(valid_sub)
    if not polys:
        return ShapelyPolygon()
    out: Any = ShapelyPolygon()
    for poly in polys:
        out = out.symmetric_difference(poly)
    return out


def _hole_count(geom: Any) -> int:
    return sum(len(g.interiors) for g in _as_polys(geom))


def _min_hole_wall_on_slice(geom: Any) -> float | None:
    """Return exact minimum wall thickness around all interior holes on a 2D slice, or None if no holes."""
    d_min: float | None = None
    for poly in _as_polys(geom):
        for i, hole in enumerate(poly.interiors):
            d = float(hole.distance(poly.exterior))
            for j, other in enumerate(poly.interiors):
                if j != i:
                    d = min(d, float(hole.distance(other)))
            d_min = d if d_min is None else min(d_min, d)
    return d_min


def _slice_survives_radius(geom: Any, r: float) -> bool:
    """Return True iff slice preserves topology AND suffers no sub-2r fin/neck loss under mitre opening.

    Morphological opening ``buffer(-r, mitre).buffer(+r, mitre)`` preserves sharp 90-degree corners
    on thick bodies while cleanly detecting attached thin fins, ribs, and connecting necks narrower
    than ``2 * r``.
    """
    raw_polys = _as_polys(geom)
    if not raw_polys:
        return False
    raw_count = len(raw_polys)
    raw_holes = _hole_count(geom)

    eroded = geom.buffer(-r, join_style="mitre", mitre_limit=2.0)
    if eroded.is_empty:
        return False
    if len(_as_polys(eroded)) != raw_count or _hole_count(eroded) < raw_holes:
        return False

    opened = eroded.buffer(r, join_style="mitre", mitre_limit=2.0)
    lost = geom.difference(opened)
    if lost.is_empty:
        return True
    # Filter tiny polygonalization/acute-corner slivers (< 0.15 * r^2 and < 0.02 mm^2)
    area_tol = max(0.02, 0.15 * r * r)
    for frag in _as_polys(lost):
        if frag.area > area_tol:
            return False
    return True


def _estimate_min_local_wall_on_slice(
    geom: Any,
    probe_step_mm: float = 0.05,
    max_wall_probe_mm: float = 3.0,
) -> tuple[float | None, bool]:
    """Estimate minimum feature wall thickness via mitre morphological opening binary search.

    Returns ``(thickness_mm, is_lower_bound)``. When ``is_lower_bound`` is True, every feature
    on the slice survived the full ``max_wall_probe_mm`` probe (true wall >= thickness_mm).
    """
    if not _as_polys(geom):
        return None, False

    lo = 0.0
    hi = max_wall_probe_mm / 2.0
    if _slice_survives_radius(geom, hi):
        return round(2.0 * hi, 3), True

    for _ in range(11):
        mid = 0.5 * (lo + hi)
        if _slice_survives_radius(geom, mid):
            lo = mid
        else:
            hi = mid
        if hi - lo <= probe_step_mm / 2.0:
            break
    return round(2.0 * lo, 3), False


def _max_dist_in_poly_to_geom(poly: ShapelyPolygon, target: Any) -> float:
    coords = np.asarray(poly.exterior.coords)
    stride = max(1, len(coords) // 48)
    pts_chk = [Point(pt[0], pt[1]) for pt in coords[::stride]]
    pts_chk.append(poly.representative_point())
    pts_chk.append(poly.centroid)
    return max(float(pt.distance(target)) for pt in pts_chk)


def _split_unsupported_region(
    u_poly: ShapelyPolygon,
    prev_slice: Any,
    prev_filled: Any,
    max_step_allowed: float,
) -> list[dict[str, Any]]:
    """Split one unsupported overhang polygon into disjoint 'bridge' and 'cantilever' parts.

    1. Fully enclosed interior ceilings: a sub-region inside ``prev_filled`` is classified as a
       ``bridge`` ONLY when its entire boundary lies within ``closed_zone = prev_slice.buffer(
       max_step_allowed + 1e-3)`` (matching the cantilever threshold with no extra slack), so
       inward ledges and inward-closing over-angle cones NEVER escape ``OVERHANG_EXCEEDS_LIMIT``.
    2. Open/partially-enclosed regions: ``touch_zone`` (``+0.04 mm``) discovers disconnected anchor
       contacts, which are then clipped back to ``closed_zone`` before forming ``anchor_hull``
       (``+1e-3 mm`` numerical tolerance only). Only geometry inside ``anchor_hull`` is ``bridge``;
       everything outside ``anchor_hull`` is ``cantilever``.
    """
    results: list[dict[str, Any]] = []
    min_area = 0.008
    closed_zone = prev_slice.buffer(max_step_allowed + 1e-3)
    touch_zone = prev_slice.buffer(max_step_allowed + 0.04)

    # 1. Truly closed ceilings inside prev_filled (zero free boundary edges outside closed_zone)
    enclosed = u_poly.intersection(prev_filled.buffer(1e-4))
    remaining_parts: list[ShapelyPolygon] = []
    for sub in _as_polys(enclosed):
        if sub.area <= min_area:
            continue
        free_edge_len = float(sub.boundary.difference(closed_zone).length)
        if free_edge_len <= 1e-3:
            d_max = _max_dist_in_poly_to_geom(sub, prev_slice)
            results.append(
                {
                    "kind": "bridge",
                    "area_mm2": float(sub.area),
                    "span_mm": 2.0 * d_max,
                    "max_step_mm": d_max,
                }
            )
        else:
            remaining_parts.append(sub)

    # 2. All non-closed regions (exterior overhangs + partial interior ledges / interior cones)
    u_open = u_poly.difference(prev_filled.buffer(1e-4))
    remaining_parts.extend(p for p in _as_polys(u_open) if p.area > min_area)
    if not remaining_parts:
        return results

    for open_poly in _as_polys(unary_union(remaining_parts)):
        if open_poly.area <= min_area:
            continue
        touch = open_poly.buffer(0.04).intersection(touch_zone)
        touch_polys = [p for p in _as_polys(touch) if p.area > 1e-4]

        if len(touch_polys) >= 2:
            # Every discovery contact must intersect BOTH unbuffered open_poly AND tight closed_zone;
            # never retain +0.04 mm discovery buffer slack (prevents 0.24..0.28 mm near-miss cantilevers).
            clipped_groups = [
                tp.intersection(open_poly).intersection(closed_zone)
                for tp in touch_polys
            ]
            valid_clipped = [
                g for g in clipped_groups if not g.is_empty and float(g.area) > 1e-6
            ]
            if len(valid_clipped) >= 2:
                anchor_hull = unary_union(valid_clipped).convex_hull.buffer(1e-3)
                bridge_geom = open_poly.intersection(anchor_hull)
                cant_geom = open_poly.difference(anchor_hull)

                for b_sub in _as_polys(bridge_geom):
                    if b_sub.area > min_area:
                        d_max = _max_dist_in_poly_to_geom(b_sub, prev_slice)
                        results.append(
                            {
                                "kind": "bridge",
                                "area_mm2": float(b_sub.area),
                                "span_mm": 2.0 * d_max,
                                "max_step_mm": d_max,
                            }
                        )
                for c_sub in _as_polys(cant_geom):
                    if c_sub.area > min_area:
                        d_max = _max_dist_in_poly_to_geom(c_sub, prev_slice)
                        results.append(
                            {
                                "kind": "cantilever",
                                "area_mm2": float(c_sub.area),
                                "span_mm": d_max,
                                "max_step_mm": d_max,
                            }
                        )
                continue

        d_max = _max_dist_in_poly_to_geom(open_poly, prev_slice)
        results.append(
            {
                "kind": "cantilever",
                "area_mm2": float(open_poly.area),
                "span_mm": d_max,
                "max_step_mm": d_max,
            }
        )

    return results


def _overall_status(findings: list[dict[str, Any]]) -> str:
    severities = {f["severity"] for f in findings}
    if "fail" in severities:
        return "fail"
    if "warn" in severities:
        return "warn"
    return "pass"


def audit_fdm_printability_impl(
    path: Path,
    profile_name: str = "generic_fdm_04",
    rules_path: Path | None = None,
    layer_height_mm: float | None = None,
    nozzle_mm: float | None = None,
    max_overhang_deg: float | None = None,
    min_wall_mm: float | None = None,
    check_support_free: bool = True,
    max_layers: int | None = None,
) -> dict[str, Any]:
    """Run deterministic all-layer FDM printability & DFM audit on a STEP, STL, or 3MF part."""
    overrides: dict[str, Any] = {}
    if layer_height_mm is not None and _require_finite(layer_height_mm, "layer_height_mm") > 0:
        overrides["layer_height_mm"] = float(layer_height_mm)
    if nozzle_mm is not None and _require_finite(nozzle_mm, "nozzle_mm") > 0:
        overrides["nozzle_mm"] = float(nozzle_mm)
    if max_overhang_deg is not None and _require_finite(max_overhang_deg, "max_overhang_deg") > 0:
        overrides["max_overhang_deg"] = float(max_overhang_deg)
    if min_wall_mm is not None and _require_finite(min_wall_mm, "min_wall_mm") > 0:
        overrides["min_wall_mm"] = float(min_wall_mm)

    profile: DfmProfile = resolve_dfm_profile(
        profile_name=profile_name,
        rules_path=rules_path,
        overrides=overrides,
    )
    mesh = _load_trimesh(path)
    findings: list[dict[str, Any]] = []

    bounds = mesh.bounds
    z_min = float(bounds[0][2])
    z_max = float(bounds[1][2])
    extents = [round(float(v), 3) for v in mesh.extents]
    height_mm = z_max - z_min

    # 1. Mesh topology gate
    is_watertight = bool(mesh.is_watertight)
    is_volume = bool(mesh.is_volume)
    body_count = int(mesh.body_count)
    volume_mm3 = round(float(abs(mesh.volume)), 3)
    area_mm2 = round(float(mesh.area), 3)

    if not is_watertight:
        findings.append(
            {
                "code": "MESH_NOT_WATERTIGHT",
                "severity": "fail",
                "z_mm": None,
                "measured": False,
                "limit": True,
                "message": "Mesh is not watertight (open/non-manifold edges detected).",
            }
        )
    if body_count != 1:
        findings.append(
            {
                "code": "MULTIPLE_DISCONNECTED_BODIES",
                "severity": "warn" if body_count > 1 else "fail",
                "z_mm": None,
                "measured": body_count,
                "limit": 1,
                "message": f"Expected 1 connected solid body, found {body_count}.",
            }
        )
    if height_mm < profile.layer_height_mm:
        findings.append(
            {
                "code": "PART_THINNER_THAN_ONE_LAYER",
                "severity": "fail",
                "z_mm": round(z_min, 3),
                "measured": round(height_mm, 3),
                "limit": profile.layer_height_mm,
                "message": (
                    f"Part height ({height_mm:.3f} mm) is thinner than one layer "
                    f"({profile.layer_height_mm:.2f} mm)."
                ),
            }
        )

    # 2. Exact all-layer Z midpoints for every layer interval [lo, min(lo + dz, z_max)]
    dz = float(profile.layer_height_mm)
    layer_cap = (
        int(max_layers)
        if max_layers is not None
        else int(os.environ.get("CAD_MCP_MAX_AUDIT_LAYERS", DEFAULT_MAX_AUDIT_LAYERS))
    )
    # Tight coordinate-precision rounding bound: STEP uses float64 (1e-6 mm); STL/3MF float32
    # bounds have <= 0.5 ULP error per endpoint -> 1.5 * 0.5 * (ulp(z_min) + ulp(z_max)), avoiding
    # ghost layers at 256.2 mm while preserving real 0.005 mm top lips even when translated to Z=10000 mm.
    if path.suffix.lower() in _STEP_EXTS:
        z_eps = 1e-6
    else:
        ulp_sum = float(np.spacing(np.float32(abs(z_min)))) + float(np.spacing(np.float32(abs(z_max))))
        z_eps = max(1e-6, 0.75 * ulp_sum)
    n_layers = max(1, int(math.ceil(max(0.0, height_mm - z_eps) / dz)))
    if n_layers > layer_cap:
        raise ValueError(
            f"Part height {height_mm:.2f} mm requires {n_layers} layers at dz={dz:.2f} mm, "
            f"exceeding max_layers={layer_cap} (raise CAD_MCP_MAX_AUDIT_LAYERS or increase layer_height_mm)."
        )

    # Unique mesh vertex Zs to nudge slice planes off coplanar horizontal faces (e.g. steps at Z=1.5 mm)
    vertex_zs = np.unique(np.round(mesh.vertices[:, 2], 6))
    zs_list: list[float] = []
    for i in range(n_layers):
        lo = z_min + i * dz
        hi = min(z_min + (i + 1) * dz, z_max)
        z_mid = 0.5 * (lo + hi)
        if hi - lo > 1e-6 and len(vertex_zs) > 0:
            idx_near = int(np.searchsorted(vertex_zs, z_mid))
            coplanar = (
                (idx_near < len(vertex_zs) and abs(float(vertex_zs[idx_near]) - z_mid) < 1e-5)
                or (idx_near > 0 and abs(float(vertex_zs[idx_near - 1]) - z_mid) < 1e-5)
            )
            if coplanar:
                nudge = min(1e-4 * dz, 0.25 * (hi - lo))
                z_mid = min(hi - 1e-7, z_mid + nudge)
        zs_list.append(z_mid)
    zs = np.asarray(zs_list, dtype=np.float64)

    # 3. First-layer bed contact check
    first_slice = _slice_poly_world(mesh, float(zs[0]))
    bed_contact_mm2 = round(float(first_slice.area), 3)
    if bed_contact_mm2 < profile.min_bed_contact_mm2:
        findings.append(
            {
                "code": "LOW_BED_CONTACT_AREA",
                "severity": "warn",
                "z_mm": round(float(zs[0]), 3),
                "measured": bed_contact_mm2,
                "limit": profile.min_bed_contact_mm2,
                "message": (
                    f"First-layer bed contact area ({bed_contact_mm2:.2f} mm²) is below "
                    f"recommended minimum ({profile.min_bed_contact_mm2:.2f} mm²); consider brim or re-orientation."
                ),
            }
        )

    # 4. All-layer support-free overhang/bridge, floating-island & morphological wall audit
    max_step_allowed = float(dz * math.tan(math.radians(profile.max_overhang_deg)))
    half_erosion = 0.5 * profile.min_erosion_mm
    wall_probe_limit = max(3.0, profile.min_wall_mm + 0.5)

    floating_islands: list[dict[str, Any]] = []
    worst_cantilever: dict[str, Any] | None = None
    worst_bridge: dict[str, Any] | None = None
    empty_slice_zs: list[float] = []
    erosion_fail_zs: list[float] = []
    min_hole_wall_mm: float | None = None
    min_hole_wall_z: float | None = None
    min_local_wall_mm: float | None = None
    min_local_wall_z: float | None = None
    min_local_wall_is_lower_bound = True

    wall_probe_stride = max(1, len(zs) // 40)

    prev = first_slice
    for idx, z_val in enumerate(zs):
        z = float(z_val)
        curr = first_slice if idx == 0 else _slice_poly_world(mesh, z)
        if curr.is_empty:
            empty_slice_zs.append(round(z, 3))
            prev = curr
            continue

        raw_polys = _as_polys(curr)

        # Single-nozzle morphological opening check (catches vanished parts, splits, AND thin attached fins)
        if not _slice_survives_radius(curr, half_erosion):
            erosion_fail_zs.append(round(z, 3))

        # Exact interior hole wall thickness check
        hole_wall = _min_hole_wall_on_slice(curr)
        if hole_wall is not None and (min_hole_wall_mm is None or hole_wall < min_hole_wall_mm):
            min_hole_wall_mm = hole_wall
            min_hole_wall_z = z

        # Sampled local wall thickness via mitre morphological opening binary search
        if idx % wall_probe_stride == 0 or idx == len(zs) - 1 or (erosion_fail_zs and erosion_fail_zs[-1] == round(z, 3)):
            local_wall, is_lb = _estimate_min_local_wall_on_slice(
                curr, max_wall_probe_mm=wall_probe_limit
            )
            if local_wall is not None and (
                min_local_wall_mm is None
                or local_wall < min_local_wall_mm
                or (local_wall == min_local_wall_mm and not is_lb and min_local_wall_is_lower_bound)
            ):
                min_local_wall_mm = local_wall
                min_local_wall_z = z
                min_local_wall_is_lower_bound = is_lb

        if idx == 0 or not check_support_free:
            prev = curr
            continue

        # Floating islands (new disconnected polygon with zero support from prev layer)
        for poly in raw_polys:
            if poly.area > 0.02 and (prev.is_empty or poly.intersection(prev).area < 1e-4):
                floating_islands.append({"z_mm": round(z, 3), "area_mm2": round(float(poly.area), 3)})

        # Split each unsupported region into disjoint anchored bridge vs free cantilever parts
        if not prev.is_empty:
            unsup = curr.difference(prev.buffer(max_step_allowed))
            if not unsup.is_empty:
                prev_polys = _as_polys(prev)
                prev_filled = (
                    unary_union([ShapelyPolygon(p.exterior) for p in prev_polys])
                    if prev_polys
                    else ShapelyPolygon()
                )
                for u_poly in _as_polys(unsup):
                    if u_poly.area <= 0.008:
                        continue
                    for region in _split_unsupported_region(
                        u_poly, prev, prev_filled, max_step_allowed
                    ):
                        region["z_mm"] = round(z, 3)
                        if region["kind"] == "bridge":
                            if worst_bridge is None or region["span_mm"] > worst_bridge["span_mm"]:
                                worst_bridge = region
                        else:
                            if (
                                worst_cantilever is None
                                or region["max_step_mm"] > worst_cantilever["max_step_mm"]
                            ):
                                worst_cantilever = region

        prev = curr

    worst_step_mm = worst_cantilever["max_step_mm"] if worst_cantilever else 0.0
    worst_overhang_z = worst_cantilever["z_mm"] if worst_cantilever else round(float(zs[0]), 3)
    worst_overhang_deg = round(math.degrees(math.atan2(worst_step_mm, dz)), 2)

    if empty_slice_zs:
        findings.append(
            {
                "code": "EMPTY_LAYER_SLICES",
                "severity": "fail",
                "z_mm": empty_slice_zs[0],
                "measured": len(empty_slice_zs),
                "limit": 0,
                "message": f"Empty cross-section slices detected at Z={empty_slice_zs[:5]} mm.",
            }
        )

    if check_support_free and floating_islands:
        findings.append(
            {
                "code": "FLOATING_ISLAND",
                "severity": "fail",
                "z_mm": floating_islands[0]["z_mm"],
                "measured": len(floating_islands),
                "limit": 0,
                "message": (
                    f"Detected {len(floating_islands)} floating island(s) without support "
                    f"(first at Z={floating_islands[0]['z_mm']:.2f} mm, area={floating_islands[0]['area_mm2']:.2f} mm²)."
                ),
            }
        )

    if check_support_free and worst_cantilever is not None:
        if worst_cantilever["max_step_mm"] > max_step_allowed + 1e-3:
            findings.append(
                {
                    "code": "OVERHANG_EXCEEDS_LIMIT",
                    "severity": "fail",
                    "z_mm": worst_cantilever["z_mm"],
                    "measured": worst_overhang_deg,
                    "limit": profile.max_overhang_deg,
                    "message": (
                        f"Worst cantilevered overhang step-out {worst_step_mm:.3f} mm "
                        f"({worst_overhang_deg:.1f} deg, area {worst_cantilever['area_mm2']:.3f} mm²) "
                        f"at Z={worst_overhang_z:.2f} mm exceeds {profile.max_overhang_deg:.1f} deg "
                        f"(limit {max_step_allowed:.3f} mm for dz={dz:.2f} mm)."
                    ),
                }
            )

    if check_support_free and worst_bridge is not None:
        b_span = float(worst_bridge["span_mm"])
        b_area = float(worst_bridge["area_mm2"])
        b_z = float(worst_bridge["z_mm"])
        if b_area > profile.max_unsupported_area_mm2:
            if b_span > profile.max_bridge_span_mm:
                findings.append(
                    {
                        "code": "BRIDGE_SPAN_EXCEEDS_LIMIT",
                        "severity": "fail",
                        "z_mm": b_z,
                        "measured": round(b_span, 3),
                        "limit": profile.max_bridge_span_mm,
                        "message": (
                            f"Anchored interior bridge/ceiling span {b_span:.2f} mm "
                            f"(area {b_area:.3f} mm²) at Z={b_z:.2f} mm exceeds "
                            f"{profile.name} bridge limit ({profile.max_bridge_span_mm:.1f} mm)."
                        ),
                    }
                )
            else:
                findings.append(
                    {
                        "code": "BRIDGE_WITHIN_LIMIT",
                        "severity": "warn",
                        "z_mm": b_z,
                        "measured": round(b_span, 3),
                        "limit": profile.max_bridge_span_mm,
                        "message": (
                            f"Anchored bridge/ceiling span {b_span:.2f} mm (area {b_area:.3f} mm²) "
                            f"at Z={b_z:.2f} mm is within {profile.name} bridge limit "
                            f"({profile.max_bridge_span_mm:.1f} mm); inspect bridge cooling."
                        ),
                    }
                )

    if erosion_fail_zs:
        findings.append(
            {
                "code": "THIN_FEATURE_BELOW_NOZZLE_WIDTH",
                "severity": "fail",
                "z_mm": erosion_fail_zs[0],
                "measured": len(erosion_fail_zs),
                "limit": profile.min_erosion_mm,
                "message": (
                    f"{len(erosion_fail_zs)} layer(s) contain features narrower than "
                    f"{profile.min_erosion_mm:.2f} mm single-nozzle threshold "
                    f"(first at Z={erosion_fail_zs[0]:.2f} mm)."
                ),
            }
        )

    if min_hole_wall_mm is not None and min_hole_wall_mm < profile.min_wall_mm:
        findings.append(
            {
                "code": "THIN_HOLE_WALL",
                "severity": "fail",
                "z_mm": round(min_hole_wall_z, 3) if min_hole_wall_z is not None else None,
                "measured": round(min_hole_wall_mm, 3),
                "limit": profile.min_wall_mm,
                "message": (
                    f"Minimum wall around interior hole is {min_hole_wall_mm:.3f} mm at "
                    f"Z={min_hole_wall_z:.2f} mm (< {profile.min_wall_mm:.2f} mm for {profile.name})."
                ),
            }
        )

    if (
        min_local_wall_mm is not None
        and not min_local_wall_is_lower_bound
        and min_local_wall_mm < profile.min_wall_mm
    ):
        # Escalate to fail only when exact single-nozzle erosion actually failed (never from binary-search quantization)
        local_wall_severity = "fail" if erosion_fail_zs else "warn"
        findings.append(
            {
                "code": "THIN_LOCAL_WALL",
                "severity": local_wall_severity,
                "z_mm": round(min_local_wall_z, 3) if min_local_wall_z is not None else None,
                "measured": round(min_local_wall_mm, 3),
                "limit": profile.min_wall_mm,
                "message": (
                    f"Estimated minimum local wall thickness is {min_local_wall_mm:.3f} mm at "
                    f"Z={min_local_wall_z:.2f} mm (< {profile.min_wall_mm:.2f} mm for {profile.name})."
                ),
            }
        )

    return {
        "gate": "fdm_printability",
        "status": _overall_status(findings),
        "part_path": str(path),
        "profile": profile.model_dump(),
        "metrics": {
            "watertight": is_watertight,
            "is_volume": is_volume,
            "body_count": body_count,
            "triangles": int(len(mesh.faces)),
            "volume_mm3": volume_mm3,
            "surface_area_mm2": area_mm2,
            "bbox_extents_mm": extents,
            "z_range_mm": [round(z_min, 3), round(z_max, 3)],
            "layers_audited": int(len(zs)),
            "layer_height_mm": round(dz, 4),
            "bed_contact_mm2": bed_contact_mm2,
            "floating_island_count": len(floating_islands),
            "worst_overhang_stepout_mm": round(worst_step_mm, 4),
            "worst_overhang_deg": worst_overhang_deg,
            "worst_overhang_z_mm": worst_overhang_z,
            "worst_cantilever_area_mm2": round(worst_cantilever["area_mm2"], 4) if worst_cantilever else 0.0,
            "worst_bridge_span_mm": round(worst_bridge["span_mm"], 3) if worst_bridge else 0.0,
            "worst_bridge_area_mm2": round(worst_bridge["area_mm2"], 4) if worst_bridge else 0.0,
            "worst_bridge_z_mm": worst_bridge["z_mm"] if worst_bridge else None,
            "erosion_failure_layers": len(erosion_fail_zs),
            "min_hole_wall_mm": round(min_hole_wall_mm, 3) if min_hole_wall_mm is not None else None,
            "min_hole_wall_z_mm": round(min_hole_wall_z, 3) if min_hole_wall_z is not None else None,
            "min_local_wall_mm": round(min_local_wall_mm, 3) if min_local_wall_mm is not None else None,
            "min_local_wall_is_lower_bound": min_local_wall_is_lower_bound,
            "min_local_wall_z_mm": round(min_local_wall_z, 3) if min_local_wall_z is not None else None,
        },
        "findings": findings,
    }


def _axis_vector(axis: str) -> tuple[float, float, float]:
    key = axis.strip().lower()
    if key == "x":
        return (1.0, 0.0, 0.0)
    if key == "y":
        return (0.0, 1.0, 0.0)
    if key == "z":
        return (0.0, 0.0, 1.0)
    raise ValueError(f"Unsupported axis '{axis}'. Expected 'x', 'y', or 'z'.")


def _build_transform_matrix(
    motion_type: str,
    axis: str,
    value: float,
    pivot_xy: tuple[float, float],
) -> np.ndarray:
    ax = _axis_vector(axis)
    if motion_type == "translate":
        mat = np.eye(4, dtype=np.float64)
        mat[:3, 3] = np.asarray(ax, dtype=np.float64) * float(value)
        return mat
    if motion_type == "rotate":
        point = [float(pivot_xy[0]), float(pivot_xy[1]), 0.0]
        return trimesh.transformations.rotation_matrix(
            math.radians(float(value)), ax, point=point
        )
    raise ValueError(f"Unsupported motion_type '{motion_type}'. Expected 'translate' or 'rotate'.")


def _shape_volume(shape: Any) -> float:
    """Compute total solid volume across None, Solid, Compound, or build123d ShapeList."""
    if shape is None:
        return 0.0
    if isinstance(shape, (list, tuple)):
        return float(sum(_shape_volume(item) for item in shape))
    if hasattr(shape, "solids"):
        solids = shape.solids()
        if solids:
            return float(sum(float(getattr(s, "volume", 0.0)) for s in solids))
    return float(getattr(shape, "volume", 0.0))


def _mesh_edges_cross_mesh(mesh_a: trimesh.Trimesh, mesh_b: trimesh.Trimesh) -> bool:
    """Detect crossing thin solids across ALL AABB-overlapping edges in bounded ray batches (no decimation)."""
    b_min, b_max = mesh_b.bounds
    edges = mesh_a.edges_unique
    if len(edges) == 0:
        return False
    p0 = mesh_a.vertices[edges[:, 0]]
    p1 = mesh_a.vertices[edges[:, 1]]
    e_min = np.minimum(p0, p1)
    e_max = np.maximum(p0, p1)
    mask = np.all((e_max >= b_min - 1e-4) & (e_min <= b_max + 1e-4), axis=1)
    if not np.any(mask):
        return False
    p0 = p0[mask]
    p1 = p1[mask]
    vecs = p1 - p0
    lengths = np.linalg.norm(vecs, axis=1)
    valid = lengths > 1e-6
    if not np.any(valid):
        return False
    p0 = p0[valid]
    vecs = vecs[valid]
    lengths = lengths[valid]
    dirs = vecs / lengths[:, None]

    # Process EVERY overlapping edge in bounded ray batches (zero silent edge striding!)
    batch_size = 1000
    eps = 2e-3
    for start_i in range(0, len(p0), batch_size):
        b_p0 = p0[start_i : start_i + batch_size]
        b_dirs = dirs[start_i : start_i + batch_size]
        b_lens = lengths[start_i : start_i + batch_size]

        locs, idx_ray, _ = mesh_b.ray.intersects_location(
            ray_origins=b_p0, ray_directions=b_dirs, multiple_hits=True
        )
        if len(idx_ray) == 0:
            continue

        for hit_pt, r_i in zip(locs, idx_ray, strict=False):
            t = float(np.dot(hit_pt - b_p0[r_i], b_dirs[r_i]))
            if eps < t < float(b_lens[r_i]) - eps:
                if mesh_b.is_watertight:
                    probe_a = hit_pt + b_dirs[r_i] * min(0.02, 0.25 * (float(b_lens[r_i]) - t))
                    probe_b = hit_pt - b_dirs[r_i] * min(0.02, 0.25 * t)
                    sd = trimesh.proximity.signed_distance(mesh_b, np.vstack([probe_a, probe_b]))
                    if float(np.max(sd)) > 1e-3:
                        return True
                else:
                    return True
    return False


def _face_max_edge_lengths(verts: np.ndarray, faces: np.ndarray) -> np.ndarray:
    """Return the longest edge length of every triangle in (verts, faces)."""
    if len(faces) == 0:
        return np.empty(0, dtype=np.float64)
    tris = verts[faces]
    e0 = np.linalg.norm(tris[:, 1] - tris[:, 0], axis=1)
    e1 = np.linalg.norm(tris[:, 2] - tris[:, 1], axis=1)
    e2 = np.linalg.norm(tris[:, 0] - tris[:, 2], axis=1)
    return np.maximum(np.maximum(e0, e1), e2)


def _dense_surface_points(
    mesh: trimesh.Trimesh,
    min_clearance_mm: float,
) -> tuple[np.ndarray, float]:
    """Deterministically subdivide coarse faces and return points + CERTIFIED geometric covering radius.

    Every triangle in the final mesh has all 3 vertices and its centroid included in the returned
    point set. By the triangle covering-radius bound, every point on any triangle of maximum edge
    length L lies at distance <= L / sqrt(3) from one of its vertices. Therefore ``max_edge / sqrt(3)``
    over the actual subdivided mesh is a 100% deterministic, mathematically certified upper bound on
    the unsampled surface gap (zero random sampling, zero area-density heuristics).
    """
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(faces) == 0:
        return verts, 0.0

    area = max(float(mesh.area), 1e-6)
    max_sub_faces = 24_000
    # Aim for edge length small enough for requested clearance while staying within the face budget
    desired_edge = max(0.35, min(1.5, 0.40 * min_clearance_mm)) if min_clearance_mm > 0 else 1.5
    budget_edge = math.sqrt((2.0 * area) / max(1, max_sub_faces // 2))
    target_edge = max(desired_edge, budget_edge)

    # Deterministic selective subdivision of ONLY triangles exceeding target_edge (safe on elongated bars)
    for _ in range(10):
        f_max = _face_max_edge_lengths(verts, faces)
        to_split = np.flatnonzero(f_max > target_edge)
        if len(to_split) == 0:
            break
        if len(faces) + 3 * len(to_split) > max_sub_faces:
            # Split the longest faces that still fit within the deterministic budget
            room = (max_sub_faces - len(faces)) // 3
            if room <= 0:
                break
            order = np.argsort(f_max[to_split])[::-1]
            to_split = to_split[order[:room]]
        verts, faces = trimesh.remesh.subdivide(verts, faces, face_index=to_split)

    final_max_edge = float(np.max(_face_max_edge_lengths(verts, faces)))
    certified_covering_radius = final_max_edge / math.sqrt(3.0)
    unique_verts = np.unique(verts, axis=0)
    centroids = verts[faces].mean(axis=1)
    pts = np.vstack([unique_verts, centroids])
    return pts, certified_covering_radius


def _batched_max_signed_distance(mesh: trimesh.Trimesh, pts: np.ndarray, batch_size: int = 512) -> float:
    """Evaluate max signed_distance over all points in memory-bounded batches without dropping points."""
    if len(pts) == 0:
        return -float("inf")
    worst = -float("inf")
    for i in range(0, len(pts), batch_size):
        sd = trimesh.proximity.signed_distance(mesh, pts[i : i + batch_size])
        m = float(np.max(sd))
        if m > worst:
            worst = m
            if worst > 1e-3:
                return worst
    return worst


def _batched_min_closest_distance(mesh: trimesh.Trimesh, pts: np.ndarray, batch_size: int = 512) -> float:
    """Evaluate min closest_point distance over all points in memory-bounded batches."""
    if len(pts) == 0:
        return float("inf")
    best = float("inf")
    for i in range(0, len(pts), batch_size):
        _, dists, _ = trimesh.proximity.closest_point(mesh, pts[i : i + batch_size])
        m = float(np.min(dists))
        if m < best:
            best = m
    return best


def _pruned_bidirectional_closest_distance(
    moving: trimesh.Trimesh,
    static: trimesh.Trimesh,
    pts_m: np.ndarray,
    pts_s: np.ndarray,
    r_m: float,
    r_s: float,
) -> float:
    """Compute exact min(closest_point(static, pts_m), closest_point(moving, pts_s)) via triangle-inequality pruning.

    For any point p in pts_m and any surface point x on static, there exists q in pts_s with
    ||x - q|| <= r_s, so ||p - x|| >= dist(p, pts_s) - r_s. Any point with dist(p, pts_s) >
    d_upper + r_s is mathematically guaranteed not to improve upon the upper bound d_upper.
    """
    tree_s = cKDTree(pts_s)
    d_kd_ms, _ = tree_s.query(pts_m, workers=1)
    tree_m = cKDTree(pts_m)
    d_kd_sm, _ = tree_m.query(pts_s, workers=1)

    d_upper = float(min(np.min(d_kd_ms), np.min(d_kd_sm)))
    cand_ms = pts_m[d_kd_ms <= d_upper + r_s + 1e-4]
    cand_sm = pts_s[d_kd_sm <= d_upper + r_m + 1e-4]

    # Evaluate the smaller candidate set first to tighten d_upper before the second set
    if len(cand_sm) <= len(cand_ms):
        best = _batched_min_closest_distance(moving, cand_sm)
        best = min(best, d_upper)
        cand_ms_tight = pts_m[d_kd_ms <= best + r_s + 1e-4]
        return float(min(best, _batched_min_closest_distance(static, cand_ms_tight)))
    best = _batched_min_closest_distance(static, cand_ms)
    best = min(best, d_upper)
    cand_sm_tight = pts_s[d_kd_sm <= best + r_m + 1e-4]
    return float(min(best, _batched_min_closest_distance(moving, cand_sm_tight)))


def _mesh_pair_clearance_and_overlap(
    moving: trimesh.Trimesh,
    static: trimesh.Trimesh,
    min_clearance_mm: float = 0.0,
    moving_pts_cache: tuple[np.ndarray, float] | None = None,
    static_pts_cache: tuple[np.ndarray, float] | None = None,
    moving_chord_err: float = 0.0,
    static_chord_err: float = 0.0,
) -> tuple[bool, float, float]:
    """Check volumetric overlap (incl. coincident & crossing solids) and approximate clearance.

    Returns ``(collides, clearance_mm, uncertainty_mm)`` where ``clearance_mm == 0.0`` on collision.
    Bidirectional exact point-to-mesh distance satisfies ``min(d_ms, d_sm) <= d_true + min(r_m, r_s)``
    relative to the tessellated meshes, and any STEP tessellation chord errors contribute additively
    from both sides: ``uncertainty = min(r_m, r_s) + moving_chord_err + static_chord_err``.
    """
    a_min, a_max = moving.bounds
    b_min, b_max = static.bounds
    aabb_gap = float(np.max(np.maximum(0.0, np.maximum(a_min - b_max, b_min - a_max))))

    pts_m, spacing_m = (
        moving_pts_cache
        if moving_pts_cache is not None
        else _dense_surface_points(moving, min_clearance_mm)
    )
    pts_s, spacing_s = (
        static_pts_cache
        if static_pts_cache is not None
        else _dense_surface_points(static, min_clearance_mm)
    )
    uncertainty = min(spacing_m, spacing_s) + float(moving_chord_err) + float(static_chord_err)

    if aabb_gap > max(0.05, min_clearance_mm + 0.05):
        min_d = _pruned_bidirectional_closest_distance(
            moving, static, pts_m, pts_s, spacing_m, spacing_s
        )
        return False, min_d, uncertainty

    # Overlapping or close AABBs: check interior volumetric containment (ALL vertices/centroids/samples)
    if static.is_watertight:
        if _batched_max_signed_distance(static, pts_m) > 1e-3:
            return True, 0.0, 0.0
        if len(moving.triangles_center) > 0:
            inward_m = moving.triangles_center - moving.face_normals * 2e-3
            inward_m = np.vstack([inward_m, moving.centroid.reshape(1, 3)])
            # Keep only probes truly inside moving itself (avoids thin-wall overshoot)
            for i in range(0, len(inward_m), 512):
                chunk = inward_m[i : i + 512]
                if moving.is_watertight:
                    chunk = chunk[trimesh.proximity.signed_distance(moving, chunk) > 5e-4]
                if len(chunk) > 0 and float(np.max(trimesh.proximity.signed_distance(static, chunk))) > 5e-4:
                    return True, 0.0, 0.0

    if moving.is_watertight:
        if _batched_max_signed_distance(moving, pts_s) > 1e-3:
            return True, 0.0, 0.0
        if len(static.triangles_center) > 0:
            inward_s = static.triangles_center - static.face_normals * 2e-3
            inward_s = np.vstack([inward_s, static.centroid.reshape(1, 3)])
            for i in range(0, len(inward_s), 512):
                chunk = inward_s[i : i + 512]
                if static.is_watertight:
                    chunk = chunk[trimesh.proximity.signed_distance(static, chunk) > 5e-4]
                if len(chunk) > 0 and float(np.max(trimesh.proximity.signed_distance(moving, chunk))) > 5e-4:
                    return True, 0.0, 0.0

    # Crossing thin solids across ALL AABB-overlapping edges in both directions
    if _mesh_edges_cross_mesh(moving, static) or _mesh_edges_cross_mesh(static, moving):
        return True, 0.0, 0.0

    # No collision detected: compute exact bidirectional surface proximity via triangle-inequality pruning
    min_d = _pruned_bidirectional_closest_distance(
        moving, static, pts_m, pts_s, spacing_m, spacing_s
    )
    return False, max(0.0, min_d), uncertainty


def check_swept_interference_impl(
    moving_path: Path,
    static_paths: list[Path],
    motion_type: str = "translate",
    axis: str = "z",
    start: float = 0.0,
    end: float = -20.0,
    steps: int = 12,
    pivot_xy: tuple[float, float] = (0.0, 0.0),
    min_clearance_mm: float = 0.0,
) -> dict[str, Any]:
    """Evaluate discrete sampled-pose interference & clearance across a linear or rotational sweep."""
    if not static_paths or len(static_paths) > MAX_STATIC_OBSTACLES:
        raise ValueError(
            f"static_paths must contain between 1 and {MAX_STATIC_OBSTACLES} obstacle paths."
        )
    if steps < 1 or steps > 120:
        raise ValueError("steps must be between 1 and 120.")
    motion_key = motion_type.strip().lower()
    if motion_key not in {"translate", "rotate"}:
        raise ValueError("motion_type must be 'translate' or 'rotate'.")
    _axis_vector(axis)
    start_f = _require_finite(start, "start")
    end_f = _require_finite(end, "end")
    min_clr_f = _require_finite(min_clearance_mm, "min_clearance_mm")
    if min_clr_f < 0:
        raise ValueError("min_clearance_mm must be non-negative.")
    px, py = _require_2d_pair(pivot_xy, "pivot_xy")

    all_step = moving_path.suffix.lower() in _STEP_EXTS and all(
        p.suffix.lower() in _STEP_EXTS for p in static_paths
    )
    params = np.linspace(start_f, end_f, int(steps) + 1)
    pose_step_size = abs(end_f - start_f) / float(steps)
    step_reports: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    worst_clearance_mm = float("inf")
    worst_step_param = float(params[0])
    worst_uncertainty_mm = 0.0
    uncertain_hit: dict[str, Any] | None = None
    max_overlap_mm3 = 0.0
    collision_steps = 0

    if all_step:
        from build123d import Axis

        moving_shape = _load_occt_shape(moving_path)
        static_shapes = [(p.name, _load_occt_shape(p)) for p in static_paths]
        ax_vec = _axis_vector(axis)
        occt_axis = Axis((px, py, 0.0), ax_vec)

        for val in params:
            v = float(val)
            moved = _transform_occt_shape(moving_shape, motion_key, ax_vec, occt_axis, v)

            step_min_clr = float("inf")
            step_overlap_vol = 0.0
            step_collides = False
            per_obs: list[dict[str, Any]] = []
            for obs_name, obs_shape in static_shapes:
                inter = moved.intersect(obs_shape)
                vol = _shape_volume(inter)
                if vol > 1e-4:
                    step_collides = True
                    step_overlap_vol += vol
                    clr = 0.0
                else:
                    clr = float(moved.distance_to(obs_shape))
                step_min_clr = min(step_min_clr, clr)
                per_obs.append(
                    {
                        "obstacle": obs_name,
                        "collides": vol > 1e-4,
                        "intersection_volume_mm3": round(vol, 4),
                        "clearance_mm": round(clr, 4),
                    }
                )

            if step_collides:
                collision_steps += 1
            if step_overlap_vol > max_overlap_mm3:
                max_overlap_mm3 = step_overlap_vol
            if step_min_clr < worst_clearance_mm:
                worst_clearance_mm = step_min_clr
                worst_step_param = v

            step_reports.append(
                {
                    "param": round(v, 4),
                    "collides": step_collides,
                    "intersection_volume_mm3": round(step_overlap_vol, 4),
                    "min_clearance_mm": round(step_min_clr, 4),
                    "obstacles": per_obs,
                }
            )
        engine = "occt_brep_sampled_poses"
    else:
        moving_mesh, moving_chord_err = _load_trimesh_with_deflection(moving_path)
        static_loaded = [(p.name, *_load_trimesh_with_deflection(p)) for p in static_paths]
        static_meshes = [(n, m) for n, m, _ in static_loaded]
        non_wt = [moving_path.name] if not moving_mesh.is_watertight else []
        non_wt.extend(n for n, m in static_meshes if not m.is_watertight)
        if non_wt:
            findings.append(
                {
                    "code": "NON_WATERTIGHT_SWEEP_MESH",
                    "severity": "warn",
                    "z_mm": None,
                    "measured": non_wt,
                    "limit": "watertight",
                    "message": (
                        f"Mesh(es) {non_wt} are not watertight; volumetric containment checks "
                        "are reduced to edge-crossing and surface proximity."
                    ),
                }
            )

        # Precompute dense surface points & certified covering radii ONCE; keep STEP chord errors separate
        moving_base_pts, moving_tri_unc = _dense_surface_points(moving_mesh, min_clr_f)
        static_cached = []
        for obs_name, obs_mesh, obs_chord_err in static_loaded:
            obs_pts, obs_tri_unc = _dense_surface_points(obs_mesh, min_clr_f)
            static_cached.append((obs_name, obs_mesh, (obs_pts, obs_tri_unc), obs_chord_err))

        for val in params:
            v = float(val)
            mat = _build_transform_matrix(motion_key, axis, v, (px, py))
            moved_mesh = moving_mesh.copy()
            moved_mesh.apply_transform(mat)
            moved_pts = trimesh.transformations.transform_points(moving_base_pts, mat)

            step_min_clr = float("inf")
            step_worst_unc = 0.0
            step_collides = False
            per_obs = []
            for obs_name, obs_mesh, obs_cache, obs_chord_err in static_cached:
                collides, clr, unc = _mesh_pair_clearance_and_overlap(
                    moved_mesh,
                    obs_mesh,
                    min_clearance_mm=min_clr_f,
                    moving_pts_cache=(moved_pts, moving_tri_unc),
                    static_pts_cache=obs_cache,
                    moving_chord_err=moving_chord_err,
                    static_chord_err=obs_chord_err,
                )
                if collides:
                    step_collides = True
                if clr < step_min_clr:
                    step_min_clr = clr
                    step_worst_unc = unc
                # Evaluate clearance margin against THIS obstacle's own uncertainty (never cross-contaminate obstacles)
                if not collides and min_clr_f > 0 and clr >= min_clr_f and (clr - unc) < min_clr_f:
                    margin = clr - unc
                    if uncertain_hit is None or margin < uncertain_hit["margin_mm"]:
                        uncertain_hit = {
                            "obstacle": obs_name,
                            "param": v,
                            "clearance_mm": clr,
                            "uncertainty_mm": unc,
                            "margin_mm": margin,
                        }
                per_obs.append(
                    {
                        "obstacle": obs_name,
                        "collides": collides,
                        "clearance_mm": round(clr, 4),
                        "clearance_uncertainty_mm": round(unc, 4),
                    }
                )

            if step_collides:
                collision_steps += 1
            if step_min_clr < worst_clearance_mm:
                worst_clearance_mm = step_min_clr
                worst_step_param = v
                worst_uncertainty_mm = step_worst_unc

            step_reports.append(
                {
                    "param": round(v, 4),
                    "collides": step_collides,
                    "min_clearance_mm": round(step_min_clr, 4),
                    "obstacles": per_obs,
                }
            )
        engine = "trimesh_sampled_proximity"

    unit = "deg" if motion_key == "rotate" else "mm"
    if collision_steps > 0:
        findings.append(
            {
                "code": "SWEPT_COLLISION",
                "severity": "fail",
                "z_mm": None,
                "measured": collision_steps,
                "limit": 0,
                "message": (
                    f"Collision detected on {collision_steps}/{len(params)} sampled poses "
                    f"(worst clearance {worst_clearance_mm:.3f} mm at {worst_step_param:.2f} {unit})."
                ),
            }
        )
    elif min_clr_f > 0 and worst_clearance_mm < min_clr_f:
        findings.append(
            {
                "code": "SWEPT_CLEARANCE_BELOW_MIN",
                "severity": "fail",
                "z_mm": None,
                "measured": round(worst_clearance_mm, 4),
                "limit": min_clr_f,
                "message": (
                    f"Minimum sampled-pose clearance {worst_clearance_mm:.3f} mm at "
                    f"{worst_step_param:.2f} {unit} is below required {min_clr_f:.3f} mm."
                ),
            }
        )
    elif not all_step and uncertain_hit is not None:
        findings.append(
            {
                "code": "CLEARANCE_WITHIN_SAMPLING_UNCERTAINTY",
                "severity": "warn",
                "z_mm": None,
                "measured": round(float(uncertain_hit["clearance_mm"]), 4),
                "limit": round(min_clr_f + float(uncertain_hit["uncertainty_mm"]), 4),
                "message": (
                    f"Measured mesh clearance {uncertain_hit['clearance_mm']:.3f} mm against "
                    f"'{uncertain_hit['obstacle']}' at {uncertain_hit['param']:.2f} {unit} is within "
                    f"conservative covering-radius bound (+/-{uncertain_hit['uncertainty_mm']:.3f} mm) "
                    f"of required {min_clr_f:.3f} mm; use STEP inputs for exact OCCT B-Rep clearance."
                ),
            }
        )

    return {
        "gate": "swept_interference",
        "status": _overall_status(findings),
        "engine": engine,
        "sampling_note": (
            "Evaluates discrete sampled poses along the trajectory (not continuous swept volume); "
            "increase steps if obstacle features are thinner than pose_step_size."
        ),
        "moving_path": str(moving_path),
        "static_paths": [str(p) for p in static_paths],
        "motion": {
            "type": motion_key,
            "axis": axis.lower(),
            "start": start_f,
            "end": end_f,
            "steps": int(steps),
            "pose_step_size": round(pose_step_size, 4),
            "unit": unit,
            "pivot_xy": [px, py],
        },
        "metrics": {
            "collision_steps": collision_steps,
            "total_steps": len(params),
            "worst_clearance_mm": round(worst_clearance_mm, 4),
            "clearance_uncertainty_mm": round(worst_uncertainty_mm, 4),
            "worst_step_param": round(worst_step_param, 4),
            "max_intersection_volume_mm3": round(max_overlap_mm3, 4) if all_step else None,
        },
        "steps": step_reports,
        "findings": findings,
    }


def check_tolerance_stackup_impl(
    part_path: Path,
    target_bore_nominal_mm: float,
    target_bore_tol_mm: float = 0.15,
    bore_axis: str = "z",
    bore_center_xy: tuple[float, float] = (0.0, 0.0),
    part_xy_tol_mm: float = 0.10,
    min_clearance_mm: float = 0.10,
    max_play_mm: float = 0.80,
) -> dict[str, Any]:
    """Evaluate MMC/nominal/LMC cylindrical bore fit tolerance stackup against measured part envelope."""
    nom = _require_finite(target_bore_nominal_mm, "target_bore_nominal_mm")
    bore_tol = _require_finite(target_bore_tol_mm, "target_bore_tol_mm")
    part_tol = _require_finite(part_xy_tol_mm, "part_xy_tol_mm")
    min_clr = _require_finite(min_clearance_mm, "min_clearance_mm")
    max_play = _require_finite(max_play_mm, "max_play_mm")
    cx, cy = _require_2d_pair(bore_center_xy, "bore_center_xy")

    if nom <= 0:
        raise ValueError("target_bore_nominal_mm must be positive.")
    if bore_tol < 0 or part_tol < 0 or min_clr < 0 or max_play < 0:
        raise ValueError("Tolerances and clearance/play bounds must be non-negative.")

    mesh = _load_trimesh(part_path)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    ax = bore_axis.strip().lower()

    if ax == "z":
        dx = verts[:, 0] - cx
        dy = verts[:, 1] - cy
    elif ax == "x":
        dx = verts[:, 1] - cx
        dy = verts[:, 2] - cy
    elif ax == "y":
        dx = verts[:, 0] - cx
        dy = verts[:, 2] - cy
    else:
        raise ValueError(f"Unsupported bore_axis '{bore_axis}'. Expected 'x', 'y', or 'z'.")

    radii = np.hypot(dx, dy)
    max_radius_mm = float(np.max(radii))
    if not math.isfinite(max_radius_mm):
        raise ValueError("Computed non-finite radial envelope.")
    measured_od_mm = 2.0 * max_radius_mm

    bore_min = nom - bore_tol
    bore_max = nom + bore_tol
    part_max = measured_od_mm + 2.0 * part_tol
    part_min = max(0.0, measured_od_mm - 2.0 * part_tol)

    tightest_diametral_clr = bore_min - part_max
    nominal_diametral_clr = nom - measured_od_mm
    loosest_diametral_play = bore_max - part_min

    findings: list[dict[str, Any]] = []
    if tightest_diametral_clr < 0.0:
        findings.append(
            {
                "code": "MMC_BORE_INTERFERENCE",
                "severity": "fail",
                "z_mm": None,
                "measured": round(tightest_diametral_clr, 4),
                "limit": min_clr,
                "message": (
                    f"Tightest-case (MMC) interference of {abs(tightest_diametral_clr):.3f} mm "
                    f"(min bore {bore_min:.3f} mm < max part OD {part_max:.3f} mm)."
                ),
            }
        )
    elif tightest_diametral_clr < min_clr:
        findings.append(
            {
                "code": "MMC_CLEARANCE_BELOW_MIN",
                "severity": "fail",
                "z_mm": None,
                "measured": round(tightest_diametral_clr, 4),
                "limit": min_clr,
                "message": (
                    f"Tightest-case (MMC) diametral clearance {tightest_diametral_clr:.3f} mm is below "
                    f"minimum required {min_clr:.3f} mm."
                ),
            }
        )

    if max_play > 0 and loosest_diametral_play > max_play:
        findings.append(
            {
                "code": "LMC_PLAY_EXCEEDS_MAX",
                "severity": "warn",
                "z_mm": None,
                "measured": round(loosest_diametral_play, 4),
                "limit": max_play,
                "message": (
                    f"Loosest-case (LMC) diametral play {loosest_diametral_play:.3f} mm exceeds "
                    f"target max play {max_play:.3f} mm."
                ),
            }
        )

    return {
        "gate": "tolerance_stackup",
        "status": _overall_status(findings),
        "part_path": str(part_path),
        "bore": {
            "nominal_mm": round(nom, 4),
            "tolerance_mm": round(bore_tol, 4),
            "min_mm": round(bore_min, 4),
            "max_mm": round(bore_max, 4),
            "axis": ax,
            "center_xy": [cx, cy],
        },
        "part": {
            "measured_max_radius_mm": round(max_radius_mm, 4),
            "measured_od_mm": round(measured_od_mm, 4),
            "xy_tolerance_mm": round(part_tol, 4),
            "min_od_mm": round(part_min, 4),
            "max_od_mm": round(part_max, 4),
        },
        "endpoints": {
            "tightest_mmc_clearance_mm": round(tightest_diametral_clr, 4),
            "nominal_clearance_mm": round(nominal_diametral_clr, 4),
            "loosest_lmc_play_mm": round(loosest_diametral_play, 4),
        },
        "findings": findings,
    }


def run_mechanical_verification_impl(
    parts: list[dict[str, Any]],
    default_profile: str = "generic_fdm_04",
    rules_path: Path | None = None,
    sweeps: list[dict[str, Any]] | None = None,
    bore_checks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run unified mechanical verification pipeline across parts, sweeps, and bore tolerance checks."""
    if not parts and not sweeps and not bore_checks:
        raise ValueError("At least one entry in parts, sweeps, or bore_checks is required.")
    if len(parts) > 32 or len(sweeps or []) > 16 or len(bore_checks or []) > 32:
        raise ValueError("Batch limits exceeded (max 32 parts, 16 sweeps, 32 bore_checks).")

    base_profile = resolve_dfm_profile(profile_name=default_profile, rules_path=rules_path)
    part_results: list[dict[str, Any]] = []
    sweep_results: list[dict[str, Any]] = []
    bore_results: list[dict[str, Any]] = []
    all_findings: list[dict[str, Any]] = []

    for item in parts:
        p_path = Path(item["path"])
        p_prof = str(item.get("profile") or default_profile)
        res = audit_fdm_printability_impl(
            path=p_path,
            profile_name=p_prof,
            rules_path=rules_path,
            layer_height_mm=item.get("layer_height_mm"),
            nozzle_mm=item.get("nozzle_mm"),
            max_overhang_deg=item.get("max_overhang_deg"),
            min_wall_mm=item.get("min_wall_mm"),
            check_support_free=bool(item.get("check_support_free", True)),
        )
        part_results.append(res)
        for f in res["findings"]:
            all_findings.append({"gate": "fdm_printability", "target": p_path.name, **f})

    for sw in sweeps or []:
        static_list = sw.get("static_paths")
        if not isinstance(static_list, list) or not (1 <= len(static_list) <= MAX_STATIC_OBSTACLES):
            raise ValueError(
                f"Each sweep 'static_paths' must be a list of 1..{MAX_STATIC_OBSTACLES} paths."
            )
        pivot_xy = _require_2d_pair(sw.get("pivot_xy", [0.0, 0.0]), "pivot_xy")
        min_clr = (
            float(sw["min_clearance_mm"])
            if sw.get("min_clearance_mm") is not None
            else base_profile.min_clearance_mm
        )
        res = check_swept_interference_impl(
            moving_path=Path(sw["moving_path"]),
            static_paths=[Path(s) for s in static_list],
            motion_type=str(sw.get("motion_type", "translate")),
            axis=str(sw.get("axis", "z")),
            start=_require_finite(sw.get("start", 0.0), "start"),
            end=_require_finite(sw.get("end", -20.0), "end"),
            steps=int(sw.get("steps", 12)),
            pivot_xy=pivot_xy,
            min_clearance_mm=min_clr,
        )
        sweep_results.append(res)
        for f in res["findings"]:
            all_findings.append(
                {"gate": "swept_interference", "target": Path(sw["moving_path"]).name, **f}
            )

    for bc in bore_checks or []:
        center_xy = _require_2d_pair(bc.get("bore_center_xy", [0.0, 0.0]), "bore_center_xy")
        part_tol = (
            float(bc["part_xy_tol_mm"])
            if bc.get("part_xy_tol_mm") is not None
            else base_profile.part_xy_tol_mm
        )
        res = check_tolerance_stackup_impl(
            part_path=Path(bc["part_path"]),
            target_bore_nominal_mm=_require_finite(
                bc["target_bore_nominal_mm"], "target_bore_nominal_mm"
            ),
            target_bore_tol_mm=_require_finite(
                bc.get("target_bore_tol_mm", 0.15), "target_bore_tol_mm"
            ),
            bore_axis=str(bc.get("bore_axis", "z")),
            bore_center_xy=center_xy,
            part_xy_tol_mm=part_tol,
            min_clearance_mm=_require_finite(
                bc.get("min_clearance_mm", 0.10), "min_clearance_mm"
            ),
            max_play_mm=_require_finite(bc.get("max_play_mm", 0.80), "max_play_mm"),
        )
        bore_results.append(res)
        for f in res["findings"]:
            all_findings.append(
                {"gate": "tolerance_stackup", "target": Path(bc["part_path"]).name, **f}
            )

    fail_count = sum(1 for f in all_findings if f["severity"] == "fail")
    warn_count = sum(1 for f in all_findings if f["severity"] == "warn")
    return {
        "pipeline": "mechanical_verification",
        "status": _overall_status(all_findings),
        "summary": {
            "parts_checked": len(part_results),
            "sweeps_checked": len(sweep_results),
            "bore_checks": len(bore_results),
            "fail_count": fail_count,
            "warn_count": warn_count,
        },
        "fdm_printability": part_results,
        "swept_interference": sweep_results,
        "tolerance_stackup": bore_results,
        "action_items": sorted(
            all_findings, key=lambda x: (0 if x["severity"] == "fail" else 1, x["target"])
        ),
    }
