"""Display names only. Search, selection and persistence still use original filenames."""
from __future__ import annotations

from functools import lru_cache
import re


_PREFIX = re.compile(r'^(?:【(?:FF14|单轨)】|FF14(?:（单轨伴奏）|可用)|三角洲(?:行动)?(?:守夜人)?口琴[-—－])+\s*', re.I)
_EDITION = re.compile(r'\s*(?:[（(]三角洲(?:行动)?口琴(?:适配|单轨|版)?[）)]|单音轨|单轨调)$')


@lru_cache(maxsize=512)
def caption(name: str, group: str = '') -> tuple[str, str, str]:
    """Separate a recognized artist and edition without losing numbered filenames."""
    prefix = _PREFIX.match(name)
    title = name[prefix.end():] if prefix else name
    version = prefix.group().strip('【】 -—－').replace('】', ' ').replace('可用', '') if prefix else ''
    edition = _EDITION.search(title)
    if edition:
        version = ' · '.join(filter(None, (version, edition.group().strip(' （）()'))))
        title = title[:edition.start()]
    artist = group
    if group:
        # The library guesses groups from repeated strings, including file series.
        # Keep a series such as "load-4" intact instead of displaying just "4".
        escaped = re.escape(group)
        stripped = re.sub(rf'^(?:{escaped})[\s—－-]+|[\s—－-]+{escaped}$', '', title)
        for left, right in ('{}', '【】', '（）', '()'):
            stripped = stripped.removesuffix(left + group + right)
        if stripped.strip().isdigit() or not stripped.strip():
            artist = ''
        else:
            title = stripped
    elif version.startswith('FF14') and title.count(' - ') == 1:
        title, artist = title.split(' - ')
    if not title.strip():
        return name, '', ''
    return title.strip(), artist, version
