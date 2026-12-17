"""Opt-in empirical RGB reference curve; never interprets a colour match as verified layers."""
from copy import deepcopy
from pathlib import Path
import json
import math

import numpy as np


class LayerModel:
    def __init__(self, data):
        self.data = deepcopy(data)
        if not isinstance(data, dict) or data.get('schema_version') != 1:
            raise ValueError('Unsupported layer-reference format')
        if not isinstance(data.get('objective'), str) or not data['objective']:
            raise ValueError('Layer reference needs an objective label')
        if data.get('source') not in ('other_agent_unverified', 'operator_reference', 'independent_measurement'):
            raise ValueError('Specify the source of the layer references')
        anchors = data.get('anchors')
        if not isinstance(anchors, list) or not 2 <= len(anchors) <= 30:
            raise ValueError('Provide 2 to 30 independently selected reference levels')
        levels, colours = [], []
        for anchor in anchors:
            level = anchor.get('layers')
            colour = anchor.get('contrast_rgb')
            if type(level) is not int or not 1 <= level <= 1000:
                raise ValueError('Reference layers must be integers from 1 to 1000')
            if not isinstance(colour, list) or len(colour) != 3 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in colour):
                raise ValueError('Reference contrast_rgb must contain three finite numbers')
            levels.append(level)
            colours.append(colour)
        if levels != sorted(set(levels)):
            raise ValueError('Reference levels must be distinct and increasing')
        self.levels = np.array(levels, float)
        self.colours = np.array(colours, float)
        if np.any(np.linalg.norm(np.diff(self.colours, axis=0), axis=1) < 1e-5):
            raise ValueError('Adjacent reference colours are indistinguishable')
        tolerance = data.get('max_residual', 0.04)
        if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not math.isfinite(tolerance) or tolerance <= 0:
            raise ValueError('max_residual must be finite and positive')
        hashes = data.get('scope_image_hashes', [])
        if not isinstance(hashes, list) or any(not isinstance(v, str) or len(v) != 64 or any(c not in '0123456789abcdef' for c in v) for v in hashes):
            raise ValueError('scope_image_hashes must contain SHA-256 values')
        if data['source'] == 'other_agent_unverified' and not hashes:
            raise ValueError('Unverified agent references must be restricted to their review images')
        self.tolerance = float(tolerance)

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text(encoding='utf-8')))

    def estimate(self, colour, objective, image_hash=None):
        base = dict(source=self.data['source'], verified=False, N_cont=None, candidate_layers=[], intervals=[])
        if objective.lower().replace('×', 'x') != self.data['objective'].lower().replace('×', 'x'):
            return dict(base, status='out_of_scope', reason='Different objective')
        hashes = self.data.get('scope_image_hashes', [])
        if hashes and image_hash not in hashes:
            return dict(base, status='out_of_scope', reason='Image is outside the reference review set')
        c = np.asarray(colour, float)
        if c.shape != (3,) or not np.isfinite(c).all():
            raise ValueError('Measured contrast must be three finite numbers')
        fits, intervals = [], []
        for i in range(len(self.levels) - 1):
            a, delta = self.colours[i], self.colours[i + 1] - self.colours[i]
            d2 = float(delta @ delta)
            t = float((c - a) @ delta / d2)
            closest = a + np.clip(t, 0, 1) * delta
            error = float(np.linalg.norm(c - closest))
            fits.append((error, i, t))
            perpendicular2 = max(0.0, float((c - a) @ (c - a)) - t * t * d2)
            if perpendicular2 <= self.tolerance ** 2:
                halfwidth = np.sqrt(max(0.0, self.tolerance ** 2 - perpendicular2) / d2)
                lo, hi = max(0.0, t - halfwidth), min(1.0, t + halfwidth)
                if lo <= hi:
                    span = self.levels[i + 1] - self.levels[i]
                    intervals.append([float(self.levels[i] + lo * span), float(self.levels[i] + hi * span)])
        error, i, t = min(fits)
        base['residual'] = error
        if error > self.tolerance:
            return dict(base, status='off_curve', reason='Colour does not match the reference trajectory')
        if (i == 0 and t < -1e-6) or (i == len(fits) - 1 and t > 1 + 1e-6):
            return dict(base, status='outside_reference_range', reason='No extrapolation beyond reference levels')
        candidates = [n for n in range(int(self.levels[0]), int(self.levels[-1]) + 1)
                      if any(lo - 1e-6 <= n <= hi + 1e-6 for lo, hi in intervals)]
        continuous = float(self.levels[i] + np.clip(t, 0, 1) * (self.levels[i + 1] - self.levels[i]))
        return dict(base, status='experimental' if len(candidates) == 1 else 'ambiguous',
                    N_cont=continuous, candidate_layers=candidates, intervals=intervals,
                    reason='Empirical colour match only; layer accuracy has not been established')
