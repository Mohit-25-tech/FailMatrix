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

from datetime import UTC, datetime, timedelta
from pathlib import Path
from runpy import run_path
from unittest.mock import Mock

import pytest
import yaml

MODULE = run_path(
    str(
        Path(__file__).resolve().parents[1]
        / ".github/scripts/contributor_management.py"
    )
)
assign = MODULE["assignment"]
alice = {"login": "Alice", "type": "User"}
bob = {"login": "Bob", "type": "User"}


def issue(*users, state="open", labels=("help wanted",)):
    return {
        "state": state,
        "assignees": list(users),
        "labels": [{"name": label} for label in labels],
    }


def command(body, user=alice):
    return {"id": 10, "body": body, "user": user, "created_at": "2026-01-01T00:00:00Z"}


@pytest.mark.parametrize(
    ("body", "current", "method", "message"),
    [
        ("/assign", issue(), None, "command is retired"),
        ("/unassign", issue(alice, bob), "DELETE", "released"),
        ("/unassign", issue(bob), None, "only release your own"),
        ("I want to work on this issue..", issue(), None, "Contributor interest"),
    ],
)
def test_assignment(body, current, method, message):
    api = Mock()
    api.comments.return_value = []
    api.request.side_effect = [
        current,
        [],
        issue(bob),
    ]
    assert assign(api, 42, command(body))
    assert message in api.comment.call_args.args[1]
    if method:
        assert api.request.call_args.args == (
            "issues/42/assignees",
            method,
            {"assignees": ["Alice"]},
        )
    else:
        assert api.request.call_count == 1


def test_bot_user_and_repeated_commands():
    api = Mock()
    assert not assign(api, 42, command("/assign", {"login": "bot", "type": "Bot"}))
    assert not assign(
        api, 42, command("/assign", {"login": "../other", "type": "User"})
    )
    api.comments.assert_not_called()
    marker = "<!-- failmatrix:assignment-command:10 -->"
    api.comments.return_value = [{"user": alice, "body": marker}]
    api.request.side_effect = [issue(bob)]
    assert assign(api, 42, command("/assign"))
    api.comments.return_value = [
        {"user": {"login": "github-actions[bot]"}, "body": marker}
    ]
    api.request.reset_mock()
    api.comment.reset_mock()
    assert not assign(api, 42, command("/assign"))
    api.request.assert_not_called()
    api.comment.assert_not_called()


def opted_in():
    return {
        **issue(labels=("bug", "help wanted")),
        "user": alice,
        "created_at": "2026-01-01T00:00:00Z",
        "body": "### Contributor interest\n\n- [X] I would like to work on this issue.",
    }


@pytest.mark.parametrize("action", ["opened", "labeled", "unassigned"])
def test_interest_events_only_assign_on_open_or_eligible_label(action):
    api = Mock()
    api.comments.return_value = []
    saved = opted_in()
    # Closed issues and open PRs do not count toward the three-issue cap.
    api.request.side_effect = [
        saved,
        [],
        [issue(), issue(), issue(state="closed"), {**issue(), "pull_request": {}}],
        saved,
        issue(alice),
        [claim("2026-01-02T00:00:00Z")],
    ]
    event = {
        "action": action,
        "label": {"name": "help wanted"},
        "issue": {"number": 42},
    }
    MODULE["run"](api, "issues", "issues", event, datetime(2026, 1, 2, tzinfo=UTC))
    if action == "unassigned":
        api.request.assert_not_called()
        api.comment.assert_not_called()
        return
    api.request.assert_any_call("issues/42/assignees", "POST", {"assignees": ["Alice"]})
    assert api.comment.call_args.args[:2] == (
        42,
        "@Alice, issue #42 is assigned to you. Submit a linked PR by "
        "2026-01-09 00:00:00 UTC. Draft PRs count.",
    )


