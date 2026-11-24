def test_requested_behavior():
    from dal import NotesDal
    rows = NotesDal()
    item = rows.insert("owner","sample","")
    assert rows.delete(item.id, "wrong") is False
    assert rows.delete(item.id, "owner") is True
