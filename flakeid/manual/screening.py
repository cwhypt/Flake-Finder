"""Rhombohedral-graphite screening of manual exploration photos, using the original analysis.

Only the microscope operation differs from the motorized workflow.  The analysis (segmentation, colour path,
clean-core scoring, ranking) is the original ``flakeid.pipeline.find_flakes(..., rhombo=...)`` and
``flakeid.rhombo.select``; this module feeds it a manual photograph and turns its answer into the proposal rows the
manual Run tab already understands (``candidate_id``, ``bbox_*``, ``area_px``, ``contrast_norm``, ...).

Camera-dependent constants of ``flakeid.rhombo`` (colour path, tolerance, layer window, area thresholds) were measured
on the original BX51/XC10 camera.  A local JSON profile overrides them for the manual microscope camera, without
editing the original module::

    {"name": "manual-10x",
     "oxide_shift_nm": 0,                     # "auto" (estimate from the substrate colour) | number | 0
     "window_layers": [3, 25],
     "min_target_um2": 300,
     "tol": {"10x": 0.07},
     "path":        {"10x": [[0,0,0], [-0.12,-0.05,0], ...]},   # contrast (R,G,B) from the substrate
     "path_layers": {"10x": [0, 1.3, ...]}}                      # layer number at each path point

Without a profile the original constants are used.  Whether they fit another camera has to be checked: see
``colour_report`` (distance of the strongest flakes of a photo from the colour path).
"""
import contextlib
import csv
import json
import tempfile
from pathlib import Path

import numpy as np

PROFILE_KEYS = {"name", "oxide_shift_nm", "window_layers", "min_target_um2", "min_uniform_um2", "tol", "path",
                "path_layers", "exclude_flags", "max_targets", "support_guard"}
DEFAULT_EXCLUDE = ("thick_or_bulk", "low_contrast", "no_signal")


class ScreeningUnavailable(ValueError):
    """Screening cannot run for this photo (missing sample info, pixel size, ...); callers fall back to blobs."""


def load_profile(path):
    return validate_profile(json.loads(Path(path).read_text(encoding="utf-8")))


def validate_profile(data):
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("rhombo profile must be a JSON object")
    extra = set(data) - PROFILE_KEYS
    if extra:
        raise ValueError("unknown rhombo profile keys: " + ", ".join(sorted(extra)))
    shift = data.get("oxide_shift_nm", 0)
    if shift != "auto" and (isinstance(shift, bool) or not isinstance(shift, (int, float)) or not np.isfinite(shift)):
        raise ValueError("oxide_shift_nm must be 'auto' or a number")
    if "window_layers" in data:
        w = data["window_layers"]
        if not (isinstance(w, (list, tuple)) and len(w) == 2 and all(isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v) for v in w) and 0 <= w[0] < w[1]):
            raise ValueError("window_layers must be [low, high]")
    for key in ("min_target_um2", "min_uniform_um2"):
        if key in data and not (isinstance(data[key], (int, float)) and not isinstance(data[key], bool) and np.isfinite(data[key]) and data[key] > 0):
            raise ValueError(key + " must be positive")
    for mag, pts in (data.get("path") or {}).items():
        arr = np.asarray(pts, float)
        lay = np.asarray((data.get("path_layers") or {}).get(mag, []), float)
        if arr.ndim != 2 or arr.shape[1] != 3 or len(arr) < 2 or not np.isfinite(arr).all() or np.any(np.linalg.norm(np.diff(arr, axis=0), axis=1) < 1e-9):
            raise ValueError("path[%s] must be a list of >= 2 [R, G, B] points" % mag)
        if lay.ndim != 1 or len(lay) != len(arr) or not np.isfinite(lay).all() or np.any(np.diff(lay) <= 0):
            raise ValueError("path_layers[%s] must increase and match the path length" % mag)
    for mag, v in (data.get("tol") or {}).items():
        if not (isinstance(v, (int, float)) and 0 < v < 1):
            raise ValueError("tol[%s] must be in (0, 1)" % mag)
    if 'max_targets' in data and (type(data['max_targets']) is not int or data['max_targets'] < 1):
        raise ValueError('max_targets must be a positive integer')
    if 'support_guard' in data and type(data['support_guard']) is not bool:
        raise ValueError('support_guard must be boolean')
    return data