@pytest.mark.parametrize(
    "blocked",
    [
        "unchecked",
        "assigned",
        "ineligible",
        "bot",
        "cap",
        "changed",
        "unconfirmed",
        "notified",
        "released",
    ],
)
def test_interest_assignment_guards(blocked):
    api = Mock()
    api.comments.return_value = []
    saved = opted_in()
    if blocked == "unchecked":
        saved["body"] = saved["body"].replace("[X]", "[ ]")
    elif blocked == "assigned":
        saved["assignees"] = [bob]
    elif blocked == "ineligible":
        saved["labels"] = [{"name": "bug"}]
    elif blocked == "bot":
        saved["user"] = {"login": "bot", "type": "Bot"}
    elif blocked == "notified":
        api.comments.return_value = [
            {
                "user": {"login": "github-actions[bot]"},
                "body": "<!-- failmatrix:issue-author-assignment -->",
            }
        ]
    latest = {**saved, "assignees": [bob]} if blocked == "changed" else saved
    timeline = (
        [
            {
                "event": "unassigned",
                "assignee": alice,
                "created_at": "2026-01-02T00:00:00Z",
            }
        ]
        if blocked == "released"
        else []
    )
    api.request.side_effect = [
        saved,
        timeline,
        [issue()] * 3 if blocked == "cap" else [],
        latest,
        issue(),
    ]
    MODULE["assign_issue_author"](api, 42)
    writes = [call for call in api.request.call_args_list if len(call.args) > 1]
    assert len(writes) == (blocked == "unconfirmed")
    api.comment.assert_not_called()


def pull(number, body, user=alice, sha="a" * 40):
    return {
        "number": number,
        "body": body,
        "user": user,
        "head": {"sha": sha},
        "author_association": "CONTRIBUTOR",
        "state": "open",
        "base": {"ref": "main"},
    }


def test_same_repository_issue_references_ignore_examples_and_other_repos():
    body = (
        "<!-- Fixes #40\nFixes #41 -->\n"
        "```text\nFixes #42\n```\n"
        "> Fixes #43\nFixes other/repo#44\n"
        "Issue: #45\nFixes https://github.com/owner/repo/issues/46\n"
        "Closes OWNER/REPO#47."
    )
    assert MODULE["issue_references"](body, "owner/repo") == {45, 46, 47}


def test_pr_eligibility_blocks_missing_invalid_and_duplicate_issues():
    api = Mock(repo="owner/repo")
    api.comments.return_value = []
    api.request.side_effect = lambda path: (
        issue(alice) if path == "issues/7" else issue(alice, state="closed")
    )
    pulls = [
        pull(1, None),
        pull(2, "Fixes #8"),
        pull(3, "Fixes #7", bob),
        pull(4, "Fixes #7"),
        pull(5, "Fixes #7"),
    ]
    results = MODULE["evaluate"](api, pulls)
    assert [result[0] for result in results.values()] == [
        False,
        False,
        False,
        True,
        False,
    ]
    assert "PR #4" in results[5][1]


@pytest.mark.parametrize("author", [alice, {"login": "owner", "type": "User"}])
def test_ambiguous_earlier_pr_does_not_reserve_local_issue(author):
    api = Mock(repo="owner/repo")
    api.comments.return_value = []
    earlier = pull(41, "Fixes #7\nFixes other/repo#8", author)
    later = {**pull(42, "Fixes #7"), "created_at": "2026-01-03T00:00:00Z"}
    api.request.side_effect = lambda path: {
        "issues/7": issue(alice),
        "pulls/41": earlier,
        "pulls/42": later,
    }[path]
    decisions = MODULE["evaluate"](api, [earlier, later])
    assert decisions[41].passed is (author != alice)
    assert decisions[41].warning is None
    assert decisions[42].passed and decisions[42].duplicate is None
    MODULE["warn_ineligible"](
        api, later, decisions[42], datetime(2026, 1, 2, tzinfo=UTC)
    )
    api.comment.assert_not_called()
    assert all(len(call.args) == 1 for call in api.request.call_args_list)


def test_exception_requires_current_maintainer_access_and_can_be_revoked():
    api = Mock(repo="owner/repo")
    candidate = pull(42, None)
    grant = {
        "body": "/eligibility-exception Docs-only change",
        "user": bob,
        "author_association": "COLLABORATOR",
    }
    api.comments.return_value = [grant]
    api.request.return_value = {"role_name": "write"}
    assert not MODULE["evaluate"](api, [candidate])[42][0]
    api.request.return_value = {"role_name": "maintain"}
    assert MODULE["evaluate"](api, [candidate])[42][0]
    api.comments.return_value = [
        grant,
        {"body": "/eligibility-normal", "user": {"login": "owner", "type": "User"}},
    ]
    assert not MODULE["evaluate"](api, [candidate])[42][0]


