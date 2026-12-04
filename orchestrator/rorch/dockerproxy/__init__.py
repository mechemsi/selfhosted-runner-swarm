# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""Docker access proxy: one filtered Docker socket per runner container.

A runner on a `docker_proxy: true` pool gets this proxy's socket instead of the
host's /var/run/docker.sock. The socket it connects to tells the proxy which
runner is calling; everything that runner creates is stamped with an owner
label, and every call on an existing container, exec, network or volume must
name one it owns. Host-level options (privileged, host namespaces, devices,
host bind mounts, extra capabilities) are refused outright. See policy.py.
"""
