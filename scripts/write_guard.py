"""The guard of the scripts that sign in to a running RealLibrary as an admin and change it (smoke_api.py, ui_*.py).

They upload, edit, trash and restore files and change settings, so each one refuses to run unless it is told
explicitly that this is wanted: the flag ``--i-know-this-writes`` or the environment ``RC_ALLOW_DESTRUCTIVE=1``.
Run them only against a throw-away instance on the sample library (scripts/make_sample_library.py), never against
a library in use.
"""

import argparse
import os
import sys

FLAG = "--i-know-this-writes"
ENV = "RC_ALLOW_DESTRUCTIVE"
# written by scripts/make_sample_library.py into the root of the sample library it creates
SAMPLE_MARKER = ".reallibrary-sample"

EPILOG = (f"This script signs in as an admin and WRITES to the instance it is pointed at. It runs only with {FLAG} "
          f"or the environment {ENV}=1. Use a throw-away instance on the sample library "
          "(scripts/make_sample_library.py), never a library in use.")


def parser(description: str) -> argparse.ArgumentParser:
    """An argument parser with the guard's flag (and its explanation in --help)."""
    ap = argparse.ArgumentParser(description=description, epilog=EPILOG)
    ap.add_argument(FLAG, dest="i_know_this_writes", action="store_true",
                    help=f"confirm that this instance may be changed (same as {ENV}=1)")
    return ap


def allowed(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "i_know_this_writes", False)) or os.environ.get(ENV) == "1"


def require(args: argparse.Namespace, script: str) -> None:
    """Exits with status 2 and an explanation unless the run was confirmed."""
    if not allowed(args):
        print(f"{script}: refusing to run. {EPILOG}", file=sys.stderr)
        sys.exit(2)
