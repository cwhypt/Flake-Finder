"""Translation-only stitching with no stage metadata and explicit disconnected maps."""
from dataclasses import asdict
from pathlib import Path
import json

import cv2
import numpy as np

from .images import read_image, write_image
from .regions import rectangles_mask


def features(image, settings, exclusions=None):
    h, w = image.shape[:2]
    scale = min(1.0, settings.match_max_size / max(h, w))
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if scale < 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    # Divide by actual dimensions, since resize rounds each axis separately.
    factor = np.array([w / gray.shape[1], h / gray.shape[0]])
    mask = (~rectangles_mask(image.shape, exclusions, 'Exclusion ROI')).astype(np.uint8) * 255
    mask = cv2.resize(mask, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_NEAREST)
    keypoints, desc = cv2.SIFT_create(nfeatures=6000).detectAndCompute(gray, mask)
    points = np.array([k.pt for k in keypoints], np.float32).reshape(-1, 2) * factor
    return points, desc


def match_pair(a, b, shape_a, shape_b, settings):
    """Return origin_b - origin_a in original pixels, or a reviewable rejection."""
    pa, da = a
    pb, db = b
    report = dict(status="rejected", reason="too few distinctive features")
    if da is None or db is None or min(len(da), len(db)) < settings.min_matches:
        return report
    matcher = cv2.BFMatcher()
    def good(x, y):
        return {m.queryIdx: m.trainIdx for pair in matcher.knnMatch(x, y, k=2)
                if len(pair) == 2 for m, n in [pair] if m.distance < 0.7 * n.distance}
    forward, backward = good(da, db), good(db, da)
    pairs = [(i, j) for i, j in forward.items() if backward.get(j) == i]
    report["matches"] = len(pairs)
    if len(pairs) < settings.min_matches:
        return report
    x = pa[[p[0] for p in pairs]].astype(np.float32)
    y = pb[[p[1] for p in pairs]].astype(np.float32)
    # This first model detects rotation/scale so unsupported motion is not silently forced to translation.
    tol = settings.match_error_px
    affine, mask = cv2.estimateAffinePartial2D(y, x, method=cv2.RANSAC,
                                             ransacReprojThreshold=tol, maxIters=4000, confidence=0.999)
    if affine is None:
        return dict(report, reason="no consistent transform")
    linear = affine[:, :2]
    if np.max(np.abs(linear - np.eye(2))) > 0.015:
        # (b -> a; rotation_deg is how far the new image must be turned to lie on the reference)
        found = mask.ravel().astype(bool)
        similarity = dict(rotation_deg=float(np.degrees(np.arctan2(affine[1, 0], affine[0, 0]))),
                          scale=float(np.hypot(affine[0, 0], affine[1, 0])),
                          inliers=int(found.sum()), inlier_ratio=float(found.mean()))
        return dict(report, reason="rotation or scale change: use one objective and fixed camera orientation",
                    similarity=similarity)
    selected = mask.ravel().astype(bool)
    shift = np.median((x - y)[selected], axis=0)
    errors = np.linalg.norm(x - y - shift, axis=1)
    selected = errors <= tol
    if selected.sum() < settings.min_matches or selected.mean() < settings.min_inlier_ratio:
        return dict(report, reason="insufficient translation agreement", inliers=int(selected.sum()))
    shift = np.median((x - y)[selected], axis=0)
    ha, wa = shape_a[:2]
    hb, wb = shape_b[:2]
    overlap = np.maximum(0, np.minimum([wa, ha], shift + [wb, hb]) - np.maximum([0, 0], shift))
    fraction = float(np.prod(overlap) / min(wa * ha, wb * hb))
    if fraction < settings.min_overlap:
        return dict(report, reason="too little overlap", overlap=fraction)
    # Keep the normal 8%-of-frame spread check, but do not require a
    # narrow valid overlap strip to be wider than itself. Its inliers must
    # still span at least half the strip in the constrained direction.
    extent = np.ptp(x[selected], axis=0)
    required_extent = 0.08 * np.array([wa, ha])
    if settings.min_overlap < .08:
        required_extent = np.minimum(required_extent, 0.5 * overlap)
    if np.any(extent < required_extent):
        return dict(report, reason="matches occupy too small an area")
    return dict(report, status="matched", reason="translation fit; inspect mosaic",
                shift_px=shift.tolist(), inliers=int(selected.sum()),
                inlier_ratio=float(selected.mean()), overlap=fraction,
                residual_px=float(np.median(np.linalg.norm(x[selected] - y[selected] - shift, axis=1))))


