import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

import tempfile
from pathlib import Path
from starlette.config import Config

def parse(raw):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "vars"
        path.write_text(raw)
        config = Config(path, environ={})
        return {key: config(key) for key in config.file_values}

assert parse('A="x\'y"\nB="different\'\nC="\n') == {"A":"x'y","B":'"different\'',"C":'"'}