@contextlib.contextmanager
def applied(profile):
    """Use the local camera profile for the duration: flakeid.rhombo.profile() (the original module's own override, the
    constants themselves are never touched; thread-local, so nothing leaks or races)."""
    from .. import rhombo as RH
    profile = validate_profile(profile or {})
    saved_shift = RH._shift
    try:
        with RH.profile(profile):
            yield RH
    finally:
        RH._shift = saved_shift


LOCAL_PROFILE = Path(__file__).resolve().parents[2] / "configs" / "manual" / "rhombo_local.json"


def sample_info_for(project, sample_group):
    """The sample's screening info stored in the project ({} if none)."""
    return dict((project.data.get("sample_info") or {}).get((sample_group or "").strip(), {}))


def set_sample_info(project, sample_group, material, oxide_nm, screening="rhombo"):
    """Record the sample's material and oxide thickness (the manual photo carries neither).  screening: 'rhombo'|'off'."""
    group = (sample_group or "").strip()
    if not group:
        raise ValueError("Give the sample / chip group first")
    if screening not in ("rhombo", "off"):
        raise ValueError("screening must be 'rhombo' or 'off'")
    if not str(material or "").strip():
        raise ValueError("material must be named, e.g. graphite")
    if isinstance(oxide_nm, bool) or not isinstance(oxide_nm, (int, float)) or not np.isfinite(oxide_nm) or not 0 < oxide_nm < 5000:
        raise ValueError("oxide_nm must be a thickness in nm, e.g. 285")
    info = dict(material=str(material).strip().lower(), oxide_nm=float(oxide_nm), screening=screening)
    if project.data.get('sample_info', {}).get(group) != info:
        for record in project.data['images']:
            if record.get('sample_group', record.get('source_group', '')) == group:
                for key in ('detail_analysis', 'detail_warning', 'detail_review', 'colour_diagnostics', 'original_analysis', 'screening_summary', 'screening_warning',
                            'detection_proposals', 'blob_proposals', 'analysis_summary'):
                    record.pop(key, None)
    project.data.setdefault("sample_info", {})[group] = info
    return project.data["sample_info"][group]


def active_profile(project=None, record=None):
    """The camera profile: the project's own ('screening_profile' dict), else configs/manual/rhombo_local.json, else {}."""
    inline = project.data.get("screening_profile") if project is not None else None
    profile = {} if project is not None and project.data.get('simulation') else (
        validate_profile(inline) if inline else (load_profile(LOCAL_PROFILE) if LOCAL_PROFILE.is_file() else {}))
    if project is not None and record is not None:
        from .colourcal import resolve
        profile = resolve(project, record, profile)
    return profile


def prepare_input(photo, detection):
    prepared = photo.copy()
    substrate = detection['substrate_mask'] & detection['valid']
    if substrate.any():
        prepared[~detection['valid']] = np.median(photo[substrate], axis=0)
    return prepared


def sample_requirements(sample_info, settings):
    """(material, oxide_nm, pixel_um), or ScreeningUnavailable naming what is missing."""
    info = sample_info or {}
    material, oxide = info.get("material"), info.get("oxide_nm")
    missing = []
    if not material:
        missing.append("sample material")
    if not isinstance(oxide, (int, float)) or isinstance(oxide, bool) or oxide <= 0:
        missing.append("oxide thickness (nm)")
    if not settings.pixel_um:
        missing.append("pixel size (um/px) of the %s objective" % settings.objective)
    if missing:
        raise ScreeningUnavailable("rhombohedral screening needs: " + ", ".join(missing))
    return str(material), float(oxide), float(settings.pixel_um)


def _image_data(photo_bgr, pixel_um, name):
    from ..io import ImageData
    rgb = np.ascontiguousarray(photo_bgr[..., ::-1])
    return ImageData(rgb=rgb, path=Path(name), pixel_um=pixel_um, pixel_um_source="manual objective calibration",
                     metadata={}, max_value=255)


def _fixed_shift(profile):
    s = (profile or {}).get("oxide_shift_nm", 0)
    return 0.0 if s in (None, "auto") else float(s)


