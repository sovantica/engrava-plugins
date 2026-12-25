"""A small YAML reader for this repository's GitHub workflow files, so the
tests and the environment check can read a workflow's structure without a
third-party parser.

It reads the subset a workflow here uses: block mappings and sequences by
indentation, plain and quoted scalars, `[a, b]` flow sequences, one-line `{a: b}` flow mappings, comments
and `|` / `>` block scalars (with the `-` and `+` chomping marks). Every
scalar comes back as a string, `null` for an empty value. Anchors, tags, merge
keys and multi-document streams are not supported, and refused loudly rather
than read wrongly: a workflow that needs one is a workflow to simplify.
"""

from __future__ import annotations

import re

_KEY_RE = re.compile(r"""^(?P<key>"[^"]*"|'[^']*'|[^\s'"#\-\[\{\|>&*!%@`][^:]*?|-[^\s:][^:]*?)\s*:(?:\s+(?P<rest>.*))?$""")


class YamlError(ValueError):
    pass


_PLAIN_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _bare_key(key: str) -> str:
    """An unquoted key. Anything but letters, digits, `_`, `-` and `.` is syntax
    this reader does not fully decode (an explicit `? key`, an alias, a tag, a
    merge key), and is unreadable rather than misread as a different key."""
    if not _BARE_KEY_RE.match(key):
        raise YamlError(f"the key {key!r} uses YAML key syntax this reader does not decode")
    return key


def _quoted_key(raw: str) -> str:
    """The text of a quoted mapping key. A quoted key that holds a backslash
    escape, or any character but letters, digits, `-` and `_`, is unreadable
    here: YAML decodes escapes (`"envir\\u006fnment"` is `environment`), this
    reader does not, so rather than guess it refuses."""
    inner = raw[1:-1]
    if not _PLAIN_KEY_RE.match(inner):
        raise YamlError(f"the quoted key {raw!r} holds an escape or a character this reader does not decode")
    return inner

def _strip_comment(text: str) -> str:
    in_single = in_double = False
    for index, ch in enumerate(text):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double and (index == 0 or text[index - 1].isspace()):
            return text[:index].rstrip()
    return text.rstrip()


def _scalar(text: str) -> object:
    text = text.strip()
    if text == "" or text == "~" or text == "null":
        return None
    if text[0] in "&*!":
        raise YamlError(f"anchors, aliases and tags are not supported: {text!r}")
    if text[0] == '"' and text.endswith('"') and len(text) >= 2:
        return bytes(text[1:-1], "utf-8").decode("unicode_escape") if "\\" in text else text[1:-1]
    if text[0] == "'" and text.endswith("'") and len(text) >= 2:
        return text[1:-1].replace("''", "'")
    if text == "[]":
        return []
    if text == "{}":
        return {}
    if text[0] == "[" and text.endswith("]"):
        return [_scalar(part) for part in _split_flow(text[1:-1])]
    if text[0] == "{" and text.endswith("}"):
        mapping: dict[str, object] = {}
        for part in _split_flow(text[1:-1]):
            key, sep, value = part.partition(":")
            if not sep:
                raise YamlError(f"cannot read the flow mapping entry {part!r}")
            key = key.strip()
            if key[:1] in "'\"" and key[-1:] == key[:1]:
                key = _quoted_key(key)
            else:
                key = _bare_key(key)
            if key in mapping:
                raise YamlError(f"duplicate key {key!r} in a flow mapping")
            mapping[key] = _scalar(value)
        return mapping
    if text[0] == "{":
        raise YamlError(f"a flow mapping that does not close on its line is not supported: {text!r}")
    return text


def _split_flow(text: str) -> list[str]:
    parts, depth, current, quote = [], 0, "", ""
    for ch in text:
        if quote:
            current += ch
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
            current += ch
        elif ch in "[{":
            depth += 1
            current += ch
        elif ch in "]}":
            depth -= 1
            current += ch
        elif ch == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        parts.append(current)
    return parts


