import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from adapter import ChatAdapter

adapter = ChatAdapter()
result = adapter.collect_stream([
    {"content": "a", "tool_calls": [{"index": 9, "id": "late", "name": "report", "arguments": '{"n":'}]},
    {"tool_calls": [{"index": 2, "id": "early", "name": "read", "arguments": "["}],
     "usage": {"input_tokens": 1}},
    {"content": "b", "tool_calls": [{"index": 9, "arguments": "1}"}, {"index": 2, "arguments": "]"}]},
    {"usage": None},
])
assert result.content == "ab"
assert result.tool_calls == [
    {"id": "early", "name": "read", "arguments": "[]"},
    {"id": "late", "name": "report", "arguments": '{"n":1}'},
]
assert result.usage is None
assert adapter.collect_stream([]).tool_calls == []
assert adapter.collect_stream([{"usage": {"total_tokens": 7}}]).usage == {"total_tokens": 7}
