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

from pathlib import Path

import pytest

from failmatrix.classification import classify_log

FIXTURES = Path(__file__).parent / "fixtures"


def test_runner_preamble_does_not_outrank_annotated_lint_failure():
    log = (FIXTURES / "runner_lint_preamble.log").read_text(encoding="utf-8")
    result = classify_log(log, "downloaded", "Run linter")
    assert result.category == "lint"
    assert result.message == "Undefined name 'missing_helper'."
    assert result.failed_step == "Run linter"


def test_runner_comment_is_ignored_but_runtime_rate_limit_is_kept():
    preamble = "##[group]Run download\n# Retries HTTP 429\n##[endgroup]\n"
    assert classify_log(preamble, "downloaded").message is None
    result = classify_log(
        preamble + "HTTP 429: Too Many Requests\n", "downloaded", "Run download"
    )
    assert result.category == "network"
    assert result.message == "HTTP 429: Too Many Requests"


def test_mypy_overload_and_assignment_are_distinct_diagnostics():
    log = (FIXTURES / "mypy_call_overload.log").read_text(encoding="utf-8")
    result = classify_log(log, "downloaded", "Typing Checks", include_additional=True)
    assert result.category == "typecheck"
    assert result.message and result.message.endswith("[call-overload]")
    (other,) = result.additional_diagnoses
    assert other.category == "typecheck"
    assert other.message.endswith("[assignment]")
    assert other.fingerprint != result.fingerprint


def test_unsquashed_pull_request_is_a_repository_policy_failure():
    result = classify_log(
        "##[group]Run Check commit count\n"
        'echo "::error::PR is not squashed ($COUNT commit(s), max allowed: 1)"\n'
        "##[endgroup]\n"
        "##[error]PR is not squashed (2 commit(s), max allowed: 1)\n",
        "downloaded",
    )
    assert result.category == "repository_policy"
    assert result.message == "PR is not squashed (2 commit(s), max allowed: 1)"


def test_terminal_runner_rate_limit_ignores_retry_warning():
    message = "Response status code does not indicate success: 429 (Too Many Requests)."
    result = classify_log(f"##[warning]{message}\n##[error]{message}\n", "downloaded")
    assert result.category == "network"
    assert result.message == message


def test_multiple_failures_keep_distinct_tests_exceptions_and_frames():
    log = (FIXTURES / "multiple_pytest_failures.log").read_text(encoding="utf-8")
    legacy = classify_log(log, "downloaded")
    result = classify_log(log, "downloaded", include_additional=True)
    assert result.fingerprint == legacy.fingerprint
    assert result.primary_test_id == "tests/io/test_csv.py::test_quoted_values"
    (other,) = result.additional_diagnoses
    assert other.exception_type == "NotImplementedError"
    assert "test_sparse_slice" in other.stack_trace[-1]
    assert other.fingerprint != result.fingerprint


def test_additional_diagnoses_do_not_merge_distinct_tests_with_same_exception():
    lines = [
        f"FAILED tests/check.py::test_{i} - AssertionError: expected result"
        for i in range(18)
    ]
    log = "\n".join([*lines[:2], lines[1], *lines[2:], "dangling"])
    result = classify_log(log, "truncated", include_additional=True)
    assert result.evidence_status == "truncated"
    assert result.diagnoses_limited
    assert len(result.additional_diagnoses) == 15
    assert len({item.fingerprint for item in result.additional_diagnoses}) == 15
    assert result.additional_diagnoses[0].test_id == "tests/check.py::test_1"


CONTAINER_ERROR = (
    "Executing the custom container implementation failed. "
    "Please contact your self hosted runner administrator."
)


@pytest.mark.parametrize(
    ("summary_line", "cleanup"),
    [
        ("FAILED tests/test_a.py::test_alpha - failed check", "ValueError"),
        ("FAILED tests/test_a.py::test_alpha", "AssertionError"),
        ("ERROR tests/test_a.py::test_alpha - AssertionError", "AssertionError"),
    ],
)
def test_pytest_summary_does_not_label_a_later_exception(summary_line, cleanup):
    summary = f"##[group]Run tests\n{summary_line}\n"
    expected = classify_log(summary, "downloaded")
    result = classify_log(summary + f"{cleanup}: cleanup failed\n", "downloaded")

    assert expected.primary_test_id == "tests/test_a.py::test_alpha"
    assert result == expected


def test_pytest_section_keeps_its_exception_through_the_summary():
    log = (
        "___ test_alpha ___\n"
        "tests/test_a.py:8: in test_alpha\n"
        "E   ValueError: invalid input\n"
        "FAILED tests/test_a.py::test_alpha - ValueError: invalid input\n"
        "RuntimeError: cleanup failed\n"
    )
    result = classify_log(log, "downloaded")

    assert result.primary_test_id == "tests/test_a.py::test_alpha"
    assert result.message == "ValueError: invalid input"
    assert result.exception_type == "ValueError"
    assert result.stack_trace == ('File "tests/test_a.py", line 8, in test_alpha',)


