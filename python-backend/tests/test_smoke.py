def test_services_import_and_state_works(m82_pair):
    assert m82_pair.has_event_data("ev1")
    assert m82_pair.has_event_data("ev2")
    assert len(m82_pair.get_event_data("ev1").time) == 1084
    assert len(m82_pair.get_event_data("ev2").time) == 1114
    assert m82_pair.get_event_identity("ev1") != m82_pair.get_event_identity("ev2")
