"""A small thread pool for work done page by page.

Decoding, OpenCV, Tesseract and the JPEG encoder all release Python's global
lock or run as their own process, so a few threads shorten the wait almost
linearly. The pool stays small because every page in work holds a full photo.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

#: Pages processed at the same time: half the processors, at most four (memory).
MAX_WORKERS = max(1, min(4, (os.cpu_count() or 2) // 2))


@contextmanager
def worker_pool() -> Iterator[ThreadPoolExecutor]:
    """Yield a pool; leaving it early (error, cancel) drops waiting work and does not wait for running work."""
    pool = ThreadPoolExecutor(MAX_WORKERS, thread_name_prefix="paperscan-page")
    try:
        yield pool
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
