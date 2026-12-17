"""Measure feature-cache reuse without changing map positions or saved analysis."""
import argparse
import json
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from flakeid.manual.localmap import Locator
from flakeid.manual.project import Project


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project',type=Path)
    parser.add_argument('-o','--report',type=Path)
    args=parser.parse_args()
    if args.report and args.report.exists():
        parser.error('Report file must not already exist')
    project=Project.load(args.project)
    images=[r for r in project.data['images'] if r['settings']['objective'] in ('5x','10x')]
    if not images:
        parser.error('No exploration photos in this project')
    first,second=Locator(),Locator()
    start=time.perf_counter()
    originals={r['id']:first.descriptor(project,r) for r in images}
    first_seconds=time.perf_counter()-start
    start=time.perf_counter()
    for record in images:
        points,desc=second.descriptor(project,record)
        expected=originals[record['id']]
        np.testing.assert_array_equal(points,expected[0])
        if desc is None or expected[1] is None:
            assert desc is expected[1]
        else:
            np.testing.assert_array_equal(desc,expected[1])
    second_seconds=time.perf_counter()-start
    report=dict(images=len(images),first_seconds=first_seconds,reopened_seconds=second_seconds,
                first=dict(computed=first.computed_features,**first.disk_cache.stats),
                reopened=dict(computed=second.computed_features,**second.disk_cache.stats),
                arrays_equal=True,scope='Descriptor extraction only; does not measure total matching/analysis speed')
    print(json.dumps(report,indent=2))
    if args.report:
        args.report.parent.mkdir(parents=True,exist_ok=True)
        with args.report.open('x',encoding='utf8') as stream:
            json.dump(report,stream,indent=2)


if __name__=='__main__':
    main()
