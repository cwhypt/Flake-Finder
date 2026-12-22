"""Display limit only: retain detector output and ordering without new scoring."""


def select(candidates, image=None, count=50, ranked=False):
    """Pixels never affect this UI-only display limit."""
    count = max(30, min(100, int(count)))
    return candidates[:count], dict(raw=len(candidates), shown=min(count, len(candidates)),
                                    requested=count, interpretation='display limit; original detector order')


def for_record(project, record, image=None):
    candidates = record.get('detection_proposals', [])
    if record['settings']['objective'] not in ('5x', '10x'):
        return candidates
    return select(candidates, count=project.data.get('candidate_limit', 50))[0]
