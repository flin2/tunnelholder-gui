import argparse
import re
import shlex
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from tunnelholder_gui import app

_ROOT = Path(__file__).resolve().parents[1]
_PROJECT_MAIN = "https://github.com/flin2/tunnelholder-gui/blob/main/"
_PAGES = [
    _ROOT / "README.md",
    _ROOT / "SECURITY.md",
    _ROOT / "CHANGELOG.md",
    *sorted((_ROOT / "docs").glob("*.md")),
]
_FENCE = re.compile(
    r"^ *`{3,}(?P<language>\w*) *\n(?P<body>.*?)^ *`{3,} *$", re.M | re.S
)
_LINK = re.compile(
    r"\[[^\]\n]+\]\(<([^>\n]+)>[^)\n]*\)"
    r"|\[[^\]\n]+\]\(([^\s)]+)[^)\n]*\)"
    r"|<((?:https?://|mailto:)[^\s>]+)>"
    r"|^[ \t]*\[[^\]\n]+\]:[ \t]*<?([^\s>]+)>?",
    re.MULTILINE,
)
_GUI_LINE = re.compile(r"^\s*(?:\$ )?(th-gui(?:[ \t]+[^\n]+)?)$", re.MULTILINE)
_GUI_SPAN = re.compile(r"(?<!`)`(th-gui(?:[ \t]+[^`\n]+)?)`(?!`)")
_SHELL_LANGUAGES = {"sh", "bash", "zsh", "shell", "console"}


@pytest.fixture(params=_PAGES, ids=lambda path: path.relative_to(_ROOT).as_posix())
def page(request):
    path = request.param
    return path, path.read_text(encoding="utf-8")


def _headings(path):
    text = _FENCE.sub("", path.read_text(encoding="utf-8"))
    slugs = set()
    for title in re.findall(r"^ {0,3}#{1,6} +(.+?) *#* *$", text, re.MULTILINE):
        base = re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
        slug = base
        suffix = 1
        while slug in slugs:
            slug = f"{base}-{suffix}"
            suffix += 1
        slugs.add(slug)
    return slugs


def test_document_links(page):
    path, text = page
    for match in _LINK.finditer(_FENCE.sub("", text)):
        link = next(group for group in match.groups() if group)
        url = urlsplit(link)
        if path.name == "README.md" or url.scheme or url.netloc:
            assert url.scheme == "https" and url.netloc, link
        if link.startswith(_PROJECT_MAIN):
            target = _ROOT / unquote(url.path.split("/blob/main/", 1)[1])
        elif url.scheme or url.netloc:
            continue
        elif url.path:
            target = path.parent / unquote(url.path)
        else:
            target = path
        target = target.resolve()
        assert target.is_relative_to(_ROOT) and target.exists(), link
        if url.fragment and target.suffix == ".md":
            assert unquote(url.fragment) in _headings(target), link


def test_runnable_blocks_explain_where_and_what_to_expect(page):
    path, text = page
    for block in _FENCE.finditer(text):
        if block["language"] not in _SHELL_LANGUAGES:
            continue
        introduction = text[: block.start()].rstrip().rsplit("\n\n", 1)[-1]
        assert re.search(r"\bin (?:a|the|your) terminal\b", introduction, re.I), path
        assert re.search(r"\bexpect\s+\S", introduction, re.I), path


def test_documented_gui_commands_parse(page, monkeypatch):
    path, text = page
    commands = _GUI_SPAN.findall(_FENCE.sub("", text))
    for block in _FENCE.finditer(text):
        commands.extend(_GUI_LINE.findall(block["body"]))
    if path.name in {"README.md", "install.md"}:
        assert {"th-gui", "th-gui --check"}.issubset(commands)

    parse_args = argparse.ArgumentParser.parse_args

    def parse_and_exit(parser, args=None, namespace=None):
        parse_args(parser, args, namespace)
        raise SystemExit(0)

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", parse_and_exit)
    for command in commands:
        _, *args = shlex.split(command, comments=True)
        assert app.main(args) == 0, command