@pytest.mark.parametrize(
    ("body", "linked", "message"),
    [
        ("<!-- Fixes #NUMBER -->", None, "Link a valid issue"),
        ("Fixes other/repo#7", None, "belongs to another repository"),
        ("Fixes #7", issue(state="closed"), "not an open issue"),
        ("Fixes #7", {**issue(), "pull_request": {}}, "not an open issue"),
        (
            "Fixes #7",
            issue(),
            "Ask a maintainer to assign you to issue [#7](https://github.com/owner/repo/issues/7)",
        ),
        (
            "Fixes #7",
            issue(bob),
            "Issue [#7](https://github.com/owner/repo/issues/7) is assigned to @Bob",
        ),
        ("Fixes #7", issue(alice), None),
        ("Fixes #7\nFixes #8", issue(), "Add one same-repository issue"),
        ("See #7 for context", issue(), "Add one same-repository issue"),
    ],
)
def test_warning_requires_a_confirmed_reason(body, linked, message):
    candidate = pull(42, body)
    api = Mock(repo="owner/repo")
    api.comments.return_value = []
    api.request.side_effect = lambda path, *args: (
        candidate if path == "pulls/42" else linked
    )
    result = MODULE["evaluate"](api, [candidate])[42]
    MODULE["warn_ineligible"](api, candidate, result)
    assert not any(len(call.args) > 1 for call in api.request.call_args_list)
    if message:
        comment = api.comment.call_args.args[1]
        assert "Contributor eligibility warning" in comment
        assert message in comment
        if linked == issue(bob):
            assert "168 hours" in comment and "Drafts count" in comment
    else:
        api.comment.assert_not_called()


def test_duplicate_warning_is_rechecked_and_deduplicated():
    earlier, candidate = pull(41, "Fixes #7"), pull(42, "Fixes #7")
    api = Mock(repo="owner/repo")
    api.comments.return_value = []
    api.request.side_effect = lambda path, *args: {
        "pulls/41": earlier,
        "pulls/42": candidate,
        "issues/7": issue(alice),
    }[path]
    result = MODULE["evaluate"](api, [earlier, candidate])[42]
    MODULE["warn_ineligible"](api, candidate, result)
    assert "PR #41 is already addressing #7" in api.comment.call_args.args[1]
    assert not any(len(call.args) > 1 for call in api.request.call_args_list)
    api.comments.return_value = [
        {
            "user": {"login": "github-actions[bot]"},
            "body": api.comment.call_args.args[2],
        }
    ]
    api.request.reset_mock()
    MODULE["warn_ineligible"](api, candidate, result)
    api.comment.assert_called_once()
    api.request.assert_not_called()


