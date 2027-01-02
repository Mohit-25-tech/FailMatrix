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

"""Parse explicit pytest-style JUnit test cases without loading DTDs."""

from xml.etree import ElementTree as ET

from failmatrix.history.models import HistoryError

_OUTCOMES = {"failure": "failed", "error": "error", "skipped": "skipped"}
_CASE_CHILDREN = {*_OUTCOMES, "properties", "system-out", "system-err"}


class _JUnitTree(ET.TreeBuilder):
    def __init__(self, max_results: int) -> None:
        super().__init__()
        self._tags: list[str] = []
        self._remaining = max_results

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise HistoryError("JUnit XML document types are forbidden.")

    def start(self, tag: str, attrs: dict[str, str]) -> ET.Element:
        if len(self._tags) >= 32:
            raise HistoryError("JUnit XML exceeds the nesting limit.")
        if tag == "testcase":
            if (
                not self._tags
                or self._tags[-1] != "testsuite"
                or any(parent != "testsuite" for parent in self._tags[1:])
            ):
                raise HistoryError("JUnit XML has a testcase outside a test suite.")
            if self._remaining == 0:
                raise HistoryError("JUnit XML exceeds the test result limit.")
            self._remaining -= 1
        self._tags.append(tag)
        return super().start(tag, attrs)

    def end(self, tag: str) -> ET.Element:
        self._tags.pop()
        return super().end(tag)


def parse_junit(raw: bytes, *, max_results: int) -> list[dict[str, str]]:
    try:
        parser = ET.XMLParser(target=_JUnitTree(max_results))
        root = ET.fromstring(raw.decode("utf-8"), parser=parser)
    except (ET.ParseError, UnicodeError):
        raise HistoryError("Could not read valid UTF-8 JUnit XML.") from None
    if root.tag not in {"testsuite", "testsuites"}:
        raise HistoryError("JUnit XML must have a testsuite or testsuites root.")

    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for case in root.iter("testcase"):
        markers = [_OUTCOMES[child.tag] for child in case if child.tag in _OUTCOMES]
        if (
            len(markers) > 1
            or any(child.tag not in _CASE_CHILDREN for child in case)
            or {"status", "result", "outcome"}.intersection(case.attrib)
            or any(
                text and text.strip() for text in [case.text, *(c.tail for c in case)]
            )
        ):
            raise HistoryError("JUnit XML contains an ambiguous testcase outcome.")
        nodeids = [
            prop.get("value")
            for prop in case.findall("./properties/property")
            if prop.get("name") == "failmatrix_nodeid"
        ]
        if len(nodeids) != 1 or not (nodeid := nodeids[0]):
            raise HistoryError(
                "Each JUnit testcase needs exactly one failmatrix_nodeid."
            )
        if nodeid in seen:
            raise HistoryError("JUnit XML contains a duplicate test identity.")
        seen.add(nodeid)
        results.append(
            {"test_id": nodeid, "outcome": markers[0] if markers else "passed"}
        )
    return results
