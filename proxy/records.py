"""Private JSON Lines journals and offline aggregation of traffic metadata."""

import json
import os
import stat
from collections import Counter
from datetime import datetime, timezone


def open_journal(path):
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags, 0o600)
    try:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError('Journal must be a regular file with private permissions (0600)')
        return os.fdopen(fd, 'a', encoding='utf-8', buffering=1)
    except BaseException:
        os.close(fd)
        raise


def record(stream, kind, **fields):
    event = {'kind': kind, 'time': datetime.now(timezone.utc).isoformat(), **fields}
    stream.write(json.dumps(event) + '\n')


class TrafficSummary:
    """Accumulate traffic counters without retaining the original records."""

    def __init__(self):
        self.requests = 0
        self.upload = 0
        self.download = 0
        self.cache_hits = 0
        self.outcomes = Counter()

    def add(self, stream, name):
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                upload, download = event['upload'], event['download']
                hit, outcome = event['cache_hit'], event['outcome']
                if (event['kind'] != 'traffic' or type(hit) is not bool
                        or not isinstance(outcome, str)
                        or any(type(n) is not int or n < 0 for n in (upload, download))):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                raise ValueError(f'{name}:{number}: invalid traffic record') from None
            self.requests += 1
            self.upload += upload
            self.download += download
            self.cache_hits += hit
            self.outcomes[outcome] += 1

    def result(self):
        return dict(requests=self.requests, upload=self.upload, download=self.download,
                    cache_hits=self.cache_hits, outcomes=dict(self.outcomes))
