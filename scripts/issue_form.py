"""Parse GitHub issue-form bodies and share small helpers for the issue processors (stdlib only).

GitHub renders a submitted form as `### Label\n\nvalue` blocks; an empty field is `_No response_`.
Everything in an issue body is attacker-controlled: treat values as data, never as code or markup.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

_HEADING = re.compile(r"^###[ \t]+(.+?)[ \t]*$", re.MULTILINE)
_NO_RESPONSE = {"_No response_", "None", "_None_"}
_CHECKED = re.compile(r"^\s*[-*]\s*\[[xX]\]\s*(.+?)\s*$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def parse(body: str) -> dict[str, str]:
    """Return {label: value} for each `### Label` section. Empty / `_No response_` -> ""."""
    body = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    fields: dict[str, str] = {}
    matches = list(_HEADING.finditer(body))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        value = _CONTROL.sub("", body[match.end():end]).strip()
        if value in _NO_RESPONSE:
            value = ""
        label = match.group(1).strip()
        if label not in fields:  # first wins: a later fake heading inside a textarea cannot override
            fields[label] = value
    return fields


def checked(value: str) -> list[str]:
    """Labels of the ticked boxes in a checkboxes field (`- [x] label`)."""
    out = []
    for line in (value or "").splitlines():
        match = _CHECKED.match(line)
        if match:
            out.append(match.group(1))
    return out


def lines(value: str) -> list[str]:
    """Non-empty, stripped lines of a textarea; drops code fences and `#` comments."""
    out = []
    for line in (value or "").splitlines():
        line = line.strip()
        if line and not line.startswith("```") and not line.startswith("#"):
            out.append(line)
    return out


def one_line(value: str, limit: int = 200) -> str:
    return re.sub(r"\s+", " ", value or "").strip()[:limit]


def md(value, limit: int = 160) -> str:
    """Quote untrusted text for a markdown report: one line, inside a code span (no mentions, links or HTML)."""
    text = one_line(str(value), limit).replace("`", "'")
    return f"`{text}`" if text else "(empty)"


def write_outputs(values: dict[str, str], path: str | None = None) -> None:
    """Append key=value lines to $GITHUB_OUTPUT. Values are forced onto one line so they cannot add keys."""
    path = path or os.environ.get("GITHUB_OUTPUT")
    rendered = "".join(f"{key}={one_line(str(val), 300)}\n" for key, val in values.items())
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(rendered)
    else:
        print(rendered, end="")


def write_report(report: str, path: str | None = None) -> None:
    path = path or os.environ.get("REPORT_PATH")
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(report, encoding="utf-8")
    else:
        print(report)