def test_pytest_exception_outranks_displayed_source_assertion():
    log = (FIXTURES / "pytest_source_context_failure.log").read_text(encoding="utf-8")
    result = classify_log(log, "downloaded")
    without_source = classify_log(
        log.replace("        assert cached_zone_data\n", ""), "downloaded"
    )
    assert result.category == "test"
    assert result.primary_test_id == "test_download_timezone_data"
    assert (
        result.message == "urllib.error.HTTPError: HTTP Error 503: Backend unavailable"
    )
    assert result.fingerprint == without_source.fingerprint


def test_prefers_evidence_from_the_matching_runner_step():
    log = (
        "##[group]Run pytest\n"
        "##[endgroup]\n"
        "FAILED tests/test_cli.py::test_arg - AssertionError: bad\n"
        "##[group]Run Build\n"
        "##[endgroup]\n"
        "fatal error: compiler failed\n"
    )

    result = classify_log(log, "downloaded", "Build")

    assert result.category == "build"
    assert result.message == "fatal error: compiler failed"
    assert result.failed_step == "Build"
    assert result.primary_test_id is None
    assert (
        result.fingerprint
        == classify_log("fatal error: compiler failed", "downloaded").fingerprint
    )


@pytest.mark.parametrize(
    "prefix",
    [
        "",
        "##[group]Run pytest\n##[endgroup]\n",
        "::group::Run Build\n::endgroup::\n",
        "##[group]Run pytest\n##[group]Run Build\n##[endgroup]\n##[endgroup]\n",
    ],
)
def test_unverified_step_boundaries_do_not_label_evidence(prefix):
    log = "FAILED tests/test_cli.py::test_arg - AssertionError: bad\n"
    result = classify_log(prefix + log, "downloaded", "Build")
    assert result.message == "AssertionError: bad"
    assert result.failed_step is None
    assert result.fingerprint == classify_log(log, "downloaded").fingerprint


@pytest.mark.parametrize("opened", ["::group::", "##[group]"])
@pytest.mark.parametrize("closed", ["", "::group::Inner\n::endgroup::\n"])
def test_an_unclosed_group_hides_no_later_step(opened, closed):
    # The runner writes the command ::group:: as ##[group] into the log.
    result = classify_log(
        "##[group]Run setup\nshell: bash\n##[endgroup]\n"
        "FAILED tests/test_setup.py::test_early - AssertionError: 0 != 1\n"
        f"{opened}Unclosed group\n{closed}"
        "##[group]Post checkout\n##[endgroup]\n"
        "Post job cleanup.\n"
        "FAILED tests/test_post.py::test_cleanup - AssertionError: 3 != 4\n"
        "##[group]Run pytest\nshell: bash\n##[endgroup]\n"
        "FAILED tests/test_app.py::test_boom - AssertionError: 1 != 2\n",
        "downloaded",
        "Run pytest",
    )
    assert result.failed_step == "Run pytest"
    assert result.category == "test"
    assert result.message == "AssertionError: 1 != 2"
    assert result.primary_test_id == "tests/test_app.py::test_boom"
    assert result.test_ids == (
        "tests/test_setup.py::test_early",
        "tests/test_app.py::test_boom",
    )


def test_extracts_test_context_and_python_trace():
    log = (FIXTURES / "pytest_failure.log").read_text(encoding="utf-8")
    result = classify_log(log, "downloaded")
    assert result.category == "test"
    assert result.test_ids == ("tests/test_cart.py::test_checkout",)
    assert result.exception_type == "AssertionError"
    assert result.message == "AssertionError: expected 200, got 503"
    assert result.failed_step == "Run pytest -q"
    assert result.stack_trace[0] == "Traceback (most recent call last):"
    assert "test_cart.py" in result.stack_trace[1]


@pytest.mark.parametrize(
    ("path", "number", "message", "category"),
    [
        ("tests/test_a.py", 15, "AssertionError: bad value", "test"),
        ("test_a.py", 15, "AssertionError", "test"),
        ("src/app.py", 42, "KeyError: 'missing'", "unknown"),
    ],
)
def test_pytest_line_keeps_the_exception_and_frame(path, number, message, category):
    result = classify_log(f"{path}:{number}: {message}\n", "downloaded")

    assert result.category == category
    assert result.exception_type == message.partition(":")[0]
    assert result.message == message
    assert result.stack_trace == (f'File "{path}", line {number}',)
    assert result.fingerprint is not None
    traceback = f'  File "{path}", line 1\n{message}'
    assert result.fingerprint == classify_log(traceback, "downloaded").fingerprint


def test_pytest_line_failures_keep_separate_frames():
    log = "a.py:1: AssertionError: bad value\nb.py:2: AssertionError: bad value\n"
    result = classify_log(log, "downloaded", include_additional=True)

    assert result.stack_trace == ('File "a.py", line 1',)
    (other,) = result.additional_diagnoses
    assert other.stack_trace == ('File "b.py", line 2',)
    assert result.fingerprint != other.fingerprint


