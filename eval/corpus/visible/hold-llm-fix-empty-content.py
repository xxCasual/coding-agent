def test_requested_behavior():
    from adapter import AdapterError, ChatAdapter
    from pytest import raises
    adapter = ChatAdapter()
    with raises(AdapterError) as seen:
        adapter.complete({})
    assert seen.value.code == "invalid_response"
