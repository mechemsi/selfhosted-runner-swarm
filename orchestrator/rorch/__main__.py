# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""Entry point for the orchestrator: python -m rorch"""

import logging
import os
import signal
import threading
from dataclasses import dataclass
from functools import partial
from types import FrameType

from rorch import hostmetrics, server
from rorch.aged_runners import DrainingDockerClient
from rorch.config import (
    PoolConfig,
    load_ci_container_max_age,
    load_ci_container_patterns,
    load_config,
    load_federation,
    load_max_runner_lifetime,
    load_max_total_runners,
    validate_pools,
)
from rorch.docker_client import ORCHESTRATOR_CONTAINER
from rorch.errors import DockerInventoryError
from rorch.federation import Federation, build_snapshot, create_peer_app
from rorch.gitea_client import ForgeClients
from rorch.github_client import DEFAULT_MAX_CONCURRENT_REQUESTS, GitHubClient
from rorch.github_drain import drain_github_runner
from rorch.lanes import TickLanes
from rorch.resolver import ConfigResolver, EffectiveConfig
from rorch.scaler import GLOBAL_CONTAINER_PREFIX, PoolScaler
from rorch.store import Store, open_store
from rorch.trusted_runner_client import TrustedRunnerClient
from rorch.version import get_version

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

DEFAULT_DB_PATH = "/app/data/rorch.db"
DEFAULT_POOL_TICK_WORKERS = 8
CLEANUP_LANE = "cleanup"
HOUSEKEEPING_LANE = "housekeeping"


@dataclass(frozen=True)
class Runtime:
    """What main() wires together once at startup and every tick reuses."""

    pools: list[PoolConfig]
    poll: int
    prune_every: int
    retention_days: int
    rate_limit_reserve: int
    github_concurrency: int
    pool_tick_workers: int
    max_total_runners: int
    max_runner_lifetime: int
    ci_container_max_age: int
    ci_container_patterns: tuple[str, ...]
    store: Store | None
    resolver: ConfigResolver
    github: GitHubClient
    forge: ForgeClients
    docker: DrainingDockerClient
    scaler: PoolScaler
    federation: Federation | None = None


def main(stop: threading.Event | None = None) -> None:
    """Run until `stop` is set; by default that is SIGTERM (docker stop) or SIGINT."""
    if stop is None:
        stop = threading.Event()
        _stop_on_signals(stop)
    runtime = _build_runtime()
    _log_banner(runtime)
    api = _start_dashboard(runtime)
    peer_api = _start_peer_listener(runtime)

    # Build ahead of demand: doing it on the first spawn stalls a queued job.
    for image in {p.runner_image for p in runtime.pools}:
        runtime.docker.ensure_image(image)

    # Pools tick on their own lanes and the loop never waits for them, so a
    # slow pool delays only itself. Cleanup and housekeeping get a separate
    # executor so busy pools cannot starve them, nor they the pools.
    pool_lanes = TickLanes(runtime.pool_tick_workers, name="pool-tick")
    maintenance = TickLanes(2, name="maintenance")
    tick_count = 0
    try:
        while not stop.is_set():
            _tick(runtime, pool_lanes, maintenance)
            tick_count += 1
            if tick_count % runtime.prune_every == 0:
                maintenance.submit(HOUSEKEEPING_LANE, lambda: _housekeeping(runtime))
            stop.wait(runtime.poll)
    finally:
        if peer_api is not None:
            peer_api.stop()
        _shut_down(api, pool_lanes, maintenance)


def _stop_on_signals(stop: threading.Event) -> None:
    """Turn SIGTERM and SIGINT into a clean stop.

    The orchestrator is PID 1 in its container, and the kernel drops signals a
    PID 1 has no handler for. Without this, `docker stop` sat out its whole
    timeout and then SIGKILLed the process mid-tick.
    """

    def request_stop(signum: int, _frame: FrameType | None) -> None:
        if not stop.is_set():
            log.info("Received %s, shutting down", signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)