def screen(photo_bgr, settings, sample_info, profile=None, name="manual_photo"):
    """Rank the photo's flakes with the original rhombohedral screening.

    Returns dict(candidates, n_flakes, n_terraces, n_targets, oxide_shift_nm, warnings, pixel_um).  ``candidates`` are
    the "worth imaging" targets (best first) as proposal rows: the manual Run-tab keys plus flake_id, score, layers,
    core_um2, quality, target_x_px/target_y_px and source='rhombo'.  Raises ScreeningUnavailable when the sample or
    objective is not configured.
    """
    from ..pipeline import find_flakes
    if settings.objective.lower() != '10x':
        raise ScreeningUnavailable('Exploration rhombo screening currently uses a 10x colour path; other objectives need their own adapter')
    material, oxide_nm, pixel_um = sample_requirements(sample_info, settings)
    profile = validate_profile(profile or {})
    warnings = []
    if '10x' not in (profile.get('path') or {}):
        warnings.append('Using original-camera 10x colour path; layer estimates are unverified for this camera.')
    with applied(profile) as RH:
        if not RH.applies(material, oxide_nm, "on"):
            raise ScreeningUnavailable("rhombohedral screening is for graphite, not " + material)
        data = _image_data(photo_bgr, pixel_um, name)
        shift = profile.get("oxide_shift_nm", 0)
        if shift == "auto":
            probe = find_flakes(data, material, oxide_nm, pixel_um=pixel_um, refine_oxide_thickness=False,
                                rhombo={"oxide_shift_nm": 0.0})
            est, misfit = RH.oxide_shift_from_substrate(probe._substrate_rgb)
            if est is None:
                warnings.append("oxide shift not estimable from the substrate colour (misfit %.3f); using 0" % misfit)
                est = 0.0
            shift = est
        result = find_flakes(data, material, oxide_nm, pixel_um=pixel_um, refine_oxide_thickness=False,
                             rhombo={"oxide_shift_nm": float(shift)})
        with tempfile.TemporaryDirectory(prefix="flakeid-rhombo-") as tmp:
            flakes_csv, ter_csv = Path(tmp, "p_flakes.csv"), Path(tmp, "p_terraces.csv")
            result.to_csv(flakes_csv, ter_csv)
            rows = RH.select(str(ter_csv), exclude=tuple(profile.get("exclude_flags", DEFAULT_EXCLUDE)),
                             min_core_um2=RH.MIN_TARGET_UM2, log=lambda *a, **k: None)
            with open(ter_csv, newline="") as fh:
                table = list(csv.DictReader(fh))
            terraces = {t["terrace_id"]: t for t in table}
            funnel = _funnel(RH, table, tuple(profile.get("exclude_flags", DEFAULT_EXCLUDE)), RH.MIN_TARGET_UM2, len(rows))
    # The complete selection, in the original's order: the per-cm2 list (targetlist.py) and the review lists cut it for
    # display only.  A profile's own max_targets still caps it (unset: no cap).
    limit = profile.get("max_targets")
    cands = [_proposal(i + 1, r, terraces.get(str(r["terrace_id"])), pixel_um) for i, r in enumerate(rows[:int(limit)] if limit else rows)]
    from dataclasses import asdict
    from .catalogue import clean_json
    return dict(candidates=cands, funnel=funnel, n_flakes=len(result.flakes), n_terraces=len(result.terraces), n_targets=len(rows),
                oxide_shift_nm=float(shift), warnings=warnings, pixel_um=pixel_um,
                substrate_rgb=np.asarray(result._substrate_rgb, float).tolist(),
                original_tables=clean_json(dict(flakes=[asdict(r) for r in result.flakes],
                                                terraces=[asdict(r) for r in result.terraces])))


