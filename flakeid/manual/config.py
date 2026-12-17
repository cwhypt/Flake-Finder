"""Validated settings, independent of the BX51 thickness calibration."""
import json
import math
from dataclasses import asdict, dataclass, fields
from pathlib import Path


@dataclass
class Settings:
    objective: str = "10x"
    pixel_um: float = None
    min_contrast: float = 0.06
    min_area_px: int = 30
    background_sigma_px: float = 80.0
    noise_sigma: float = 4.0
    smooth_sigma_px: float = 1.0
    border_px: int = 5
    match_max_size: int = 1600
    min_matches: int = 12
    min_inlier_ratio: float = 0.4
    match_error_px: float = 3.0
    min_overlap: float = 0.12
    max_canvas_pixels: int = 40000000
    terrace_min_area_px: int = 80
    terrace_colour_tolerance: float = 0.03
    terrace_gradient_max: float = 0.02
    terrace_scale: float = 0.5
    terrace_edge_px: int = 1

    def validate(self):
        if not isinstance(self.objective, str) or not self.objective.strip():
            raise ValueError("objective must be a nonempty label, e.g. 5x or 10x")
        for name in ("pixel_um", "min_contrast", "background_sigma_px", "noise_sigma",
                     "smooth_sigma_px", "match_error_px", "terrace_colour_tolerance", "terrace_gradient_max", "terrace_scale"):
            v = getattr(self, name)
            if name == "pixel_um" and v is None:
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
                raise ValueError(name + " must be finite and positive")
        for name, lower in (("min_area_px", 1), ("border_px", 0), ("match_max_size", 128),
                            ("min_matches", 4), ("max_canvas_pixels", 1), ("terrace_min_area_px", 4), ("terrace_edge_px", 0)):
            v = getattr(self, name)
            if type(v) is not int or v < lower:
                raise ValueError(name + " must be an integer >= " + str(lower))
        for name in ("min_inlier_ratio", "min_overlap"):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 < v <= 1:
                raise ValueError(name + " must be in (0, 1]")
        if not 0.1 <= self.terrace_scale <= 1:
            raise ValueError('terrace_scale must be in [0.1, 1]')
        return self

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("settings must be a JSON object")
        extra = set(data) - {f.name for f in fields(cls)}
        if extra:
            raise ValueError("unknown settings: " + ", ".join(sorted(extra)))
        return cls(**data).validate()

    def save(self, path):
        self.validate()
        Path(path).write_text(json.dumps(asdict(self), indent=2, allow_nan=False) + "\n", encoding="utf-8")
