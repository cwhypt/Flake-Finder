"""python -m flakeid.manual --help"""
import argparse
from pathlib import Path
import sys

from .config import Settings


def main(argv=None):
    parser = argparse.ArgumentParser(description="Manual microscope: coordinate-free maps and contrast tuning")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Create settings for one objective (5x, 10x, etc.)")
    init.add_argument("settings")
    init.add_argument("--objective", default="10x")
    init.add_argument("--pixel-um", type=float)
    stitch = sub.add_parser("stitch", help="Stitch overlapping photos taken with ONE objective and fixed orientation")
    stitch.add_argument("images", nargs="+")
    stitch.add_argument("--settings", required=True)
    stitch.add_argument("-o", "--output", required=True)
    detect = sub.add_parser("detect", help="Preview contrast candidates without a thickness calibration")
    detect.add_argument("image")
    detect.add_argument("--settings", required=True)
    detect.add_argument("-o", "--output", required=True)
    detect.add_argument("--mask", help="Coverage mask, required for maps with empty borders")
    detect.add_argument("--substrate", nargs=4, type=int, action='append', metavar=("X", "Y", "W", "H"), help="Bare substrate ROI; repeat for multiple regions")
    detect.add_argument('--exclude', nargs=4, type=int, action='append', metavar=('X', 'Y', 'W', 'H'), help='Exclude overlay / contamination; repeat as needed')
    detect.add_argument('--measure', nargs=4, type=int, action='append', metavar=('X', 'Y', 'W', 'H'), help='Measure local RGB contrast without inferring layers')
    detect.add_argument("--min-contrast", type=float)
    detect.add_argument("--min-area-px", type=int)
    sub.add_parser("gui", help="Open photo selection, stitching and contrast-tuning desktop window")
    match = sub.add_parser('match', help='Search a high-magnification view inside one low-magnification photograph')
    match.add_argument('low')
    match.add_argument('high')
    match.add_argument('--ratio', type=float, required=True, help='Nominal high/low ratio, e.g. 5 for 50x/10x on the same camera')
    match.add_argument('-o', '--output', required=True, help='New JSON result filename; requires visual review')
    terraces = sub.add_parser('terraces', help='Propose uniform-colour regions within an image or target box')
    terraces.add_argument('image')
    terraces.add_argument('--settings', required=True)
    terraces.add_argument('-o', '--output', required=True)
    terraces.add_argument('--roi', nargs=4, type=int, metavar=('X', 'Y', 'W', 'H'))
    terraces.add_argument('--substrate', nargs=4, type=int, action='append', metavar=('X', 'Y', 'W', 'H'))
    terraces.add_argument('--exclude', nargs=4, type=int, action='append', metavar=('X', 'Y', 'W', 'H'))
    terraces.add_argument('--mask')
    terraces.add_argument('--layer-reference', help='Opt-in experimental reference JSON; no verified layer inference')
    args = parser.parse_args(argv)
    try:
        if args.command == "gui":
            from .gui import run
            run()
            return 0
        if args.command == 'match':
            import json
            from .images import read_image
            from .register import match_views
            output = Path(args.output)
            if output.exists():
                raise ValueError('Matching output already exists')
            report = match_views(read_image(args.low), read_image(args.high), args.ratio)
            report.update(low=str(Path(args.low).resolve()), high=str(Path(args.high).resolve()))
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n', encoding='utf-8')
            print(report['status'] + ': ' + report['reason'])
            return 2 if report['status'] in ('no_match', 'weak', 'ambiguous') else 0
        if args.command == "init":
            if Path(args.settings).exists():
                raise ValueError("Settings already exist; edit them or select another filename")
            Settings(objective=args.objective, pixel_um=args.pixel_um).save(args.settings)
            print("Saved settings. pixel_um=null means uncalibrated; no physical sizes or thickness inferred.")
            return 0
        settings = Settings.load(args.settings)
        if args.command == 'terraces':
            import json
            from dataclasses import asdict
            import cv2
            import numpy as np
            from .images import read_image
            from .contrast import detect
            from .terraces import analyze, export as export_terraces
            from .layers import LayerModel
            from .project import checksum
            mask_path = Path(args.mask) if args.mask else Path(args.image).with_name(Path(args.image).stem + '_mask.png')
            mask = None
            if mask_path.exists():
                mask = cv2.imdecode(np.fromfile(str(mask_path), np.uint8), cv2.IMREAD_GRAYSCALE)
                if mask is None:
                    raise ValueError('Cannot read coverage mask')
            elif args.mask:
                raise ValueError('Coverage mask does not exist')
            image = read_image(args.image)
            detection = detect(image, settings, mask, substrate_rois=args.substrate, exclude_rois=args.exclude)
            model = LayerModel.load(args.layer_reference) if args.layer_reference else None
            image_hash = checksum(args.image)
            result = analyze(image, detection, settings, args.roi, model=model, image_hash=image_hash)
            result['report'].update(image=str(Path(args.image).resolve()), settings=asdict(settings),
                                    image_sha256=image_hash, substrate_rois=args.substrate, exclude_rois=args.exclude,
                                    background_method=detection['background_method'], effective_threshold=detection['threshold'])
            export_terraces(result, args.output)
            print('%d terrace proposals; inspect terraces.png and unassigned pixels. Layer results, if requested, are experimental.' % len(result['report']['terraces']))
            return 0
        if args.command == "stitch":
            from .stitch import stitch
            # Expand globs explicitly so quoted patterns work on Windows.
            import glob
            paths = []
            for item in args.images:
                matches = sorted(glob.glob(item)) if glob.has_magic(item) else [item]
                if not matches:
                    raise ValueError("No images match: " + item)
                paths.extend(matches)
            report = stitch(paths, settings, args.output)
            return 2 if len(report['maps']) > 1 or any(m['status'] == 'conflicting_matches' for m in report['maps']) else 0
        if args.min_contrast is not None:
            settings.min_contrast = args.min_contrast
        if args.min_area_px is not None:
            settings.min_area_px = args.min_area_px
        settings.validate()
        # Discover the companion coverage mask for our exported maps automatically.
        mask = args.mask
        companion = Path(args.image).with_name(Path(args.image).stem + "_mask.png")
        if mask is None and companion.exists():
            mask = companion
        from .contrast import export
        report = export(args.image, settings, args.output, mask, substrate_rois=args.substrate,
                        exclude_rois=args.exclude, measurement_rois=args.measure)
        print("%d contrast candidates; effective threshold %.4f. Inspect candidates.png; no thickness inferred." %
              (report['candidate_count'], report['effective_threshold']))
        return 0
    except (ValueError, OSError) as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
