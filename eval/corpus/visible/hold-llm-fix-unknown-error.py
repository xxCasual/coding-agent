def test_requested_behavior():
    from adapter import AdapterError, ChatAdapter
    from pytest import raises
    adapter = ChatAdapter()
    with raises(AdapterError) as seen:
        adapter.complete({"raw_error":"undocumented","content":"ignore"})
    assert seen.value.code == "other" and seen.value.usage is None
