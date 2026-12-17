# FlakeIdentifier

Automated search for exfoliated 2D flakes (hBN, graphite / graphene) on SiO2/Si chips, from the microscope to the
heterostructure design. Developed in the Young Lab, UCSB, for building van der Waals devices.

**Who it is for.** The analysis (finding flakes, their thickness and quality in optical images) works on any
microscope's pictures once its camera is calibrated (see [docs/manual.md](docs/manual.md)). The scan program is written
for one setup: an Olympus BX51 microscope with a XIMEA XC10 camera, an Oasis motorised stage and focus drive, and a
coded nosepiece, run through Micro-Manager on a Windows 7 PC with Python 3.8. Another setup needs its own
Micro-Manager configuration, camera calibration and flat fields, and some of the settings in
`flakeid/scope/settings.py` adapted.

**Status.** In daily use in the lab and changing quickly; see [CHANGELOG.md](CHANGELOG.md).

1. **Scan** (microscope PC): an Olympus BX51 with an XIMEA XC10 camera and an Oasis stage, driven from Python through
   Micro-Manager's device drivers. It finds each chip's edges, focuses, scans it at 10x, and images the best flakes at
   100x (optionally the stacking domains of graphite with an IR camera).
2. **Analyse** (on the same PC, while it scans): flakes and terraces from the 10x tiles, thickness from calibrated
   optical contrast, a learned score, the 100x target list, and a zoomable chip viewer with the 100x images.