@pytest.mark.parametrize("tail", ["AssertionError: bad value", "AssertionError"])
def test_pytest_line_can_repeat_the_preceding_exception(tail):
    log = f"E   AssertionError: bad value\ntest_a.py:15: {tail}\n"
    result = classify_log(log, "downloaded", include_additional=True)

    assert result.message == "AssertionError: bad value"
    assert result.stack_trace == ('File "test_a.py", line 15',)
    assert result.additional_diagnoses == ()


@pytest.mark.parametrize(
    ("prefix", "message"),
    [
        ("", "AssertionError: bad value"),
        (
            "E   AssertionError: bad value\n    assert False\n",
            "AssertionError: bad value",
        ),
        ("E   KeyError\n", "KeyError"),
    ],
)
def test_pytest_line_summary_keeps_one_named_diagnosis_with_its_frame(prefix, message):
    log = (
        "==================== FAILURES ====================\n"
        f"{prefix}"
        f"C:\\project\\tests\\test_a.py:15: {message}\n"
        "============= short test summary info =============\n"
        f"FAILED tests/test_a.py::test_demo - {message}\n"
        "1 failed in 0.01s\n"
    )
    result = classify_log(log, "downloaded", include_additional=True)

    assert result.primary_test_id == "tests/test_a.py::test_demo"
    assert result.stack_trace == (r'File "C:\project\tests\test_a.py", line 15',)
    assert result.message == message
    assert result.additional_diagnoses == ()
    assert result == classify_log(log, "downloaded")


@pytest.mark.parametrize(
    ("path", "between", "detail"),
    [
        ("test_a.py", "", "bad value"),
        ("tests/test_a.py", "", "other value"),
        ("tests/test_a.py", "##[group]Run next\n", "bad value"),
        (
            "tests/test_a.py",
            "tests/test_a.py:42: AssertionError: bad value\n",
            "bad value",
        ),
    ],
)
def test_pytest_line_summary_needs_one_matching_location_in_the_step(
    path, between, detail
):
    log = (
        "tests/test_a.py:15: AssertionError: bad value\n"
        f"{between}"
        f"FAILED {path}::test_demo - AssertionError: {detail}\n"
    )
    result = classify_log(log, "downloaded", include_additional=True)

    assert result.primary_test_id == f"{path}::test_demo"
    assert result.stack_trace == ()
    (other,) = result.additional_diagnoses
    assert other.stack_trace == ('File "tests/test_a.py", line 15',)


@pytest.mark.parametrize("detail", ["AssertionError: bad value", "KeyError: 'missing'"])
def test_pytest_line_repeated_location_gives_each_parameter_its_frame(detail):
    log = (
        f"tests/test_a.py:15: {detail}\n"
        f"tests/test_a.py:15: {detail}\n"
        f"FAILED tests/test_a.py::test_demo[1] - {detail}\n"
        f"FAILED tests/test_a.py::test_demo[2] - {detail}\n"
    )
    result = classify_log(log, "downloaded", include_additional=True)

    assert result.primary_test_id == "tests/test_a.py::test_demo[1]"
    (other,) = result.additional_diagnoses
    assert other.test_id == "tests/test_a.py::test_demo[2]"
    assert result.stack_trace == ('File "tests/test_a.py", line 15',)
    assert other.stack_trace == result.stack_trace


def test_pytest_line_summary_replaces_diagnosis_before_frame_truncation():
    prefix = "/work/" + "nested/" * 75
    other = f"{prefix}tests/test_b.py:42: AssertionError: bad value\n"
    path = prefix + "tests/test_a.py"
    log = (
        f"{other}"
        f"{path}:15: AssertionError: bad value\n"
        "FAILED tests/test_a.py::test_demo - AssertionError: bad value\n"
    )
    result = classify_log(log, "downloaded", include_additional=True)

    assert result.primary_test_id == "tests/test_a.py::test_demo"
    assert result.stack_trace == (f'File "{path}", line 15',)
    (remaining,) = result.additional_diagnoses
    assert remaining.fingerprint == classify_log(other, "downloaded").fingerprint
    assert len(remaining.stack_trace[0]) == 512


@pytest.mark.parametrize("with_summary", [False, True])
@pytest.mark.parametrize(
    ("detail", "continuation", "footer"),
    [
        ("requests.exceptions.ConnectionError: no", "", "ConnectionError"),
        ("ValueError: no", "E   more detail\n", "ValueError"),
    ],
)
def test_pytest_setup_footer_preserves_the_exception(
    detail, continuation, footer, with_summary
):
    log = (
        "________ ERROR at setup of test_demo ________\n"
        f"E   {detail}\n{continuation}"
        f"src/x.py:3: {footer}\n"
    )
    if with_summary:
        log += f"ERROR src/x.py::test_demo - {detail}\n"
    result = classify_log(log, "downloaded", include_additional=True)

    assert result.primary_test_id == ("src/x.py::test_demo" if with_summary else None)
    assert result.exception_type == detail.partition(":")[0]
    assert result.message == detail
    assert result.stack_trace == ('File "src/x.py", line 3',)
    assert result.additional_diagnoses == ()
    assert result == classify_log(log, "downloaded")