@pytest.mark.parametrize(
    ("case", "closes"),
    [
        ("missing", True),
        ("unassigned", True),
        ("other-assignee", True),
        ("closed-issue", True),
        ("foreign-issue", True),
        ("duplicate", True),
        ("grandfathered", False),
        ("ambiguous", False),
        ("unexpected-native-link", False),
        ("permission-error", False),
        ("assignment-changed", False),
        ("duplicate-closed", False),
        ("exception", False),
        ("valid", False),
    ],
)
def test_enforcement_requires_fresh_definitive_eligibility(case, closes):
    api = Mock(repo="owner/repo")
    cutoff = datetime(2026, 1, 2, tzinfo=UTC)
    candidate = {
        **pull(
            42,
            {
                "missing": "",
                "grandfathered": "",
                "ambiguous": "Fixes #7\nFixes #8",
                "foreign-issue": "Fixes other/repo#7",
            }.get(case, "Fixes #7"),
        ),
        "created_at": "2026-01-01T23:59:59Z"
        if case == "grandfathered"
        else "2026-01-02T00:00:00Z",
    }
    earlier = pull(41, "Fixes #7")
    linked = {
        "other-assignee": issue(bob),
        "closed-issue": issue(state="closed"),
        "duplicate": issue(alice),
        "duplicate-closed": issue(alice),
        "valid": issue(alice),
    }.get(case, issue())
    api.comments.return_value = []
    api.pr_issue_links.return_value = {"nodes": [], "pageInfo": {"hasNextPage": False}}
    if case in {"foreign-issue", "unexpected-native-link"}:
        api.pr_issue_links.return_value["nodes"] = [
            {
                "number": 7 if case == "foreign-issue" else 8,
                "repository": {
                    "nameWithOwner": "other/repo"
                    if case == "foreign-issue"
                    else "owner/repo"
                },
            }
        ]
    records = {"pulls/41": earlier, "pulls/42": candidate, "issues/7": linked}
    api.request.side_effect = lambda path, *args: records[path]
    pulls = (
        [earlier, candidate]
        if case in {"duplicate", "duplicate-closed"}
        else [candidate]
    )
    result = MODULE["evaluate"](api, pulls)[42]
    if case == "permission-error":
        api.pr_issue_links.side_effect = RuntimeError("Permission denied")
    if case == "assignment-changed":
        api.comment.side_effect = lambda *args: records.update(
            {"issues/7": issue(alice)}
        )
    if case == "duplicate-closed":
        api.comment.side_effect = lambda *args: earlier.update(state="closed")
    if case == "exception":
        api.comments.return_value = [
            {
                "body": "/eligibility-exception Approved",
                "user": {"type": "User", "login": "maintainer"},
                "author_association": "COLLABORATOR",
            }
        ]
        records["collaborators/maintainer/permission"] = {"role_name": "maintain"}

    MODULE["warn_ineligible"](api, candidate, result, cutoff)
    writes = [call for call in api.request.call_args_list if len(call.args) > 1]
    assert bool(writes) is closes
    if closes:
        api.request.assert_called_with("pulls/42", "PATCH", {"state": "closed"})
        api.comment.assert_called_once()
        assert "closure" in api.comment.call_args.args[1]
        marker = api.comment.call_args.args[2]
        api.comments.return_value = [{"user": {"login": MODULE["BOT"]}, "body": marker}]
        MODULE["warn_ineligible"](api, candidate, result, cutoff)
        api.comment.assert_called_once()
    elif case in {
        "grandfathered",
        "ambiguous",
        "permission-error",
        "unexpected-native-link",
    }:
        assert "warning" in api.comment.call_args.args[1]
    elif case in {"exception", "valid"}:
        api.comment.assert_not_called()


@pytest.mark.parametrize("value", ["", "2026-01-01", "2026-01-03T00:00:00Z"])
def test_rollout_ignores_unset_malformed_and_future_cutoffs(value):
    now = datetime(2026, 1, 2, tzinfo=UTC)
    assert MODULE["rollout_cutoff"](value, now) is None
    assert MODULE["rollout_cutoff"]("2026-01-02T00:00:00Z", now) == now


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("new-level", [("DELETE", "level%201"), ("POST", {"labels": ["level 2"]})]),
        ("unlabeled", [("DELETE", "level%201"), ("DELETE", "wocs")]),
        ("conflicting-levels", [("DELETE", "level%201")]),
        ("same", []),
        ("ambiguous", []),
        ("changed-pr", []),
        ("api-error", []),
        ("different-native-link", []),
    ],
)
def test_wocs_labels_mirror_verified_issue_labels(case, expected):
    api = Mock(repo="owner/repo")
    candidate = {
        **pull(42, "Fixes #7\nFixes #8" if case == "ambiguous" else "Fixes #7"),
        "labels": [{"name": name} for name in ["documentation", "wocs", "level 1"]],
    }
    names = {
        "unlabeled": ["level 2"],
        "conflicting-levels": ["wocs", "level 2", "level 3"],
        "same": ["wocs", "level 1"],
    }.get(case, ["WOCS", "level 2"])
    api.pr_issue_links.return_value = {
        "pageInfo": {"hasNextPage": False},
        "nodes": (
            [{"number": 8, "repository": {"nameWithOwner": api.repo}}]
            if case == "different-native-link"
            else []
        ),
    }
    results = {
        "labels?per_page=100": [
            {"name": name} for name in ["wocs", "level 1", "level 2", "level 3"]
        ],
        "issues/7": issue(alice, labels=names),
        "pulls/42": {**candidate, "body": "Fixes #8"}
        if case == "changed-pr"
        else candidate,
    }

    def request(path, method="GET", body=None, **kwargs):
        if method == "GET":
            if path == "issues/7" and case == "api-error":
                raise RuntimeError("Issue unavailable")
            return results[path]
        assert path.startswith("issues/42/labels")
        return None

    api.request.side_effect = request
    MODULE["sync_wocs_labels"](api, [candidate])
    assert [
        (args[1], args[2] if len(args) == 3 else args[0].rsplit("/", 1)[-1])
        for args, _ in api.request.call_args_list
        if len(args) > 1
    ] == expected


