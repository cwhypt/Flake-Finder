"""Batch reanalyse saved photographs with per-image checkpoints and optional resume."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from flakeid.manual import batch
from flakeid.manual.project import Project


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project',type=Path)
    parser.add_argument('--group')
    parser.add_argument('--objective',choices=['5x','10x','20x','50x'])
    parser.add_argument('--failed-only',action='store_true')
    parser.add_argument('--resume',action='store_true')
    args=parser.parse_args()
    if args.resume and (args.group is not None or args.objective or args.failed_only):
        parser.error('--resume uses the latest saved run; do not combine it with new filters')
    project=Project.load(args.project)
    try:
        ids=batch.resume_selection(project) if args.resume else batch.selection(project,args.group,args.objective,args.failed_only)
    except ValueError as exc:
        parser.exit(1,str(exc)+'\n')
    if not ids:
        print('No matching or unfinished photographs.')
        return
    def progress(row):
        print('%d/%d %s: %s %s' % (row['index'],row['total'],row['name'],row['status'],row.get('mode',row.get('error',''))),flush=True)
    # Ctrl+C may interrupt a photo; the running checkpoint lets --resume repeat
    # that uncommitted photo without repeating already finished ones.
    try:
        result=batch.analyze(project,ids,progress=progress)
    except KeyboardInterrupt:
        print('Interrupted. Finished photos were saved; use --resume for the remaining photos.',file=sys.stderr)
        raise SystemExit(130)
    print('%s: %d complete / %d failed' % (result['run']['status'],result['run']['completed_count'],result['run']['failed_count']))


if __name__=='__main__':
    main()
