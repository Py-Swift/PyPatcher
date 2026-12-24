"""``python -m py_patcher``: applies a folder of patch files to a folder of source files."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ._errors import PatchError
from ._files import patch_files, patch_folder


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m py_patcher", description="Patch Python and Cython files.")
    parser.add_argument("patches", type=Path, help="folder of patch files, with the same layout as SOURCE")
    parser.add_argument("source", type=Path, help="folder of the files to patch")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("-o", "--out", type=Path, metavar="FOLDER", help="write the patched files here")
    target.add_argument("--in-place", action="store_true", help="overwrite the files in SOURCE")
    options = parser.parse_args(arguments)
    try:
        patched = patch_folder(options.patches, options.source, options.source if options.in_place else options.out)
    except PatchError as error:
        print(error, file=sys.stderr)
        return 1
    for path in patched:
        print(f"patched {path}")
    if not patched:
        is_there = patch_files(options.patches)
        print(f"there {'is nothing in the' if is_there else 'are no'} patch files in {options.patches}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