def test_pytest_fingerprint_matches_traceback_at_the_innermost_frame():
    log = (
        "tests/test_a.py:10: in test_helper\n"
        "src/mod.py:42: in helper\n"
        "E   AssertionError: expected 2"
    )
    traceback = (
        "Traceback (most recent call last):\n"
        '  File "tests/test_b.py", line 20, in test_helper\n'
        '  File "src/mod.py", line 42, in helper\n'
        "AssertionError: expected 2"
    )
    fingerprint = classify_log(log, "downloaded").fingerprint
    assert fingerprint == classify_log(traceback, "downloaded").fingerprint
    other_site = log.replace("src/mod.py", "src/other.py")
    assert fingerprint != classify_log(other_site, "downloaded").fingerprint


def test_deep_pytest_trace_keeps_the_failing_frame_within_the_limit():
    log = (
        "tests/test_a.py:10: in test_helper\n" * 49
        + "src/caller.py:20: in call\n"
        + "src/wrapper.py:30: in wrap\n"
        + "src/mod.py:42: in helper\n"
        + "E   AssertionError: expected 2"
    )
    result = classify_log(log, "downloaded")
    other = log.replace("caller.py", "other.py")
    assert result.fingerprint == classify_log(other, "downloaded").fingerprint
    assert len(result.stack_trace) == 50
    assert result.stack_trace[-1] == 'File "src/mod.py", line 42, in helper'


def test_extracts_dependency_failure_and_javascript_trace():
    log = (FIXTURES / "npm_ci_failure.log").read_text(encoding="utf-8")
    result = classify_log(log, "downloaded")
    assert result.category == "dependency"
    assert result.exception_type == "Error"
    assert result.message == "Error: Cannot find module '@example/compiler'"
    assert len(result.stack_trace) == 2
    assert result.failed_step == "Run npm ci"


@pytest.mark.parametrize(
    ("line", "category"),
    [
        ("FAILED tests/test_math.py::test_add - AssertionError: 2 != 3", "test"),
        ("src/main.cpp:8:4: error: use of undeclared identifier 'x'", "build"),
        ("ERROR: No matching distribution found for demo", "dependency"),
        ("curl: Could not resolve host: packages.example", "network"),
        ("OSError: [Errno 28] No space left on device", "resource"),
        ("##[error]The operation timed out", "timeout"),
        ("src/main.py:4:1: F401 imported but unused", "lint"),
        (
            "src/main.ts(12,4): error TS2322: Type 'string' is not assignable",
            "typecheck",
        ),
        ("Error: invalid configuration syntax", "configuration"),
        ("PermissionError: [Errno 13] Permission denied", "permission"),
        ("##[error]Unexpected service state", "unknown"),
    ],
)
def test_classifies_supported_failure_categories(line, category):
    result = classify_log(line, "downloaded")
    assert result.category == category
    assert len(result.fingerprint) == 64


CAPACITY = (
    "Failed to launch runner: failed to create fleet: no capacity for the instance "
    "types (InsufficientInstanceCapacity) (the full error is in the server logs)"
)
SPHINX = "sphinx.errors.SphinxParallelError: RuntimeError: Unexpected exception in `a`"


@pytest.mark.parametrize(
    ("line", "category"),
    [
        (CAPACITY, "resource"),
        (f"##[error]{CAPACITY}", "resource"),
        (
            "##[error]Failed to launch runner: failed to create fleet: denied",
            "resource",
        ),
        (SPHINX, "build"),
        (f"##[error]{SPHINX}", "build"),
        ("sphinx.errors.ExtensionError: Could not import extension demo", "build"),
        ("urllib.error.HTTPError: HTTP Error 401: Unauthorized", "permission"),
        ("urllib.error.HTTPError: HTTP Error 403: Forbidden", "permission"),
        ("urllib.error.HTTPError: HTTP Error 429: Too Many Requests", "network"),
        ("HTTPError: 429 Client Error: Too Many Requests for url: /demo", "network"),
        ("npm error 429 Too Many Requests - GET https://registry.example", "network"),
        ("curl: (22) The requested URL returned error: 429", "network"),
        ("toomanyrequests: You have reached your pull rate limit.", "network"),
        ("Error: API rate limit exceeded for user", "network"),
        ("Error: You have exceeded a secondary rate limit.", "network"),
        # GitHub sends 403 for a rate limit too.
        ("gh: API rate limit exceeded for user ID 1. (HTTP 403)", "network"),
        ("urllib.error.HTTPError: HTTP Error 403: rate limit exceeded", "network"),
        ("403 API rate limit of 5000 still exceeded until 10:00 (HTTP 403)", "network"),
        # A server says this when it refuses, so it is no announcement of a retry.
        ("Error: HTTP 429 Too Many Requests: retry after 35", "network"),
    ],
)
def test_classifies_runner_sphinx_and_http_failures(line, category):
    result = classify_log(line, "downloaded")
    assert result.category == category
    assert len(result.fingerprint) == 64


