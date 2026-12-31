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

"""Offline validator for relative Markdown links, anchors, and SVG assets."""

from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

_MD_LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_HTML_ATTR = re.compile(r'(?:href|src)="([^"]+)"')
_HEADING = re.compile(r"^#{1,6}\s+(.+)$")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")


def _strip_fenced_blocks(text: str) -> str:
    kept: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        match = _FENCE.match(line)
        if match:
            token = match.group(1)
            if fence_char is None:
                fence_char = token[0]
                fence_len = len(token)
            elif token[0] == fence_char and len(token) >= fence_len:
                fence_char = None
                fence_len = 0
            continue
        if fence_char is None:
            kept.append(line)
    return "\n".join(kept)


def _slugify(heading: str) -> str:
    slug = heading.strip().lower()
    slug = re.sub(r"[^\w\s-]", "", slug)
    return re.sub(r"\s+", "-", slug)


def _anchors(markdown: str) -> set[str]:
    result: set[str] = set()
    counts: dict[str, int] = {}
    for line in markdown.splitlines():
        match = _HEADING.match(line)
        if not match:
            continue
        base = _slugify(match.group(1))
        count = counts.get(base, 0)
        counts[base] = count + 1
        result.add(base if count == 0 else f"{base}-{count}")
    return result


def validate_repo(root: Path) -> list[str]:
    errors: list[str] = []
    md_files = sorted(
        path
        for path in [root / "README.md", *(root / "docs").rglob("*.md")]
        if path.is_file()
    )
    anchor_cache: dict[Path, set[str]] = {}
    for path in md_files:
        cleaned = _strip_fenced_blocks(path.read_text(encoding="utf-8"))
        anchor_cache[path.resolve()] = _anchors(cleaned)

    for path in md_files:
        cleaned = _strip_fenced_blocks(path.read_text(encoding="utf-8"))
        rel = path.relative_to(root).as_posix()
        links = [*_MD_LINK.findall(cleaned), *_HTML_ATTR.findall(cleaned)]
        for raw_link in links:
            target = raw_link.strip()
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            file_part, has_hash, anchor = target.partition("#")
            if not file_part:
                resolved = path.resolve()
            else:
                resolved = (path.parent / file_part).resolve()
                if not resolved.exists():
                    errors.append(f"{rel}: missing target '{raw_link}'")
                    continue
            if has_hash and resolved in anchor_cache:
                if anchor not in anchor_cache[resolved]:
                    errors.append(f"{rel}: missing anchor '#{anchor}' in '{raw_link}'")

    for svg in sorted((root / "docs").rglob("*.svg")):
        rel = svg.relative_to(root).as_posix()
        try:
            tree = ET.parse(svg)
        except ET.ParseError as error:
            errors.append(f"{rel}: invalid SVG XML ({error})")
            continue
        tag = tree.getroot().tag
        if tag != "{http://www.w3.org/2000/svg}svg" and tag != "svg":
            errors.append(f"{rel}: unexpected root tag '{tag}'")
    return errors


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    errors = validate_repo(root)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print("Documentation links, anchors, and SVG assets are valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
