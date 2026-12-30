"""Characters nobody can see are written out where the owner decides; ordinary text stays as it is."""
import pytest

from icloud_mcp.safety import reveal


@pytest.mark.parametrize("text", ["Hi Bob\r\n\tsee you", "\u2764\ufe0f\u200d\U0001f525", "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645", "caf\u00e9",
                                  "1\ufe0f\u20e3 \u2139\ufe0f \u00a9\ufe0f \u2600\ufe0f \u3297\ufe0f", "\U0001f468\u200d\U0001f469\u200d\U0001f467",
                                  "\u05e9\u05dc\u05d5\u05dd\u200f!", "\u0915\u094d\u200d\u0937"])
def test_ordinary_text_is_left_alone(text):
    assert reveal(text) == text


@pytest.mark.parametrize("text", ["\u200b", "\u202e", "\U000e0101", "\x08", "\u200c\u200d\u200c\u200d", "\ufe01" * 5, "\u200c", "\ufe0f", "\u206a\u206b",
                                  *"\u034f\u061c\u115f\u1160\u17b4\u180b\u180f\u2028\u2065\u206f\u2800\u3164\uffa0\ufff9\U0001bca0\U0001d173\U000e0080\U000e01f0"])
def test_unseen_characters_are_written_out(text):
    assert reveal(f"a{text}b") == "a" + "".join(f"\u27e8U+{ord(c):04X}\u27e9" for c in text) + "b"


@pytest.mark.parametrize("sentence", ["Yes, that is confirmed", "\u1ec7\u1ebf\u4f60\u597d", "\u0414\u0430, \u0432\u0441\u0451 \u0432\u0435\u0440\u043d\u043e"])
@pytest.mark.parametrize("marks", ["\ufe03\ufe0a", "\ufe0e", "\ufe0f", "\u200d", "\u200e\u200c"])
def test_a_mark_after_each_letter_is_written_out(sentence, marks):
    out = reveal("".join(c + marks for c in sentence))
    assert not set(marks) & set(out)


@pytest.mark.parametrize("mark", ["\u200d", "\u200e", "\ufe0f"])
def test_a_mark_at_the_start_is_written_out(mark):
    assert reveal(mark + "Hello") != mark + "Hello"
