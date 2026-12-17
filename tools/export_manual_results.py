"""Export a saved manual microscope project as a portable flake report."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from flakeid.manual.project import Project
from flakeid.manual.resultexport import export


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project',type=Path)
    parser.add_argument('-o','--output',type=Path,required=True)
    parser.add_argument('--target-id',action='append',help='Stable UUID to include; repeat for multiple targets')
    args=parser.parse_args()
    try:
        result=export(Project.load(args.project),args.output,args.target_id)
    except (ValueError,OSError) as exc:
        parser.exit(1,str(exc)+'\n')
    print('Exported %d flakes / %d images to %s/index.html' % (result['targets'],result['images'],result['directory']))


if __name__=='__main__':
    main()
