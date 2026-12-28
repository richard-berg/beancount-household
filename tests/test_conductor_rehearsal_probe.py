from pathlib import Path


def test_no_marker() -> None:
    assert not Path(__file__).with_name("test_conductor_rehearsal_marker.py").exists()
