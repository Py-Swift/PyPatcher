"""The ``pypatcher`` command: applies a folder of patch files to a folder of source files."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ._errors import PatchError
from ._files import apply_patches, patch_files
from ._writing import is_same, old_c_files, other_files


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pypatcher", description="Patch Python and Cython files.")
    parser.add_argument("patches", type=Path, help="folder of patch files, with the same layout as SOURCE")
    parser.add_argument("source", type=Path, help="folder of the files to patch")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("-o", "--out", type=Path, metavar="FOLDER", help="make a patched copy of SOURCE here")
    target.add_argument("--in-place", action="store_true", help="change the files in SOURCE itself")
    options = parser.parse_args(arguments)
    patches, source, out = options.patches, options.source, options.source if options.in_place else options.out
    try:
        changed = apply_patches(patches, source, out)
    except PatchError as error:
        print(error, file=sys.stderr)
        return 1
    for path, code in changed.items():
        print(f"{'removed' if code is None else 'patched'} {path}")
    patched = [path for path, code in changed.items() if code is not None]
    if not changed:
        print(f"there {'is nothing in the' if patch_files(patches) else 'are no'} patch files in {patches}")
    if not is_same(out, source):
        print(f"copied all other files of {source} to {out}")
        if others := other_files(source, out, patched):
            said = ", ".join(map(str, others[:3])) + (f" and {len(others) - 3} more" if len(others) > 3 else "")
            print(f"note: {out} has files that aren't from {source}: {said}. They can get into the wheel. "
                  f"Delete {out} and run this again if you don't want them")  # fmt: skip
    if old := old_c_files(source, out, patched):
        print("note: this C code is older than the code that it was made from. If the build doesn't make it again, "
              f"delete it: {', '.join(map(str, old))}")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
