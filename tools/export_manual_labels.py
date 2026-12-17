"""Export a manual microscope project's keep / review / reject decisions as labels for tools/fit_scorer.py."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flakeid.manual.labelexport import export_labels
from flakeid.manual.project import Project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('-o', '--output', type=Path, required=True, help='an empty folder')
    args = parser.parse_args()
    try:
        result = export_labels(Project.load(args.project), args.output)
    except (ValueError, OSError) as exc:
        parser.exit(1, str(exc) + '\n')
    print('%d labels on %d photos in %s' % (result['labels'], result['scans'], result['directory']))
    for reason, count in sorted(result['skipped'].items()):
        print('  skipped %d: %s' % (count, reason))
    print('Fit with: python tools/fit_scorer.py --labels %s/labels_joined.json --images %s/images --scans %s/scans.json -o scorer.json'
          % ((result['directory'],) * 3))


if __name__ == '__main__':
    main()
