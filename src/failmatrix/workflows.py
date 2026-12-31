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

"""Read job-level reusable workflow references as data."""

import re
from collections.abc import Callable

import yaml
from yaml.events import AliasEvent, CollectionEndEvent, CollectionStartEvent
from yaml.nodes import MappingNode, Node, ScalarNode

from failmatrix.github import WorkflowFile

_LOCAL_CALL = re.compile(r"\./(\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml)")
_MAP_TAG = "tag:yaml.org,2002:map"
_STRING_TAG = "tag:yaml.org,2002:str"


def _mapping(node: Node | None) -> dict[str, Node]:
    if not isinstance(node, MappingNode) or node.tag != _MAP_TAG:
        raise ValueError("Workflow YAML structure could not be verified.")
    values: dict[str, Node] = {}
    for key, value in node.value:
        if not isinstance(key, ScalarNode) or key.tag != _STRING_TAG:
            raise ValueError("Workflow YAML keys could not be verified.")
        name = key.value.casefold()
        if name == "<<" or name in values:
            raise ValueError("Workflow YAML contains ambiguous keys.")
        values[name] = value
    return values


def local_workflow_calls(text: str) -> tuple[str, ...]:
    """Return all local job-level calls; fail closed for ambiguous configuration."""
    depth = 0
    try:
        for event in yaml.parse(text, Loader=yaml.BaseLoader):
            if isinstance(event, AliasEvent):
                raise ValueError("Workflow YAML aliases cannot be verified.")
            if isinstance(event, CollectionStartEvent):
                depth += 1
                if depth > 32:
                    raise ValueError("Workflow YAML exceeds the nesting limit.")
            elif isinstance(event, CollectionEndEvent):
                depth -= 1
        document = yaml.compose(text, Loader=yaml.BaseLoader)
    except (yaml.YAMLError, RecursionError, UnicodeError):
        # Parser errors can contain the source text.
        raise ValueError("Workflow YAML could not be parsed.") from None

    jobs = _mapping(_mapping(document).get("jobs"))
    if not jobs:
        raise ValueError("Workflow YAML contains no jobs.")
    calls: dict[str, None] = {}
    for job in jobs.values():
        uses = _mapping(job).get("uses")
        if uses is None:
            continue
        match = (
            _LOCAL_CALL.fullmatch(uses.value)
            if isinstance(uses, ScalarNode) and uses.tag == _STRING_TAG
            else None
        )
        if match is None:
            raise ValueError(
                "A non-local or invalid reusable workflow cannot be verified."
            )
        calls[match[1]] = None
    return tuple(calls)


def workflow_chain(
    path: str, read: Callable[[str], WorkflowFile], limit: int = 10
) -> tuple[tuple[str, str], ...]:
    """Read immutable caller and local callee blobs without evaluating workflow code."""
    active: set[str] = set()
    verified: dict[str, str] = {}

    def visit(name: str) -> None:
        if name in active:
            raise ValueError("Local reusable workflows contain a cycle.")
        if name in verified:
            return
        if len(active) + len(verified) >= limit:
            raise ValueError("Workflow verification exceeded the file limit.")
        active.add(name)
        file = read(name)
        for callee in local_workflow_calls(file.text):
            visit(callee)
        active.remove(name)
        verified[name] = file.sha

    visit(path)
    return tuple(sorted(verified.items()))
