# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Mohit Nirmal and FailMatrix contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Safe presentation of untrusted CI evidence."""

import hashlib
import re
import unicodedata
from typing import Any
from urllib.parse import quote, unquote, urlsplit

REDACTED = "[redacted]"
_ESCAPE = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)"
    r"|(?:\x1b[P^_X]|\x90|\x98|\x9e|\x9f)[^\x1b\x9c]*(?:\x1b\\|\x9c|$)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b[ -/]*[@-Z\\-_]"
)
_NON_CLEAN_ASCII_RUN = re.compile(r"[^\t\n\x20-\x7e]+")
_CONTROL_ASCII = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?"
    r"(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)",
    re.DOTALL,
)
_KNOWN_TOKEN = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{8,}|github_pat_[A-Za-z0-9_]{8,}"
    r"|xox[baprs]-[A-Za-z0-9-]{8,}|(?:AKIA|ASIA)[A-Z0-9]{16}"
    r"|sk_(?:live|test)_[A-Za-z0-9]{8,}|AIza[A-Za-z0-9_-]{35}"
    r"|npm_[A-Za-z0-9]{36}|hf_[A-Za-z0-9]{34}"
    r"|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b"
    # These can end in "-", so no \b follows. Every PyPI token starts with AgE.
    r"|\b(?:pypi-AgE[A-Za-z0-9_-]{16,}"
    r"|glpat-[A-Za-z0-9_-]{20,}(?:(?:\.[0-9a-z]{2})?\.[0-9a-z]{9})?)"
)
_AUTH = re.compile(r"(?i)\b(Bearer|Basic)[ \t]+[A-Za-z0-9._~+/=-]+")
_USERINFO = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)[^/\s?#]+@")
_URL = re.compile(r"https?://[^\s<>\"']+", re.I)
_SECRET_WORDS = (
    "password|passwd|token|secret|credential|credentials|api[-_]?key|private[-_]?key"
    "|authorization|proxy[-_]?authorization|cookie|set[-_]?cookie|client[-_]?secret"
    "|access[-_]?key(?:[-_]?id)?|connection[-_]?string"
)
_SECRET_NAME = rf"(?:[A-Za-z0-9]+[-_])*(?:{_SECRET_WORDS})"


def _secret_keywords(words: str) -> tuple[str, ...]:
    expanded = {
        re.sub(r"\(\?:.*", "", word).replace("[-_]?", sep)
        for word in words.split("|")
        for sep in (("_", "-", "") if "[-_]?" in word else ("",))
    }
    return tuple(
        sorted(k for k in expanded if not any(o != k and o in k for o in expanded))
    )


_SECRET_KEYWORDS = _secret_keywords(_SECRET_WORDS)
_KNOWN_TOKEN_PREFIXES = tuple(
    "ghp_ gho_ ghu_ ghs_ ghr_ github_pat_ xox AKIA ASIA sk_live_ sk_test_ AIza "
    "npm_ hf_ eyJ pypi-AgE glpat-".split()
)
_LABEL = re.compile(
    rf"(?i)(?<![\w-])((?:[\"']?{_SECRET_NAME}[\"']?)\s*[:=][ \t]*)"
    r"[^\r\n]+"
)
_SECRET_BLOCK_HINT = re.compile(r":[ \t]*[|>]")
_SECRET_BLOCK = re.compile(
    rf"(?im)^([ \t]*(?:{_SECRET_NAME})[ \t]*:[ \t]*)[|>][+-]?[^\n]*"
    r"(?:\n[ \t]+[^\n]*)+"
)
_HEADER = re.compile(
    r"(?im)^([ \t]*(?:authorization|proxy-authorization|cookie|set-cookie)"
    r"\s*:[ \t]*).*$"
)
_SECRET_KEY = re.compile(_SECRET_NAME, re.I)
_SIGNED = re.compile(
    r"(?i)(?:^|[&;])(?:sig|signature|key|code|se|sp|sv|x-amz-[^=]+|x-goog-[^=]+|"
    rf"awsaccesskeyid|googleaccessid|{_SECRET_NAME})="
)
_TAG_MIN_LEN = 256


class _RedactedStr(str):
    """A string already redacted for a specific Redactor secret set."""

    __slots__ = ("_redactor_digest",)
    _redactor_digest: bytes

    def __new__(cls, value: str, digest: bytes) -> "_RedactedStr":
        obj = super().__new__(cls, value)
        obj._redactor_digest = digest
        return obj

    def __deepcopy__(self, memo: object) -> "_RedactedStr":
        return self


def _strip_disallowed(match: re.Match[str]) -> str:
    return "".join(
        char
        for char in match.group(0)
        if unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
    )


def clean_text(value: str) -> str:
    """Remove terminal escape sequences, controls, and invisible formatting."""
    # Printable ASCII (plus tab/newline) has no escape initiators, CR, or
    # control/format/surrogate characters; return unchanged at C speed.
    if not _NON_CLEAN_ASCII_RUN.search(value):
        return value
    if "\x1b" in value or not value.isascii():
        value = _ESCAPE.sub("", value)
    if "\r" in value:
        value = value.replace("\r\n", "\n").replace("\r", "")
    if value.isascii():
        return _CONTROL_ASCII.sub("", value)
    return _NON_CLEAN_ASCII_RUN.sub(_strip_disallowed, value)


def _signed_url(match: re.Match[str]) -> str:
    url = match[0]
    base, found, query = url.partition("?")
    if found and _SIGNED.search(unquote(query)):
        return base + "?" + REDACTED
    return url


def _redact_label_lines(
    value: str, keywords: tuple[str, ...], *, is_ascii: bool = True
) -> str:
    if "\n" not in value:
        return _LABEL.sub(r"\1" + REDACTED, value)
    parts = value.split("\n")
    changed = False
    for index, line in enumerate(parts):
        if line and (
            (not is_ascii and not line.isascii())
            or (keywords and any(keyword in line.lower() for keyword in keywords))
        ):
            redacted = _LABEL.sub(r"\1" + REDACTED, line)
            if redacted != line:
                parts[index] = redacted
                changed = True
    return "\n".join(parts) if changed else value


class Redactor:
    """Remove known credentials and recognizable secret formats before use."""

    def __init__(self, token: str | None = None) -> None:
        variants = {token, quote(token, safe="")} if token else set()
        self._secrets = tuple(sorted(variants, key=lambda value: (-len(value), value)))
        self._digest = hashlib.sha256("\0".join(self._secrets).encode("utf-8")).digest()

    def text(self, value: str) -> str:
        if isinstance(value, _RedactedStr) and value._redactor_digest == self._digest:
            return value
        value = clean_text(value)
        for secret in self._secrets:
            if secret in value:
                value = value.replace(secret, REDACTED)
        if "PRIVATE KEY-----" in value:
            value = _PRIVATE_KEY.sub(REDACTED, value)
        if "://" in value:
            value = _URL.sub(_signed_url, value)
            if "@" in value:
                value = _USERINFO.sub(r"\1" + REDACTED + "@", value)
        is_ascii = value.isascii()
        lower = value.lower()
        active_secret_kws = tuple(
            keyword for keyword in _SECRET_KEYWORDS if keyword in lower
        )
        if not is_ascii or "authorization" in lower or "cookie" in lower:
            value = _HEADER.sub(r"\1" + REDACTED, value)
        if not is_ascii or "bearer" in lower or "basic" in lower:
            value = _AUTH.sub(r"\1 " + REDACTED, value)
        if not is_ascii or active_secret_kws:
            if _SECRET_BLOCK_HINT.search(value):
                value = _SECRET_BLOCK.sub(r"\1" + REDACTED, value)
            value = _redact_label_lines(value, active_secret_kws, is_ascii=is_ascii)
        if any(prefix in value for prefix in _KNOWN_TOKEN_PREFIXES):
            value = _KNOWN_TOKEN.sub(REDACTED, value)
        if len(value) >= _TAG_MIN_LEN:
            return _RedactedStr(value, self._digest)
        return value

    def data(self, value: Any, *, reuse_lists: bool = False) -> Any:
        """Sanitize a tree. Only reuse lists in a private copy of the input."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {
                self.text(key): REDACTED
                if _SECRET_KEY.fullmatch(clean_text(key))
                else self.data(item, reuse_lists=reuse_lists)
                for key, item in value.items()
            }
        if reuse_lists and isinstance(value, list):
            for index, item in enumerate(value):
                value[index] = self.data(item, reuse_lists=True)
            return value
        if isinstance(value, (list, tuple)):
            return [self.data(item, reuse_lists=reuse_lists) for item in value]
        return value


def github_source_url(value: str) -> str | None:
    """Accept only HTTPS GitHub source links that are safe Markdown targets."""
    if not re.fullmatch(r"https://(?:api\.)?github\.com/[A-Za-z0-9_./-]+", value):
        return None
    return (
        value
        if not any(part in {".", ".."} for part in urlsplit(value).path.split("/"))
        else None
    )
