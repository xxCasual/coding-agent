import tempfile
from pathlib import Path
from starlette.config import Config

def parse(raw):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "vars"
        path.write_text(raw)
        config = Config(path, environ={})
        return {key: config(key) for key in config.file_values}


def test_requested_behavior():
    assert parse("A='value'\nB=unmatched'\n") == {"A":"value","B":"unmatched'"}
