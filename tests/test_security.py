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

import httpx
import pytest

from failmatrix import github
from failmatrix.github import GitHubClient, GitHubError, parse_target
from failmatrix.security import Redactor, clean_text, github_source_url

RUN = "https://github.com/org/repo/actions/runs/10"


def test_redactor_only_reuses_lists_when_requested():
    redactor = Redactor("fixture-value")
    rows = [{"fixture-value": "sample\u202e", "password": "private"}]
    data = {"jobs": rows}
    expected = {"jobs": [{"[redacted]": "sample", "password": "[redacted]"}]}
    assert redactor.data(data) == expected
    assert rows == [{"fixture-value": "sample\u202e", "password": "private"}]
    result = redactor.data(data, reuse_lists=True)
    assert result == expected
    assert result["jobs"] is rows


def test_redactor_removes_control_sequences_credentials_and_signed_queries():
    raw = (
        "\x1b]8;;https://hidden.test\x07visible\x1b]8;;\x07\n"
        "\x9b31mcolo\x1b[0mr\u202e\0\r\n"
        "Authorization: Bearer fake-bearer-value\n"
        "PASSWORD='fake password with spaces'\n"
        "client_secret: |\n  multiline-fake-secret\n"
        "https://person:fake-url-password@host.test/path\n"
        "https://logs.test/path?%73ig=fake-sas&se=123\n"
        "ghp_FAKEPAT1234567890\n"
        "-----BEGIN OPENSSH PRIVATE KEY-----\n"
        "fake-private-key\n"
        "-----END OPENSSH PRIVATE KEY-----\n"
        "exact-test-token\n"
    )
    safe = Redactor("exact-test-token").text(raw)
    assert "visible\ncolor\n" in safe
    for value in (
        "hidden.test",
        "fake-bearer-value",
        "fake password",
        "multiline-fake-secret",
        "fake-url-password",
        "fake-sas",
        "FAKEPAT",
        "fake-private-key",
        "exact-test-token",
        "\x1b",
        "\x9b",
        "\u202e",
        "\0",
        "\r",
    ):
        assert value not in safe
    assert "[redacted]" in safe


@pytest.mark.parametrize(
    "key",
    ["\x1b[31mapi_key\x1b[0m", "pass\u200bword", "client\0_secret", "\x9b1mtoken"],
)
def test_redactor_matches_secret_keys_after_cleaning_them(key):
    assert Redactor().data({key: "private", "plain": "text"}) == {
        clean_text(key): "[redacted]",
        "plain": "text",
    }


def test_redactor_matches_a_secret_key_that_contains_the_local_token():
    data = {"fixture_password": "private"}
    assert Redactor("fixture").data(data) == {"[redacted]_password": "[redacted]"}


# Joined here, so that no scanner takes the source for a leak.
@pytest.mark.parametrize(
    "token",
    [
        "pypi-" + "AgEIcHlwaS5vcmc" + "aB3_-" * 12,
        "npm_" + "aB3x" * 9,
        "hf_" + "aB" * 17,
        "glpat-" + "aB3x" * 5,
        "glpat-" + "aB3x" * 4 + "aB3-",
        "glpat-" + "aB3_" * 10 + ".01" + "0a1b2c3",
        "glpat-" + "aB3_" * 10 + ".01" + ".0a1b2c3d4",
    ],
)
def test_redactor_removes_bare_package_and_model_tokens(token):
    redactor = Redactor()
    assert redactor.text(f"push with {token}, failed") == "push with [redacted], failed"
    assert redactor.data({"caption": [token]}) == {"caption": ["[redacted]"]}


@pytest.mark.parametrize(
    "value",
    [
        "pypi-publish and pypi-attestations-with-a-very-long-package-name",
        "pypi-AgE",
        "npm_config_registry npm_lifecycle_event npm_package_dependencies_typescript",
        "hf_hub_download hf_transfer hf_AutoModelForConditionalGenerationConfig",
        "glpat-short and my-glpat-prefix",
    ],
)
def test_redactor_keeps_words_that_only_look_like_tokens(value):
    assert Redactor().text(value) == value
    assert Redactor().data({"caption": value}) == {"caption": value}


@pytest.mark.parametrize(
    "value",
    [
        " " + RUN,
        RUN + "\n",
        RUN.replace("org", "or\tg"),
        RUN.replace("github.com", "github.com:443"),
        RUN.replace("github.com", "github.com@evil.test"),
        RUN.replace("repo", "%2e%2e"),
        RUN + "/" * 3000,
    ],
)
def test_rejects_ambiguous_target_urls(value):
    with pytest.raises(GitHubError) as error:
        parse_target(value)
    assert value not in str(error.value)


@pytest.mark.parametrize(
    "value",
    [
        "javascript:alert(1)",
        "https://github.com@evil.test/org/repo",
        "https://github.com/org/repo?token=unsafe",
        "https://github.com/org/../repo",
        "https://github.com/org/repo)![x](https://evil.test",
    ],
)
def test_only_safe_github_source_links_are_rendered(value):
    assert github_source_url(value) is None


