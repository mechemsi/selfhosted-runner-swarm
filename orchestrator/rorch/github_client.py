# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""GitHub API client for runner management."""

import hashlib
import http.client
import json
import logging
import math
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Self

from rorch.config import DEFAULT_RUNNER_GROUP_ID, MAIN_TRUSTED_LABEL, PoolConfig
from rorch.errors import GitHubRateLimitError
from rorch.protocols import JobInfo, RunnerInfo

log = logging.getLogger(__name__)

MAX_CONDITIONAL_CACHE_ENTRIES = 2048
SECONDARY_RATE_LIMIT_BASE_SECONDS = 60
SECONDARY_RATE_LIMIT_MAX_SECONDS = 900
MUTATION_DELAY_SECONDS = 1.0
DEFAULT_MAX_CONCURRENT_REQUESTS = 8
# Run statuses whose jobs can be waiting for a runner. A run stays "pending" (for example
# behind a concurrency group or while GitHub has not started it yet) while its jobs are
# already "queued" for a self-hosted label; leaving it out stranded those jobs forever.
_ACTIVE_RUN_STATUSES = ("queued", "pending", "in_progress")
_QUEUE_PAGE_SIZE = 50
# GitHub's status-filtered run listings can leave a live run out for hours (cfieds,
# 2026-12-06 and 2026-12-10: 14 jobs queued ~7 h while every listing above came back empty,
# until a newer run's runners happened to take them). The newest runs, listed without a
# status filter, are checked as well; a run that is not completed there gets its jobs read.
_RECENT_RUNS_PATH = "runs?per_page=" + str(_QUEUE_PAGE_SIZE)
# Runs found that way are followed by id until they complete, even once newer runs push them
# off that page. Bounded per repo; the oldest ids go first.
MAX_MISSED_RUNS_PER_REPO = 100
# A followed run whose reads keep failing (deleted, or GitHub down) is given up after this long.
MISSED_RUN_FOLLOW_SECONDS = 24 * 3600.0
_RETRYABLE_READ_STATUS = {408, 500, 502, 503, 504}
# Pools on one repository (CI, heavy, deploy, main lanes) tick together and used to scan it
# once each. A scan response younger than this is reused, so the repo costs one scan per tick
# however many pools serve it; each pool still applies its own label filter.
SHARED_SCAN_SECONDS = 10.0
MAX_SHARED_SCAN_ENTRIES = 512


class _TransientReadError(RuntimeError):
    """A failed GitHub read that can be retried."""


@dataclass(frozen=True)
class ConditionalResponse:
    """Last successful GET response and its GitHub validator."""

    etag: str
    data: Any


@dataclass(frozen=True)
class QueueScan:
    """Queued jobs found, and GitHub requests that failed while looking (`queued` is a floor)."""

    queued: int = 0
    failed: int = 0
    # Age in seconds of every queued job this pool serves, ignoring queued_min_age.
    ages: tuple[float, ...] = ()

    def __add__(self, other: Self) -> Self:
        return type(self)(
            self.queued + other.queued, self.failed + other.failed, self.ages + other.ages
        )


def _job_info(job: dict[str, Any], run: dict[str, Any], repo: str) -> JobInfo:
    """Map one GitHub jobs-API entry onto JobInfo."""
    return JobInfo(
        job_id=int(job.get("id", 0)),
        repo=repo,
        # `name` is the run's display name; workflow_name is the file's name and
        # is the more stable label when a run sets a custom run-name.
        workflow=str(run.get("workflow_name") or run.get("name") or run.get("display_title") or ""),
        job_name=str(job.get("name", "")),
        runner=str(job.get("runner_name") or ""),
        status=str(job.get("status", "")),
        conclusion=str(job.get("conclusion") or ""),
        url=str(job.get("html_url") or ""),
        started_at=str(job.get("started_at") or ""),
        completed_at=str(job.get("completed_at") or ""),
    )


