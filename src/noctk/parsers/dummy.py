"""Placeholder parser that shows how registration works.

Delete this module once a real parser exists.
"""

from noctk.registry import register


@register(name="dummy", command="show dummy")
def parse_dummy(text: str) -> list[str]:
    """Return the non-blank lines of the output, stripped."""
    return [line.strip() for line in text.splitlines() if line.strip()]
