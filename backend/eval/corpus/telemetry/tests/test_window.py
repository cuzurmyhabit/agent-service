from telemetry.window import bucket_start, group_counts


def test_bucket_start_floors_to_window():
    assert bucket_start(125, 60) == 120
    assert bucket_start(179, 60) == 120
    assert bucket_start(180, 60) == 180


def test_group_counts():
    assert group_counts([0, 59, 60, 179], 60) == {0: 2, 60: 1, 120: 1}
