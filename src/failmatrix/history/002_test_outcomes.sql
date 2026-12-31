-- SPDX-License-Identifier: Apache-2.0
-- Copyright 2026 Mohit Nirmal and FailMatrix contributors
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     http://www.apache.org/licenses/LICENSE-2.0
--
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.

CREATE TABLE test_reports (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    step_number INTEGER NOT NULL CHECK (step_number > 0),
    manifest_version INTEGER NOT NULL CHECK (manifest_version > 0),
    context_digest TEXT NOT NULL CHECK (length(context_digest) = 64),
    complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
    context_conflict INTEGER NOT NULL DEFAULT 0 CHECK (context_conflict IN (0, 1)),
    UNIQUE (job_id, step_number)
);

CREATE TABLE test_outcomes (
    report_id INTEGER NOT NULL REFERENCES test_reports(id) ON DELETE CASCADE,
    test_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (
        outcome IN ('passed', 'failed', 'skipped', 'error', 'ambiguous')
    ),
    PRIMARY KEY (report_id, test_id)
);

CREATE INDEX history_test_identity ON test_outcomes(test_id, report_id);
