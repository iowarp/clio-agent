"""Load numpy's bundled OpenBLAS with a one-thread pool in this process."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

THREADS_VAR = "OPENBLAS_NUM_THREADS"


@contextmanager
def single_thread_pool() -> Iterator[None]:
    """Size OpenBLAS's thread pool to one while the block first loads it.

    OpenBLAS commits a 32 MB buffer per worker thread when its library loads,
    one worker per extra logical CPU. The server does no BLAS work, so one
    thread is enough. The variable is removed afterwards so code kernels and
    MCP servers this process starts keep their own default. A value the person
    set is left as it is.
    """
    if THREADS_VAR in os.environ:
        yield
        return
    os.environ[THREADS_VAR] = "1"
    try:
        yield
    finally:
        os.environ.pop(THREADS_VAR, None)
