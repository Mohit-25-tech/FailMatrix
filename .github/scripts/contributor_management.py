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

"""Handle trusted contributor workflow events. GitHub content is data."""

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote

BOT = "github-actions[bot]"
ASSIGNMENT_WINDOW = timedelta(hours=168)
REMINDER_AGE = timedelta(days=5)
ELIGIBLE_LABELS = {"good first issue", "help wanted"}
BLOCKED_LABELS = {"duplicate", "invalid", "wontfix", "question", "blocked"}
WOCS_LEVELS = {"level 1", "level 2", "level 3"}
WOCS_LABELS = {"wocs", *WOCS_LEVELS}
_PENDING_RELEASE = re.compile(r"<!-- failmatrix:assignment-release-pending:(\d+) -->\Z")
_LOGIN = re.compile(r"[A-Za-z0-9-]{1,39}")
_INTEREST = re.compile(
    r"^### Contributor interest\s*\n\s*"
    r"- \[[xX]\] I would like to work on this issue\.\s*\Z",
    re.MULTILINE,
)
_REQUEST = re.compile(
    r"(?:(?:please |(?:can|could|would) you )?assign "
    r"(?:me(?: this issue)?|(?:this(?: issue)?|it)(?: to me)?)|"
    r"(?:(?:can|could|may) i|i (?:want|would like) to|i['’]d like to) "
    r"(?:work on|take|claim) (?:this(?: issue)?|it))"
    r"(?:,? please)?[?.!]*",
    re.IGNORECASE,
)
_ISSUE_REF = re.compile(
    r"^\s{0,3}(?:(?:fix(?:es|ed)?|clos(?:e|es|ed)|resolv(?:e|es|ed))\s+|issue:\s*)"
    r"(?:(https://github\.com/[\w.-]+/[\w.-]+/issues/)|(\b[\w.-]+/[\w.-]+)?#)"
    r"([1-9][0-9]{0,9})\.?\s*$",
    re.IGNORECASE,
)


