import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from starlette.datastructures import URL

original = URL("https://example.test/a?flag&q=a%20b&&bad=%FF")
updated = original.append_query_params([("filter","x"),("filter","y")])
assert str(updated) == "https://example.test/a?flag&q=a%20b&&bad=%FF&filter=x&filter=y"
assert str(original.append_query_params({})) == str(original)
