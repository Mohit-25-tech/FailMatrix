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

"""Generate an Actions report using the pinned CLI and its Markdown renderer."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from failmatrix.github import GitHubError, parse_target
from failmatrix.reporting import render_text


def generate_report(url: str, token: str, runner_temp: Path) -> tuple[Path, str]:
    parse_target(url)
    if not token:
        raise ValueError("Missing GitHub token")
    if any(char in str(runner_temp) for char in "\r\n"):
        raise ValueError("Invalid runner temporary directory")

    # Keep untrusted repository files and user site imports out of CLI execution.
    with TemporaryDirectory(prefix="failmatrix-work-", dir=runner_temp) as work:
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-X",
                "utf8",
                "-c",
                "from failmatrix.cli import app; app()",
                "ingest",
                "--format",
                "json",
                "--",
                url,
            ],
            cwd=work,
            env={**os.environ, "GH_TOKEN": token},
            capture_output=True,
            check=True,
            timeout=240,
        )
    report = json.loads(result.stdout)
    status = report["summary"]["analysis_status"]
    if status not in {"complete_for_collected_runs", "incomplete"}:
        raise ValueError("Invalid report status")
    # The CLI has already sanitized the report, including its evidence.
    markdown = render_text(report, markdown=True)
    path = Path(mkdtemp(prefix="failmatrix-report-", dir=runner_temp)) / "report.md"
    path.write_text(markdown + "\n", encoding="utf-8")
    return path, status


def main() -> int:
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as outputs:
        try:
            path, status = generate_report(
                os.environ.get("FAILMATRIX_URL", ""),
                os.environ.get("GH_TOKEN", ""),
                Path(os.environ["RUNNER_TEMP"]).resolve(),
            )
        except (
            GitHubError,
            subprocess.SubprocessError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
        ):
            # Child stderr and input values can contain untrusted text.
            outputs.write("report-path=\nstatus=error\n")
            print(
                "FailMatrix could not generate a report. Check URL and token access.",
                file=sys.stderr,
            )
            return 1
        outputs.write(f"report-path={path}\nstatus={status}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
