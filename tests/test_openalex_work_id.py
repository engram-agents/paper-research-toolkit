"""One rule for "is this a work": it carries an id that names an OpenAlex work."""

import inspect

import pytest

from bibtoolkit import _openalex
from research_index import identity


@pytest.mark.parametrize("w", [
    None, [], {}, {"id": None}, {"id": 3}, {"id": True}, {"id": ""}, {"id": " "},
    {"id": "garbage"}, {"id": "https://openalex.org/"}, {"id": "W"},
    {"id": "https://openalex.org/Wabc"},
    {"id": "https://notopenalex.org/W1"}, {"id": "https://evil.com/openalex.org/W1"},
    {"id": "https://api.openalex.org/W1"}, {"id": "openalex.org/W1"},
    {"id": "https://example.org/W123"}, {"id": "notW123"}, {"id": "xW1"},
    {"id": "https://openalex.org/works/W1"},
    {"id": "W123abc"}, {"id": "https://openalexXorg/W1"}, {"id": "w123"},
], ids=repr)
def test_has_work_id_false(w):
    assert _openalex.has_work_id(w) is False


@pytest.mark.parametrize("w", [
    {"id": "W1"}, {"id": "https://openalex.org/W123"}, {"id": "https://openalex.org/W123 "},
    {"id": "http://openalex.org/W123"},
], ids=repr)
def test_has_work_id_true(w):
    assert _openalex.has_work_id(w) is True


def test_has_string_id_is_gone():
    assert not hasattr(_openalex, "has_string_id")


def test_identity_shares_the_work_id_pattern():
    assert identity._OPENALEX is _openalex.WORK_ID_RE


def test_identity_does_not_compile_its_own_work_id_pattern():
    # re.compile caches by pattern text, so a textual copy would still be the same object
    # and the `is` check above could not see it. Read the source as well.
    assert "W\\d" not in inspect.getsource(identity)
