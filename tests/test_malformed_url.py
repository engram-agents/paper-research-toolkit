"""A url that `urlsplit` cannot read names no paper: `normalize` returns "", as for any value
that is not valid, and every command treats it as it treats other text that names nothing."""

import pytest
import requests

from bibtoolkit import add, snowball
from bibtoolkit.aliases import classify, expand, normalize
from research_index import cli, store

pytestmark = pytest.mark.usefixtures("ri_env")

MALFORMED = ["http://[x", "https://[::1/paper"]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*a, **k):
        pytest.fail("the network was asked")
    monkeypatch.setattr(requests, "get", refuse)


@pytest.mark.parametrize("url", MALFORMED)
def test_a_malformed_url_is_no_alias(url):
    assert normalize("url", url) == ""
    assert expand("url", url) == []
    assert classify(url) == []


@pytest.mark.parametrize("url", ["http://[::1]/paper", "https://[2001:db8::1]:8080/p"])
def test_a_valid_ipv6_link_is_still_a_url(url):
    assert normalize("url", url) == url
    assert expand("url", url) == classify(url) == [("url", url)]


def test_an_unknown_scheme_still_raises():
    with pytest.raises(ValueError, match="unknown alias scheme"):
        normalize("isbn", "http://[x")


def _counts(db):
    conn = store.connect(db)
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("works", "aliases", "events")}


@pytest.mark.parametrize("url", MALFORMED)
def test_bib_add_refuses_it(tmp_path, capsys, url):
    bib = tmp_path / "x.bib"
    assert add.main([url, "--bib", str(bib)]) == 2
    assert "Cannot resolve seed" in capsys.readouterr().err
    assert not bib.exists()


@pytest.mark.parametrize("url", MALFORMED)
def test_bib_snowball_skips_it(capsys, url):
    assert snowball.main([url]) == 2
    assert "no seed could be followed" in capsys.readouterr().err


@pytest.mark.parametrize("command,message", [("add", "cannot resolve"), ("show", "no work matches")])
@pytest.mark.parametrize("url", MALFORMED)
def test_ri_add_and_show_refuse_it(tmp_path, capsys, command, message, url):
    db = str(tmp_path / "i.db")
    assert cli.main([command, url, "--db", db]) == 2
    assert message in capsys.readouterr().err
    assert _counts(db) == {"works": 0, "aliases": 0, "events": 0}


@pytest.mark.parametrize("url", MALFORMED)
def test_import_bib_keeps_the_entry_without_a_url_alias(tmp_path, capsys, url):
    db, bib, out = str(tmp_path / "i.db"), tmp_path / "r.bib", tmp_path / "out.bib"
    bib.write_text("@misc{ok,\n  title = {Ok},\n  doi = {10.5555/ok},\n}\n"
                   "@misc{k,\n  title = {K},\n  url = {%s},\n}\n" % url)
    for _ in range(2):          # a second import finds the entry by its bibkey
        assert cli.main(["import-bib", str(bib), "--project", "p", "--db", db]) == 0
    conn = store.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM works").fetchone()[0] == 2
    assert conn.execute("SELECT scheme, value FROM aliases").fetchall() == [("doi", "10.5555/ok")]
    assert cli.main(["bib", "--project", "p", "--out", str(out), "--db", db]) == 0
    assert "{%s}" % url in out.read_text()