@pytest.mark.parametrize(
    ("line", "category"),
    [
        ("AssertionError: expected HTTP Error 403, got 200", "test"),
        ("AssertionError: expected HTTP 429, got 200", "test"),
        ("Assertion failed: got HTTP 429", "test"),
        ("FAILED tests/test_a.py::test_b - assert 'HTTP Error 429' in ''", "test"),
        ("AssertionError: InsufficientInstanceCapacity was not raised", "test"),
        ("urllib.error.HTTPError: HTTP Error 503: Backend unavailable", "unknown"),
        ("sphinx.errors.SphinxParallelError: TimeoutError: timed out", "timeout"),
        ("Got HTTP 429, retrying in 5 seconds", None),
        ("HTTP 429, retry in 5s", None),
        ("Rate limit exceeded, will retry in 5 seconds", None),
        ("Collected 429 requests", None),
        ("loading extension sphinx.errors.demo", None),
    ],
)
def test_similar_lines_keep_their_category(line, category):
    assert classify_log(line, "downloaded").category == category


def test_custom_container_wrapper_preserves_lint_failure():
    log = (
        "##[group]Run linter\n"
        "##[endgroup]\n"
        "Lint failed!\n"
        "##[error][OSDC] Step script exited with code 1.\n"
        "##[error]Process completed with exit code 1.\n"
        f"##[error]{CONTAINER_ERROR}\n"
    )
    result = classify_log(log, "downloaded", "Run linter")
    assert result.category == "lint"
    assert result.message == "Lint failed!"
    assert result.failed_step == "Run linter"
    assert result.fingerprint == classify_log("Lint failed!", "downloaded").fingerprint


def test_custom_container_error_is_a_fallback():
    wrapper = f"##[error]{CONTAINER_ERROR}"
    result = classify_log(wrapper, "downloaded")
    assert result.category == "unknown"
    assert result.message == CONTAINER_ERROR

    detail = "##[error]Workspace mount failed"
    for log in (f"{wrapper}\n{detail}", f"{detail}\n{wrapper}"):
        assert classify_log(log, "downloaded").message == "Workspace mount failed"


def test_ignores_warning_retry_and_exit_wrappers():
    log = "\n".join(
        (
            "##[warning]Network is unreachable",
            "WARNING: Retrying after connection refused",
            "main.c:4:2: warning: unknown option",
            "Retrying connection refused",
            "src.js:20 warning use let no-var",
            "##[error][OSDC] Step script exited with code 1.",
            "##[error]Process completed with exit code 1.",
            "Error: command failed with exit code 1",
        )
    )
    result = classify_log(log, "downloaded", "install")
    assert result.category is None
    assert result.fingerprint is None
    assert result.failed_step == "install"


@pytest.mark.parametrize(
    "status", ["unavailable", "budget_exhausted", "unsupported_encoding"]
)
def test_missing_or_unsupported_data_remains_unclassified(status):
    result = classify_log(None, status, "test")
    assert result.evidence_status == status
    assert result.category is None
    assert result.fingerprint is None
    assert result.failed_step == "test"


def test_truncation_classifies_complete_lines_only():
    log = "AssertionError: expected a value\nPermissionError: per"
    result = classify_log(log, "truncated")
    assert result.evidence_status == "truncated"
    assert result.category == "test"
    assert classify_log("PermissionError: per", "truncated").category is None
    assert (
        classify_log("Error:\0payload", "downloaded").evidence_status
        == "unsupported_content"
    )


def test_fingerprint_ignores_ansi_timestamps_runner_paths_and_trace_line_offsets():
    log = (FIXTURES / "pytest_failure.log").read_text(encoding="utf-8")
    changed = (
        log.replace("2026-12-26", "2026-12-27")
        .replace("/shop/shop/", "/alternate/alternate/")
        .replace("line 42", "line 108")
        .replace("AssertionError", "\x1b[31mAssertionError\x1b[0m")
    )
    original = classify_log(log, "downloaded").fingerprint
    assert original
    assert classify_log(changed, "downloaded").fingerprint == original
    assert (
        classify_log(log.replace("got 503", "got 500"), "downloaded").fingerprint
        != original
    )
    assert (
        classify_log(
            log.replace("test_checkout", "test_save"), "downloaded"
        ).fingerprint
        != original
    )


def test_extracts_go_and_unittest_cases():
    go = "--- FAIL: TestCreate/negative (0.00s)\n    item_test.go:7: assertion failed"
    unittest = (
        "FAIL: test_create (tests.test_items.ItemTests)\n"
        "AssertionError: expected one item"
    )
    assert classify_log(go, "downloaded").test_ids == ("TestCreate/negative",)
    assert classify_log(go.splitlines()[0], "downloaded").category == "test"
    assert classify_log(unittest, "downloaded").test_ids == (
        "test_create (tests.test_items.ItemTests)",
    )