@pytest.mark.parametrize("enabled", [False, True])
def test_wocs_label_sync_is_opt_in(enabled):
    api = Mock(repo="owner/repo")
    api.request.side_effect = [
        [],
        [{"name": name} for name in ["wocs", "level 1", "level 2", "level 3"]],
    ]
    MODULE["run"](
        api,
        "eligibility",
        "workflow_dispatch",
        {},
        datetime(2026, 1, 2, tzinfo=UTC),
        wocs_enabled=enabled,
    )
    assert api.request.call_count == (2 if enabled else 1)


@pytest.mark.parametrize("change", ["error", "exception", "assigned", "comment-failed"])
def test_warning_stops_when_fresh_verification_or_comments_fail(change):
    api = Mock(repo="owner/repo")
    candidate = {**pull(42, "Fixes #7"), "created_at": "2026-01-02T00:00:00Z"}
    api.comments.return_value = []
    api.pr_issue_links.return_value = {"nodes": [], "pageInfo": {"hasNextPage": False}}
    api.request.side_effect = lambda path, *args: (
        candidate if path == "pulls/42" else issue()
    )
    result = MODULE["evaluate"](api, [candidate])[42]

    if change == "error":
        api.request.side_effect = RuntimeError("temporary failure")
    elif change == "exception":
        api.comments.return_value = [
            {
                "body": "/eligibility-exception Approved",
                "user": {"type": "User", "login": "owner"},
            }
        ]
    elif change == "assigned":
        api.request.side_effect = lambda path, *args: (
            candidate if path == "pulls/42" else issue(alice)
        )
    else:
        api.comment.side_effect = RuntimeError("comment could not be posted")

    MODULE["warn_ineligible"](api, candidate, result, datetime(2026, 1, 2, tzinfo=UTC))
    assert not any(len(call.args) > 1 for call in api.request.call_args_list)
    if change == "comment-failed":
        api.comment.assert_called_once()
    else:
        api.comment.assert_not_called()


def test_api_failure_skips_warning_and_never_closes_prs():
    api = Mock(repo="owner/repo")
    api.comments.return_value = []
    api.request.side_effect = RuntimeError("404 or temporary API failure")
    candidate = pull(42, "Fixes #7")
    result = MODULE["evaluate"](api, [candidate])[42]
    assert not result.passed and result.warning is None
    MODULE["warn_ineligible"](api, candidate, result)
    api.comment.assert_not_called()
    assert not any(len(call.args) > 1 for call in api.request.call_args_list)


@pytest.mark.parametrize(
    ("event_name", "action", "resolved"),
    [
        ("pull_request_target", "reopened", False),
        ("pull_request_target", "reopened", True),
        ("pull_request_target", "synchronize", False),
        ("issues", "unassigned", False),
        ("push", None, False),
    ],
)
def test_events_warn_open_ineligible_prs_without_closing(event_name, action, resolved):
    candidate, unrelated = pull(42, "Fixes #7"), pull(43, "Fixes #8", sha="b" * 40)
    for item in (candidate, unrelated):
        item["created_at"] = "2026-01-01T00:00:00Z"
    cutoff = datetime(2026, 1, 2, tzinfo=UTC)
    api = Mock(repo="owner/repo")
    api.comments.return_value = []
    api.request.side_effect = lambda path, *args, **kwargs: {
        "pulls?state=open&per_page=100": [candidate, unrelated],
        "pulls/42": candidate,
        "pulls/43": unrelated,
        "issues/7": issue(alice) if resolved else issue(),
        "issues/8": issue(),
    }[path]
    event = {"action": action, "issue": {"number": 7}, "pull_request": candidate}
    MODULE["run"](
        api, "eligibility", event_name, event, datetime(2026, 1, 30, tzinfo=UTC), cutoff
    )
    assert not any("PATCH" in call.args for call in api.request.call_args_list)
    warned = [call.args[0] for call in api.comment.call_args_list]
    expected = [43] if resolved else [42, 43]
    assert warned == expected
    if not resolved:
        assert (
            "[#7](https://github.com/owner/repo/issues/7)"
            in api.comment.call_args_list[0].args[1]
        )
        # Re-running the same event must not duplicate existing warning comments.
        markers = {
            call.args[0]: [
                {
                    "user": {"login": "github-actions[bot]"},
                    "body": call.args[2],
                }
            ]
            for call in api.comment.call_args_list
        }
        api.comments.side_effect = lambda num: markers.get(num, [])
        api.comment.reset_mock()
        MODULE["run"](
            api,
            "eligibility",
            event_name,
            event,
            datetime(2026, 1, 30, tzinfo=UTC),
            cutoff,
        )
        api.comment.assert_not_called()


