import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])



from batch import complete_batch
assert complete_batch([{"raw_error":"timeout"}])["total_usage"] is None
result = complete_batch([
    {"content":"one","usage":{"input_tokens":5,"output_tokens":7}},
    {"raw_error":"timeout"},
    {"content":"two"},
])
assert result["total_usage"] is None
assert result["items"] == [
    {"index":0,"content":"one","error_code":None},
    {"index":1,"content":None,"error_code":"timeout"},
    {"index":2,"content":"two","error_code":None},
]
