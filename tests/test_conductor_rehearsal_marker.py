from pathlib import Path


def test_marker() -> None:
    assert Path(__file__).is_file()