def claim(created="2026-01-01T00:00:00Z", event_id=123, actor="github-actions[bot]"):
    return {
        "event": "assigned",
        "id": event_id,
        "assignee": alice,
        "actor": {"login": actor},
        "created_at": created,
    }


@pytest.mark.parametrize(
    ("hours", "previous", "protection", "action"),
    [
        (120 - 1 / 3600, False, None, None),
        (120, False, None, "reminder"),
        (168 - 1 / 3600, True, None, None),
        (168, False, None, "release"),
        (168, False, "draft", None),
        (168, False, "unverified-link", None),
        (168, False, "late-link", "release"),
        (168, False, "late-draft", "release"),
        (168, False, "other-author", "release"),
        (168, False, "manual", None),
        (168, False, "reassigned", None),
        (168, False, "race", None),
        (168, False, "notice-race", "pending"),
    ],
)
def test_assignment_deadline_and_protection(hours, previous, protection, action):
    api = Mock(repo="owner/repo")
    saved = {**issue(alice), "number": 42, "comments": int(previous)}
    events = [claim(actor="owner" if protection == "manual" else "github-actions[bot]")]
    new_claim = claim("2026-01-07T00:00:00Z", 124)
    if protection == "reassigned":
        events.append(new_claim)
    submitted = (
        "2026-01-08T00:00:00Z" if protection == "late-draft" else "2026-01-06T00:00:00Z"
    )
    pulls = (
        [
            {
                **pull(43, "Fixes #42", bob if protection == "other-author" else alice),
                "draft": True,
                "created_at": submitted,
                "updated_at": (
                    "2026-01-08T00:00:00Z"
                    if protection in {"unverified-link", "late-link"}
                    else submitted
                ),
            }
        ]
        if protection
        in {"draft", "unverified-link", "late-link", "late-draft", "other-author"}
        else []
    )
    if protection == "late-link":
        events.append(
            {
                "event": "cross-referenced",
                "created_at": "2026-01-08T00:00:00Z",
                "source": {
                    "issue": {
                        "number": 43,
                        "pull_request": {},
                        "repository_url": "https://api.github.com/repos/owner/repo",
                    }
                },
            }
        )
    timelines = iter(
        [
            events,
            [*events, new_claim] if protection == "race" else events,
            [*events, new_claim] if protection == "notice-race" else events,
        ]
    )
    api.request.side_effect = lambda path, method="GET", *args, **kwargs: (
        next(timelines)
        if "/timeline" in path
        else pulls
        if path.startswith("pulls?")
        else issue()
        if method == "DELETE"
        else saved
    )
    api.linked_prs.return_value = {
        "nodes": [],
        "pageInfo": {"hasNextPage": False},
    }
    api.comments.return_value = (
        []
        if not previous
        else [
            {
                "user": {"login": "github-actions[bot]"},
                "body": "<!-- failmatrix:assignment-reminder:123 -->",
            }
        ]
    )
    api.comment.return_value = {"id": 234}
    now = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=hours)
    assert MODULE["expire_assignment"](api, saved, pulls, now) == (action == "release")
    if action != "release":
        assert all("DELETE" not in call.args for call in api.request.call_args_list)
    if action:
        assert action in api.comment.call_args.args[-1]
        assert "2026-01-08 00:00:00 UTC" in api.comment.call_args.args[1]
    else:
        api.comment.assert_not_called()


