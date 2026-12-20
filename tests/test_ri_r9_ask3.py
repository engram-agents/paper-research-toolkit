"""Round 9, Ask 3: `ri manifest` says on stderr when rendering leaves evidence rows out."""

import pytest

from research_index import cli

from .test_ri_r9 import HEADER, _bib

pytestmark = pytest.mark.usefixtures("ri_env")


def _b1_db(tmp_path):
    db = str(tmp_path / "c.db")
    same = tmp_path / "same.bib"
    same.write_text(_bib(("a", "10.1/x"), ("b", "10.1/x")))
    man = tmp_path / "m.tsv"
    man.write_text(HEADER + "\nref_1\ta\tua\tta\nref_1\tb\tub\ttb\n")
    assert cli.main(["import-bib", str(same), "--project", "p", "--manifest", str(man),
                     "--db", db]) == 0
    return db


LEFT_OUT = ("ri manifest: 1 evidence row(s) left out: their bibkey moved to another work; "
            "re-import the manifest to relink them")


def test_ask3_manifest_says_when_rows_are_left_out(tmp_path, capsys):
    db = _b1_db(tmp_path)
    moved = tmp_path / "moved.bib"
    moved.write_text(_bib(("a", "10.1/x"), ("b", "10.1/y")))
    assert cli.main(["import-bib", str(moved), "--project", "p", "--db", db]) == 0
    capsys.readouterr()
    out = tmp_path / "out.tsv"
    assert cli.main(["manifest", "--project", "p", "--out", str(out), "--db", db]) == 0
    err = capsys.readouterr().err
    assert err.splitlines() == [LEFT_OUT]
    assert out.read_text() == HEADER + "\nref_1\ta\tua\tta\n"  # the file output is unchanged


def test_ask3_manifest_prints_nothing_on_the_plain_round_trip(tmp_path, capsys):
    db = _b1_db(tmp_path)
    capsys.readouterr()
    assert cli.main(["manifest", "--project", "p", "--db", db]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.count("\n") == 3
