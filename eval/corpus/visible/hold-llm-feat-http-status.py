def test_requested_behavior():
    from adapter import AdapterError, ChatAdapter
    from pytest import raises
    adapter = ChatAdapter()
    with raises(AdapterError) as seen:
        adapter.complete({"http_status":500,"content":"ignore"})
    assert seen.value.http_status == 500