def _funnel(RH, table, exclude, min_core_um2, selected):
    """Where the original ``rhombo.select`` filters lose the terraces of one photo (display only; same tests, same order).

    Counts only: no threshold is changed and nothing is added back.  Used to explain an empty target list."""
    def num(v, d=float("nan")):
        try:
            x = float(v)
        except (TypeError, ValueError):
            return d
        return x if x == x else d
    flags, below, above, small = {}, 0, 0, 0
    excluded = in_window = passed = 0
    best_layers, best_core = None, 0.0
    low, high = RH.window()
    for t in table:
        hit = set(filter(None, (t.get("quality") or "").split(";"))) & set(exclude)
        n = num(t.get("layers"))
        if n == n and (best_layers is None or n > best_layers):
            best_layers = n
        if hit:
            excluded += 1
            for flag in hit:
                flags[flag] = flags.get(flag, 0) + 1
            continue
        if not RH.in_window(n):
            if n == n and n < low:
                below += 1
            else:
                above += 1
            continue
        in_window += 1
        core = max(num(t.get("core_um2"), 0.0), num(t.get("flake_core_um2"), 0.0))
        best_core = max(best_core, core)
        if core >= min_core_um2:
            passed += 1
        else:
            small += 1
    return dict(terraces=len(table), excluded=excluded, excluded_flags=flags, below_window=below, above_window=above,
                in_window=in_window, core_too_small=small, passed=passed, selected=int(selected),
                window=[float(low), float(high)], min_core_um2=float(min_core_um2),
                max_layers=None if best_layers is None else round(float(best_layers), 1),
                best_core_in_window_um2=round(float(best_core), 1))


def _proposal(rank, row, terrace, pixel_um):
    """A target row as a manual-proposal dict (keeps the keys the Run tab and pin_proposal read)."""
    t = terrace or {}

    def num(key, default=0.0):
        try:
            v = float(t.get(key))
        except (TypeError, ValueError):
            return default
        return v if v == v else default
    cr, cg, cb = num("contrast_r"), num("contrast_g"), num("contrast_b")
    return dict(candidate_id=rank, source="rhombo", rank=rank, flake_id=int(float(row["flake_id"])),
                terrace_id=int(float(row["terrace_id"])), score=float(row["score"]), layers=int(row["layers"]),
                core_um2=float(row["clean_area_um2"]), quality=row.get("quality", ""),
                x_px=num("x_px"), y_px=num("y_px"),
                target_x_px=float(row["target_x_px"]), target_y_px=float(row["target_y_px"]),
                bbox_x=int(num("bbox_x_px")), bbox_y=int(num("bbox_y_px")),
                bbox_w=max(int(num("bbox_w_px")), 1), bbox_h=max(int(num("bbox_h_px")), 1),
                area_px=int(round(num("area_um2") / pixel_um ** 2)), area_um2=num("flake_area_um2", num("area_um2")),
                contrast_r=cr, contrast_g=cg, contrast_b=cb, contrast_norm=float(np.linalg.norm([cr, cg, cb])))


def colour_report(photo_bgr, settings, sample_info, profile=None, top=8):
    """Strongest terraces of a photo and their distance from the current colour path: a quick check of whether the
    path fits this camera (strong flakes far from the path mean it needs localizing)."""
    from ..pipeline import find_flakes
    material, oxide_nm, pixel_um = sample_requirements(sample_info, settings)
    with applied(profile) as RH:
        result = find_flakes(_image_data(photo_bgr, pixel_um, "report"), material, oxide_nm, pixel_um=pixel_um,
                             refine_oxide_thickness=False, rhombo={"oxide_shift_nm": _fixed_shift(profile)})
        rows = []
        for t in result.terraces:
            c = np.array([t.contrast_r, t.contrast_g, t.contrast_b])
            dist, n = RH._project(c, RH._path("10x"), RH.PATH_LAYERS["10x"])
            rows.append(dict(terrace_id=t.terrace_id, area_um2=round(t.area_um2, 1), contrast=c.round(3).tolist(),
                             path_distance=round(float(dist), 3), layers_on_path=round(float(n), 1),
                             on_path=bool(dist <= RH.TOL["10x"])))
    rows.sort(key=lambda r: -float(np.linalg.norm(r["contrast"])))
    return rows[:top]


def annotate(overlay_bgr, candidates):
    """Draw ranked targets (rank, layers) on a copy of the overlay."""
    import cv2
    out = overlay_bgr.copy()
    for c in candidates:
        x, y, w, h = c["bbox_x"], c["bbox_y"], c["bbox_w"], c["bbox_h"]
        cv2.rectangle(out, (x, y), (x + w - 1, y + h - 1), (0, 200, 0), 2)
        cx, cy = int(c["target_x_px"]), int(c["target_y_px"])
        cv2.drawMarker(out, (cx, cy), (0, 0, 255), cv2.MARKER_CROSS, 24, 2)
        cv2.putText(out, "#%d %dL" % (c["rank"], c["layers"]), (x, max(16, y - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                    (0, 200, 0), 2)
    return out
