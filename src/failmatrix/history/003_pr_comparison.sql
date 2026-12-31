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

CREATE TABLE pr_revisions (
    id INTEGER PRIMARY KEY,
    repository_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    number INTEGER NOT NULL CHECK (number > 0),
    head_sha TEXT NOT NULL CHECK (length(head_sha) = 40),
    base_sha TEXT NOT NULL CHECK (length(base_sha) = 40),
    observed_at INTEGER NOT NULL,
    complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
    UNIQUE (repository_id, number, head_sha, base_sha)
);

CREATE INDEX history_pr_latest
    ON pr_revisions(repository_id, number, observed_at DESC);

CREATE TABLE pr_attempts (
    revision_id INTEGER NOT NULL REFERENCES pr_revisions(id) ON DELETE CASCADE,
    attempt_id INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    workflow_digest TEXT CHECK (length(workflow_digest) = 64),
    provenance TEXT NOT NULL CHECK (provenance IN ('github_pr_reference', 'verified_merge')),
    complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
    context_conflict INTEGER NOT NULL DEFAULT 0 CHECK (context_conflict IN (0, 1)),
    PRIMARY KEY (revision_id, attempt_id)
);

CREATE INDEX history_pr_attempt ON pr_attempts(attempt_id, revision_id);

CREATE TRIGGER history_pr_same_repository BEFORE INSERT ON pr_attempts
WHEN (SELECT r.repository_id FROM runs r JOIN attempts a ON a.run_id = r.id
      WHERE a.id = NEW.attempt_id)
     IS NOT (SELECT repository_id FROM pr_revisions WHERE id = NEW.revision_id)
BEGIN
    SELECT RAISE(ABORT, 'PR and attempt repositories differ');
END;

CREATE TABLE comparison_job_contexts (
    job_id INTEGER NOT NULL,
    fingerprint_version INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    step_number INTEGER CHECK (step_number > 0),
    PRIMARY KEY (job_id, fingerprint_version, fingerprint),
    FOREIGN KEY (job_id, fingerprint_version, fingerprint)
        REFERENCES occurrences(job_id, fingerprint_version, fingerprint) ON DELETE CASCADE
);

CREATE TRIGGER history_pr_job_removed BEFORE DELETE ON jobs
BEGIN
    UPDATE pr_revisions SET complete = 0 WHERE id IN
        (SELECT revision_id FROM pr_attempts WHERE attempt_id = OLD.attempt_id);
    UPDATE pr_attempts SET complete = 0 WHERE attempt_id = OLD.attempt_id;
END;

CREATE TRIGGER history_pr_attempt_removed BEFORE DELETE ON pr_attempts
BEGIN
    UPDATE pr_revisions SET complete = 0 WHERE id = OLD.revision_id;
END;