def test_metadata_and_logs_are_sanitized_before_becoming_evidence():
    token = "local-credential"

    def handler(request):
        assert request.headers["authorization"] == f"Bearer {token}"
        path = request.url.path
        if path.endswith("/runs/10"):
            return httpx.Response(
                200,
                json={
                    "id": 10,
                    "run_attempt": 1,
                    "status": "completed",
                    "name": "\x1b[31mrun",
                    "nested": {"password": "nested-secret"},
                    "caption": f"repeated {token}",
                },
            )
        if path.endswith("/jobs"):
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 20,
                            "status": "completed",
                            "conclusion": "failure",
                            "name": "job\u202e name",
                            "api_key": "raw-key-value",
                        }
                    ]
                },
            )
        return httpx.Response(200, content=b"failure\nTOKEN=unrelated-opaque-value\n")

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        report = GitHubClient(http, token).collect(parse_target(RUN))

    run = report.runs[0]
    job = run.attempts[0].jobs[0]
    assert run.metadata["name"] == "run"
    assert run.metadata["nested"]["password"] == "[redacted]"
    assert run.metadata["caption"] == "repeated [redacted]"
    assert job.metadata["name"] == "job name"
    assert job.metadata["api_key"] == "[redacted]"
    assert job.log == "failure\nTOKEN=[redacted]\n"


def test_truncated_log_discards_unterminated_line_before_returning_it():
    with httpx.Client() as http:
        result = GitHubClient(http, "full-secret-value").log_text(
            b"complete line\npartial full-secret-v", "truncated"
        )
    assert result == "complete line\n"


def test_malformed_auth_is_rejected_without_echoing_credentials():
    with httpx.Client() as http, pytest.raises(GitHubError) as error:
        GitHubClient(http, "fake-token\r\nCookie: value")
    assert "fake-token" not in str(error.value)


def test_metadata_limit_stops_streaming_and_omits_body(monkeypatch):
    monkeypatch.setattr(github, "MAX_METADATA_BYTES", 8)

    class Oversized(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"x":"private-response'
            pytest.fail("must stop at the first oversized chunk")

    def handler(_):
        return httpx.Response(200, stream=Oversized())

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(GitHubError, match="size limit") as error:
            GitHubClient(http).collect(parse_target(RUN))
    assert "private-response" not in str(error.value)


def test_clean_text_fast_path_matches_unicode_category_filtering():
    import unicodedata

    def reference(value: str) -> str:
        from failmatrix.security import _ESCAPE

        cleaned = _ESCAPE.sub("", value).replace("\r\n", "\n").replace("\r", "")
        return "".join(
            char
            for char in cleaned
            if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
        )

    samples = [
        "plain printable ASCII\nwith\ttabs and spaces\n",
        "windows\r\ncrlf\rline\n",
        "\x1b[31mred error\x1b[0m\x07\x00\x7f\n",
        "café ✓ \u202ebidi\u200bzero\x9b31mhidden\n",
    ]
    for sample in samples:
        assert clean_text(sample) == reference(sample)


def test_redactor_skips_same_token_recheck_but_redacts_new_or_unredacted_text():
    from dataclasses import asdict

    from failmatrix.security import Redactor

    pad = "INFO progress step running ok value=42 path=/work/src/a.py\n"
    raw = pad * 20 + "Authorization: Bearer secret-bearer\n"
    r1 = Redactor("tok-one")
    r2 = Redactor("tok-one")
    r_other = Redactor("tok-two")

    first = r1.text(raw)
    assert "secret-bearer" not in first
    # Same-token redactor reuses the already-redacted string (including via asdict).
    assert r2.text(first) is first
    copied = asdict(github.Job(metadata={"id": 1}, log=first))
    assert copied["log"] is first
    assert r2.data(copied, reuse_lists=True)["log"] is first

    # Plain, mutated, and different-token strings still go through redaction.
    mutated = first + "api_key=leaked-value\n"
    assert "leaked-value" not in r2.text(mutated)
    with_second = r1.text(pad * 20 + "tok-two leaked\n")
    assert "tok-two" not in r_other.text(with_second)


def test_redactor_handles_long_keyword_free_line_with_label_elsewhere():
    long_line = "a" * (512 * 1024)
    raw = f"{long_line}\npassword=super-secret-value\n"
    redacted = Redactor().text(raw)
    assert redacted == f"{long_line}\npassword=[redacted]\n"


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("plain line\npa\u017f\u017fword=MYSECRET\n", "MYSECRET"),
        ("to\u212aen=KELVINSECRET", "KELVINSECRET"),
        ("Ba\u017fic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("coo\u212aie: session=COOKIEVAL", "COOKIEVAL"),
    ],
)
def test_redactor_handles_unicode_casefold_secret_labels(raw, secret):
    redacted = Redactor().text(raw)
    assert secret not in redacted
    assert "[redacted]" in redacted


def test_invalid_baseline_list_returns_safe_error():
    def handler(_):
        return httpx.Response(200, json={"workflow_runs": "private-payload"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(GitHubError, match="invalid evidence listing") as error:
            GitHubClient(http).baseline_runs("org/repo", "main", "a" * 40)
    assert "private-payload" not in str(error.value)


@pytest.mark.parametrize(
    "location",
    [
        "https://api.github.com\\@evil.test/?token=credential",
        "https://user:credential@api.github.com/repos/org/repo",
        "https://api.github.com:444/repos/org/repo?token=credential",
        "https://evil.test/?token=credential",
    ],
)
def test_unsafe_redirect_is_not_requested_or_echoed(location):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": location})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(GitHubError) as error:
            GitHubClient(http, "credential").collect(parse_target(RUN))
    assert len(requests) == 1
    assert "credential" not in str(error.value)
