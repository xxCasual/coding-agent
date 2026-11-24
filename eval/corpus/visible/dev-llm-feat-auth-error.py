import pytest

from adapter import AdapterError, ChatAdapter

def test_auth_failure_has_dedicated_code():
    with pytest.raises(AdapterError) as captured:
        ChatAdapter().complete({"raw_error": "auth"})
    assert captured.value.code == "auth"
