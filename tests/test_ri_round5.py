"""Round 5: an arXiv error entry whose <id> carries a fragment or query is still an error."""

import json
import xml.etree.ElementTree as ET

import pytest

from bibtoolkit import _arxiv

from .test_ri_fetch import T, fetch  # noqa: F401
from .test_ri_round4 import ERROR_FEED, _serve

FRAG_ID = "https://arxiv.org/api/errors#start_must_be_an_integer"
FRAG_FEED = (ERROR_FEED
             .replace("<id>https://arxiv.org/api/errors</id>", f"<id>{FRAG_ID}</id>")
             .replace("<summary>Invalid query string: '('</summary>",
                      "<summary>start must be an integer</summary>"))
MSG = "start must be an integer"


def test_the_fixture_has_the_live_shape():
    assert f"<id>{FRAG_ID}</id>" in FRAG_FEED and f"<summary>{MSG}</summary>" in FRAG_FEED
    assert "<id>https://arxiv.org/</id>" in FRAG_FEED


def test_fragment_id_at_200_raises_with_the_summary(monkeypatch):
    _serve(monkeypatch, FRAG_FEED)
    with pytest.raises(RuntimeError) as e:
        _arxiv.search("q")
    assert MSG in str(e.value)


def test_fragment_id_at_200_is_a_failed_source_exit_3(tmp_path, monkeypatch):
    _serve(monkeypatch, FRAG_FEED)
    rc, out, err = fetch(tmp_path, T("A", "", "q"), extra=("--json",))
    assert rc == 3
    assert f"SOURCE FAILED arxiv [A]: arxiv API error: {MSG}" in err
    assert [(f["source"], f["topic"]) for f in json.loads(out)["failures"]] == [("arxiv", "A")]


def test_fragment_id_at_400_carries_status_and_summary(monkeypatch):
    _serve(monkeypatch, FRAG_FEED, 400)
    with pytest.raises(RuntimeError) as e:
        _arxiv.search("q")
    assert "400" in str(e.value) and MSG in str(e.value)


def test_fetch_metadata_on_a_fragment_error_feed_is_none(monkeypatch):
    _serve(monkeypatch, FRAG_FEED)
    assert _arxiv.fetch_metadata("2501.13956") is None
    _serve(monkeypatch, FRAG_FEED, 400)
    assert _arxiv.fetch_metadata("2501.13956") is None


def _msg_for(entry_id):
    feed = ERROR_FEED.replace("<id>https://arxiv.org/api/errors</id>", f"<id>{entry_id}</id>")
    return _arxiv._error_message(ET.fromstring(feed.split("?>", 1)[1]))


@pytest.mark.parametrize("entry_id", [
    "https://arxiv.org/api/errors",
    "https://arxiv.org/api/errors/",
    "https://arxiv.org/api/errors?x=1",
    "https://arxiv.org/api/errors#frag",
    "https://arxiv.org/api/errors/#frag",
    "  https://arxiv.org/api/errors#frag  ",
])
def test_error_ids_that_match(entry_id):
    assert _msg_for(entry_id) == "Invalid query string: '('"


@pytest.mark.parametrize("entry_id", [
    "http://arxiv.org/abs/2612.12345v1",
    "https://arxiv.org/api/errors/extra",
    "https://arxiv.org/abs/2612.12345#/api/errors",
    "https://arxiv.org/abs/2612.12345?next=/api/errors",
])
def test_ids_that_do_not_match(entry_id):
    assert _msg_for(entry_id) is None
