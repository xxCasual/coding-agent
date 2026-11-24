


def test_requested_behavior():
    from batch import complete_batch
    payloads = [{"content":"ready","usage":{"input_tokens":3,"output_tokens":2}},{"raw_error":"timeout"}]
    result = complete_batch(payloads)
    assert result["total_usage"] == {"input_tokens":3,"output_tokens":2}
    assert result["items"][1]["error_code"] == "timeout"
