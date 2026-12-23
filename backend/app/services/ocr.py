"""One tesseract run: on one thread and with a low priority.

By default tesseract splits the work of one picture between four threads, and on a small processor they mostly wait for
each other: a page took as long as on one thread, an enlarged part longer, for two to four times the processor time.
OCR is background work, so it also gives way to everything else on the machine (``nice``)."""

import functools
import os
import shutil
import subprocess

NICENESS = "10"


@functools.lru_cache(maxsize=1)
def _command() -> tuple[str, ...]:
    return ("nice", "-n", NICENESS, "tesseract") if shutil.which("nice") else ("tesseract",)


def text(image: str, args: list[str], timeout: int) -> str:
    """What tesseract reads in the picture file ``image``; "" when it does not end in time or cannot be started. An
    ``OMP_THREAD_LIMIT`` of the installation is kept."""
    env = {**os.environ, "OMP_THREAD_LIMIT": os.environ.get("OMP_THREAD_LIMIT") or "1"}
    try:
        res = subprocess.run([*_command(), image, "stdout", *args], capture_output=True, timeout=timeout, check=False,
                             env=env)
    except (subprocess.TimeoutExpired, OSError):
        return ""
    return res.stdout.decode("utf-8", "ignore")
