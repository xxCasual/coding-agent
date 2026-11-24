import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from starlette.exceptions import HTTPException

assert HTTPException(498).detail == ""
assert HTTPException(499, "custom").detail == "custom"
assert HTTPException(404).detail == "Not Found"
