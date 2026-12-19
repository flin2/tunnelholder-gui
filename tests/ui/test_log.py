from PySide6.QtCore import Qt
from PySide6.QtGui import QDesktopServices, QTextCursor

from tunnelholder_gui import commands
from tunnelholder_gui.ui.log import ActivityLog


def _anchors(log):
    block = log.view.document().firstBlock()
    anchors = []
    while block.isValid():
        fragment = block.begin()
        while not fragment.atEnd():
            span = fragment.fragment()
            if span.charFormat().isAnchor():
                anchors.append((span.text(), span.charFormat().anchorHref()))
            fragment += 1
        block = block.next()
    return anchors


def test_log_displays_literal_text_and_only_web_links_open_on_click(qtbot, monkeypatch):
    log = ActivityLog()
    qtbot.addWidget(log)
    log.resize(650, 200)
    log.show()
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url))
    bad_line = '<b>Lab & campus</b> javascript:alert(1) <a href="file:///lab">lab</a>'
    links = [
        "http://example.edu/path",
        "https://example.edu/campus?lab=vm&holder=office",
    ]
    log.append(bad_line)
    log.append(" · ".join(links))
    assert log.view.toPlainText() == f"{bad_line}\n{' · '.join(links)}"
    assert _anchors(log) == [(url, url) for url in links]
    assert not opened
    for url in links:
        cursor = log.view.document().find(url)
        cursor.setPosition(cursor.selectionStart() + 3, QTextCursor.MoveMode.MoveAnchor)
        qtbot.mouseClick(
            log.view.viewport(),
            Qt.MouseButton.LeftButton,
            pos=log.view.cursorRect(cursor).center(),
        )
    assert [url.toString() for url in opened] == links


def test_log_keeps_last_5000_lines_including_headers(qtbot):
    log = ActivityLog()
    qtbot.addWidget(log)
    log.command_header(1, commands.status())
    for index in range(5003):
        log.command_line(1, commands.status(), str(index))
    log.command_header(2, commands.config_check())
    lines = log.view.toPlainText().splitlines()
    assert log.view.document().blockCount() == len(lines) == 5000
    assert lines[:2] == ["4", "5"]
    assert lines[-2:] == ["5002", "$ th config check --json"]

    log.command_line(1, commands.status(), "late status error")
    assert log.view.toPlainText().splitlines()[-3:] == [
        "$ th config check --json",
        "$ th status --json",
        "late status error",
    ]
    assert log.view.document().blockCount() == 5000