class GitHubClient:
    """Handles all GitHub REST API communication for runner orchestration."""

    API_BASE = "https://api.github.com"
    API_VERSION = "2022-11-28"
    TIMEOUT = 10
    REPO_PAGE_SIZE = 100

    def __init__(
        self,
        rate_limit_reserve: int = 100,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        max_concurrent_requests: int = DEFAULT_MAX_CONCURRENT_REQUESTS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._rate_limit_reserve = rate_limit_reserve
        self._wall_clock = wall_clock
        self._monotonic = monotonic
        self._sleep = sleep
        # Bounds requests in flight across every pool and thread. It used to be
        # one lock held across the whole HTTP round trip, which serialised every
        # pool's scan behind every other pool's: repo_check_workers and parallel
        # pool ticks bought nothing, because each request waited for the last.
        self._request_slots = threading.BoundedSemaphore(max(1, max_concurrent_requests))
        # Guards the caches and rate-limit bookkeeping below. Held only for
        # dictionary work, never across network I/O.
        self._state_lock = threading.Lock()
        # Mutations stay strictly serial and paced, as GitHub asks.
        self._mutation_lock = threading.Lock()
        self._blocked_until: dict[bytes, float] = {}
        self._secondary_failures: dict[bytes, int] = {}
        self._conditional_cache: OrderedDict[tuple[bytes, str], ConditionalResponse] = OrderedDict()
        self._shared_scans: dict[tuple[bytes, str], tuple[float, Any]] = {}
        self._shared_scan_locks: dict[tuple[bytes, str], threading.Lock] = {}
        # (token, listing path) -> {run id: monotonic time it was first missed}
        self._missed_runs: dict[tuple[bytes, str], dict[int, float]] = {}
        self._last_mutation_at = 0.0
        self._last_remaining: int | None = None
        self._last_reset_at: float | None = None
        # Highest retry_at across tokens, so the dashboard can report a
        # cooldown without iterating _blocked_until while a request mutates it.
        self._blocked_until_any = 0.0

    def _request(
        self,
        pat: str,
        path: str,
        method: str = "GET",
        *,
        body: dict[str, object] | None = None,
        api_version: str | None = None,
    ) -> Any | None:
        token_key = hashlib.sha256(pat.encode()).digest()
        cache_key = (token_key, path)

        with self._state_lock:
            self._raise_if_blocked(token_key, self._wall_clock())
            cached = self._conditional_cache.get(cache_key) if method == "GET" else None

        with self._request_slots:
            self._pace_mutation(method)

            url = f"{self.API_BASE}{path}"
            req = urllib.request.Request(url, method=method)
            req.add_header("Authorization", f"Bearer {pat}")
            req.add_header("Accept", "application/vnd.github+json")
            req.add_header("X-GitHub-Api-Version", api_version or self.API_VERSION)
            req.add_header("User-Agent", "rorch-runner-orchestrator")
            if body is not None:
                req.data = json.dumps(body).encode()
                req.add_header("Content-Type", "application/json")
            if cached is not None:
                req.add_header("If-None-Match", cached.etag)

            try:
                with urllib.request.urlopen(req, timeout=self.TIMEOUT) as resp:
                    headers = resp.headers
                    status = resp.status
                    response_body = resp.read() if method != "DELETE" else b""
                with self._state_lock:
                    self._update_rate_limit(token_key, headers)
                    self._secondary_failures.pop(token_key, None)
                    if method == "DELETE":
                        return status == 204
                    data = json.loads(response_body)
                    self._cache_conditional_response(cache_key, headers.get("ETag"), data)
                    return data
            except urllib.error.HTTPError as error:
                if error.code == 304 and cached is not None:
                    with self._state_lock:
                        self._update_rate_limit(token_key, error.headers)
                        self._secondary_failures.pop(token_key, None)
                        if cache_key in self._conditional_cache:
                            self._conditional_cache.move_to_end(cache_key)
                    return cached.data

                text = error.read().decode(errors="replace")
                if self._is_rate_limit_error(error, text):
                    with self._state_lock:
                        retry_at, reason = self._rate_limit_retry(token_key, error, text)
                        self._block_token(token_key, retry_at, reason)
                    raise GitHubRateLimitError(retry_at, reason) from error
                if method == "GET" and error.code in _RETRYABLE_READ_STATUS:
                    raise _TransientReadError(f"HTTP {error.code}: {text[:200]}") from error

                log.error(
                    "GitHub API %s %d: %s — %s",
                    method,
                    error.code,
                    path,
                    text[:200],
                )
                return None
            except GitHubRateLimitError:
                raise
            except Exception as error:
                if method == "GET" and isinstance(
                    error,
                    (
                        urllib.error.URLError,
                        TimeoutError,
                        ConnectionError,
                        http.client.IncompleteRead,
                    ),
                ):
                    raise _TransientReadError(str(error) or type(error).__name__) from error
                log.error("GitHub %s request failed: %s", method, error)
                return None

    def _raise_if_blocked(self, token_key: bytes, now: float) -> None:
        blocked_until = self._blocked_until.get(token_key, 0.0)
        if blocked_until <= now:
            self._blocked_until.pop(token_key, None)
            return
        raise GitHubRateLimitError(blocked_until, "GitHub API cooldown is active")

    def _pace_mutation(self, method: str) -> None:
        if method not in {"POST", "PATCH", "PUT", "DELETE"}:
            return
        with self._mutation_lock:
            delay = MUTATION_DELAY_SECONDS - (self._wall_clock() - self._last_mutation_at)
            if delay > 0:
                self._sleep(delay)
            self._last_mutation_at = self._wall_clock()

    def rate_limit_status(self) -> dict[str, Any]:
        """Last-seen API budget, for the dashboard. Read-only, makes no API call.

        Read under `_state_lock` so `remaining` and `reset_at` come from the
        same response: the API serves requests on several threads while pool
        ticks update these. The lock only ever guards dictionary work, never
        network I/O, so a dashboard refresh does not wait on a GitHub request.
        """
        with self._state_lock:
            remaining = self._last_remaining
            reset_at = self._last_reset_at
            blocked_until = self._blocked_until_any
        return {
            "remaining": remaining,
            "reset_at": reset_at,
            "reserve": self._rate_limit_reserve,
            "blocked_until": blocked_until if blocked_until > self._wall_clock() else 0.0,
        }

    def _update_rate_limit(self, token_key: bytes, headers: Any) -> None:
        remaining = self._parse_int_header(headers, "X-RateLimit-Remaining")
        reset_at = self._parse_int_header(headers, "X-RateLimit-Reset")
        if remaining is not None:
            self._last_remaining = remaining
        if reset_at is not None:
            self._last_reset_at = float(reset_at)
        if (
            remaining is not None
            and remaining <= self._rate_limit_reserve
            and reset_at is not None
            and reset_at > self._wall_clock()
        ):
            retry_at = float(reset_at + 1)
            reason = f"GitHub API reserve reached ({remaining} remaining)"
            self._block_token(
                token_key,
                retry_at,
                reason,
            )
            raise GitHubRateLimitError(retry_at, reason)

    def _rate_limit_retry(
        self,
        token_key: bytes,
        error: urllib.error.HTTPError,
        body: str,
    ) -> tuple[float, str]:
        now = self._wall_clock()
        retry_after = self._parse_int_header(error.headers, "Retry-After")
        reset_at = self._parse_int_header(error.headers, "X-RateLimit-Reset")
        remaining = self._parse_int_header(error.headers, "X-RateLimit-Remaining")

        if retry_after is not None:
            return now + retry_after, f"GitHub requested retry after {retry_after}s"
        if remaining == 0 and reset_at is not None:
            return float(reset_at + 1), f"GitHub primary rate limit exhausted: {body[:120]}"

        failures = self._secondary_failures.get(token_key, 0) + 1
        self._secondary_failures[token_key] = failures
        delay = min(
            SECONDARY_RATE_LIMIT_BASE_SECONDS * (2 ** (failures - 1)),
            SECONDARY_RATE_LIMIT_MAX_SECONDS,
        )
        return now + delay, f"GitHub secondary rate limit; backing off {delay}s"

    @staticmethod
    def _is_rate_limit_error(error: urllib.error.HTTPError, body: str) -> bool:
        remaining = error.headers.get("X-RateLimit-Remaining")
        return (
            error.code == 429
            or remaining == "0"
            or "rate limit" in body.lower()
            or error.headers.get("Retry-After") is not None
        )

    def _block_token(self, token_key: bytes, retry_at: float, reason: str) -> None:
        previous = self._blocked_until.get(token_key, 0.0)
        self._blocked_until[token_key] = max(previous, retry_at)
        self._blocked_until_any = max(self._blocked_until_any, retry_at)
        if retry_at > previous:
            wait_seconds = max(1, int(retry_at - self._wall_clock()))
            log.warning("%s; pausing GitHub requests for %ds", reason, wait_seconds)

    def _cache_conditional_response(
        self,
        cache_key: tuple[bytes, str],
        etag: str | None,
        data: Any,
    ) -> None:
        if not etag:
            self._conditional_cache.pop(cache_key, None)
            return
        self._conditional_cache[cache_key] = ConditionalResponse(etag=etag, data=data)
        self._conditional_cache.move_to_end(cache_key)
        while len(self._conditional_cache) > MAX_CONDITIONAL_CACHE_ENTRIES:
            self._conditional_cache.popitem(last=False)

    @staticmethod
    def _parse_int_header(headers: Any, name: str) -> int | None:
        value = headers.get(name)
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _get(self, pat: str, path: str, *, api_version: str | None = None) -> Any | None:
        for delay in (1.0, 2.0, None):
            try:
                return self._request(pat, path, "GET", api_version=api_version)
            except _TransientReadError as error:
                if delay is None:
                    log.error("GitHub GET %s failed after retries: %s", path, error)
                    return None
                log.warning("GitHub GET %s failed, retrying in %gs: %s", path, delay, error)
                self._sleep(delay)

    def _get_shared(self, pat: str, path: str) -> Any | None:
        """GET a scan response, reusing one fetched under SHARED_SCAN_SECONDS ago.

        One lock per path makes it single-flight: a second pool asking while the first is
        fetching waits for that answer instead of sending the same request. Failures are
        not kept, so the next pool retries.
        """
        key = (hashlib.sha256(pat.encode()).digest(), path)
        with self._state_lock:
            lock = self._shared_scan_locks.setdefault(key, threading.Lock())
        with lock:
            now = self._monotonic()
            with self._state_lock:
                hit = self._shared_scans.get(key)
            if hit is not None and now - hit[0] < SHARED_SCAN_SECONDS:
                return hit[1]
            data = self._get(pat, path)
            if data is not None:
                with self._state_lock:
                    self._shared_scans[key] = (now, data)
                    if len(self._shared_scans) > MAX_SHARED_SCAN_ENTRIES:
                        self._drop_stale_scans(now)
            return data

    def _drop_stale_scans(self, now: float) -> None:
        """Forget expired scans (run ids keep changing, so the keys would pile up)."""
        stale = [k for k, (at, _) in self._shared_scans.items() if now - at >= SHARED_SCAN_SECONDS]
        for key in stale:
            del self._shared_scans[key]
            self._shared_scan_locks.pop(key, None)

    def _delete(self, pat: str, path: str) -> bool | None:
        return self._request(pat, path, "DELETE")

    def list_repositories(self, pool: PoolConfig) -> list[str] | None:
        """List accessible, active repositories owned by a personal account."""
        repositories: set[str] = set()
        skipped_public: set[str] = set()
        excluded: set[str] = set()
        page = 1

        while True:
            data = self._get(
                pool.pat,
                f"/user/repos?affiliation=owner&visibility=all&per_page={self.REPO_PAGE_SIZE}&page={page}",
            )
            if not isinstance(data, list):
                return None

            for repo in data:
                owner = repo.get("owner", {}).get("login", "")
                name = repo.get("name", "")
                if owner.lower() != pool.owner.lower() or not name:
                    continue
                if repo.get("archived") or repo.get("disabled"):
                    continue
                # A self-hosted runner on a public repo is code execution for
                # anyone who can open a fork PR, on the host holding the Docker
                # socket. Skipped unless the pool explicitly opts in.
                if not repo.get("private", True) and not pool.include_public_repos:
                    skipped_public.add(name)
                    continue
                if pool.excludes_repo(name):
                    excluded.add(name)
                    continue
                repositories.add(name)

            if len(data) < self.REPO_PAGE_SIZE:
                break
            page += 1

        if skipped_public:
            log.info(
                "[%s] Skipping %d public repositor%s (set include_public_repos to override): %s",
                pool.name,
                len(skipped_public),
                "y" if len(skipped_public) == 1 else "ies",
                ", ".join(sorted(skipped_public)),
            )
        if excluded:
            log.info(
                "[%s] Excluded %d repositor%s by exclude_repos: %s",
                pool.name,
                len(excluded),
                "y" if len(excluded) == 1 else "ies",
                ", ".join(sorted(excluded)),
            )
        return sorted(repositories)

    def is_public_repo(self, pool: PoolConfig) -> bool | None:
        """Whether a repo-level pool points at a public repository.

        None when it cannot be determined (API error), so callers can stay
        quiet rather than warn on a transient failure.
        """
        if not pool.repo:
            return None
        data = self._get(pool.pat, f"/repos/{pool.owner}/{pool.repo}")
        if not isinstance(data, dict) or "private" not in data:
            return None
        return not data["private"]

    def get_queued_count(self, pool: PoolConfig, jobs: list[JobInfo] | None = None) -> int:
        """Count all queued jobs for a pool (single repo or entire org).

        Pass `jobs` to also collect the running/finished jobs seen on the way. A request that fails
        makes the count a lower bound rather than aborting it: the scaler only scales up, so acting
        on what was counted still provisions more than skipping the pool would.
        """
        return self._logged_scan(pool, jobs).queued

    def get_queued_ages(self, pool: PoolConfig, jobs: list[JobInfo] | None = None) -> list[float]:
        """Ages of every queued job the pool serves, for federated scaling (one scan, same cost)."""
        return list(self._logged_scan(pool, jobs).ages)

    def _logged_scan(self, pool: PoolConfig, jobs: list[JobInfo] | None) -> QueueScan:
        scan = self._scan_queue(pool, jobs)
        if scan.failed:
            log.warning(
                "[%s] Queue scan incomplete: %d GitHub request(s) failed; "
                "queued=%d is a lower bound",
                pool.name,
                scan.failed,
                scan.queued,
            )
        return scan

    def _scan_queue(self, pool: PoolConfig, jobs: list[JobInfo] | None) -> QueueScan:
        if pool.repo:
            return self._scan_repo(pool, pool.repo, jobs)
        repositories = self._pool_repositories(pool)
        if repositories is None:
            return QueueScan(failed=1)
        scans = (self._scan_repo(pool, repo, jobs) for repo in repositories)
        return sum(scans, QueueScan())

    def _pool_repositories(self, pool: PoolConfig) -> list[str] | None:
        if pool.is_personal_level:
            return self.list_repositories(pool)
        repos = self._get(pool.pat, f"/orgs/{pool.owner}/repos?per_page=100&type=all")
        if not isinstance(repos, list):
            return None
        return [repo["name"] for repo in repos]

    def _scan_repo(self, pool: PoolConfig, repo: str, jobs: list[JobInfo] | None) -> QueueScan:
        """Count jobs waiting for a runner in a single repo.

        When `jobs` is supplied, every non-queued job seen along the way is
        appended to it. That is what powers "which runner ran what" — this walk
        already fetches the full job payload to count the queued ones, so
        recording the rest costs no extra API requests.
        """
        scan = QueueScan()
        seen: set[int] = set()
        runs_path = f"/repos/{pool.owner}/{repo}/actions"
        filters = ""
        if pool.is_main_trusted:
            runs_path += f"/workflows/{pool.main_workflow.rsplit('/', 1)[-1]}"
            filters = "&branch=main&event=push"
        for status in _ACTIVE_RUN_STATUSES:
            path = f"{runs_path}/runs?status={status}&per_page={_QUEUE_PAGE_SIZE}{filters}"
            for run in self._queue_records(pool.pat, path, "workflow_runs"):
                if run is None:
                    scan += QueueScan(failed=1)
                    break
                # A run can change status between two listings; count its jobs once.
                if run["id"] in seen:
                    continue
                seen.add(run["id"])
                scan += self._scan_run(pool, repo, run, jobs)
        return scan + self._scan_recent_runs(
            pool, repo, f"{runs_path}/{_RECENT_RUNS_PATH}{filters}", seen, jobs
        )

    def _scan_recent_runs(
        self,
        pool: PoolConfig,
        repo: str,
        path: str,
        seen: set[int],
        jobs: list[JobInfo] | None,
    ) -> QueueScan:
        """Scan unfinished runs the status-filtered listings missed.

        The newest runs come from one unfiltered page; a run found that way is remembered and
        read by id on later ticks until it completes, so newer runs cannot push it out of sight.
        Pools sharing the listing scan concurrently, so the remembered set only ever receives
        this scan's additions and confirmed completions, never a wholesale replacement.
        """
        data = self._get_shared(pool.pat, path)
        runs = data.get("workflow_runs") if isinstance(data, dict) else None
        scan = QueueScan() if isinstance(runs, list) else QueueScan(failed=1)
        key = (hashlib.sha256(pool.pat.encode()).digest(), path)
        now = self._monotonic()
        with self._state_lock:
            followed = dict(self._missed_runs.get(key, {}))
        added: set[int] = set()
        done: set[int] = set()
        on_page: set[int] = set()
        for run in runs if isinstance(runs, list) else []:
            on_page.add(run["id"])
            if run.get("status") == "completed":
                done.add(run["id"])
            elif run["id"] not in seen:
                seen.add(run["id"])
                added.add(run["id"])
                scan += self._scan_missed_run(pool, repo, run, jobs)
        for run_id in sorted(set(followed) - on_page - seen):
            run = self._get_shared(pool.pat, f"/repos/{pool.owner}/{repo}/actions/runs/{run_id}")
            if isinstance(run, dict) and run.get("status") == "completed":
                done.add(run_id)
            elif isinstance(run, dict):
                seen.add(run_id)
                scan += self._scan_missed_run(pool, repo, run, jobs)
            else:
                # Kept for the next tick: a failed read is not a finished run.
                scan += QueueScan(failed=1)
                if now - followed[run_id] >= MISSED_RUN_FOLLOW_SECONDS:
                    done.add(run_id)
        self._update_missed_runs(key, added, done, now)
        return scan

    def _update_missed_runs(
        self, key: tuple[bytes, str], added: set[int], done: set[int], now: float
    ) -> None:
        with self._state_lock:
            current = self._missed_runs.setdefault(key, {})
            for run_id in added:
                current.setdefault(run_id, now)
            for run_id in done:
                current.pop(run_id, None)
            for run_id in sorted(current)[:-MAX_MISSED_RUNS_PER_REPO]:
                del current[run_id]
            if not current:
                del self._missed_runs[key]

    def _scan_missed_run(
        self, pool: PoolConfig, repo: str, run: dict[str, Any], jobs: list[JobInfo] | None
    ) -> QueueScan:
        found = self._scan_run(pool, repo, run, jobs)
        if found.ages:
            log.info(
                "[%s] %s run %s (%s) has %d queued job(s) but is missing from GitHub's "
                "status listings",
                pool.name,
                repo,
                run["id"],
                run.get("status"),
                len(found.ages),
            )
        return found

    def _scan_run(
        self, pool: PoolConfig, repo: str, run: dict[str, Any], jobs: list[JobInfo] | None
    ) -> QueueScan:
        path = (
            f"/repos/{pool.owner}/{repo}/actions/runs/{run['id']}/jobs"
            f"?filter=latest&per_page={_QUEUE_PAGE_SIZE}"
        )
        ages: list[float] = []
        failed = 0
        for job in self._queue_records(pool.pat, path, "jobs"):
            if job is None:
                failed = 1
                break
            if job.get("status") == "queued":
                # Only jobs this pool's runners can take: a job for another
                # pool's labels (or a GitHub-hosted one) must not start runners
                # here that sit idle, or worse, take a job meant for elsewhere.
                if _serves_queued_job(pool, run, job.get("labels") or []):
                    ages.append(self._age(job))
            elif jobs is not None:
                jobs.append(_job_info(job, run, repo))
        queued = sum(1 for age in ages if not pool.queued_min_age or age >= pool.queued_min_age)
        return QueueScan(queued=queued, failed=failed, ages=tuple(ages))

    def _queue_records(self, pat: str, path: str, key: str) -> Iterator[dict[str, Any] | None]:
        """Yield records in order, with None marking a page that could not be read."""
        page = 1
        while True:
            data = self._get_shared(pat, path if page == 1 else f"{path}&page={page}")
            if not isinstance(data, dict) or not isinstance(records := data.get(key, []), list):
                yield None
                return
            yield from records
            total = data.get("total_count")
            if len(records) < _QUEUE_PAGE_SIZE or (
                isinstance(total, int) and page * _QUEUE_PAGE_SIZE >= total
            ):
                return
            page += 1

    def _age(self, job: dict[str, Any]) -> float:
        """Seconds queued; an unreadable timestamp is infinitely old, so the job counts."""
        try:
            created = datetime.fromisoformat(str(job["created_at"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            return math.inf
        return self._wall_clock() - created.timestamp()

    def list_runners(self, pool: PoolConfig) -> list[RunnerInfo] | None:
        """Fetch runner state once for cleanup and scaling decisions."""
        if pool.is_main_trusted:
            raw_runners = self._list_main_group_runners(pool)
        else:
            data = self._get(pool.pat, pool.api_runners_path)
            raw_runners = data.get("runners") if isinstance(data, dict) else None
        if not isinstance(raw_runners, list):
            return None

        runners: list[RunnerInfo] = []
        for runner in raw_runners:
            if not isinstance(runner, dict):
                continue
            runner_id = runner.get("id")
            name = runner.get("name")
            status = runner.get("status")
            if not isinstance(runner_id, int) or not isinstance(name, str):
                continue
            if not isinstance(status, str):
                status = "unknown"
            runners.append(
                RunnerInfo(
                    id=runner_id,
                    name=name,
                    status=status,
                    busy=runner.get("busy") is True,
                )
            )
        return runners

    def _list_main_group_runners(self, pool: PoolConfig) -> list[object] | None:
        page_size = 100
        path = f"{_main_group_path(pool)}/runners?per_page={page_size}"
        runners: list[object] = []
        page = 1
        while True:
            data = self._get(pool.pat, f"{path}&page={page}")
            if not isinstance(data, dict):
                return None
            entries = data.get("runners")
            total = data.get("total_count")
            if not isinstance(entries, list) or not isinstance(total, int):
                return None
            runners.extend(entries)
            if len(runners) == total:
                return runners
            if len(entries) != page_size or len(runners) > total:
                return None
            page += 1

    def deregister_runner(self, pool: PoolConfig, runner_id: int) -> bool:
        """Delete one runner registration."""
        return self._delete(pool.pat, f"{pool.api_runners_path}/{runner_id}") is True

    def create_main_jit_config(self, pool: PoolConfig, name: str) -> str | None:
        """Require GitHub-side assignment rules before registering a trusted runner."""
        group_path = _main_group_path(pool)
        group = self._get(pool.pat, group_path)
        if not _restricts_main_workflow(group, pool):
            log.error(
                "[%s] GitHub runner group must restrict access to the configured main workflow",
                pool.name,
            )
            return None

        policy = self._get(
            pool.pat,
            f"/orgs/{pool.owner}/actions/policies/{pool.main_actions_policy_id}",
            api_version="2026-03-10",
        )
        if not _restricts_push_events(policy, pool):
            log.error(
                "[%s] GitHub Actions policy must allow only push for the main workflow", pool.name
            )
            return None

        access = self._get(pool.pat, f"{group_path}/repositories")
        if not _restricts_main_repository(access, pool):
            log.error(
                "[%s] GitHub runner group must select only the configured private repo", pool.name
            )
            return None

        data = self._request(
            pool.pat,
            f"{pool.api_runners_path}/generate-jitconfig",
            "POST",
            body={
                "name": name,
                "runner_group_id": pool.main_runner_group_id,
                "labels": [MAIN_TRUSTED_LABEL],
                "work_folder": "_work",
            },
        )
        config = data.get("encoded_jit_config") if isinstance(data, dict) else None
        return config if isinstance(config, str) and config else None

    def create_isolated_jit_config(self, pool: PoolConfig, name: str) -> str | None:
        """Register one single-job runner for an isolated pool; the runner never sees the PAT.

        GitHub adds no default labels to a JIT runner, so all of them are sent.
        """
        data = self._request(
            pool.pat,
            f"{pool.api_runners_path}/generate-jitconfig",
            "POST",
            body={
                "name": name,
                "runner_group_id": DEFAULT_RUNNER_GROUP_ID,
                "labels": sorted(pool.label_set),
                "work_folder": "_work",
            },
        )
        config = data.get("encoded_jit_config") if isinstance(data, dict) else None
        return config if isinstance(config, str) and config else None


def _serves_queued_job(pool: PoolConfig, run: dict[str, Any], labels: list[str]) -> bool:
    if not pool.serves_labels(labels):
        return False
    if not pool.is_main_trusted:
        return True
    return bool(labels) and run.get("event") == "push" and run.get("head_branch") == "main"


def _main_group_path(pool: PoolConfig) -> str:
    return f"/orgs/{pool.owner}/actions/runner-groups/{pool.main_runner_group_id}"


def _restricts_main_workflow(group: object, pool: PoolConfig) -> bool:
    workflow = f"{pool.owner}/{pool.repo}/{pool.main_workflow}@refs/heads/main"
    return (
        isinstance(group, dict)
        and group.get("id") == pool.main_runner_group_id
        and group.get("default") is False
        and group.get("visibility") == "selected"
        and group.get("allows_public_repositories") is False
        and group.get("restricted_to_workflows") is True
        and group.get("selected_workflows") == [workflow]
    )


def _restricts_push_events(policy: object, pool: PoolConfig) -> bool:
    if not isinstance(policy, dict) or policy.get("enforcement") != "active":
        return False
    conditions = policy.get("conditions")
    if not isinstance(conditions, dict) or set(conditions) != {"repository_name", "workflow_path"}:
        return False
    repositories = conditions["repository_name"]
    if not isinstance(repositories, dict) or (
        repositories.get("include") != [pool.repo] or repositories.get("exclude") != []
    ):
        return False
    if conditions["workflow_path"] != {"include": [pool.main_workflow], "exclude": []}:
        return False
    rules = policy.get("rules")
    return (
        isinstance(rules, list)
        and {
            "type": "restrict_action_events",
            "parameters": {"allowed_events": ["push"]},
        }
        in rules
    )


def _restricts_main_repository(access: object, pool: PoolConfig) -> bool:
    if not isinstance(access, dict) or access.get("total_count") != 1:
        return False
    repositories = access.get("repositories")
    if not isinstance(repositories, list) or len(repositories) != 1:
        return False
    repository = repositories[0]
    if not isinstance(repository, dict) or repository.get("private") is not True:
        return False
    full_name = repository.get("full_name")
    return (
        isinstance(full_name, str)
        and full_name.casefold() == f"{pool.owner}/{pool.repo}".casefold()
    )