def test_diagnostic_fingerprints_normalize_path_separators_and_line_offsets():
    windows = classify_log(
        r"pkg\module.py:9: error: Incompatible types [assignment]", "downloaded"
    )
    linux = classify_log(
        "pkg/module.py:19: error: Incompatible types [assignment]", "downloaded"
    )
    dot_relative = classify_log(
        "./pkg/module.py:42:3: error: Incompatible types [assignment]", "downloaded"
    )
    runner_win = classify_log(
        r"D:\a\org\repo\pkg\module.py:5: error: Incompatible types [assignment]",
        "downloaded",
    )
    assert windows.category == "typecheck"
    assert windows.message == r"pkg\module.py:9: error: Incompatible types [assignment]"
    assert linux.message == "pkg/module.py:19: error: Incompatible types [assignment]"
    assert windows.fingerprint == linux.fingerprint == dot_relative.fingerprint
    assert runner_win.fingerprint == linux.fingerprint

    ts_win = classify_log(
        r"src\main.ts(12,4): error TS2322: Type 'string' is not assignable",
        "downloaded",
    )
    ts_linux = classify_log(
        "src/main.ts(28,10): error TS2322: Type 'string' is not assignable",
        "downloaded",
    )
    assert ts_win.category == "typecheck"
    assert ts_win.fingerprint == ts_linux.fingerprint
    assert (
        ts_win.message
        == r"src\main.ts(12,4): error TS2322: Type 'string' is not assignable"
    )

    win_drive_paren = classify_log(
        r"C:\repo\src\main.ts(12,4): error TS2322: Type 'string' is not assignable",
        "downloaded",
    )
    win_drive_colon = classify_log(
        "C:/repo/src/main.ts:28:10: error TS2322: Type 'string' is not assignable",
        "downloaded",
    )
    assert win_drive_paren.category == "typecheck"
    assert win_drive_paren.fingerprint == win_drive_colon.fingerprint
    assert (
        win_drive_paren.message
        == r"C:\repo\src\main.ts(12,4): error TS2322: Type 'string' is not assignable"
    )

    call_a = classify_log("test_api.Client(7) returned HTTP 403", "downloaded")
    call_b = classify_log("test_api.Client(8) returned HTTP 403", "downloaded")
    assert call_a.category == "permission" and call_b.category == "permission"
    assert call_a.fingerprint is not None and call_b.fingerprint is not None
    assert call_a.fingerprint != call_b.fingerprint

    distinct_file = classify_log(
        "pkg/other.py:19: error: Incompatible types [assignment]", "downloaded"
    )
    distinct_code = classify_log(
        "pkg/module.py:19: error: Incompatible types [arg-type]", "downloaded"
    )
    distinct_msg = classify_log(
        "pkg/module.py:19: error: Different mismatch [assignment]", "downloaded"
    )
    assert (
        len(
            {
                linux.fingerprint,
                distinct_file.fingerprint,
                distinct_code.fingerprint,
                distinct_msg.fingerprint,
            }
        )
        == 4
    )


def test_bazel_action_count_does_not_change_the_failure_fingerprint():
    target = "//tests/math:sum_test (Aborted)"
    log = f"FAIL: {target}\nINFO: Build completed, 1 test FAILED, 24240 total actions"
    first = classify_log(log, "downloaded")
    second = classify_log(log.replace("24240", "24241"), "downloaded")
    assert first.fingerprint == second.fingerprint
    assert first.fingerprint is not None
    assert first.message == f"FAIL: {target}"
    assert first.primary_test_id == target


def test_bazel_summary_alone_is_not_failure_evidence():
    summary = "INFO: Build completed, 2 tests FAILED, 107 total actions"
    assert classify_log(summary, "downloaded").fingerprint is None
    assert classify_log("2 tests failed", "downloaded").category == "test"


def test_classify_log_fast_path_preserves_failures_in_large_and_ansi_logs():
    header = (
        "2026-12-28T12:00:00Z ##[group]Run pytest\n"
        "FAILED tests/test_mod.py::test_case_0 - AssertionError: expected 1 got 2\n"
    )
    pad = (
        "INFO progress step running ok value=42 "
        "path=/home/runner/work/repo/repo/src/a.py\n"
    )
    large = header + pad * 2000
    result = classify_log(large, "downloaded")
    assert result.category == "test"
    assert result.primary_test_id == "tests/test_mod.py::test_case_0"
    assert result.exception_type == "AssertionError"

    # ANSI escape inside a keyword must still be classified after stripping ANSI.
    ansi_split = "src/app.c:10:2: \x1b[31mer\x1b[0mror: undeclared identifier\n"
    ansi_result = classify_log(ansi_split, "downloaded")
    assert ansi_result.category == "build"

    # Diagnostic lines with only a colon-line-col code (no "error" word) still classify.
    ruff_line = "src/app.py:12:5: E501 Line too long\n"
    assert classify_log(ruff_line, "downloaded").category == "lint"

    # Error markers wrapping a pytest failure still extract the test ID.
    marked = "##[error]FAILED tests/test_mod.py::test_case_1 - ValueError: boom\n"
    marked_result = classify_log(marked, "downloaded")
    assert marked_result.category == "test"
    assert marked_result.primary_test_id == "tests/test_mod.py::test_case_1"

    # Rules merged after the fast path was introduced remain reachable.
    assert classify_log("API rate limit exceeded\n", "downloaded").category == "network"
    capacity_log = "InsufficientInstanceCapacity in us-east-1\n"
    assert classify_log(capacity_log, "downloaded").category == "resource"
    assert (
        classify_log("sphinx.errors.SphinxError: bad ref\n", "downloaded").category
        == "build"
    )