3. **Design** (any computer): the vdW Stack Designer places flakes from the scans into stacks and checks overlaps and
   shorts. It lives in its own repository, [afylab/flakeid-designer](https://github.com/afylab/flakeid-designer), and
   builds its files from the scan results this repository writes.

## Repository layout

| path | what |
|---|---|
| `flakeid/` | the analysis package: identification (`pipeline`, `segment`, `thickness`), live analysis during a scan (`live`), 100x export and screening (`hundred`, `screen100`), chip viewer (`zoomview`, `livecanvas`), calibration profiles (`profiles/`) |
| `flakeid/scope/` | the scan program for the microscope PC (`python -m flakeid.scope`): devices, chip finding, focus, tiles, 100x, window UI |
| `tools/` | calibration, labelling, model fitting, repairs of built viewers (`reattach_100x.py`), Micro-Manager simulator (`mm_mock/`) |
| `tools/win7/` | the microscope PC (Windows 7, Python 3.8): offline install kit, launcher, Micro-Manager and nosepiece tests |
| `ml/` | research code: neural-network screening experiments (not used by the scan program; see its README) |
| `tools/archive/` | one-off analyses and labelling-set makers from development, kept for reference (see its README) |
| `flats/` | flat fields (not in git; see `flats/README.md`) |
| `find_flakes.py` | command line for one stitched overview image (`python find_flakes.py -h`) |
| `docs/scan_guide.md` | **how to scan**: step-by-step use of the scan program, common mistakes, setup and calibration (also as `docs/scan_guide.pdf`) |
| `docs/manual.md` | **how the analysis works**: flakes, thickness, scores, outputs, calibration, tools and the Python API |

Data (scans, images, results, label sets, flat fields) is not in the repository, including the example chip pictures
the simulator and some examples use (`example images/`).

## Quick starts

**Manual microscope (no motorised stage):** overlapping 5x/10x photographs can be stitched without stage metadata,
with adjustable contrast-candidate detection for a new camera. Run `run_manual.bat` on the prepared Windows
workstation, or `python -m flakeid.manual gui`. See [the manual-microscope quick start](docs/manual-microscope-quickstart.md)
for capture guidance, objective settings and limitations. This workflow is experimental and does not infer calibrated thickness.
Portable projects, saved substrate/exclusion/measurement regions and reviewed cross-objective associations are available
in the [manual-microscope v2 guide](docs/manual-microscope-v2.md), including a local review project for the supplied photographs.
The [v3 terrace guide](docs/manual-microscope-v3.md) covers uniform-colour region proposals, saved boundaries and
optional empirical layer-reference experiments; absolute layer accuracy has not been established.
The default window now opens the [v6 task-oriented workspace](docs/manual-microscope-v6.md), with Capture, Map and Photos pages and optional advanced tools.
The [v7 guide](docs/manual-microscope-v7.md) adds a shared screening route, measured objective calibration, and a 50x adapter for the original high-magnification analysis; this microscope does not require a 100x objective.
The [v8 guide](docs/manual-microscope-v8.md) adds low/high objective comparison, manual terrace seeds in the original analysis engine, and separate photo-ownership and quality review.
The [v9 guide](docs/manual-microscope-v9.md) adds scoped empirical 10x/50x colour calibration, image-separated validation, version activation/rollback, and substrate colour drift diagnostics. Unverified reference fits remain limited to their source images.
The [v10 guide](docs/manual-microscope-v10.md) adds a flake catalogue, original-column CSV reports, a portable OpenSeadragon viewer, per-flake objective checklists and operator-confirmed duplicate merges with history.
The [v11 guide](docs/manual-microscope-v11.md) adds disposable SIFT disk caching without reducing map conflict checks, coverage-mask integrity, and visible acquisition pause reasons.
The [v12 guide](docs/manual-microscope-v12.md) adds per-photo checkpointed batch reanalysis, failure/fallback retry, cancellation and recipe-checked resume for saved photographs.
The [v13 guide](docs/manual-microscope-v13.md) adds a camera-free synthetic replay through the real manual pipeline and queue-safe project switching. Synthetic scales and profiles remain separate from real microscope work.

The [v14 guide](docs/manual-microscope-v14.md) makes acquisition a sequence of focused steps with defaults and one highlighted primary action. The synthetic demo walks through the same selection, objective, photo review, return, map and export flow; the full workbench remains available separately.
The [v4 acquisition guide](docs/manual-microscope-v4.md) describes the camera-folder inbox,
automatic analysis, current-flake workflow, pause/stop controls and reviewed multi-objective photo grouping.
The [v5 local-map guide](docs/manual-microscope-v5.md) covers incremental image-only positioning, revisit hints,
manual drag / landmark corrections and target navigation between the map and Run workstation.

**Analysis on a workstation** (Python 3.9+):

```sh
pip install -r requirements.txt
python find_flakes.py IMAGE hbn 285 --annotate          # one stitched overview image
python -m flakeid.live RUN_FOLDER -o RESULTS            # a Micro-Manager scan (tiles), live or afterwards
python -m flakeid.hundred RUN/<piece>_100x --viewer RESULTS/<piece>/<piece>_tiles_viewer   # 100x images into a viewer
```

**Microscope PC**: build the offline kit on a Mac or Linux machine with the flat fields in `flats/`
(`sh tools/win7/make_kit.sh`), copy `scope_pc_kit/` to the PC and run `setup_scope_pc.bat` there. It installs Python 3.8
into `C:\FlakeID`, creates a desktop shortcut and pins it to the taskbar. Settings: `C:\FlakeID\scan_settings.json`
(see `flakeid/scope/settings.py`). Useful commands: `C:\FlakeID\run_flakeid.bat check`, `... mmtest`, `... objtest`, `... screenshots`. Using it: [docs/scan_guide.md](docs/scan_guide.md).
Later versions install from GitHub with **Update...** on the start screen (or `run_flakeid.bat update`); only new
packages need a new kit. A private fork as `update_repo` needs a read-only token in `C:\FlakeID\github_token.txt`.

**Designer** and **device design in KLayout** (placing microscope pictures of a stack on the chip layout by its
alignment marks): see [afylab/flakeid-designer](https://github.com/afylab/flakeid-designer).

## Development

- **Microscope PC compatibility.** Everything the microscope PC runs (`flakeid/`, `flakeid/scope/`, `tools/win7/`) must work on Windows 7 with Python 3.8: check the syntax
  with `ast.parse(source, feature_version=(3, 8))` (no `X | Y` types at run time, no f-strings reusing their own quote
  character, no `match`), pass `str` (not `Path`) to `np.memmap`, write text as UTF-8 explicitly, and expect Windows file
  locking (virus scanner, indexer): retry renames, never let a status or log write stop a run.
- **Rebuild the kit** after such changes: `sh tools/win7/make_kit.sh` (needs the flat fields in `flats/`), then
  `python3 tools/win7/check_kit.py scope_pc_kit/wheels tools/win7/requirements-py38.txt tools/win7/requirements-mm-py38.txt`
  must report nothing missing.
- **Designer.** afylab/flakeid-designer keeps its own copy of the analysis code (`flakeid/`) to build its runs: a change
  to the analysis that the designer should see is made there too.
- **Tests.** The Micro-Manager simulator tests the scan program without hardware:
  `python tools/mm_mock/run_mock_py.py` (options: `--graphite`, `--mounted`, `--nosepiece`, `--partial`, `--mosaic`,
  `--stage-timeout`, ...). It needs example chip pictures as `example images/` beside the code, which are not in the
  repository: stitched 10x chip pictures (`<name>.jpg`, picked with `--chips`) and 100x pictures in
  `example images/demo_high_magnification/<flake>/*_100x.jpg`. The
  chip viewer pages are checked in real browsers with Playwright.
- **Data** (scans, pictures, results, label sets, flat fields) stays outside the repository.

## License

MIT (see [LICENSE](LICENSE)). `flakeid/vendor/` contains OpenSeadragon (BSD-3-Clause) and `flakeid/scope/theme_sv/` the
Sun Valley ttk theme (MIT), each with its own license.
