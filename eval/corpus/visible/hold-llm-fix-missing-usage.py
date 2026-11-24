def test_requested_behavior():
    from adapter import AdapterError, ChatAdapter
    from pytest import raises
    adapter = ChatAdapter()
    assert adapter.complete({"content":"example"}).usage is None
