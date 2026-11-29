"""os.replace with a short retry: on Windows a rename can fail for a moment when a scanner or indexer holds a handle."""
import os
import time


def replace(src, dst, attempts: int = 10, delay: float = 0.05) -> None:
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay * (attempt + 1))
