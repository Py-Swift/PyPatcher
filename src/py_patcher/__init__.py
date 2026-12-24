"""Patches Python and Cython source files with files that look like the code they patch."""

from ._errors import PatchError as PatchError
from ._files import patch_folder as patch_folder
from ._markers import *
from ._markers import __all__ as __all__
from ._patcher import patch_source as patch_source
