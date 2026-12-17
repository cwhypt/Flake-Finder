# Manual microscope development

## User-confirmed interaction rules

- Follow the original application's interaction logic, not only its theme. Read `flakeid/scope/ui.py` and `docs/scan_guide.md` before changing the acquisition workflow; consult the original result viewer for result browsing.
- The default user experience is a sequence of focused windows/steps. Show the current decision, useful defaults, one prominent primary action, and a clear explanation of what to do physically. Do not expose a wall of independent buttons or make users find their way between expert tabs to complete routine acquisition.
- Keep advanced tools available through an explicit secondary entry. When opening another task window, hide/release the current guide and restore it after that task closes. Avoid competing modal windows.
- Demo and real acquisition must share the same workflow. Demo should highlight the current action and teach the whole path; synthetic photos/calibrations must remain clearly isolated from real acquisition.
- Selecting a default is not consent to a scientific conclusion: photo ownership, spatial registration, analysis quality, and physical validation remain separate, explicit actions. Browsing must not silently change the acquisition target.
- Preserve the user's manual workflow: explore at 5x/10x, photograph a useful flake under all required objectives at the same position, then return to exploration. Maximum objective is 50x; never relabel it 100x. Locate through image overlap, not invented stage coordinates.
- The primary acquisition source is the Moticam A5 live video feed with in-app snapshots. Photo import and external camera folder watching are secondary entries. XYZ movement, focus and objective changes stay manual; reuse the existing capture/import/analysis interfaces.
- After explicit objective confirmation, a stable live view triggers one automatic snapshot per view; manual retake remains available. Red/green borders reflect actual saving, analysis and image-overlap placement. Candidate overlays pause automatic advance for explicit review. Movement hides stale overlays and resets readiness; stability never confirms focus, ownership, registration quality or scientific conclusions.
- Validate a full user journey, including waiting, cancelling, retrying, and returning to the low-magnification view. Keep Python 3.8-compatible syntax in manual modules. Preserve user photos, archives, `.env`, and project data; do not commit secrets or generated results.

Entry points: `flakeid/manual/workspace.py`, `flakeid/manual/guided.py`; quickstart: `docs/manual-microscope-quickstart.md`.
