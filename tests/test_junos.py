import pytest

from noctk.junos import is_ip_address, parse_age, parse_duration


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("38", 38),
        ("1:12", 72),
        ("3:41:07", 3 * 3600 + 41 * 60 + 7),
        ("4d 8:20:16", 4 * 86400 + 8 * 3600 + 20 * 60 + 16),
        ("6w3d 4:12:55", 45 * 86400 + 4 * 3600 + 12 * 60 + 55),
        ("28w4d21h", 200 * 86400 + 21 * 3600),
        ("2w", 14 * 86400),
        ("", None),
        ("never", None),
        ("1d 2d 3:00", None),
        ("abc 1:00", None),
    ],
)
def test_parse_duration(text: str, seconds: int | None) -> None:
    assert parse_duration(text) == seconds


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("192.0.2.1", True),
        ("2001:db8::1", True),
        ("192.0.2.1+179", False),
        ("unspecified", False),
        ("", False),
    ],
)
def test_is_ip_address(token: str, expected: bool) -> None:
    assert is_ip_address(token) is expected


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("00:14:52", 14 * 60 + 52),
        ("03:12:45", 3 * 3600 + 12 * 60 + 45),
        ("1d 02:14", 86400 + 2 * 3600 + 14 * 60),
        ("2w5d 03:12", 19 * 86400 + 3 * 3600 + 12 * 60),
        ("6w3d 4:12:55", 45 * 86400 + 4 * 3600 + 12 * 60 + 55),
        ("", None),
        ("a while", None),
        ("soon 03:12", None),
    ],
)
def test_parse_age(text: str, seconds: int | None) -> None:
    assert parse_age(text) == seconds