class _Reader:
    def __init__(self, text: str) -> None:
        self.lines = text.replace("\t", "    ").splitlines()
        self.i = 0

    def _skip_blank(self) -> None:
        while self.i < len(self.lines) and (
            not self.lines[self.i].strip() or self.lines[self.i].lstrip().startswith("#")
        ):
            self.i += 1

    def _peek(self) -> tuple[int, str] | None:
        self._skip_blank()
        if self.i >= len(self.lines):
            return None
        line = self.lines[self.i]
        return len(line) - len(line.lstrip()), line.strip()

    def parse(self, indent: int) -> object:
        peeked = self._peek()
        if peeked is None or peeked[0] < indent:
            return None
        if peeked[1] == "---":
            raise YamlError("multi-document streams are not supported")
        if peeked[1].startswith("- ") or peeked[1] == "-":
            return self._sequence(peeked[0])
        return self._mapping(peeked[0])

    def _value(self, indent: int, rest: str | None, key_line_indent: int) -> object:
        rest = _strip_comment(rest) if rest is not None else ""
        if rest and rest[0] in "|>":
            return self._block_scalar(indent, rest)
        if rest:
            return _scalar(rest)
        peeked = self._peek()
        if peeked is None:
            return None
        child_indent, content = peeked
        if child_indent > key_line_indent:
            return self.parse(child_indent)
        if child_indent == key_line_indent and (content.startswith("- ") or content == "-"):
            return self._sequence(child_indent)
        return None

    def _block_scalar(self, parent_indent: int, header: str) -> str:
        fold = header[0] == ">"
        chomp = "-" if "-" in header else "+" if "+" in header else ""
        self.i += 1
        block: list[str] = []
        base: int | None = None
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.strip():
                lead = len(line) - len(line.lstrip())
                if lead <= parent_indent:
                    break
                if base is None:
                    base = lead
                block.append(line[base:])
            else:
                block.append("")
            self.i += 1
        while block and block[-1] == "" and chomp != "+":
            block.pop()
        text = (" ".join(block) if fold else "\n".join(block))
        return text if chomp == "-" else text + "\n"

    def _mapping(self, indent: int) -> dict:
        result: dict[str, object] = {}
        while True:
            peeked = self._peek()
            if peeked is None or peeked[0] != indent or peeked[1].startswith("- "):
                if peeked is not None and peeked[0] > indent:
                    raise YamlError(f"unexpected indentation at line {self.i + 1}: {self.lines[self.i]!r}")
                return result
            line = self.lines[self.i]
            match = _KEY_RE.match(_strip_comment(line.strip()) if not line.strip().endswith(("|", ">", "|-", ">-", "|+", ">+")) else line.strip())
            if match is None:
                raise YamlError(f"cannot read line {self.i + 1}: {line!r}")
            key = match.group("key")
            if key[0] in "'\"":
                key = _quoted_key(key)
            else:
                key = _bare_key(key)
            if key in result:
                raise YamlError(f"duplicate key {key!r} at line {self.i + 1}")
            rest = match.group("rest")
            self.i += 1
            if rest is not None and _strip_comment(rest)[:1] in ("|", ">") and _strip_comment(rest):
                self.i -= 1
                result[key] = self._block_scalar(indent, _strip_comment(rest))
            else:
                result[key] = self._value(indent, rest, indent)

    def _sequence(self, indent: int) -> list:
        result: list[object] = []
        while True:
            peeked = self._peek()
            if peeked is None or peeked[0] != indent or not (peeked[1].startswith("- ") or peeked[1] == "-"):
                return result
            line = self.lines[self.i]
            after = line[indent + 1 :]
            inner = after.lstrip()
            if not inner:
                self.i += 1
                peeked = self._peek()
                result.append(self.parse(peeked[0]) if peeked and peeked[0] > indent else None)
                continue
            offset = indent + 1 + (len(after) - len(inner))
            stripped = _strip_comment(inner)
            if _KEY_RE.match(stripped) and not stripped.startswith(("'", '"')) or (
                stripped[:1] in "'\"" and _KEY_RE.match(stripped)
            ):
                self.lines[self.i] = " " * offset + inner
                result.append(self._mapping(offset))
            else:
                self.i += 1
                result.append(_scalar(stripped))


def load(text: str) -> object:
    reader = _Reader(text)
    result = reader.parse(0)
    if reader._peek() is not None:
        raise YamlError(f"unread content at line {reader.i + 1}: {reader.lines[reader.i]!r}")
    return result
