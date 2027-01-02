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

import json
import sqlite3
from contextlib import closing

import pytest
from test_flaky import REPO, TEST, attempt, payload
from typer.testing import CliRunner

from failmatrix.cli import app
from failmatrix.history.junit import parse_junit
from failmatrix.history.models import HistoryError
from failmatrix.history.storage import SQLiteStore
from failmatrix.history.test_results import MAX_MANIFEST_BYTES, read_manifest


def case(nodeid=TEST, body=""):
    return (
        '<testcase classname="test_cart" name="test_add"><properties>'
        f'<property name="failmatrix_nodeid" value="{nodeid}"/>'
        f"</properties>{body}</testcase>"
    )


def suite(*cases):
    return (
        "<testsuites><testsuite>" + "".join(cases) + "</testsuite></testsuites>"
    ).encode()


def test_import_binds_saved_job_and_retains_exact_outcomes(tmp_path):
    store = SQLiteStore(tmp_path / "history.db")
    record = attempt(1, "failure")
    store.save(REPO, [record])
    header, report = tmp_path / "header.json", tmp_path / "results.xml"
    metadata = payload(record, "passed")
    del metadata["results"]
    header.write_text(json.dumps(metadata), encoding="utf-8")
    report.write_bytes(
        suite(
            case(),
            case(
                "test_cart.py::test_fail[x &amp; y]",
                "<failure>ghp_" + "Z" * 36 + "</failure>",
            ),
            case("test_cart.py::test_error", "<error/>"),
            case("test_cart.py::test_skip", "<skipped/>"),
        )
    )
    args = [
        "history",
        "--db",
        str(store.path),
        "import-test-results",
        str(header),
        "--junit",
        str(report),
    ]
    runner = CliRunner()
    assert runner.invoke(app, args).exit_code == 2
    for _ in range(2):
        result = runner.invoke(app, [*args, "--trust-source"])
        assert result.exit_code == 0, result.output
    with closing(sqlite3.connect(store.path)) as db:
        assert dict(db.execute("SELECT test_id, outcome FROM test_outcomes")) == {
            TEST: "passed",
            "test_cart.py::test_fail[x & y]": "failed",
            "test_cart.py::test_error": "error",
            "test_cart.py::test_skip": "skipped",
        }
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert b"ghp_" not in store.path.read_bytes()

    for field, value, message in (
        ("head_sha", "c" * 40, "No saved job"),
        ("step_number", 3, "step is absent"),
    ):
        header.write_text(json.dumps({**metadata, field: value}), encoding="utf-8")
        rejected = runner.invoke(app, [*args, "--trust-source"])
        assert rejected.exit_code == 1 and message in rejected.output
    header.write_text(json.dumps(metadata), encoding="utf-8")
    report.write_bytes(suite(case(body="<failure/>")))
    assert runner.invoke(app, [*args, "--trust-source"]).exit_code == 0
    with closing(sqlite3.connect(store.path)) as db:
        assert db.execute(
            "SELECT outcome FROM test_outcomes WHERE test_id=?", (TEST,)
        ).fetchone() == ("ambiguous",)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (
            b'<!DOCTYPE testsuite [<!ENTITY x "hello">]><testsuite>&x;</testsuite>',
            "document types are forbidden",
        ),
        (
            b'<!DOCTYPE testsuite SYSTEM "https://example.com/file"><testsuite/>',
            "document types are forbidden",
        ),
        (b"<testsuite>", "valid UTF-8"),
        (b"<testsuite>\xff</testsuite>", "valid UTF-8"),
        (b"<testsuite>" * 33 + b"</testsuite>" * 33, "nesting limit"),
        (b"<other/>", "testsuite or testsuites"),
        (
            b"<testsuite><wrapper><testsuite><testcase/></testsuite></wrapper></testsuite>",
            "outside a test suite",
        ),
        (suite(case(), case()), "duplicate test identity"),
        (suite(case(body="<failure/><error/>")), "ambiguous testcase outcome"),
        (suite(case(body="<rerunFailure/>")), "ambiguous testcase outcome"),
        (
            suite(case().replace("<testcase ", '<testcase status="unknown" ')),
            "ambiguous testcase outcome",
        ),
        (
            suite(case().replace("<testcase ", '<testcase outcome="failed" ')),
            "ambiguous testcase outcome",
        ),
        (
            suite(case().replace("<testcase ", '<testcase outcome="passed" ')),
            "ambiguous testcase outcome",
        ),
        (suite("<testcase/>"), "exactly one failmatrix_nodeid"),
        (
            suite(
                case().replace(
                    "</properties>",
                    '<property name="failmatrix_nodeid" value="other.py::test"/>'
                    "</properties>",
                )
            ),
            "exactly one failmatrix_nodeid",
        ),
    ],
)
def test_unsafe_or_ambiguous_junit_is_rejected(raw, message):
    with pytest.raises(HistoryError, match=message):
        parse_junit(raw, max_results=5000)


@pytest.mark.parametrize("outcome", ["failed", "passed", "unknown"])
def test_outcome_attribute_is_rejected_before_history_write(tmp_path, outcome):
    store = SQLiteStore(tmp_path / "history.db")
    record = attempt(1, "failure")
    store.save(REPO, [record])
    header, report = tmp_path / "header.json", tmp_path / "results.xml"
    metadata = payload(record, "passed")
    del metadata["results"]
    header.write_text(json.dumps(metadata), encoding="utf-8")
    report.write_bytes(
        suite(case().replace("<testcase ", f'<testcase outcome="{outcome}" '))
    )
    result = CliRunner().invoke(
        app,
        [
            "history",
            "--db",
            str(store.path),
            "import-test-results",
            str(header),
            "--junit",
            str(report),
            "--trust-source",
        ],
    )
    assert result.exit_code == 1
    assert "ambiguous testcase outcome" in result.output
    with closing(sqlite3.connect(store.path)) as db:
        assert db.execute("SELECT COUNT(*) FROM test_outcomes").fetchone() == (0,)


def test_import_limits_and_sensitive_id(tmp_path, monkeypatch):
    metadata = payload(attempt(1, "failure"), "failed")
    header, report = tmp_path / "header.json", tmp_path / "results.xml"
    header.write_text(json.dumps(metadata), encoding="utf-8")
    report.write_bytes(suite(case()))
    with pytest.raises(HistoryError, match="Unexpected fields"):
        read_manifest(header, junit=report)
    del metadata["results"]
    header.write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(HistoryError, match="open the local JUnit"):
        read_manifest(header, junit=tmp_path / "missing.xml")
    report.write_bytes(b"x" * (MAX_MANIFEST_BYTES + 1))
    with pytest.raises(HistoryError, match="byte limit"):
        read_manifest(header, junit=report)
    with pytest.raises(HistoryError, match="test result limit"):
        parse_junit(suite(case(), case("x.py::test_y")), max_results=1)
    report.write_bytes(suite())
    with pytest.raises(HistoryError, match="between 1 and 5000"):
        read_manifest(header, junit=report)
    monkeypatch.setenv("GH_TOKEN", "example-sensitive-id")
    report.write_bytes(suite(case("x.py::test[example-sensitive-id]")))
    with pytest.raises(HistoryError, match="invalid or sensitive text") as error:
        read_manifest(header, junit=report)
    assert "example-sensitive-id" not in str(error.value)