def solve_positions(count, edges, tolerance):
    """Joint least squares per connected component; preserve isolated frames."""
    remaining = set(range(count))
    components = []
    while remaining:
        group = {min(remaining)}
        while True:
            expanded = group | {e[k] for e in edges if e['a'] in group or e['b'] in group for k in ('a', 'b')}
            if expanded == group:
                break
            group = expanded
        remaining -= group
        ids = sorted(group)
        index = {v: k for k, v in enumerate(ids)}
        local = [e for e in edges if e['a'] in group and e['b'] in group]
        A = np.zeros((len(local) + 1, len(ids)))
        B = np.zeros((len(local) + 1, 2))
        A[0, 0] = 1
        for row, edge in enumerate(local, 1):
            A[row, index[edge['a']]] = -1
            A[row, index[edge['b']]] = 1
            B[row] = edge['shift_px']
        pos = np.linalg.lstsq(A, B, rcond=None)[0]
        error = np.linalg.norm(A[1:] @ pos - B[1:], axis=1)
        inconsistent = bool(len(error) and np.max(error) > tolerance)
        components.append(dict(indices=ids, positions=pos, needs_review=inconsistent,
                               max_loop_error_px=float(np.max(error)) if len(error) else 0.0))
    return components


def render(paths, positions, max_pixels):
    """Nearest-interior ownership: no blended double edges; missing pixels have a mask."""
    positions = np.rint(positions).astype(int)
    origin = positions.min(axis=0)
    positions -= origin
    shapes = [read_image(p).shape[:2] for p in paths]
    size = np.max([pos + [shape[1], shape[0]] for pos, shape in zip(positions, shapes)], axis=0)
    w, h = map(int, size)
    if w * h > max_pixels:
        raise ValueError("Map exceeds max_canvas_pixels; use smaller groups or increase the explicit limit")
    canvas = np.zeros((h, w, 3), np.uint8)
    weight = np.zeros((h, w), np.float32)
    for path, (x, y), (ih, iw) in zip(paths, positions, shapes):
        image = read_image(path)
        yy, xx = np.ogrid[:ih, :iw]
        score = np.minimum(np.minimum(xx + 1, iw - xx), np.minimum(yy + 1, ih - yy)).astype(np.float32)
        roi = weight[y:y + ih, x:x + iw]
        take = score > roi
        canvas[y:y + ih, x:x + iw][take] = image[take]
        roi[take] = score[take]
    return canvas, (weight > 0).astype(np.uint8) * 255, positions


def stitch(paths, settings, output, log=print, exclusions=None):
    settings.validate()
    paths = [Path(p).resolve() for p in paths]
    if not paths or len(set(paths)) != len(paths):
        raise ValueError("Select at least one image; duplicate paths are not allowed")
    exclusions = exclusions or [[] for _ in paths]
    if len(exclusions) != len(paths):
        raise ValueError('Need one exclusion list per image')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("Choose an empty output folder to preserve existing results")
    descriptors, shapes = [], []
    for path, excluded in zip(paths, exclusions):
        log("Features: " + path.name)
        image = read_image(path)
        shapes.append(image.shape)
        descriptors.append(features(image, settings, excluded))
    pairs = []
    # Compare all pairs to support hand motion, revisits and input in arbitrary order.
    for i in range(len(paths)):
        for j in range(i + 1, len(paths)):
            log("Match: %s / %s" % (paths[i].name, paths[j].name))
            pairs.append(dict(a=i, b=j, **match_pair(descriptors[i], descriptors[j], shapes[i], shapes[j], settings)))
    components = solve_positions(len(paths), [p for p in pairs if p['status'] == 'matched'], settings.match_error_px)
    report = dict(schema_version=1, objective=settings.objective, settings=asdict(settings),
                  exclusions=exclusions,
                  coordinate_system="relative image pixels, no stage coordinates", images=[str(p) for p in paths],
                  pairs=pairs, maps=[], status="inspect_required")
    for number, component in enumerate(components, 1):
        ids = component['indices']
        name = "map_%02d" % number
        # Do not render an inconsistent graph as if it were a usable map.
        if component['needs_review']:
            report['maps'].append(dict(name=name, indices=ids, status="conflicting_matches",
                                       max_loop_error_px=component['max_loop_error_px']))
            continue
        image, mask, pos = render([paths[i] for i in ids], component['positions'], settings.max_canvas_pixels)
        write_image(output / (name + ".png"), image)
        write_image(output / (name + "_mask.png"), mask)
        report['maps'].append(dict(name=name, indices=ids, positions_px=pos.tolist(),
                                   status="unconnected" if len(ids) == 1 and len(paths) > 1 else "inspect_required",
                                   max_loop_error_px=component['max_loop_error_px']))
    (output / "stitch.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    log("Wrote %d separate map(s); inspect seams and stitch.json." % len(components))
    return report
