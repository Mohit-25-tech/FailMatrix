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

"""Deterministic classification of failed CI job logs."""

import hashlib
import json
import re
from dataclasses import dataclass, replace

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?Z?[ \t]")
_LOCATION = re.compile(
    r"^((?:[A-Za-z]:[/\\])?[\w./\\-]+\.[\w]+)(?::\d+(?::\d+)?|\(\d+,\d+\))(?=[:\s])"
)
_RUNNER_PATH = re.compile(
    r"(?:/home/runner/work/|/Users/runner/work/|/__w/|[A-Za-z]:[/\\]a[/\\])"
    r"[^/\\\s]+[/\\][^/\\\s]+[/\\]"
)
_EXCEPTION = re.compile(
    r"^(?P<type>(?:[\w]+\.)*[A-Z]\w*(?:Error|Exception|Failure)|Error|Exception)"
    r"(?::\s*(?P<message>.*))?$"
)
_PYTEST_PREFIX = re.compile(
    r"^(?:FAILED CONSISTENTLY:\s+|(?:FAILED|ERROR)\s+(?:\[\d+(?:\.\d+)?s\]\s+)?)"
    r"(\S+?::[^\s\[\]]+)"
)
_PYTEST_SEPARATOR = re.compile(r"\s+-\s+")
_UNDERSCORES = re.compile(r"^_+\s+((?:test_|Test)\S.*?)\s+_+$")
_PYTEST_COLLECTION = re.compile(r"^_+\s+ERROR collecting .+\s+_+$")
_CMAKE_MISSING_PACKAGE = re.compile(
    r"""^Could not find a package configuration file provided by ["'][^"']+["']"""
)
_TEST = re.compile(
    r"^(?:--- FAIL:\s+(\S+)|(?:FAIL|ERROR):\s+([^\s]+\s+\([^)]+\))|[●✕]\s+(.+))"
)
_FRAME = re.compile(r'^(?:\s+File ".+", line \d+|\s+at\s+\S.+)')
_PYTHON_START = ("Traceback", 'File "')
_PYTEST_FRAME = re.compile(r"^(\S+\.py):(\d+):(?:\s+in\s+(\S+)|\s*[\w.]*Error\b)")
_NOISE = re.compile(
    r"^(?:##\[(?:warning|notice)\]|::(?:warning|notice)\b|"
    r"warn(?:ing)?(?:\b|:)|npm warn\b|"
    r"retrying\b|will retry\b|attempt \d+/\d+\b|post job cleanup\b|"
    r"process completed with exit code\b|the process .+ failed with exit code\b|"
    r"command (?:failed|exited) with (?:exit code|status)\b|"
    r"error: test failed, to rerun\b|"
    r"INFO: Build completed, \d+ tests? FAILED, \d+ total actions?\b|"
    r"##\[error\]finishing:|no test coverage found\b|"
    r"pip's dependency resolver does not currently take into account|"
    r"\[OSDC\] Step script exited with code\b)",
    re.IGNORECASE,
)
_CONTAINER_WRAPPER = (
    "Executing the custom container implementation failed. "
    "Please contact your self hosted runner administrator."
)
_DIAGNOSTIC_WARNING = re.compile(r"^\S+:\d+(?::\d+)?:\s*warning\b", re.I)
_RULES = tuple(
    (category, re.compile(pattern, re.IGNORECASE))
    for category, pattern in (
        (
            "repository_policy",
            r"\b(?:PR|pull request) title (?:must|does not|is invalid)"
            r"|^(?:PR|pull request) is not squashed\b"
            r"|\b(?:repository|branch protection) policy (?:violation|rejected)"
            r"|\bGH013: repository rule violations\b"
            r"|\b(?:CLA|contributor license agreement) (?:is required|not signed)"
            r"|\b(?:blocked|rejected) by (?:a )?repository ruleset",
        ),
        (
            "performance",
            r"^(?:(?:error|failure):\s*)?(?:performance|benchmark) regression"
            r"(?:s)? (?:detected|exceeded)\b"
            r"|\b(?:benchmark|latency|throughput)\b.*\bexceeds? (?:the )?"
            r"(?:allowed |regression )?threshold\b",
        ),
        (
            # GitHub sends 403 for a rate limit too, so this goes before permission.
            # A test that asserts one, and a retry of one, is no such failure.
            "network",
            r"^(?!.*\b(?:AssertionError|assert(?:ion)?|retrying|retry in|will retry)\b)"
            r".*(?:\bHTTP (?:Error )?429\b|\breturned error: 429\b"
            r"|Response status code does not indicate success: 429 "
            r"\(Too Many Requests\)"
            r"|\b429:? (?:Client Error: )?Too Many Requests\b|\btoomanyrequests:"
            r"|\brate limit (?:already |of \d+ still )?exceeded\b"
            r"|\bexceeded a secondary rate limit\b)",
        ),
        (
            "permission",
            r"permission denied|access denied|operation not permitted|\bEACCES\b"
            r"|PermissionError\b|authentication failed|authorization failed"
            r"|\bHTTP (?:401|403)\b",
        ),
        (
            "resource",
            r"out of memory|oomkilled|\bENOMEM\b|\bENOSPC\b|no space left on device"
            r"|cannot allocate memory|MemoryError\b"
            r"|^(?:error:\s*)?(?:failed to createartifact:\s*)?"
            r"artifact storage quota has been hit\b",
        ),
        (
            "timeout",
            r"\btimed out\b|\btimeout(?:error| expired| exceeded)\b|deadline exceeded"
            r"|exceeded (?:its |the )?(?:maximum )?time limit",
        ),
        (
            "network",
            r"connection (?:refused|reset|aborted)|could not resolve host"
            r"|temporary failure in name resolution"
            r"|failed to establish a new connection"
            r"|\b(?:ECONNRESET|ECONNREFUSED|ENOTFOUND|EAI_AGAIN)\b"
            r"|network is unreachable|certificate verify failed",
        ),
        (
            "dependency",
            r"no matching distribution|could not find a version that satisfies"
            r"|resolutionimpossible|unsatisfiable|unable to resolve dependenc"
            r"|cannot find module|ModuleNotFoundError|ERR_MODULE_NOT_FOUND"
            r"|could not resolve (?:dependencies|package)|\bERESOLVE\b"
            r"|^npm (?:error|err!) `?npm ci`? can only install packages when your "
            r"package\.json and (?:package-lock\.json(?: or npm-shrinkwrap\.json)?"
            r"|npm-shrinkwrap\.json) (?:are|is) in sync\b"
            r"|^error:\s*these packages do not match the hashes "
            r"from the requirements file\b",
        ),
        (
            "typecheck",
            r"\b(?:error\s+)?TS\d{4}\b|\[(?:arg-type|assignment|return-value|"
            r"call-arg|call-overload|union-attr|attr-defined|override|operator|"
            r"name-defined|valid-type|"
            r"import-not-found)\]|incompatible type|type .+ is not assignable",
        ),
        (
            "lint",
            r"\b(?:ruff|flake8|eslint|pylint)\b.*(?:error|found|failed)"
            r"|^Lint failed!$|^Found \d+ errors?\.$|would reformat|would be reformatted"
            r"|^[\w./\\-]+:\d+:\d+:\s+[A-Z]{1,4}\d{2,4}\s+\S"
            r"|^\S.*:\d+(?::\d+)?\s+error\s+.+\s+(?:@[\w-]+/)?[\w-]+/[\w-]+$",
        ),
        (
            "configuration",
            r"invalid (?:configuration|config file)|failed to (?:parse|load)"
            r" (?:the )?(?:configuration|config file)|unknown (?:configuration )?option"
            r"|configuration file .+ not found|unrecognized arguments"
            r"|yaml(?:exception|error)"
            r"|missing required (?:environment variable|configuration)",
        ),
        (
            "build",
            r"fatal error:|compilation (?:failed|terminated)|undefined reference"
            r"|linker command failed|failed to build|could not compile|\bSyntaxError\b"
            r"|\berror(?:\[[A-Z]\d+\])?:.+(?:expected |cannot compile|undeclared)"
            r"|^[\w./\\-]+\.(?:c|cc|cpp|rs|go|java):\d+(?::\d+)?:\s+error:",
        ),
        (
            "test",
            r"\bAssertionError\b|assertion (?:failed|error)|\btests? failed\b"
            r"|^FAIL\s+\S.*\.(?:test|spec)\.\w+",
        ),
        # After "test", so that an assertion about one of these stays a test failure.
        ("permission", r"\bHTTP Error (?:401|403)\b"),
        (
            "resource",
            r"\bInsufficient(?:Instance|Host)?Capacity\b"
            r"|\bno capacity for (?:the )?instance types?\b"
            r"|^(?:error:\s*)?failed to (?:launch|provision) (?:the )?runner\b",
        ),
        ("build", r"^sphinx\.errors\.\w+(?::|$)"),
    )
)
_GENERIC = re.compile(
    r"^(?:error|fatal)(?:\b|:)|:\d+(?::\d+)?:\s+(?:error|fatal)\b", re.I
)
_ERROR_MARKER = re.compile(r"^(?:##\[error\]|::error(?: [^:]*)?::)\s*")
_ERROR_PREFIX = re.compile(r"^error:\s*", re.I)
_PYTEST_E = re.compile(r"^E\s{2,}")
_CARGO_SECTION = re.compile(r"^---- ([\w:]+) stdout ----$")
_CARGO_DOCTEST_PATH = re.compile(r"(?:[A-Za-z]:[/\\])?[\w.@/\\ -]+\.rs")
_CARGO_DOCTEST_LABEL = re.compile(r"(?:[\w:<>.,& -]+ )?\(line \d+\)")
_CARGO_PANIC = re.compile(
    r"^thread '([\w:]+)'(?: \(\d+\))? panicked at "
    r"((?:[A-Za-z]:[/\\])?[\w./\\ -]+\.rs:\d+:\d+):(?:\s*(.*))?$"
)
_CARGO_PANIC_BOUNDARY = re.compile(
    r"^(?:---- |thread '[^']+'(?: \(\d+\))? panicked at |"
    r"note: run with `?RUST_BACKTRACE\b|stack backtrace:|"
    r"(?:failures|successes):$|test result:|test .+ \.\.\. |running \d+ tests?$|"
    r"Traceback \(most recent call last\):|"
    r"error: (?:test failed|doctest failed|could not compile)|"
    r"::[\w-]+(?:[ \t]|::)|##\[[\w-]+\])"
)
_RUST_ERROR = re.compile(r"^error\[E\d{4}\]:\s*\S")
_ESLINT_ROW = re.compile(r"^(\d+:\d+)[ \t]+(error|warning)[ \t]+(.*)$")
_ESLINT_RULE = re.compile(r"(?:@[\w-]+/[\w-]+/|@?[\w-]+/)?[\w-]+")
_ESLINT_FILE = re.compile(
    r"^(?:[A-Za-z]:[/\\])?[\w.@/\\ -]+\.(?:[cm]?[jt]s|[jt]sx|vue|svelte)$"
)
_STRUCTURED_LOCATION = re.compile(
    r"^((?:[A-Za-z]:[/\\])?[\w.@/\\ -]+\.(?:rs|[cm]?[jt]s|[jt]sx|vue|svelte))"
    r":\d+:\d+(?=: (?P<kind>panic(?::|$)|error ))"
)
_NPM_CODE = re.compile(r"^npm (?:error|ERR!) code \S+$", re.I)
_COLON_DIAG = re.compile(r":\d+:\d+:")
_TS_CODE = re.compile(r"\bTS\d{4}\b", re.I)
# Strict superset of lowercase literals across _EXCEPTION, _RULES, and _GENERIC
# so ordinary informational lines can be skipped with fast C substring checks.
_CLASSIFY_LITERALS = tuple(
    (
        "error|exception|fail|fatal|assert|429|toomanyrequests:|rate limit|capacity"
        "|denied|permitted|eacces|http 401|http 403|memory|oomkilled|enomem|enospc"
        "|no space|timed out|timeout|deadline exceeded|time limit|connection|resolve"
        "|econn|enotfound|eai_again|unreachable|certificate verify"
        "|no matching distribution|version that satisfies|resolutionimpossible"
        "|unsatisfiable|cannot find module|err_module_not_found|eresolve"
        "|incompatible type|not assignable|arg-type|assignment|return-value|call-arg"
        "|call-overload"
        "|union-attr|attr-defined|override|operator|name-defined|valid-type"
        "|import-not-found|found |reformat|invalid |unknown |configuration"
        "|unrecognized arguments|yaml|missing required|compilation|undefined reference"
        "|linker command|could not compile|title |policy |gh013:|cla "
        "|contributor license|ruleset|not squashed|regression|threshold"
        "|artifact storage quota|npm ci|import file mismatch:"
    ).split("|")
)
_SUPPORTED = {"downloaded", "truncated", "timed_out", "interrupted"}