@pytest.mark.parametrize("saved_despite_error", [False, True])
@pytest.mark.parametrize("reassigned", [None, alice, bob])
def test_expiry_notice_recovers_after_unassignment_without_duplicate_writes(
    saved_despite_error, reassigned
):
    api = Mock(repo="owner/repo")
    current = {**issue(alice), "number": 42, "comments": 0}
    events = [claim()]
    comments = []
    api.comments.side_effect = lambda number: list(comments)
    api.linked_prs.return_value = {"nodes": [], "pageInfo": {"hasNextPage": False}}
    writes = []
    now = datetime(2026, 1, 8, tzinfo=UTC)

    def comment(number, body, marker):
        notice = {
            "id": 234,
            "body": f"{body}\n\n{marker}",
            "user": {"login": MODULE["BOT"]},
        }
        comments.append(notice)
        current["comments"] = 1
        return notice

    def request(path, method="GET", body=None, **kwargs):
        if method == "DELETE":
            writes.append(method)
            current["assignees"] = []
            events.append(
                {
                    **claim("2026-01-08T00:00:00Z", 124),
                    "event": "unassigned",
                }
            )
            return current
        if method == "PATCH":
            assert path == "issues/comments/234"
            writes.append(method)
            if writes.count(method) == 1:
                if saved_despite_error:
                    comments[0]["body"] = body["body"]
                raise RuntimeError("notification response lost")
            comments[0]["body"] = body["body"]
            return comments[0]
        if "/timeline" in path:
            return list(events)
        return [] if path.startswith("pulls?") else current

    api.comment.side_effect = comment
    api.request.side_effect = request
    with pytest.raises(RuntimeError, match="notification response lost"):
        MODULE["expire_assignment"](api, current, [], now)
    if reassigned:
        current["assignees"] = [reassigned]
        events.append({**claim("2026-01-08T00:30:00Z", 125), "assignee": reassigned})
    for hours in (1, 2):
        assert not MODULE["expire_assignment"](
            api, current, [], now + timedelta(hours=hours)
        )
    assert current["assignees"] == ([reassigned] if reassigned else [])
    assert writes == (
        ["DELETE", "PATCH"] if saved_despite_error else ["DELETE", "PATCH", "PATCH"]
    )
    api.comment.assert_called_once()
    assert "<!-- failmatrix:assignment-release:123 -->" in comments[0]["body"]


def test_stale_unassign_cannot_remove_a_new_claim():
    api = Mock()
    api.comments.return_value = []
    api.request.side_effect = [
        issue(alice),
        [
            {
                "event": "assigned",
                "assignee": alice,
                "created_at": "2026-01-02T00:00:00Z",
            }
        ],
    ]
    assert assign(api, 42, command("/unassign"))
    assert "fresh command" in api.comment.call_args.args[1]
    assert all(len(call.args) == 1 for call in api.request.call_args_list)


def test_eligibility_warnings_stop_after_assignment_without_posting_statuses():
    api = Mock(repo="owner/repo")
    candidate = {
        **pull(42, "Fixes #7"),
        "base": {"ref": "main"},
        "merge_commit_sha": "b" * 40,
    }
    saved = {}

    def request(path, method="GET", body=None, **kwargs):
        assert method == "GET"
        assert "statuses/" not in path and not path.endswith("/status")
        if path == "pulls?state=open&per_page=100":
            return [candidate]
        if path == "pulls/42":
            return candidate
        assert path == "issues/7"
        return issue(alice) if saved else issue()

    api.comments.return_value = []
    api.request.side_effect = request
    now = datetime(2026, 1, 30, tzinfo=UTC)
    recheck = MODULE["run"]
    recheck(api, "eligibility", "issues", {"action": "unassigned"}, now)
    api.comment.assert_called_once()
    assert (
        "[#7](https://github.com/owner/repo/issues/7)" in api.comment.call_args.args[1]
    )
    api.comment.reset_mock()
    saved["assignment"] = True
    recheck(api, "eligibility", "issues", {"action": "assigned"}, now)
    api.comment.assert_not_called()


def test_management_workflow_only_checks_out_trusted_main():
    path = (
        Path(__file__).resolve().parents[1]
        / ".github/workflows/contributor-management.yml"
    )
    workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert workflow["concurrency"]["queue"] == "max"
    jobs = workflow["jobs"]
    assert jobs["assignments"]["permissions"]["issues"] == "write"
    assert "statuses" not in jobs["assignments"]["permissions"]
    assert "statuses" not in jobs["eligibility"]["permissions"]
    assert jobs["eligibility"]["permissions"]["issues"] == "read"
    assert jobs["eligibility"]["permissions"]["pull-requests"] == "write"
    for job in jobs.values():
        checkout = job["steps"][0]
        assert checkout["with"] == {
            "ref": "refs/heads/main",
            "persist-credentials": "false",
        }
        assert all("${{" not in step.get("run", "") for step in job["steps"])