class GitHub:
    def __init__(self, repo: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo):
            raise ValueError("Invalid repository")
        self.repo = repo

    def request(
        self,
        path: str,
        method: str = "GET",
        body: dict[str, Any] | None = None,
        *,
        paginate: bool = False,
    ) -> Any:
        endpoint = path if path == "graphql" else f"repos/{self.repo}/{path}"
        args = ["gh", "api", "--method", method, endpoint]
        if paginate:
            args += ["--paginate", "--slurp"]
        if body is not None:
            args += ["--input", "-"]
        result = subprocess.run(
            args,
            input=json.dumps(body) if body is not None else "",
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        if result.returncode:
            raise RuntimeError(
                f"GitHub {method} request failed for {path.split('/')[0]}."
            )
        data = json.loads(result.stdout) if result.stdout else None
        if not paginate:
            return data
        if not isinstance(data, list) or any(
            not isinstance(page, list) for page in data
        ):
            raise RuntimeError("GitHub returned an invalid paginated response.")
        return [item for page in data for item in page]

    def comments(self, number: int) -> list[dict[str, Any]]:
        return self.request(f"issues/{number}/comments?per_page=100", paginate=True)

    def comment(self, number: int, text: str, marker: str) -> dict[str, Any]:
        return self.request(
            f"issues/{number}/comments", "POST", {"body": f"{text}\n\n{marker}"}
        )

    def linked_prs(self, issue: int) -> dict[str, Any]:
        owner_name, name = self.repo.split("/")
        result = self.request(
            "graphql",
            "POST",
            {
                "query": """
                    query($owner:String!, $name:String!, $issue:Int!) {
                      repository(owner:$owner, name:$name) {
                        issue(number:$issue) {
                          closedByPullRequestsReferences(
                            first:100, includeClosedPrs:true
                          ) {
                            nodes {
                              number state createdAt baseRefName
                              author { login }
                              repository { nameWithOwner }
                            }
                            pageInfo { hasNextPage }
                          }
                        }
                      }
                    }
                """,
                "variables": {"owner": owner_name, "name": name, "issue": issue},
            },
        )
        if result.get("errors"):
            raise RuntimeError("Could not verify linked pull requests.")
        data = result["data"]["repository"]["issue"]
        if data is None:
            raise RuntimeError("Could not verify linked pull requests.")
        return data["closedByPullRequestsReferences"]

    def pr_issue_links(self, number: int) -> dict[str, Any]:
        owner_name, name = self.repo.split("/")
        result = self.request(
            "graphql",
            "POST",
            {
                "query": """
                    query($owner:String!, $name:String!, $number:Int!) {
                      repository(owner:$owner, name:$name) {
                        pullRequest(number:$number) {
                          closingIssuesReferences(first:100) {
                            nodes { number repository { nameWithOwner } }
                            pageInfo { hasNextPage }
                          }
                        }
                      }
                    }
                """,
                "variables": {"owner": owner_name, "name": name, "number": number},
            },
        )
        data = ((result.get("data") or {}).get("repository") or {}).get("pullRequest")
        if result.get("errors") or not data:
            raise RuntimeError("Could not verify native issue links.")
        return data["closingIssuesReferences"]


def human(user: dict[str, Any]) -> str | None:
    login = user.get("login", "")
    return login if user.get("type") == "User" and _LOGIN.fullmatch(login) else None


def bot_marker(comments: list[dict[str, Any]], marker: str) -> dict[str, Any] | None:
    return next(
        (c for c in comments if c["user"]["login"] == BOT and marker in c["body"]),
        None,
    )


def eligible(issue: dict[str, Any]) -> bool:
    labels = {label["name"].casefold() for label in issue["labels"]}
    return (
        "pull_request" not in issue
        and issue["state"] == "open"
        and bool(labels & ELIGIBLE_LABELS)
        and not labels & BLOCKED_LABELS
    )


def assignees(data: dict[str, Any]) -> set[str]:
    return {user["login"].casefold() for user in data["assignees"]}


def assignment_changed(api: GitHub, number: int, login: str, since: str) -> bool:
    events = api.request(f"issues/{number}/timeline?per_page=100", paginate=True)
    return any(
        event.get("event") in {"assigned", "unassigned"}
        and (event.get("assignee") or {}).get("login", "").casefold() == login
        and moment(event["created_at"]) >= moment(since)
        for event in events
    )


def interested_author(issue: dict[str, Any]) -> str | None:
    if (
        not eligible(issue)
        or issue.get("locked")
        or issue["assignees"]
        or not _INTEREST.search(issue.get("body") or "")
    ):
        return None
    return human(issue["user"])


def assign_issue_author(api: GitHub, number: int) -> None:
    path = f"issues/{number}"
    issue = api.request(path)
    author = interested_author(issue)
    if not author:
        return
    login = author.casefold()
    marker = "<!-- failmatrix:issue-author-assignment -->"
    if bot_marker(api.comments(number), marker) or assignment_changed(
        api, number, login, issue["created_at"]
    ):
        return
    active = api.request(
        f"issues?state=open&assignee={author}&per_page=100", paginate=True
    )
    if (
        sum(item["state"] == "open" and "pull_request" not in item for item in active)
        >= 3
    ):
        return
    # Bot runs are serialized. Refresh the issue in case a maintainer edited it.
    latest = api.request(path)
    if interested_author(latest) != author:
        return
    updated = api.request(f"{path}/assignees", "POST", {"assignees": [author]})
    if assignees(updated) == {login}:
        claim = bot_claim(assignment_events(api, number), login)
        if claim and moment(claim["created_at"]) >= moment(latest["created_at"]):
            deadline = moment(claim["created_at"]) + ASSIGNMENT_WINDOW
            api.comment(
                number,
                f"@{author}, issue #{number} is assigned to you. "
                f"Submit a linked PR by {deadline_text(deadline)}. Draft PRs count.",
                marker,
            )


def assignment(api: GitHub, number: int, comment: dict[str, Any]) -> bool:
    author = human(comment["user"])
    command = comment["body"].strip().casefold()
    if not author or (
        command not in {"/assign", "/unassign"} and not _REQUEST.fullmatch(command)
    ):
        return False

    marker = f"<!-- failmatrix:assignment-command:{int(comment['id'])} -->"
    comments = api.comments(number)
    if bot_marker(comments, marker):
        return False

    issue = api.request(f"issues/{number}")
    current = assignees(issue)
    if "pull_request" in issue or issue.get("locked"):
        return False
    if command == "/unassign":
        if author.casefold() not in current:
            response = "You can only release your own assignment."
        elif assignment_changed(api, number, author.casefold(), comment["created_at"]):
            response = (
                "Your assignment changed after this comment. Post a fresh command."
            )
        else:
            updated = api.request(
                f"issues/{number}/assignees", "DELETE", {"assignees": [author]}
            )
            response = (
                "Your assignment has been released."
                if author.casefold() not in assignees(updated)
                else "Could not release the assignment. Ask a maintainer to help."
            )
    else:
        hint = f"<!-- failmatrix:assignment-interest-hint:{author.casefold()} -->"
        if bot_marker(comments, hint):
            return False
        response = (
            "The `/assign` command is retired. Select Contributor interest when "
            "filing a bug or feature request, or ask a maintainer to assign you."
            f"\n\n{hint}"
        )

    api.comment(number, response, marker)
    return True


def issue_links(body: str | None) -> set[tuple[str | None, int]]:
    """Read explicit references outside Markdown fences and comments."""
    refs = set()
    fence = ""
    clean = re.sub(r"<!--[^\0]*?(?:-->|\Z)", "", body or "")
    for line in clean.splitlines():
        if match := re.match(r"^\s{0,3}(`{3,}|~{3,})(.*)$", line):
            token, trailing = match.groups()
            if not fence:
                fence = token
            elif token.startswith(fence) and not trailing.strip():
                fence = ""
            continue
        if not fence and (match := _ISSUE_REF.match(line)):
            url, slug, number = match.groups()
            target = (
                url.casefold()
                .removeprefix("https://github.com/")
                .removesuffix("/issues/")
                if url
                else slug
            )
            refs.add((target.casefold() if target else None, int(number)))
    return refs


def issue_references(body: str | None, repo: str) -> set[int]:
    return {
        number
        for target, number in issue_links(body)
        if target in {None, repo.casefold()}
    }


def owner(api: GitHub, user: dict[str, Any]) -> bool:
    login = human(user)
    return bool(login and login.casefold() == api.repo.split("/", 1)[0].casefold())


def exception(api: GitHub, number: int) -> bool:
    for comment in reversed(api.comments(number)):
        text = comment["body"].strip()
        if text != "/eligibility-normal" and not re.fullmatch(
            r"/eligibility-exception\s+\S[^\r\n]*", text
        ):
            continue
        actor = human(comment["user"])
        if not actor:
            continue
        if not owner(api, comment["user"]):
            if comment.get("author_association") not in {
                "OWNER",
                "MEMBER",
                "COLLABORATOR",
            }:
                continue
            role = api.request(f"collaborators/{actor}/permission")["role_name"]
            if role not in {"admin", "maintain"}:
                continue
        return text != "/eligibility-normal"
    return False


class Decision(NamedTuple):
    passed: bool
    reason: str
    warning: str | None = None
    duplicate: int | None = None


def evaluate(api: GitHub, pulls: list[dict[str, Any]]) -> dict[int, Decision]:
    outcomes: dict[int, Decision] = {}
    claimed: dict[int, int] = {}
    issues: dict[int, dict[str, Any]] = {}
    for pull in sorted(pulls, key=lambda item: item["number"]):
        number = pull["number"]
        user = pull["user"]
        repo = api.repo.casefold()
        links = {(target or repo, ref) for target, ref in issue_links(pull["body"])}
        refs = {ref for target, ref in links if target == repo}
        unambiguous = len(links) == 1
        if owner(api, user) or (user["type"], user["login"]) == (
            "Bot",
            "dependabot[bot]",
        ):
            outcomes[number] = Decision(True, "Repository owner or Dependabot.")
            for ref in refs if unambiguous else ():
                claimed.setdefault(ref, number)
            continue
        try:
            if exception(api, number):
                outcomes[number] = Decision(
                    True, "Maintainer exception recorded in this PR."
                )
                for ref in refs if unambiguous else ():
                    claimed.setdefault(ref, number)
                continue
            if not unambiguous or not refs:
                reason = "Add one same-repository issue using Fixes #NUMBER."
                instruction = (
                    "Link a valid issue in this repository using `Fixes #<number>` "
                    "on its own line and obtain assignment to that issue."
                )
                missing = not links and not re.search(
                    r"#\s*\d|/issues/|\b(?:fixes|closes|resolves|issue:)\s*#",
                    re.sub(r"<!--[^\0]*?(?:-->|\Z)", "", pull["body"] or ""),
                    re.IGNORECASE,
                )
                outcomes[number] = Decision(
                    False,
                    reason,
                    instruction
                    if missing
                    else (
                        "The referenced issue belongs to another repository. "
                        f"{instruction}"
                    )
                    if not refs and unambiguous
                    else None,
                )
                continue
            ref = next(iter(refs))
            if ref not in issues:
                issues[ref] = api.request(f"issues/{ref}")
            issue = issues[ref]
            if issue["state"] != "open" or "pull_request" in issue:
                reason = f"#{ref} is not an open issue."
                outcomes[number] = Decision(
                    False,
                    reason,
                    f"{reason} Link an open issue assigned to you.",
                )
            elif not human(user) or user["login"].casefold() not in assignees(issue):
                current = [human(assignee) for assignee in issue["assignees"]]
                issue_link = f"[#{ref}](https://github.com/{api.repo}/issues/{ref})"
                warning = None
                if not current:
                    warning = (
                        "Ask a maintainer to assign you to issue "
                        f"{issue_link} and wait until you are assigned before "
                        "proceeding with this pull request."
                    )
                elif all(current):
                    names = ", ".join(
                        f"@{login}" for login in sorted(filter(None, current))
                    )
                    warning = (
                        f"Issue {issue_link} is assigned to {names}. Ask a maintainer "
                        "before taking over. A bot-managed assignment expires "
                        "after 168 hours unless the assignee submits a qualifying "
                        "linked PR before the deadline. Drafts count."
                    )
                outcomes[number] = Decision(
                    False,
                    f"Ask a maintainer to assign you to #{ref}.",
                    warning,
                )
            elif ref in claimed:
                reason = f"PR #{claimed[ref]} is already addressing #{ref}."
                outcomes[number] = Decision(
                    False,
                    reason,
                    f"{reason} Please coordinate there.",
                    claimed[ref],
                )
            else:
                claimed[ref] = number
                outcomes[number] = Decision(
                    True, f"Author is assigned to open issue #{ref}."
                )
        except (RuntimeError, subprocess.TimeoutExpired):
            outcomes[number] = Decision(
                False,
                "Could not verify issue or access. Ask a maintainer to recheck.",
            )
    return outcomes


def open_pulls(api: GitHub) -> list[dict[str, Any]]:
    return api.request("pulls?state=open&per_page=100", paginate=True)


def sync_wocs_labels(api: GitHub, pulls: list[dict[str, Any]]) -> None:
    available = {
        label["name"].casefold(): label["name"]
        for label in api.request("labels?per_page=100", paginate=True)
        if not label.get("archived_at")
    }
    missing = WOCS_LABELS - available.keys()
    if missing:
        raise RuntimeError(
            f"Create the WOCS repository labels: {', '.join(sorted(missing))}."
        )

    for pull in pulls:
        number = pull["number"]
        current = {
            label["name"].casefold(): label["name"]
            for label in pull["labels"]
            if label["name"].casefold() in WOCS_LABELS
        }
        try:
            refs = issue_links(pull["body"])
            if len(refs) > 1:
                continue
            desired: set[str] = set()
            verified_ref = set()
            if refs:
                target, ref = next(iter(refs))
                if target in {None, api.repo.casefold()}:
                    verified_ref.add((api.repo.casefold(), ref))
                    issue = api.request(f"issues/{ref}")
                    if "pull_request" not in issue:
                        labels = {label["name"].casefold() for label in issue["labels"]}
                        if "wocs" in labels:
                            desired.add("wocs")
                            levels = labels & WOCS_LEVELS
                            if len(levels) == 1:
                                desired.update(levels)
            if current.keys() == desired:
                continue
            if not native_links_agree(api, number, verified_ref):
                continue
            latest = api.request(f"pulls/{number}")
            if (
                latest["state"] != "open"
                or latest["base"]["ref"] != "main"
                or latest["body"] != pull["body"]
            ):
                continue
            current = {
                label["name"].casefold(): label["name"]
                for label in latest["labels"]
                if label["name"].casefold() in WOCS_LABELS
            }
            path = f"issues/{number}/labels"
            for name in sorted(current.keys() - desired):
                api.request(f"{path}/{quote(current[name], safe='')}", "DELETE")
            add = desired - current.keys()
            if add:
                api.request(
                    path, "POST", {"labels": [available[name] for name in sorted(add)]}
                )
        except (RuntimeError, subprocess.TimeoutExpired):
            print(f"PR #{number}: Could not synchronize WOCS labels.")


def native_links_agree(api: GitHub, number: int, refs: set[tuple[str, int]]) -> bool:
    links = api.pr_issue_links(number)
    return not links["pageInfo"]["hasNextPage"] and all(
        link
        and (link["repository"]["nameWithOwner"].casefold(), link["number"]) in refs
        for link in links["nodes"]
    )


def warn_ineligible(
    api: GitHub,
    pull: dict[str, Any],
    decision: Decision,
    cutoff: datetime | None = None,
) -> None:
    if decision.passed or not human(pull["user"]):
        return
    number = pull["number"]
    endpoint = f"pulls/{number}"

    def confirmed(*, closing: bool = False) -> bool:
        latest = api.request(endpoint)
        if (
            not human(latest["user"])
            or latest["state"] != "open"
            or latest.get("locked")
            or latest["base"]["ref"] != "main"
            or latest["head"]["sha"] != pull["head"]["sha"]
            or latest["body"] != pull["body"]
        ):
            return False
        candidates = [latest]
        if decision.duplicate is not None:
            earlier = api.request(f"pulls/{decision.duplicate}")
            if earlier["state"] != "open" or earlier["base"]["ref"] != "main":
                return False
            candidates.append(earlier)
        if closing:
            if not eligible_for_closure(latest, cutoff):
                return False
            refs = {
                (target or api.repo.casefold(), ref)
                for target, ref in issue_links(latest["body"])
            }
            if not native_links_agree(api, number, refs):
                return False
        return evaluate(api, candidates)[number] == decision

    try:
        closing = False
        if decision.warning and eligible_for_closure(pull, cutoff):
            try:
                closing = confirmed(closing=True)
            except (RuntimeError, subprocess.TimeoutExpired):
                pass
        message = decision.warning or decision.reason
        digest = hashlib.sha256(message.encode()).hexdigest()
        action = "closure" if closing else "warning"
        marker = f"<!-- failmatrix:eligibility-{action}:{digest} -->"
        if not bot_marker(api.comments(number), marker):
            if not confirmed(closing=closing):
                return
            api.comment(
                number,
                f"**Contributor eligibility {action}**\n\n{message}"
                + ("\n\nResolve this before reopening the PR." if closing else ""),
                marker,
            )
        if closing and confirmed(closing=True):
            api.request(endpoint, "PATCH", {"state": "closed"})
    except (RuntimeError, subprocess.TimeoutExpired):
        print(f"PR #{number}: Could not complete the eligibility action.")


def eligible_for_closure(pull: dict[str, Any], cutoff: datetime | None) -> bool:
    return (
        cutoff is not None
        and bool(pull.get("created_at"))
        and moment(pull["created_at"]) >= cutoff
        and pull.get("author_association")
        in {
            "NONE",
            "FIRST_TIMER",
            "FIRST_TIME_CONTRIBUTOR",
            "CONTRIBUTOR",
        }
    )


def moment(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def rollout_cutoff(value: str, now: datetime) -> datetime | None:
    if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value):
        try:
            cutoff = moment(value)
            return cutoff if cutoff <= now else None
        except ValueError:
            pass
    return None


def deadline_text(deadline: datetime) -> str:
    return deadline.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def assignment_events(api: GitHub, number: int) -> list[dict[str, Any]]:
    return api.request(f"issues/{number}/timeline?per_page=100", paginate=True)


def bot_claim(events: list[dict[str, Any]], login: str) -> dict[str, Any] | None:
    claim = next(
        (
            event
            for event in reversed(events)
            if event.get("event") in {"assigned", "unassigned"}
            and (event.get("assignee") or {}).get("login", "").casefold() == login
        ),
        None,
    )
    if (
        claim
        and claim["event"] == "assigned"
        and (claim.get("actor") or {}).get("login") == BOT
    ):
        return claim
    return None


def protects_assignment(
    api: GitHub,
    number: int,
    login: str,
    assigned_at: datetime,
    pulls: list[dict[str, Any]],
    events: list[dict[str, Any]],
) -> bool:
    deadline = assigned_at + ASSIGNMENT_WINDOW
    candidates = set()
    for pull in pulls:
        if (
            pull["base"]["ref"] == "main"
            and pull["user"]["login"].casefold() == login
            and assigned_at <= moment(pull["created_at"]) < deadline
            and issue_references(pull["body"], api.repo) == {number}
        ):
            if moment(pull["updated_at"]) < deadline:
                return True
            candidates.add(pull["number"])
    linked = api.linked_prs(number)
    if linked["pageInfo"]["hasNextPage"] or None in linked["nodes"]:
        return True
    for pull in linked["nodes"]:
        if (
            pull["state"] == "OPEN"
            and pull["baseRefName"] == "main"
            and pull["repository"]["nameWithOwner"].casefold() == api.repo.casefold()
            and (pull.get("author") or {}).get("login", "").casefold() == login
            and assigned_at <= moment(pull["createdAt"]) < deadline
        ):
            candidates.add(pull["number"])
    # A timely PR edited after the deadline may have linked the issue earlier.
    # Defer release if GitHub supplies no timestamp for that link.
    linked_at = {}
    repo_url = f"https://api.github.com/repos/{api.repo}".casefold()
    for event in events:
        source = (event.get("source") or {}).get("issue") or {}
        if (
            event.get("event") == "cross-referenced"
            and "pull_request" in source
            and source.get("repository_url", "").casefold() == repo_url
            and source["number"] in candidates
        ):
            when = moment(event["created_at"])
            linked_at[source["number"]] = min(
                linked_at.get(source["number"], when), when
            )
    return any(linked_at.get(pr, assigned_at) < deadline for pr in candidates)


def finish_expiry_notice(
    api: GitHub, number: int, notice: dict[str, Any], claim: dict[str, Any], author: str
) -> None:
    deadline = moment(claim["created_at"]) + ASSIGNMENT_WINDOW
    api.request(
        f"issues/comments/{int(notice['id'])}",
        "PATCH",
        {
            "body": (
                f"@{author}, your assignment to issue #{number} expired at "
                f"{deadline_text(deadline)} and was released.\n\n"
                f"<!-- failmatrix:assignment-release:{int(claim['id'])} -->"
            )
        },
    )


def retry_expiry_notices(
    api: GitHub, number: int, comments: list[dict[str, Any]]
) -> None:
    pending = {
        int(match[1]): comment
        for comment in comments
        if comment["user"]["login"] == BOT
        and (match := _PENDING_RELEASE.search(comment["body"]))
    }
    if not pending:
        return
    claims: dict[str, dict[str, Any]] = {}
    for event in assignment_events(api, number):
        if event.get("event") not in {"assigned", "unassigned"}:
            continue
        author = human(event.get("assignee") or {})
        if not author:
            continue
        login = author.casefold()
        if event["event"] == "assigned":
            claims[login] = event
        elif (claim := claims.pop(login, None)) and claim["id"] in pending:
            if (event.get("actor") or {}).get("login") == BOT and moment(
                event["created_at"]
            ) >= moment(claim["created_at"]) + ASSIGNMENT_WINDOW:
                finish_expiry_notice(api, number, pending[claim["id"]], claim, author)


def expire_assignment(
    api: GitHub, issue: dict[str, Any], pulls: list[dict[str, Any]], now: datetime
) -> bool:
    number = issue["number"]
    if "pull_request" in issue:
        return False
    comments = api.comments(number) if issue.get("comments") else []
    # Recover prior releases even if a new assignment is already in place.
    retry_expiry_notices(api, number, comments)
    if not eligible(issue) or issue.get("locked") or len(issue["assignees"]) != 1:
        return False
    author = human(issue["assignees"][0])
    if not author:
        return False
    login = author.casefold()
    events = assignment_events(api, number)
    claim = bot_claim(events, login)
    if not claim:
        return False
    assigned_at = moment(claim["created_at"])
    deadline = assigned_at + ASSIGNMENT_WINDOW
    if now - assigned_at < REMINDER_AGE or protects_assignment(
        api, number, login, assigned_at, pulls, events
    ):
        return False
    if now < deadline:
        marker = f"<!-- failmatrix:assignment-reminder:{int(claim['id'])} -->"
        if not bot_marker(comments, marker):
            api.comment(
                number,
                f"@{author}, submit a linked PR for issue #{number} by "
                f"{deadline_text(deadline)}. Draft PRs count.",
                marker,
            )
        return False
    latest = api.request(f"issues/{number}")
    if assignees(latest) != {login} or not eligible(latest) or latest.get("locked"):
        return False
    # Recheck links and timeline before acting on aged evidence.
    fresh_events = assignment_events(api, number)
    if bot_claim(fresh_events, login) != claim or protects_assignment(
        api, number, login, assigned_at, open_pulls(api), fresh_events
    ):
        return False
    marker = f"<!-- failmatrix:assignment-release-pending:{int(claim['id'])} -->"
    notice = bot_marker(comments, marker)
    if notice is None:
        notice = api.comment(
            number,
            f"@{author}, the assignment deadline for issue #{number} passed at "
            f"{deadline_text(deadline)}. The bot is processing its release.",
            marker,
        )
        # The comment request leaves time for a maintainer to replace the claim.
        if bot_claim(assignment_events(api, number), login) != claim:
            return False
    updated = api.request(
        f"issues/{number}/assignees", "DELETE", {"assignees": [author]}
    )
    if login in assignees(updated):
        return False
    finish_expiry_notice(api, number, notice, claim, author)
    return True


def run(
    api: GitHub,
    mode: str,
    event_name: str,
    event: dict[str, Any],
    now: datetime,
    cutoff: datetime | None = None,
    wocs_enabled: bool = False,
) -> None:
    if mode == "issues":
        if event_name == "issues":
            action = event["action"]
            if action == "opened" or (
                action == "labeled"
                and event["label"]["name"].casefold() in ELIGIBLE_LABELS
            ):
                assign_issue_author(api, event["issue"]["number"])
        elif event_name == "issue_comment":
            item = event["issue"]
            if event["action"] == "created" and "pull_request" not in item:
                assignment(api, item["number"], event["comment"])
        elif event_name in {"schedule", "workflow_dispatch"}:
            pulls = open_pulls(api)
            candidates = api.request("issues?state=open&per_page=100", paginate=True)
            failed = 0
            for item in candidates:
                try:
                    expire_assignment(api, item, pulls, now)
                except (RuntimeError, subprocess.TimeoutExpired):
                    failed += 1
            if failed:
                raise RuntimeError(
                    f"Assignment expiry could not be verified for {failed} issue(s)."
                )
        return
    if event_name == "issue_comment":
        comment = event["comment"]
        if not human(comment["user"]):
            return
        if "pull_request" in event["issue"]:
            old = event.get("changes", {}).get("body", {}).get("from", "")
            if not any(
                body.strip().startswith(
                    ("/eligibility-exception", "/eligibility-normal")
                )
                for body in (comment["body"], old)
            ):
                return
        elif comment["body"].strip().casefold() != "/unassign":
            return
    pulls = [pr for pr in open_pulls(api) if pr["base"]["ref"] == "main"]
    outcomes = evaluate(api, pulls)
    for pr in pulls:
        warn_ineligible(api, pr, outcomes[pr["number"]], cutoff)
    if wocs_enabled:
        sync_wocs_labels(api, pulls)


def main() -> None:
    api = GitHub(os.environ["GITHUB_REPOSITORY"])
    event = json.loads(
        Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")
    )
    mode = sys.argv[1]
    if mode not in {"issues", "eligibility"}:
        raise ValueError("Invalid contributor-management mode.")
    now = datetime.now(UTC)
    cutoff = rollout_cutoff(os.environ.get("CONTRIBUTOR_GOVERNANCE_CUTOFF", ""), now)
    wocs_enabled = os.environ.get("CONTRIBUTOR_WOCS_ENABLED") == "true"
    run(api, mode, os.environ["GITHUB_EVENT_NAME"], event, now, cutoff, wocs_enabled)


if __name__ == "__main__":
    main()
