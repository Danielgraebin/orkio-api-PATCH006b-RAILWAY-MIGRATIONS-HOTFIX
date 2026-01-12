from __future__ import annotations
import time, random
from typing import Callable, TypeVar

T = TypeVar("T")

def call_with_retry(fn: Callable[[], T], *, max_retries: int = 4, base_delay: float = 0.4, max_delay: float = 4.0) -> T:
    last_err: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except Exception as e:
            last_err = e
            if attempt >= max_retries:
                raise
            # exponential backoff with jitter
            delay = min(max_delay, base_delay * (2 ** attempt))
            delay = delay * (0.5 + random.random())
            time.sleep(delay)
    raise last_err or RuntimeError("retry failed")
