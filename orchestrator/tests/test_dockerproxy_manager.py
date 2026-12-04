# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

from rorch.dockerproxy.__main__ import runner_from_inspect
from rorch.dockerproxy.policy import OWNER_LABEL, WORK_DIR

NAME = "gh-runner-pve3-ci-aaaa1111"
SOCKET = f"/run/rorch-docker/{NAME}/docker.sock"


def test_learns_what_the_runner_container_itself_mounts() -> None:
    info = {
        "Image": "sha256:abc",
        "Config": {"Labels": {}},
        "Mounts": [
            {"Type": "volume", "Name": f"rorch-work-{NAME}", "Destination": WORK_DIR},
            {
                "Type": "bind",
                "Source": "/opt/hostedtoolcache",
                "Destination": "/opt/hostedtoolcache",
            },
            {"Type": "bind", "Source": SOCKET, "Destination": "/var/run/docker.sock"},
            {
                "Type": "bind",
                "Source": f"/run/rorch-docker/{NAME}",
                "Destination": "/run/rorch-docker",
            },
            {"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/x"},
        ],
    }
    runner = runner_from_inspect(NAME, SOCKET, info)
    assert runner is not None
    assert runner.work_volume == f"rorch-work-{NAME}"
    assert runner.image == "sha256:abc"
    assert runner.host_binds == frozenset({("/opt/hostedtoolcache", "/opt/hostedtoolcache")})


def test_a_job_container_wearing_a_runner_name_is_not_a_runner() -> None:
    info = {"Image": "x", "Config": {"Labels": {OWNER_LABEL: "someone"}}, "Mounts": []}
    assert runner_from_inspect(NAME, SOCKET, info) is None