def test_secondary_js_exception_captures_trailing_frames():
    js_msg = "TypeError: Cannot read properties of undefined (reading 'id')"
    js_log = (
        "FAILED tests/test_a.py::test_primary - AssertionError: primary failed\n"
        f"{js_msg}\n"
        "    at render (src/app.js:10:5)\n"
        "    at main (src/main.js:20:3)\n"
    )
    res = classify_log(js_log, "downloaded", include_additional=True)
    assert res.category == "test"
    assert res.primary_test_id == "tests/test_a.py::test_primary"
    assert res.stack_trace == ()
    assert len(res.additional_diagnoses) == 1
    diag = res.additional_diagnoses[0]
    assert diag.exception_type == "TypeError"
    assert diag.message == js_msg
    assert diag.stack_trace == (
        "at render (src/app.js:10:5)",
        "at main (src/main.js:20:3)",
    )
    assert diag.fingerprint != res.fingerprint


def test_secondary_js_reversed_order_keeps_trailing_frames():
    js_msg = "TypeError: Cannot read properties of undefined (reading 'id')"
    fwd = classify_log(
        "FAILED tests/test_a.py::test_primary - AssertionError: primary failed\n"
        f"{js_msg}\n"
        "    at render (src/app.js:10:5)\n"
        "    at main (src/main.js:20:3)\n",
        "downloaded",
        include_additional=True,
    )
    rev = classify_log(
        f"{js_msg}\n"
        "    at render (src/app.js:10:5)\n"
        "    at main (src/main.js:20:3)\n"
        "FAILED tests/test_a.py::test_primary - AssertionError: primary failed\n",
        "downloaded",
        include_additional=True,
    )
    assert rev.primary_test_id == "tests/test_a.py::test_primary"
    assert len(rev.additional_diagnoses) == 1
    assert (
        rev.additional_diagnoses[0].fingerprint
        == fwd.additional_diagnoses[0].fingerprint
    )


def test_primary_only_js_exception_adds_no_duplicate_diagnosis():
    js_msg = "TypeError: Cannot read properties of undefined (reading 'id')"
    primary_only = classify_log(
        f"{js_msg}\n    at render (src/app.js:10:5)\n",
        "downloaded",
        include_additional=True,
    )
    assert primary_only.exception_type == "TypeError"
    assert primary_only.additional_diagnoses == ()


def test_consecutive_js_exceptions_do_not_leak_frames():
    two_js = classify_log(
        "TypeError: first failure\n"
        "    at firstFn (src/first.js:1:1)\n"
        "TypeError: second failure\n"
        "    at secondFn (src/second.js:2:2)\n",
        "downloaded",
        include_additional=True,
    )
    assert two_js.stack_trace == ("at firstFn (src/first.js:1:1)",)
    assert len(two_js.additional_diagnoses) == 1
    assert two_js.additional_diagnoses[0].stack_trace == (
        "at secondFn (src/second.js:2:2)",
    )


def test_secondary_js_frames_are_bounded():
    long_path = "a" * 600
    many_frames = "\n".join(
        [
            "FAILED tests/test_a.py::test_primary - AssertionError: primary failed",
            "TypeError: deep stack",
            f"    at inner ({long_path}.js:1:1)",
            *[f"    at frame{i} (src/f{i}.js:{i}:1)" for i in range(12)],
        ]
    )
    bounded = classify_log(many_frames, "downloaded", include_additional=True)
    (deep,) = bounded.additional_diagnoses
    assert len(deep.stack_trace) == 8
    assert deep.stack_trace[0].startswith("at inner (")
    assert len(deep.stack_trace[0]) == 512


def test_secondary_js_diagnoses_respect_cap():
    many_js = "\n".join(
        [
            "FAILED tests/test_a.py::test_primary - AssertionError: primary failed",
            *[
                f"TypeError: error {i}\n    at fn{i} (src/m{i}.js:{i}:1)"
                for i in range(18)
            ],
        ]
    )
    capped = classify_log(many_js, "downloaded", include_additional=True)
    assert capped.diagnoses_limited
    assert len(capped.additional_diagnoses) == 15
    assert capped.additional_diagnoses[0].stack_trace == ("at fn0 (src/m0.js:0:1)",)
    assert capped.additional_diagnoses[1].stack_trace == ("at fn1 (src/m1.js:1:1)",)


