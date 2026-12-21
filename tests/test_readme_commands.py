"""README drift test: the README's `ri` section and the CLI must name the same subcommands,
and every environment variable the code reads must appear in the README.

It checks names only: not flags, defaults or exit codes."""

import argparse
import ast
import re
from pathlib import Path

from research_index import cli

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
SECTION = "## research-index (ri)"


def _subcommands(parser: argparse.ArgumentParser) -> dict:
    """Subparser name -> parser, read off the parser (never hard-coded)."""
    out = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            out.update(action.choices)
    return out


def _ri_section(text: str) -> str:
    start = text.index(SECTION)
    nxt = re.search(r"^## ", text[start + len(SECTION):], re.M)
    return text[start:start + len(SECTION) + nxt.start()] if nxt else text[start:]


def _named(section: str) -> set:
    """Words that follow `ri ` in the section: the subcommands it names."""
    return set(re.findall(r"(?<![\w-])ri ([a-z][a-z-]*)\b", section))


def _env_vars() -> set:
    """Names passed to os.environ / os.getenv in either package (a literal, or a module-level
    string constant)."""
    found = set()
    for pkg in ("bibtoolkit", "research_index"):
        for path in (ROOT / pkg).glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            consts = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign)
                      and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)
                      for t in n.targets if isinstance(t, ast.Name)}

            def name_of(arg):
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    return arg.value
                if isinstance(arg, ast.Name):
                    return consts.get(arg.id)

            def is_environ(node):
                return (isinstance(node, ast.Attribute) and node.attr == "environ"
                        and isinstance(node.value, ast.Name) and node.value.id == "os")

            for node in ast.walk(tree):
                arg = None
                if isinstance(node, ast.Call) and node.args:
                    f = node.func
                    if isinstance(f, ast.Attribute) and (
                            (f.attr in ("get", "pop", "setdefault") and is_environ(f.value))
                            or (f.attr == "getenv" and isinstance(f.value, ast.Name)
                                and f.value.id == "os")):
                        arg = node.args[0]
                elif isinstance(node, ast.Subscript) and is_environ(node.value):
                    arg = node.slice
                if arg is not None and name_of(arg):
                    found.add(name_of(arg))
    return found


def test_readme_names_exactly_the_cli_subcommands():
    top = _subcommands(cli.build_parser())
    assert top, "found no subcommands: the parser reader is blind"
    named = _named(_ri_section(README.read_text(encoding="utf-8")))
    assert named == set(top), (
        f"in the CLI, not named in the README ri section: {sorted(set(top) - named)}; "
        f"named in the README ri section, not in the CLI: {sorted(named - set(top))}")


def test_readme_names_the_nested_triage_subcommands():
    nested = _subcommands(_subcommands(cli.build_parser())["triage"])
    assert nested, "found no triage subcommands: the parser reader is blind"
    section = _ri_section(README.read_text(encoding="utf-8"))
    missing = sorted(n for n in nested if f"ri triage {n}" not in section)
    assert not missing, f"`ri triage <x>` not named in the README ri section: {missing}"


def test_readme_mentions_every_environment_variable_the_code_reads():
    env = _env_vars()
    assert env, "found no environment variables: the source reader is blind"
    text = README.read_text(encoding="utf-8")
    # whole names: `RESEARCH_INDEX_BYX` must not satisfy `RESEARCH_INDEX_BY`
    missing = sorted(v for v in env if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(v)}(?![A-Za-z0-9_])", text))
    assert not missing, f"read by the code, absent from the README: {missing}"
