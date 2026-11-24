from starlette.datastructures import URL


def test_requested_behavior():
    original = URL("https://test.example/items?group=a")
    result = original.append_query_params([("group", "b"), ("page", "2")])
    assert str(result) == "https://test.example/items?group=a&group=b&page=2"
    assert str(original) == "https://test.example/items?group=a"
