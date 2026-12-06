# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""Resolve and force-remove an idle GitHub runner registration."""

import re
import urllib.parse

from rorch.config import PoolConfig
from rorch.github_client import GitHubClient


def drain_github_runner(client: GitHubClient, name: str, pools: list[PoolConfig]) -> bool:
    """Force-remove a registration that was idle at the time of the read.

    The maintenance loop must leave this unwired. GitHub may assign a job
    before the DELETE, and its listener can cancel the job after deregistration.
    """
    pool = _drain_pool(name, pools)
    if pool is None:
        return False
    if pool.is_main_trusted:
        runners = client._list_main_group_runners(pool)
    else:
        query = urllib.parse.urlencode({"name": name})
        data = client._get(pool.pat, f"{pool.api_runners_path}?{query}")
        runners = data.get("runners") if isinstance(data, dict) else None
    if not isinstance(runners, list):
        return False
    matches = [r for r in runners if isinstance(r, dict) and r.get("name") == name]
    if len(matches) != 1 or matches[0].get("busy") is not False:
        return False
    runner_id = matches[0].get("id")
    return type(runner_id) is int and runner_id > 0 and client.deregister_runner(pool, runner_id)


def _drain_pool(name: str, pools: list[PoolConfig]) -> PoolConfig | None:
    prefix, _, suffix = name.rpartition("-")
    if not re.fullmatch(r"[a-f0-9]{8}", suffix):
        return None

    matches: list[PoolConfig] = []
    for pool in pools:
        if pool.is_gitea:
            continue
        if pool.is_personal_level:
            parent_prefix = f"{pool.container_prefix}-"
            repo = prefix.removeprefix(parent_prefix)
            if (
                repo != prefix
                and re.fullmatch(r"[\w.-]+", repo, re.ASCII)
                and repo not in {".", ".."}
            ):
                matches.append(pool.for_repository(repo))
        elif pool.container_prefix == prefix:
            matches.append(pool)
    return matches[0] if len(matches) == 1 else None