@dataclass(frozen=True)
class Diagnosis:
    category: str
    message: str
    test_id: str | None
    exception_type: str | None
    stack_trace: tuple[str, ...]
    failed_step: str | None
    fingerprint: str


_MAX_DIAGNOSES = 16


@dataclass(frozen=True)
class Classification:
    evidence_status: str
    category: str | None = None
    message: str | None = None
    test_ids: tuple[str, ...] = ()
    exception_type: str | None = None
    stack_trace: tuple[str, ...] = ()
    failed_step: str | None = None
    fingerprint: str | None = None
    primary_test_id: str | None = None
    additional_diagnoses: tuple[Diagnosis, ...] = ()
    diagnoses_limited: bool = False


@dataclass(frozen=True)
class _Finding:
    category: str
    message: str
    step: str | None
    exception: str | None
    test_id: str | None
    trace: tuple[str, ...]
    strength: int


def _normalize_location(match: re.Match[str]) -> str:
    path = match.group(1).replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def _explicit_path(path: str) -> bool:
    return path.startswith(("/", "./", "../", ".\\", "..\\")) or (
        len(path) >= 3 and path[0].isalpha() and path[1:3] in {":/", ":\\"}
    )


def _valid_structured_site(match: re.Match[str]) -> bool:
    path = match[1]
    if match["kind"].startswith("panic"):
        return path.endswith(".rs")
    return " " not in path or _explicit_path(path)