def _shut_down(api: server.ApiServer | None, pool_lanes: TickLanes, maintenance: TickLanes) -> None:
    """Stop serving, then wait for ticks already started.

    The loop submits nothing once stopped, so this is at most one round of
    work. A tick talking to GitHub or Docker cannot be interrupted; Docker's
    stop timeout is the backstop for one that hangs.
    """
    if api is not None:
        api.stop()
    pool_lanes.shutdown()
    maintenance.shutdown()
    log.info("Orchestrator stopped")


def _build_runtime() -> Runtime:
    poll = int(os.environ.get("POLL_INTERVAL", "15"))
    pools = load_config()
    validate_pools(pools)
    max_total_runners = load_max_total_runners()
    max_runner_lifetime = load_max_runner_lifetime()
    retention_days = int(os.environ.get("HISTORY_RETENTION_DAYS", "14"))

    store = None if os.environ.get("RORCH_DB", "").lower() == "off" else open_store(_db_url())
    resolver = ConfigResolver(pools, max_total_runners, max_runner_lifetime, store)

    rate_limit_reserve = max(0, int(os.environ.get("GITHUB_RATE_LIMIT_RESERVE", "100")))
    github_concurrency = _bounded_env(
        "GITHUB_MAX_CONCURRENT_REQUESTS", DEFAULT_MAX_CONCURRENT_REQUESTS, 1, 32
    )
    github = TrustedRunnerClient(
        rate_limit_reserve=rate_limit_reserve, max_concurrent_requests=github_concurrency
    )
    forge = ForgeClients(github, max_concurrent_requests=github_concurrency)
    docker = DrainingDockerClient(
        store=store,
        registration_token=forge.registration_token,
        main_jit_config=github.create_main_jit_config,
    )
    scaler = PoolScaler(forge, docker, max_total_runners=max_total_runners, store=store)
    scaler.federation = _build_federation()
    return Runtime(
        pools=pools,
        poll=poll,
        prune_every=max(1, 900 // poll),  # ~every 15 minutes
        retention_days=retention_days,
        rate_limit_reserve=rate_limit_reserve,
        github_concurrency=github_concurrency,
        # Default: a worker per configured pool (at least 8), so no pool waits for another.
        pool_tick_workers=_bounded_env(
            "POOL_TICK_WORKERS", max(DEFAULT_POOL_TICK_WORKERS, len(pools)), 1, 64
        ),
        max_total_runners=max_total_runners,
        max_runner_lifetime=max_runner_lifetime,
        ci_container_max_age=load_ci_container_max_age(),
        ci_container_patterns=load_ci_container_patterns(),
        store=store,
        resolver=resolver,
        github=github,
        forge=forge,
        docker=docker,
        scaler=scaler,
        federation=scaler.federation,
    )


def _build_federation() -> Federation | None:
    """None unless peers or a peer token are configured. A bad block disables it, never exits."""
    config, errors = load_federation()
    token = os.environ.get("RORCH_PEER_TOKEN", "").strip()
    for error in errors:
        log.error("%s; federation disabled", error)
    if config.peers and not token:
        log.error("federation peers configured but RORCH_PEER_TOKEN is empty; federation disabled")
        return None
    if not config.peers and not token:
        return None
    log.info(
        "Federation: scaling %s, peers %s, max temp %.0f C",
        "ON" if config.enabled else "off",
        ", ".join(p.name for p in config.peers) or "none",
        config.max_temp_c,
    )
    return Federation(config, token)


def _start_peer_listener(runtime: Runtime) -> server.ApiServer | None:
    """Read-only snapshot for peers, on its own port; only with a token."""
    federation = runtime.federation
    if federation is None or not federation.token:
        return None
    port = int(os.environ.get("RORCH_PEER_PORT", "8081"))
    peer_api = server.ApiServer(
        create_peer_app(federation), os.environ.get("RORCH_PEER_HOST", "0.0.0.0"), port
    )
    peer_api.start()
    log.info("Peer snapshot listening on port %d", peer_api.port)
    return peer_api


def _refresh_federation(runtime: Runtime, effective: EffectiveConfig) -> None:
    federation = runtime.federation
    if federation is None:
        return
    counts = runtime.scaler.pool_counts()
    pools = {
        p.name: counts[p.name]
        for p in effective.pools
        if not p.is_personal_level and p.name in counts
    }
    global_free = None
    if effective.max_total_runners:
        try:
            running = len(runtime.docker.running_containers(GLOBAL_CONTAINER_PREFIX))
        except DockerInventoryError as error:
            log.warning("Withdrawing local federation capacity: %s", error)
            global_free = 0
            # Peers also count idle runners, so withdraw the cached pool counts.
            pools.clear()
        else:
            global_free = max(0, effective.max_total_runners - running)
    instance = next((p.instance for p in runtime.pools), "")
    federation.refresh(
        build_snapshot(instance, get_version(), hostmetrics.read(), pools, global_free)
    )


def _log_banner(runtime: Runtime) -> None:
    log.info("=" * 60)
    log.info("GitHub Runner Orchestrator v%s  —  multi-pool", get_version())
    for pool in runtime.pools:
        _log_pool(pool)
    log.info("Poll interval: %ds  (image prune every %d ticks)", runtime.poll, runtime.prune_every)
    log.info("GitHub API reserve: %d requests", runtime.rate_limit_reserve)
    log.info(
        "Concurrency: %d pool ticks, %d GitHub requests in flight",
        runtime.pool_tick_workers,
        runtime.github_concurrency,
    )
    if len(runtime.pools) > runtime.pool_tick_workers:
        log.warning(
            "%d pools but POOL_TICK_WORKERS=%d: some pools will wait for a free worker",
            len(runtime.pools),
            runtime.pool_tick_workers,
        )
    log.info(
        "Global runner cap: %s",
        runtime.max_total_runners if runtime.max_total_runners else "unlimited",
    )
    log.info(
        "Max runner lifetime: %s",
        f"{runtime.max_runner_lifetime}m" if runtime.max_runner_lifetime else "disabled",
    )
    log.info(
        "Leftover CI container reaper: %s",
        f"{runtime.ci_container_max_age}m" if runtime.ci_container_max_age else "disabled",
    )
    log.info("State store: %s", "enabled" if runtime.store else "disabled (config.yml only)")
    _warn_public_repo_pools(runtime.pools, runtime.forge)
    log.info("=" * 60)


def _log_pool(pool: PoolConfig) -> None:
    log.info(
        "  [%s]  %s  max=%d  min_idle=%d  (%s)",
        pool.name,
        pool.display,
        pool.max_runners,
        pool.min_idle,
        _pool_scope(pool),
    )
    # Never any part of the token: 20 characters was half of a 40-character ghp_ PAT, in plain logs.
    log.info("    PAT: %s", "SET" if pool.pat else "MISSING")


def _pool_scope(pool: PoolConfig) -> str:
    if pool.is_personal_level:
        return "personal all-repositories"
    return "org-level" if pool.is_org_level else "repo-level"


def _start_dashboard(runtime: Runtime) -> server.ApiServer | None:
    if runtime.store is None:
        return None
    return server.start(
        server.Deps(
            store=runtime.store,
            resolver=runtime.resolver,
            docker=runtime.docker,
            rate_limit_status=runtime.github.rate_limit_status,
            token=server.resolve_token(runtime.store),
            readonly_token=server.resolve_readonly_token(),
            host_state=lambda: _host_state(runtime),
        ),
        host=os.environ.get("RORCH_API_HOST", "127.0.0.1"),
        port=int(os.environ.get("RORCH_API_PORT", "8080")),
    )


def _host_state(runtime: Runtime) -> dict[str, object]:
    federation = runtime.federation
    own = federation.own() if federation else None
    host = own["host"] if own else hostmetrics.read().as_dict()
    return {"host": host, "federation": federation.status() if federation else None}


def _tick(runtime: Runtime, pool_lanes: TickLanes, maintenance: TickLanes) -> None:
    """Start whatever is due and return at once; only peer fetches (bounded timeout) wait."""
    effective = runtime.resolver.resolve()
    try:
        _refresh_federation(runtime, effective)
    except Exception:
        log.error("Federation refresh failed", exc_info=True)
    runtime.scaler.max_total_runners = effective.max_total_runners

    if effective.paused:
        log.info("All provisioning paused — skipping tick")
    else:
        _submit_pool_ticks(runtime.scaler, effective, pool_lanes)

    maintenance.submit(CLEANUP_LANE, lambda: _cleanup(runtime, effective))


def _submit_pool_ticks(scaler: PoolScaler, effective: EffectiveConfig, lanes: TickLanes) -> None:
    """Give every pool a tick on its own lane.

    Pools not yet due return from `scaler.tick` immediately (github_poll_interval),
    so submitting each one every loop is cheap. A pool whose previous tick is
    still running is skipped, never ticked twice at once. One pool's failure
    (a bad PAT, a GitHub outage for that owner) is logged by its lane and cannot
    starve the rest.
    """
    for pool in effective.pools:
        state = effective.state_for(pool.name)
        lanes.submit(pool.name, lambda pool=pool, state=state: scaler.tick(pool, state))
    lanes.forget_except({pool.name for pool in effective.pools})


def _cleanup(runtime: Runtime, effective: EffectiveConfig) -> None:
    try:
        runtime.docker.cleanup_aged(
            GLOBAL_CONTAINER_PREFIX,
            effective.max_runner_lifetime,
            exclude=frozenset({ORCHESTRATOR_CONTAINER}) | effective.protected,
            drain_github=partial(drain_github_runner, runtime.github, pools=effective.pools),
        )
    except Exception:
        log.error("Aged-runner cleanup failed", exc_info=True)

    # Every tick, not housekeeping: ~30 leaked job networks exhaust Docker's
    # address pools, and that can happen well inside one housekeeping interval.
    try:
        runtime.docker.prune_networks()
    except Exception:
        log.error("Network prune failed", exc_info=True)


def _housekeeping(runtime: Runtime) -> None:
    try:
        runtime.docker.cleanup_ci_containers(
            runtime.ci_container_max_age, runtime.ci_container_patterns
        )
    except Exception:
        log.error("Leftover CI container cleanup failed", exc_info=True)
    try:
        runtime.docker.prune_images()
        runtime.docker.prune_build_cache()
        runtime.docker.prune_volumes()
    except Exception:
        log.error("Docker prune failed", exc_info=True)
    if runtime.store is None:
        return
    try:
        runtime.store.prune(runtime.retention_days)
        runtime.store.prune_idempotency()
    except Exception:
        log.error("History prune failed", exc_info=True)


def _warn_public_repo_pools(pools: list, forge: ForgeClients) -> None:
    """Flag repo-level pools aimed at public repositories.

    `include_public_repos` only filters pools that *discover* repositories. A
    pool naming a repo explicitly bypasses it, which is exactly how a public
    repo keeps its self-hosted runners after the discovery filter was added.

    A warning rather than a refusal: this must never stop a running deployment
    from starting.
    """
    public = [p for p in pools if p.repo and forge.is_public_repo(p) is True]
    if not public:
        return
    for pool in public:
        log.warning(
            "Pool '%s' targets the PUBLIC repository %s. A fork PR there picks its own "
            "runs-on labels, so anyone who can open a PR can run code on this host — "
            "which owns the Docker socket and every PAT in this config. Remove the pool "
            "unless you accept that.",
            pool.name,
            pool.display,
        )


def _bounded_env(name: str, default: int, low: int, high: int) -> int:
    """An integer setting clamped to [low, high]; a bad value falls back to the default."""
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        log.warning("%s=%r is not an integer; using %d", name, raw, default)
        value = default
    return min(high, max(low, value))


def _db_url() -> str:
    """Where state lives: a MariaDB URL, or a SQLite file path.

    RORCH_DB_URL wins (e.g. mysql://rorch:pw@mariadb:3306/rorch). Otherwise the
    historical SQLite path is used, so an existing install keeps working
    untouched after an upgrade.
    """
    url = os.environ.get("RORCH_DB_URL", "").strip()
    if url:
        return url
    configured = os.environ.get("RORCH_DB_PATH")
    if configured:
        return configured
    return DEFAULT_DB_PATH if os.path.isdir("/app") else "rorch.db"


if __name__ == "__main__":
    main()
