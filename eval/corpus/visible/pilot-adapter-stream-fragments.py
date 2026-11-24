from adapter import ChatAdapter

def test_merges_text_and_one_tool():
    result = ChatAdapter().collect_stream([
        {"content": "search", "tool_calls": [{"index": 0, "id": "id-a", "name": "lookup"}]},
        {"content": " now", "tool_calls": [{"index": 0, "arguments": "{}"}]},
    ])
    assert result.content == "search now"
    assert result.tool_calls == [{"id": "id-a", "name": "lookup", "arguments": "{}"}]
    assert result.usage is None