def has_structured_location(message: str) -> bool:
    """Identify source sites in the Rust and ESLint diagnostic formats."""
    match = _STRUCTURED_LOCATION.match(message)
    return bool(match and _valid_structured_site(match))


def _normalize(message: str) -> str:
    message = _STRUCTURED_LOCATION.sub(
        lambda match: (
            _normalize_location(match) if _valid_structured_site(match) else match[0]
        ),
        message,
    )
    message = _RUNNER_PATH.sub("", message)
    message = _LOCATION.sub(_normalize_location, message)
    message = re.sub(r"(?<= at )0x[0-9a-fA-F]+(?=>|\b)", "<address>", message)
    return " ".join(message.split())


def failure_frame(trace: tuple[str, ...]) -> str:
    """Python lists the innermost frame last, JavaScript lists it first."""
    if not trace:
        return ""
    # Pytest frames are normalized to File lines without a traceback header.
    if trace[0].startswith(_PYTHON_START):
        for frame in reversed(trace):
            if frame.startswith('File "'):
                return frame
    return trace[0]


def _fingerprint(finding: _Finding, test_id: str | None) -> str:
    message = _normalize(finding.message)
    site = ""
    if frame := failure_frame(finding.trace):
        site = _RUNNER_PATH.sub("", frame.strip()).replace("\\", "/")
        site = re.sub(r'(?<=File ")[^"]*?/(?:site|dist)-packages/', "", site)
        site = re.sub(r", line \d+|(?<=\w):\d+:\d+(?=\)|$)", "", site)
    fields = [finding.category, test_id, finding.exception, message, site]
    canonical = json.dumps(fields, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _pytest_summary(line: str) -> tuple[str, str | None] | None:
    prefix = _PYTEST_PREFIX.match(line)
    if not prefix:
        return None

    # Parameter IDs can contain nested brackets and even the diagnostic separator.
    # Scan once so a truncated ID cannot be mistaken for a shorter test name.
    end = prefix.end()
    if line.startswith("[", end):
        depth = 0
        for i in range(end, len(line)):
            if line[i] == "[":
                depth += 1
            elif line[i] == "]":
                if depth > 1:
                    depth -= 1
                # A literal ] can occur inside an ID such as test_arg[a]b].
                elif i + 1 == len(line) or _PYTEST_SEPARATOR.match(line, i + 1):
                    end = i + 1
                    break
        else:
            return None

    node = line[prefix.start(1) : end]
    if end == len(line):
        return node, None
    separator = _PYTEST_SEPARATOR.match(line, end)
    if not separator:
        return None
    return node, line[separator.end() :]


def _test_matches(node: str, label: str) -> bool:
    qualified, bracket, params = node.split("::", 1)[-1].partition("[")
    suffix = bracket + params
    return label in {
        node,
        qualified.replace("::", ".") + suffix,
        qualified.rsplit("::", 1)[-1] + suffix,
    }


def _cargo_doctest_id(header: str) -> str | None:
    # The suffix and delimiter are fixed by rustdoc. Split once instead
    # of letting ambiguous path/label spacing drive regex backtracking.
    path, sep, label = header.rpartition(".rs - ")
    if (
        sep
        and _CARGO_DOCTEST_PATH.fullmatch(path + ".rs")
        and _CARGO_DOCTEST_LABEL.fullmatch(label)
    ):
        return header
    return None


def classify_log(
    log: str | None,
    log_status: str,
    failed_step: str | None = None,
    *,
    failed_step_only: bool = False,
    include_additional: bool = False,
) -> Classification:
    """Classify the strongest observed failure and retain evidence provenance."""
    if log_status not in _SUPPORTED or not log:
        return Classification(log_status, failed_step=failed_step)
    if "\0" in log:
        return Classification("unsupported_content", failed_step=failed_step)
    lines = log.splitlines()
    if log_status != "downloaded" and not log.endswith(("\n", "\r")):
        lines = lines[:-1]

    finding = None
    diagnoses: dict[tuple[str, str | None, str | None, str, str], Diagnosis] = {}
    diagnoses_limited = False

    def record(candidate: _Finding) -> None:
        nonlocal diagnoses_limited
        test = candidate.test_id
        if (
            candidate.strength < 3 and not (candidate.exception and candidate.trace)
        ) or not (
            (test and "::" in test)
            or _LOCATION.match(candidate.message)
            or has_structured_location(candidate.message)
            or (candidate.exception and failure_frame(candidate.trace))
        ):
            return
        if len(candidate.message) > 2048 or (test and len(test) > 512):
            diagnoses_limited = True
            return
        digest = _fingerprint(candidate, test)
        # A repeated short summary may omit the frame from the detailed failure.
        # Keep separate anchored frames when both records supply them.
        identity = (
            candidate.category,
            test,
            candidate.exception,
            _normalize(candidate.message),
        )
        key = (*identity, digest if candidate.trace else "")
        if key in diagnoses:
            return
        summary_key = (*identity, "")
        if candidate.trace:
            diagnoses.pop(summary_key, None)
        elif any(item[:4] == identity for item in diagnoses):
            return
        if len(diagnoses) >= _MAX_DIAGNOSES:
            diagnoses_limited = True
            return
        kept_trace = (
            candidate.trace[-8:]
            if candidate.trace and candidate.trace[0].startswith(_PYTHON_START)
            else candidate.trace[:8]
        )
        diagnoses[key] = Diagnosis(
            candidate.category,
            candidate.message,
            test,
            candidate.exception,
            tuple(frame[:512] for frame in kept_trace),
            failed_step if failed_step_only else candidate.step,
            digest,
        )

    test_ids: list[str] = []
    step = None
    preamble_depth = 0  # Groups open since a runner step header, that one included.
    step_ids: list[str] = []
    confirmed_ids: list[str] = []
    finding_ids: list[str] = []
    finding_aliases: list[str] = []

    def matches_failed_step(label: str | None) -> bool:
        if failed_step is None or label is None:
            return False
        return label.casefold().removeprefix("run ") == (
            failed_step.casefold().removeprefix("run ")
        )

    has_ansi = "\x1b" in log
    active_literals: tuple[str, ...]
    if has_ansi:
        active_literals = _CLASSIFY_LITERALS
        check_colon_diag = True
        check_ts_code = True
    else:
        log_lower = log.lower()
        active_literals = tuple(lit for lit in _CLASSIFY_LITERALS if lit in log_lower)
        check_colon_diag = ":" in log and bool(_COLON_DIAG.search(log))
        check_ts_code = "ts" in log_lower and bool(_TS_CODE.search(log))

    test_id = None
    trace: list[str] = []
    source_assertion = None
    cleanup = False
    attach_frames = False
    attached_trailing = False
    pending_diagnosis: _Finding | None = None
    pending_trace: list[str] = []
    cargo_test = None
    cargo_doctest = False
    cargo_detail_index = -1
    eslint_file = None
    collecting = False
    cmake_error = False

    def flush_pending() -> None:
        nonlocal pending_diagnosis
        if pending_diagnosis is not None:
            if pending_trace:
                record(replace(pending_diagnosis, trace=tuple(pending_trace)))
            pending_diagnosis = None
            pending_trace.clear()

    for index, raw in enumerate(lines):
        if index == cargo_detail_index:
            continue
        content = _ANSI.sub("", raw) if has_ansi and "\x1b" in raw else raw
        if content and "0" <= content[0] <= "9":
            content = _TIMESTAMP.sub("", content)
        line = content.strip()
        if not line:
            eslint_file = None
            continue
        first = line[0]
        import_mismatch = collecting and line == "import file mismatch:"
        collecting = first == "_" and _PYTEST_COLLECTION.fullmatch(line) is not None
        if first == "C" and line.startswith("CMake Error at "):
            cmake_error = line.endswith(" (find_package):")
        elif cmake_error and not content[0].isspace():
            cmake_error = False
        if first in "#:":
            if preamble_depth and line.startswith("# "):
                # Shell comments printed in a runner preamble are not diagnostics.
                continue
            if line == "::endgroup::" or line.startswith("::group::"):
                cargo_test = None
                eslint_file = None
                continue
            if line == "##[endgroup]":
                cargo_test = None
                eslint_file = None
                preamble_depth = max(0, preamble_depth - 1)
                continue
            if line.startswith("##[group]"):
                cargo_test = None
                eslint_file = None
                label = line.removeprefix("##[group]").strip()
                runner_header = preamble_depth == 0 and label.lower().startswith(
                    ("run ", "post ")
                )
                if runner_header or preamble_depth:
                    # The runner closes its command preamble before step output. A group
                    # of the step itself isn't counted, since a step can leave it open.
                    preamble_depth += 1
                if runner_header:
                    # Keep the label until the next runner step header.
                    flush_pending()
                    attach_frames = False
                    attached_trailing = False
                    step = label
                    step_ids = []
                    confirmed_ids = []
                    test_id = None
                    trace = []
                    source_assertion = None
                    cargo_test = None
                    eslint_file = None
                    attach_frames = False
                    cleanup = label.lower().startswith("post ")
                continue
        if first in "Pp" and line.lower().startswith("post job cleanup"):
            flush_pending()
            attach_frames = False
            attached_trailing = False
            cleanup = True
            continue
        if cleanup:
            continue
        if line.startswith("---- ") and line.endswith(" stdout ----"):
            flush_pending()
            cargo_section = _CARGO_SECTION.fullmatch(line)
            cargo_test = (
                cargo_section[1]
                if cargo_section
                else _cargo_doctest_id(
                    line.removeprefix("---- ").removesuffix(" stdout ----")
                )
            )
            cargo_doctest = cargo_test is not None and cargo_section is None
            eslint_file = None
            test_id = None
            trace = []
            source_assertion = None
            attach_frames = False
            attached_trailing = False
            continue
        if line in {"failures:", "successes:"} or line.startswith("test result:"):
            cargo_test = None

        # A compact formatter places the file on its own line before rows.
        # Track only a plain source path; do not associate isolated fragments
        # with a stale file after an intervening unrelated line.
        if (
            line.endswith(
                (
                    ".js",
                    ".jsx",
                    ".ts",
                    ".tsx",
                    ".mjs",
                    ".cjs",
                    ".mts",
                    ".cts",
                    ".vue",
                    ".svelte",
                )
            )
            and _ESLINT_FILE.fullmatch(line)
            and (" " not in line or _explicit_path(line))
        ):
            eslint_file = line
            continue
        eslint_row = _ESLINT_ROW.fullmatch(line) if first.isdigit() else None
        special_category = None
        special_message = None
        special_test = None
        if eslint_row:
            if eslint_row[2] == "warning":
                continue
            # Split columns rather than using an ambiguous regex for the free
            # form diagnostic message. Except for parsing errors, a rule
            # must be a separate final column.
            row_message = eslint_row[3].strip()
            columns = re.split(r"[ \t]{2,}", row_message)
            if (
                row_message.startswith("Parsing error:")
                and row_message[len("Parsing error:") :].strip()
            ):
                # Stylish omits the rule column for parser diagnostics.
                detail = row_message
            elif len(columns) >= 2 and _ESLINT_RULE.fullmatch(columns[-1]):
                detail = "  ".join(columns)
            else:
                continue
            special_category = "lint"
            special_message = (
                f"{eslint_file}:{eslint_row[1]}: error {detail}"
                if eslint_file
                else line
            )
        else:
            eslint_file = None
        if cargo_test and first == "t" and (panic := _CARGO_PANIC.fullmatch(line)):
            if panic[1] == cargo_test or (cargo_doctest and panic[1] == "main"):
                detail = panic[3] or ""
                if not detail and index + 1 < len(lines):
                    next_line = _ANSI.sub("", lines[index + 1])
                    next_line = _TIMESTAMP.sub("", next_line).strip()
                    # Rust prints arbitrary panic payloads directly below the
                    # panic site. Never consume a new section or runner marker.
                    if (
                        next_line
                        and not _CARGO_PANIC_BOUNDARY.match(next_line)
                        and not _RUST_ERROR.match(next_line)
                        and not _ESLINT_ROW.fullmatch(next_line)
                        and not _pytest_summary(next_line)
                        and not _TEST.match(next_line)
                    ):
                        detail = next_line
                        cargo_detail_index = index + 1
                special_category = "test"
                special_test = cargo_test
                special_message = f"{panic[2]}: panic"
                if detail:
                    special_message += f": {detail}"
                if special_test not in test_ids:
                    test_ids.append(special_test)
                if special_test not in step_ids:
                    step_ids.append(special_test)
                cargo_test = None
        marked_error = first in "#:" and line.startswith(("##[error]", "::error"))
        is_traceback = line.startswith("Traceback (most recent call last):")
        if (
            special_category is None
            and not marked_error
            and not attach_frames
            and pending_diagnosis is None
            and first not in "_>●✕-"
            and not is_traceback
            and ".py:" not in line
            and not (content and content[0].isspace() and _FRAME.match(content))
        ):
            low = line.lower()
            matched_hint = any(lit in low for lit in active_literals)
            if not matched_hint:
                if check_colon_diag and ":" in line and _COLON_DIAG.search(line):
                    matched_hint = True
                elif check_ts_code and "ts" in low and _TS_CODE.search(line):
                    matched_hint = True
            if not matched_hint:
                attach_frames = False
                continue
        if _NOISE.match(line) or _DIAGNOSTIC_WARNING.match(line):
            continue
        if marked_error:
            line = _ERROR_MARKER.sub("", line)
            if not line or _NOISE.match(_ERROR_PREFIX.sub("", line)):
                continue
            is_traceback = line.startswith("Traceback (most recent call last):")
        elif line[:6].lower() == "error:" and _NOISE.match(_ERROR_PREFIX.sub("", line)):
            continue

        doctest = re.match(r"(?:\d+\s+)?FAILED \[doctest\]\s+(\S+)$", line)
        if doctest:
            special_category = "test"
            special_test = doctest[1]
            special_message = line
            for later in lines[index + 1 : index + 4]:
                unexpected = re.match(
                    r"UNEXPECTED EXCEPTION:\s+(.+)$", later.strip()
                )
                if unexpected:
                    special_message = unexpected[1]
                    break
            if special_test not in test_ids:
                test_ids.append(special_test)
            if special_test not in step_ids:
                step_ids.append(special_test)
        if _RUST_ERROR.match(line):
            special_category = "build"
            special_message = line
        summary = _pytest_summary(line)
        if line.startswith("FAILED CONSISTENTLY:"):
            if summary and summary[1] is None and ".py::" in summary[0]:
                if summary[0] not in confirmed_ids:
                    confirmed_ids.append(summary[0])
            continue
        test = _TEST.match(line)
        section = _UNDERSCORES.match(line)
        if section and section[1].startswith(("test", "Test")):
            flush_pending()
            attach_frames = False
            attached_trailing = False
            test_id = section[1]
            trace = []
            source_assertion = None
            continue
        if summary or test:
            flush_pending()
            attach_frames = False
            attached_trailing = False
            if summary:
                test_id = summary[0]
            else:
                assert test is not None
                test_id = next(group for group in test.groups() if group)
            if test_id not in test_ids:
                test_ids.append(test_id)
            if test_id not in step_ids:
                step_ids.append(test_id)
            trace = []
        if is_traceback:
            flush_pending()
            attach_frames = False
            attached_trailing = False
            trace = [line]
            continue
        pytest_frame = _PYTEST_FRAME.match(line) if ".py:" in line else None
        if (content and content[0].isspace() and _FRAME.match(content)) or pytest_frame:
            frame = line
            if pytest_frame:
                filename, number, function = pytest_frame.groups()
                frame = f'File "{filename}", line {number}'
                if function:
                    frame += f", in {function}"
            if pending_diagnosis is not None and len(pending_trace) < 50:
                pending_trace.append(frame)
            if attach_frames or pending_diagnosis is None:
                if len(trace) < 50:
                    trace.append(frame)
                elif trace[0].startswith(_PYTHON_START) and frame.startswith('File "'):
                    # Keep the innermost Python frame even when the trace is capped.
                    trace[-1] = frame
                if finding and attach_frames:
                    finding = replace(finding, trace=tuple(trace))
                    attached_trailing = True
            continue
        flush_pending()
        if line.startswith(">") and line[1:].lstrip().startswith("assert "):
            source_assertion = line[1:].lstrip()
            continue
        if attached_trailing:
            trace = []
            attached_trailing = False
        attach_frames = False

        message = special_message or ((summary[1] or line) if summary else line)
        if test and test[1]:
            message = f"--- FAIL: {test_id}"
        if message.startswith("E"):
            message = _PYTEST_E.sub("", message)
        if message == "AssertionError" and source_assertion and not summary:
            message = f"AssertionError: {source_assertion}"
        exception = _EXCEPTION.match(message)
        category: str | None
        if special_category:
            category = special_category
        elif import_mismatch:
            category = "configuration"
        elif cmake_error and _CMAKE_MISSING_PACKAGE.match(message):
            category = "dependency"
        elif exception and exception["type"].rsplit(".", 1)[-1] == "AssertionError":
            category = "test"
        else:
            category = next(
                (name for name, rule in _RULES if rule.search(message)), None
            )
        lint_annotation = (
            category is None
            and marked_error
            and message.lower().startswith(
                ("undefined name '", 'undefined name "', "undefined name `")
            )
        )
        if lint_annotation:
            category = "lint"
        if category is None and (test_id or summary):
            if exception or summary or test:
                category = "test"
        if category is None and test_id and message.startswith("assert "):
            category = "test"
        if category is None and (exception or marked_error or _GENERIC.search(message)):
            category = "unknown"
        if category is None:
            continue

        strength = 1 if category == "unknown" else 3
        if lint_annotation:
            strength = 4
        if message == _CONTAINER_WRAPPER:
            # Keep the runner's generic error only when the step has no better detail.
            strength = 0
        if summary:
            strength = (
                4 if summary[1] and (not exception or exception["message"]) else 2
            )
        if test_id and exception and exception["message"]:
            strength = 5
        elif test_id and message.startswith("assert "):
            # Pytest can print source assertions as context for another error.
            strength = 2
        elif exception and not exception["message"]:
            strength = 2
        elif category == "test" and exception and not test_id and step_ids:
            # An unscoped assertion after a summary cannot outrank the named test.
            strength = 2
        if test and not exception:
            strength = 2
        if special_test:
            strength = 4
        if _NPM_CODE.match(message) or message.casefold() == "lint failed!":
            strength = 2
        candidate = _Finding(
            category,
            message,
            step,
            exception["type"] if exception else None,
            special_test
            if special_category
            else (None if import_mismatch else test_id),
            tuple(trace)
            if exception or (test_id and message.startswith("assert "))
            else (),
            strength,
        )
        can_attach = bool(exception or (test_id and message.startswith("assert ")))
        if include_additional:
            record(candidate)
            if can_attach and not candidate.trace:
                pending_diagnosis = candidate
                pending_trace.clear()
        if summary:
            # A pytest summary identifies this line, not a new failure section.
            test_id = None
            source_assertion = None
        if (
            finding is None
            or (
                not failed_step_only and matches_failed_step(candidate.step),
                candidate.strength,
            )
            > (
                not failed_step_only and matches_failed_step(finding.step),
                finding.strength,
            )
            or (
                not finding.trace
                and bool(candidate.trace)
                and candidate.strength == finding.strength
                and candidate.category == finding.category
                and candidate.exception == finding.exception
                and candidate.test_id == finding.test_id
                and candidate.step == finding.step
                and _normalize(candidate.message) == _normalize(finding.message)
            )
        ):
            finding = candidate
            finding_ids = step_ids
            finding_aliases = confirmed_ids
            attach_frames = can_attach
            attached_trailing = False
            if attach_frames:
                trace = list(candidate.trace)
                continue
        trace = []

    flush_pending()
    if finding is None:
        return Classification(
            log_status, test_ids=tuple(test_ids), failed_step=failed_step
        )
    primary_test = finding.test_id
    if primary_test is None and finding.category == "test" and len(finding_ids) == 1:
        primary_test = finding_ids[0]
    if primary_test:
        possible = [name for name in finding_ids if _test_matches(name, primary_test)]
        if len(possible) == 1:
            primary_test = possible[0]
        aliases = [
            name
            for name in finding_aliases
            if name == primary_test or name.endswith("/" + primary_test)
        ]
        if len(aliases) == 1:
            test_ids = [name for name in test_ids if name != primary_test]
            primary_test = aliases[0]
        if primary_test not in test_ids:
            test_ids.insert(0, primary_test)
    evidence_step = finding.step
    if failed_step is not None:
        evidence_step = (
            failed_step
            if failed_step_only or matches_failed_step(finding.step)
            else None
        )
    fingerprint = _fingerprint(finding, primary_test)
    additional = tuple(
        diagnosis
        for diagnosis in diagnoses.values()
        if diagnosis.fingerprint != fingerprint
        and not (
            diagnosis.test_id == primary_test
            and diagnosis.category == finding.category
            and diagnosis.exception_type == finding.exception
            and _normalize(diagnosis.message) == _normalize(finding.message)
            and (not diagnosis.stack_trace or not finding.trace)
        )
    )
    return Classification(
        log_status,
        finding.category,
        finding.message,
        tuple(test_ids),
        finding.exception,
        finding.trace,
        evidence_step,
        fingerprint,
        primary_test,
        additional,
        diagnoses_limited,
    )