def test_pytest_sections_keep_their_own_frames():
    log = (
        "____ test_one ____\n"
        "tests/test_a.py:10: in test_one\n"
        "E   AssertionError: first\n"
        "____ test_two ____\n"
        "tests/test_b.py:20: in test_two\n"
        "E   AssertionError: second\n"
    )
    res = classify_log(log, "downloaded", include_additional=True)
    assert res.stack_trace == ('File "tests/test_a.py", line 10, in test_one',)
    assert len(res.additional_diagnoses) == 1
    assert res.additional_diagnoses[0].stack_trace == (
        'File "tests/test_b.py", line 20, in test_two',
    )


def test_warnings_do_not_break_or_leak_js_frames():
    log = (
        "TypeError: first failure\n"
        "::warning::deprecated runtime\n"
        "    at firstFn (src/first.js:1:1)\n"
        "::warning::another warning\n"
        "TypeError: second failure\n"
        "    at secondFn (src/second.js:2:2)\n"
    )
    res = classify_log(log, "downloaded", include_additional=True)
    assert res.stack_trace == ("at firstFn (src/first.js:1:1)",)
    assert len(res.additional_diagnoses) == 1
    assert res.additional_diagnoses[0].stack_trace == (
        "at secondFn (src/second.js:2:2)",
    )


def test_echoed_exception_before_python_traceback_keeps_its_frames():
    same_log = (
        "ValueError: boom\n"
        "Traceback (most recent call last):\n"
        '  File "src/app.py", line 10, in run\n'
        "ValueError: boom\n"
    )
    same = classify_log(same_log, "downloaded", include_additional=True)
    assert same.message == "ValueError: boom"
    assert same.stack_trace == (
        "Traceback (most recent call last):",
        'File "src/app.py", line 10, in run',
    )
    assert same.additional_diagnoses == ()

    diff_log = (
        "TypeError: unrelated\n"
        "Traceback (most recent call last):\n"
        '  File "src/app.py", line 10, in run\n'
        "ValueError: boom\n"
    )
    diff = classify_log(diff_log, "downloaded", include_additional=True)
    assert diff.message == "TypeError: unrelated"
    assert diff.stack_trace == ()
    assert len(diff.additional_diagnoses) == 1
    assert diff.additional_diagnoses[0].message == "ValueError: boom"


@pytest.mark.parametrize(
    "node",
    [
        "tests/test_cli.py::test_arg",
        "tests/[v2]/test_cli.py::test_arg",
        "tests/test_cli.py::test_arg[a]b]",
        "tests/test_cli.py::test_arg[a b]",
        "tests/test_cli.py::TestCLI::test_arg[a [b - c] d]",
        "tests/test_cli.py::test_arg[a - b]",
        "tests/test_cli.py::test_arg[case::one - two]",
    ],
)
def test_pytest_summary_separates_node_from_diagnostic(node):
    message = "AssertionError: bad - expected [x] instead"
    result = classify_log(f"FAILED {node} - {message}", "downloaded")
    assert result.primary_test_id == node
    assert result.test_ids == (node,)
    assert result.message == message
    assert result.exception_type == "AssertionError"


def test_pytest_section_matches_a_bracketed_path_and_literal_closing_bracket():
    node = "tests/[v2]/test_cli.py::TestCLI::test_arg[a]b c]"
    log = f"___ TestCLI.test_arg[a]b c] ___\nE   AssertionError: bad\nFAILED {node}"
    result = classify_log(log, "downloaded")
    assert result.primary_test_id == node
    assert result.test_ids == (node,)


def test_timed_pytest_error_without_a_diagnostic_preserves_the_parameter():
    node = "test_cli.py::test_arg[one two]"
    result = classify_log(f"ERROR [0.12s] {node}", "downloaded")
    assert result.primary_test_id == node


@pytest.mark.parametrize("suffix", ["[a - b", "[a [b]", "[a b] extra", " stray", "]"])
def test_malformed_pytest_summary_does_not_guess_a_partial_id(suffix):
    line = f"FAILED test_cli.py::test_arg{suffix} - AssertionError: bad"
    result = classify_log(line, "downloaded")
    assert result.primary_test_id is None
    assert result.test_ids == ()


def test_long_pytest_parameter_with_repeated_delimiters():
    node = "test_cli.py::test_arg[" + "x - [y] " * 10_000 + "]"
    result = classify_log(f"FAILED {node} - AssertionError: bad", "downloaded")
    assert result.primary_test_id == node
    assert result.message == "AssertionError: bad"


def test_pytest_section_keeps_double_colons_inside_the_parameter():
    node = "tests/test_cli.py::TestCLI::test_arg[x::y z]"
    log = (
        "___ TestCLI.test_arg[x::y z] ___\n"
        "E   AssertionError: bad\n"
        f"FAILED {node} - AssertionError: bad"
    )
    result = classify_log(log, "downloaded")
    assert result.primary_test_id == node
    assert result.test_ids == (node,)


def test_consistent_failure_preserves_full_parameterized_path():
    node = "test_cli.py::test_arg[a - b]"
    log = f"FAILED {node} - AssertionError: bad\nFAILED CONSISTENTLY: tests/{node}"
    result = classify_log(log, "downloaded")
    assert result.primary_test_id == f"tests/{node}"
