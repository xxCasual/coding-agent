def test_requested_behavior():
    from adapter import AdapterError, ChatAdapter
    from pytest import raises
    adapter = ChatAdapter()
    with raises(AdapterError) as seen:
        adapter.complete({"raw_error":"auth"})
    assert seen.value.code == "auth" and seen.value.usage is None
