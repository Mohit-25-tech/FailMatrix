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

"""Global pytest guards keeping the test suite strictly offline."""

import socket

import pytest


def _block_network(*args: object, **kwargs: object) -> None:
    raise RuntimeError(
        "Unexpected network access during pytest. "
        "Mock HTTP calls with httpx.MockTransport instead."
    )


@pytest.fixture(autouse=True)
def _forbid_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that attempts DNS resolution or outbound socket connects."""
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex
    af_unix = getattr(socket, "AF_UNIX", None)

    def guarded_connect(self: socket.socket, address: object) -> object:
        if af_unix is not None and self.family == af_unix:
            return orig_connect(self, address)  # type: ignore[arg-type]
        raise RuntimeError(
            f"Unexpected outbound socket connect({address!r}) during pytest."
        )

    def guarded_connect_ex(self: socket.socket, address: object) -> int:
        if af_unix is not None and self.family == af_unix:
            return orig_connect_ex(self, address)  # type: ignore[arg-type]
        raise RuntimeError(
            f"Unexpected outbound socket connect_ex({address!r}) during pytest."
        )

    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        monkeypatch.setattr(socket, name, _block_network)
    monkeypatch.setattr(socket, "create_connection", _block_network)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
