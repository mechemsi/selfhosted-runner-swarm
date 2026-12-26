# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""Tests for GitHub API repository discovery."""

import io
import json
import threading
import time
import urllib.error
from dataclasses import replace
from datetime import UTC, datetime
from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest

from rorch.config import PoolConfig
from rorch.errors import GitHubRateLimitError
from rorch.github_client import GitHubClient
from rorch.github_drain import drain_github_runner
from rorch.protocols import JobInfo, RunnerInfo


def _repo(name: str, owner: str = "test-user", **overrides: object) -> dict[str, object]:
    repo: dict[str, object] = {
        "name": name,
        "owner": {"login": owner},
        "archived": False,
        "disabled": False,
    }
    repo.update(overrides)
    return repo


class TestListRepositories:
    def test_returns_none_when_discovery_request_fails(self) -> None:
        client = GitHubClient()
        client._get = MagicMock(return_value=None)  # type: ignore[method-assign]
        pool = PoolConfig(
            name="personal",
            pat="token",
            owner="test-user",
            scope="personal",
        )

        assert client.list_repositories(pool) is None

    def test_returns_only_active_repositories_owned_by_account(self) -> None:
        client = GitHubClient()
        client._get = MagicMock(  # type: ignore[method-assign]
            return_value=[
                _repo("zeta"),
                _repo("alpha"),
                _repo("archived", archived=True),
                _repo("disabled", disabled=True),
                _repo("someone-elses", owner="another-user"),
            ]
        )
        pool = PoolConfig(
            name="personal",
            pat="token",
            owner="Test-User",
            scope="personal",
        )

        repositories = client.list_repositories(pool)

        assert repositories == ["alpha", "zeta"]
        client._get.assert_called_once_with(  # type: ignore[attr-defined]
            "token",
            "/user/repos?affiliation=owner&visibility=all&per_page=100&page=1",
        )

    def test_paginates_until_github_returns_less_than_one_page(self) -> None:
        client = GitHubClient()
        first_page = [_repo(f"repo-{index}") for index in range(100)]
        client._get = MagicMock(  # type: ignore[method-assign]
            side_effect=[first_page, [_repo("last-repo")]]
        )
        pool = PoolConfig(
            name="personal",
            pat="token",
            owner="test-user",
            scope="personal",
        )

        repositories = client.list_repositories(pool)

        assert len(repositories) == 101
        assert "last-repo" in repositories
        assert client._get.call_count == 2  # type: ignore[attr-defined]


class TestRunnerOperations:
    def test_lists_typed_runner_snapshot(self) -> None:
        client = GitHubClient()
        client._get = MagicMock(  # type: ignore[method-assign]
            return_value={
                "runners": [
                    {"id": 1, "name": "idle", "status": "online", "busy": False},
                    {"id": 2, "name": "busy", "status": "online", "busy": True},
                ]
            }
        )
        pool = PoolConfig(name="repo", pat="token", owner="owner", repo="project")

        runners = client.list_runners(pool)

        assert runners == [
            RunnerInfo(id=1, name="idle", status="online", busy=False),
            RunnerInfo(id=2, name="busy", status="online", busy=True),
        ]

    def test_deregisters_one_runner(self) -> None:
        client = GitHubClient()
        client._delete = MagicMock(return_value=True)  # type: ignore[method-assign]
        pool = PoolConfig(name="repo", pat="token", owner="owner", repo="project")

        assert client.deregister_runner(pool, 42)
        client._delete.assert_called_once_with(  # type: ignore[attr-defined]
            "token", "/repos/owner/project/actions/runners/42"
        )


def _response(data: bytes, headers: dict[str, str], status: int = 200) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value = response
    response.status = status
    response.headers = headers
    response.read.return_value = data
    return response


class TestDrainRunner:
    @staticmethod
    def _runner(name: str, busy: bool | None = False) -> MagicMock:
        data = {"runners": [{"id": 42, "name": name, "busy": busy}], "total_count": 1}
        return _response(json.dumps(data).encode(), {})

    @pytest.mark.regression
    @pytest.mark.parametrize("delete_status", [204, 422])
    def test_uses_deregistration_result_for_an_idle_runner(
        self, pool: PoolConfig, delete_status: int
    ) -> None:
        name = f"{pool.container_prefix}-cafe0123"
        delete = (
            _response(b"", {}, status=204)
            if delete_status == 204
            else urllib.error.HTTPError("", 422, "Runner is still running a job", {}, None)
        )

        with patch("urllib.request.urlopen", side_effect=[self._runner(name), delete]) as api:
            assert drain_github_runner(GitHubClient(), name, [pool]) is (delete_status == 204)

        request, deletion = (call.args[0] for call in api.call_args_list)
        assert request.selector == f"{pool.api_runners_path}?name={name}"
        assert (deletion.method, deletion.selector) == ("DELETE", f"{pool.api_runners_path}/42")

    @pytest.mark.parametrize("busy", [True, None])
    def test_keeps_runners_without_a_confirmed_idle_registration(
        self, pool: PoolConfig, busy: bool | None
    ) -> None:
        name = f"{pool.container_prefix}-cafe0123"
        with patch("urllib.request.urlopen", return_value=self._runner(name, busy)) as api:
            assert drain_github_runner(GitHubClient(), name, [pool]) is False

        api.assert_called_once()

    def test_resolves_repository_scope_for_personal_runner(self, personal_pool: PoolConfig) -> None:
        repo = "repo-with-dashes"
        name = f"{personal_pool.for_repository(repo).container_prefix}-cafe0123"
        with patch(
            "urllib.request.urlopen",
            side_effect=[self._runner(name), _response(b"", {}, status=204)],
        ) as api:
            assert drain_github_runner(GitHubClient(), name, [personal_pool])

        deletion = api.call_args.args[0]
        assert deletion.selector == f"/repos/{personal_pool.owner}/{repo}/actions/runners/42"

    def test_keeps_runners_in_an_ambiguous_scope(
        self, pool: PoolConfig, personal_pool: PoolConfig
    ) -> None:
        pool = replace(pool, name=f"{personal_pool.name}-other-repo")
        name = f"{pool.container_prefix}-cafe0123"

        with patch("urllib.request.urlopen") as api:
            assert drain_github_runner(GitHubClient(), name, [personal_pool, pool]) is False

        api.assert_not_called()

    def test_uses_the_trusted_group_to_find_the_jit_runner(self, pool: PoolConfig) -> None:
        pool = replace(pool, main_runner_group_id=12)
        name = f"{pool.container_prefix}-cafe0123"
        with patch(
            "urllib.request.urlopen",
            side_effect=[self._runner(name), _response(b"", {}, status=204)],
        ) as api:
            assert drain_github_runner(GitHubClient(), name, [pool])

        request, deletion = (call.args[0] for call in api.call_args_list)
        org_path = f"/orgs/{pool.owner}/actions"
        assert request.selector == f"{org_path}/runner-groups/12/runners?per_page=100&page=1"
        assert deletion.selector == f"{org_path}/runners/42"


class TestReadRetries:
    @staticmethod
    def _http_error(code: int) -> urllib.error.HTTPError:
        return urllib.error.HTTPError(
            "https://api.github.com/test", code, "GitHub error", {}, io.BytesIO(b"{}")
        )

    def test_runner_listing_retries_timeout_and_service_error(self, pool: PoolConfig) -> None:
        sleep = MagicMock()
        client = GitHubClient(sleep=sleep)
        reply = _response(b'{"runners": []}', {})

        with patch(
            "urllib.request.urlopen", side_effect=[TimeoutError(), self._http_error(503), reply]
        ) as urlopen:
            assert client.list_runners(pool) == []

        assert urlopen.call_count == 3
        assert [call.args for call in sleep.call_args_list] == [(1.0,), (2.0,)]

    def test_runner_listing_stops_retrying_after_three_attempts(self, pool: PoolConfig) -> None:
        sleep = MagicMock()
        client = GitHubClient(sleep=sleep)

        with patch("urllib.request.urlopen", side_effect=TimeoutError()) as urlopen:
            assert client.list_runners(pool) is None

        assert urlopen.call_count == 3
        assert sleep.call_count == 2

    def test_missing_repository_is_not_retried(self, pool: PoolConfig) -> None:
        sleep = MagicMock()
        client = GitHubClient(sleep=sleep)

        with patch("urllib.request.urlopen", side_effect=self._http_error(404)) as urlopen:
            assert client.list_runners(pool) is None

        urlopen.assert_called_once()
        sleep.assert_not_called()


class TestRateLimitProtection:
    def test_reuses_cached_body_after_conditional_304(self) -> None:
        client = GitHubClient(rate_limit_reserve=0)
        first = _response(b'{"value": 1}', {"ETag": '"version-1"'})
        not_modified = urllib.error.HTTPError(
            url="https://api.github.com/test",
            code=304,
            msg="Not Modified",
            hdrs={},
            fp=io.BytesIO(b""),
        )

        with patch("urllib.request.urlopen", side_effect=[first, not_modified]) as urlopen:
            first_data = client._get("token", "/test")
            second_data = client._get("token", "/test")

        assert first_data == {"value": 1}
        assert second_data == first_data
        second_request = urlopen.call_args_list[1].args[0]
        assert second_request.get_header("If-none-match") == '"version-1"'

    def test_stops_requests_until_primary_limit_reset(self) -> None:
        clock = MagicMock(return_value=100.0)
        client = GitHubClient(rate_limit_reserve=0, wall_clock=clock)
        exhausted = urllib.error.HTTPError(
            url="https://api.github.com/test",
            code=403,
            msg="Forbidden",
            hdrs={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "200"},
            fp=io.BytesIO(b'{"message":"API rate limit exceeded"}'),
        )

        with patch("urllib.request.urlopen", side_effect=exhausted) as urlopen:
            with pytest.raises(GitHubRateLimitError) as first_error:
                client._get("token", "/test")
            with pytest.raises(GitHubRateLimitError):
                client._get("token", "/another-test")

        assert first_error.value.retry_at_epoch == 201
        urlopen.assert_called_once()

    def test_preserves_configured_request_reserve(self) -> None:
        clock = MagicMock(return_value=100.0)
        client = GitHubClient(rate_limit_reserve=100, wall_clock=clock)
        response = _response(
            b'{"value": 1}',
            {"X-RateLimit-Remaining": "100", "X-RateLimit-Reset": "200"},
        )

        with patch("urllib.request.urlopen", return_value=response) as urlopen:
            with pytest.raises(GitHubRateLimitError) as reserve_error:
                client._get("token", "/test")
            with pytest.raises(GitHubRateLimitError):
                client._get("token", "/another-test")

        assert reserve_error.value.retry_at_epoch == 201
        urlopen.assert_called_once()

    def test_uses_retry_after_for_secondary_limit(self) -> None:
        clock = MagicMock(return_value=100.0)
        client = GitHubClient(rate_limit_reserve=0, wall_clock=clock)
        limited = urllib.error.HTTPError(
            url="https://api.github.com/test",
            code=429,
            msg="Too Many Requests",
            hdrs={"Retry-After": "90"},
            fp=io.BytesIO(b'{"message":"slow down"}'),
        )

        with (
            patch("urllib.request.urlopen", side_effect=limited),
            pytest.raises(GitHubRateLimitError) as error,
        ):
            client._get("token", "/test")

        assert error.value.retry_at_epoch == 190


class TestRepositoryDiscoveryFilters:
    """A self-hosted runner on a public repo is code execution for any forker."""

    _REPOS: ClassVar[list[dict[str, object]]] = [
        {"name": "private-api", "private": True, "owner": {"login": "acme"}},
        {"name": "public-docs", "private": False, "owner": {"login": "acme"}},
        {"name": "legacy-thing", "private": True, "owner": {"login": "acme"}},
        {"name": "archived", "private": True, "owner": {"login": "acme"}, "archived": True},
        {"name": "someone-else", "private": True, "owner": {"login": "other"}},
    ]

    def _discover(self, pool: PoolConfig, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        client = GitHubClient()
        monkeypatch.setattr(
            client, "_get", lambda pat, path: self._REPOS if "page=1" in path else []
        )
        return client.list_repositories(pool) or []

    def test_public_repos_excluded_by_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pool = PoolConfig(name="p", pat="ghp_x", owner="acme", scope="personal")
        assert self._discover(pool, monkeypatch) == ["legacy-thing", "private-api"]

    def test_public_repos_included_when_opted_in(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pool = PoolConfig(
            name="p", pat="ghp_x", owner="acme", scope="personal", include_public_repos=True
        )
        assert "public-docs" in self._discover(pool, monkeypatch)

    def test_exclude_repos_applies_on_top(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pool = PoolConfig(
            name="p", pat="ghp_x", owner="acme", scope="personal", exclude_repos="legacy-*"
        )
        assert self._discover(pool, monkeypatch) == ["private-api"]

    def test_archived_and_other_owners_still_excluded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pool = PoolConfig(
            name="p", pat="ghp_x", owner="acme", scope="personal", include_public_repos=True
        )
        found = self._discover(pool, monkeypatch)
        assert "archived" not in found
        assert "someone-else" not in found


class TestPublicRepoDetection:
    def _client(self, payload: object, monkeypatch: pytest.MonkeyPatch) -> GitHubClient:
        client = GitHubClient()
        monkeypatch.setattr(client, "_get", lambda pat, path: payload)
        return client

    def test_public_repo_detected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pool = PoolConfig(name="p", pat="ghp_x", owner="acme", repo="docs")
        assert self._client({"private": False}, monkeypatch).is_public_repo(pool) is True

    def test_private_repo_detected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pool = PoolConfig(name="p", pat="ghp_x", owner="acme", repo="api")
        assert self._client({"private": True}, monkeypatch).is_public_repo(pool) is False

    def test_discovery_pool_is_not_applicable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pool = PoolConfig(name="p", pat="ghp_x", owner="acme", scope="personal")
        assert self._client({"private": False}, monkeypatch).is_public_repo(pool) is None

    def test_api_failure_is_inconclusive_not_a_false_warning(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pool = PoolConfig(name="p", pat="ghp_x", owner="acme", repo="api")
        assert self._client(None, monkeypatch).is_public_repo(pool) is None


def _queued(created_at: str) -> dict[str, object]:
    return {"id": 1, "status": "queued", "labels": ["self-hosted"], "created_at": created_at}


def _scan_client(responses: dict[str, object]) -> GitHubClient:
    """A client whose GET returns the response of the first path fragment that matches."""
    client = GitHubClient()

    def fake_get(pat: str, path: str) -> object:
        for fragment, data in responses.items():
            if fragment in path:
                return data
        if "/runs?per_page=" in path:  # the unfiltered newest-runs listing, unless a test sets it
            return {"workflow_runs": []}
        raise AssertionError(f"unexpected request {path}")

    client._get = fake_get  # type: ignore[method-assign]
    return client


_RUNS = {"workflow_runs": [{"id": 1, "name": "ci"}]}
_JOBS = {"jobs": [{"id": 10, "status": "queued"}, {"id": 11, "status": "completed"}]}


class TestQueuedCount:
    """A failed GitHub request must not pass for 'nothing queued'.

    The count stays a best-effort number (the scaler only scales up, so a partial count still
    provisions more than skipping the pool would), but an incomplete scan says so.
    """

    def test_counts_queued_jobs_and_collects_the_rest(self, pool: PoolConfig) -> None:
        client = _scan_client(
            {
                "status=queued": _RUNS,
                "status=pending": {"workflow_runs": []},
                "status=in_progress": {"workflow_runs": []},
                "runs/1/jobs": _JOBS,
            }
        )
        jobs: list[JobInfo] = []

        assert client.get_queued_count(pool, jobs) == 1
        assert [job.job_id for job in jobs] == [11]

    def test_counts_only_queued_jobs_the_pool_can_run(self, pool: PoolConfig) -> None:
        client = _scan_client(
            {
                "status=queued": _RUNS,
                "status=pending": {"workflow_runs": []},
                "status=in_progress": {"workflow_runs": []},
                "runs/1/jobs": {
                    "jobs": [
                        {"id": 1, "status": "queued", "labels": ["self-hosted", "linux"]},
                        {"id": 2, "status": "queued", "labels": ["self-hosted", "deploy"]},
                        {"id": 3, "status": "queued", "labels": ["ubuntu-latest"]},
                    ]
                },
            }
        )

        assert client.get_queued_count(pool) == 1
        deploy_pool = replace(pool, runner_labels="self-hosted,linux,deploy")
        assert client.get_queued_count(deploy_pool) == 2

    def test_queued_min_age_counts_only_older_jobs(self, pool: PoolConfig) -> None:
        client = _scan_client(
            {
                "status=queued": _RUNS,
                "status=pending": {"workflow_runs": []},
                "status=in_progress": {"workflow_runs": []},
                "runs/1/jobs": {
                    "jobs": [
                        _queued("2026-01-01T00:00:00Z"),
                        _queued("2026-01-01T00:09:30Z"),
                        {"id": 3, "status": "queued", "labels": ["self-hosted"]},
                        _queued("not a date"),
                    ]
                },
            }
        )
        client._wall_clock = lambda: datetime(2026, 1, 1, 0, 10, tzinfo=UTC).timestamp()

        assert client.get_queued_count(pool) == 4
        assert client.get_queued_count(replace(pool, queued_min_age=120)) == 3  # 30 s old one waits
        # Federation sees every matching job with its age, whatever queued_min_age says.
        ages = client.get_queued_ages(replace(pool, queued_min_age=120))
        assert sorted(ages)[:2] == [30.0, 600.0] and len(ages) == 4

    def test_pending_run_with_queued_job_counts_for_its_pool(self, pool: PoolConfig) -> None:
        """A run can sit "pending" while its jobs are already queued for a runner."""
        client = _scan_client(
            {
                "status=queued": {"workflow_runs": []},
                "status=pending": {"workflow_runs": [{"id": 7, "name": "Deploy"}]},
                "status=in_progress": {"workflow_runs": []},
                "runs/7/jobs": {
                    "jobs": [
                        {
                            "id": 70,
                            "status": "queued",
                            "labels": ["self-hosted", "linux", "petopolis-deploy"],
                        },
                    ]
                },
            }
        )
        deploy_pool = replace(pool, runner_labels="self-hosted,linux,petopolis-deploy")

        assert client.get_queued_count(deploy_pool) == 1
        assert client.get_queued_count(pool) == 0

    def test_run_missing_from_status_listings_is_found_among_recent_runs(
        self, pool: PoolConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        """cfieds 2026-12-10: every status listing came back empty for ~7 h while 14 jobs waited."""
        caplog.set_level("INFO")
        empty = {"workflow_runs": []}
        client = _scan_client(
            {
                "status=": empty,
                "runs?per_page=50": {
                    "workflow_runs": [
                        {"id": 1, "status": "queued"},
                        {"id": 2, "status": "completed"},
                        {"id": 3, "status": "in_progress"},
                    ]
                },
                "runs/1/jobs": _JOBS,
                "runs/3/jobs": {"jobs": [{"id": 30, "status": "queued", "labels": ["docker"]}]},
            }
        )
        jobs: list[JobInfo] = []

        assert client.get_queued_count(pool, jobs) == 2
        assert [job.job_id for job in jobs] == [11]
        assert "test-repo run 3 (in_progress) has 1 queued job(s)" in caplog.text

    def test_missed_run_is_followed_after_newer_runs_push_it_off_the_page(
        self, pool: PoolConfig
    ) -> None:
        now = [100.0]
        page: dict[str, object] = {"workflow_runs": [{"id": 3, "status": "in_progress"}]}
        run_3: dict[str, object] = {"id": 3, "status": "in_progress"}
        requests: list[str] = []

        def fake_get(pat: str, path: str) -> object:
            requests.append(path)
            if "status=" in path:
                return {"workflow_runs": []}
            if path.endswith("runs?per_page=50"):
                return page
            if path.endswith("/runs/3"):
                return run_3
            if "runs/3/jobs" in path:
                return {"jobs": [{"id": 30, "status": "queued", "labels": ["docker"]}]}
            raise AssertionError(f"unexpected request {path}")

        client = GitHubClient(monotonic=lambda: now[0])
        client._get = fake_get  # type: ignore[method-assign]

        def tick() -> int:
            now[0] += 11  # past the shared-scan window
            return client.get_queued_count(pool)

        assert tick() == 1
        page = {"workflow_runs": [{"id": n, "status": "completed"} for n in range(100, 150)]}
        assert tick() == 1  # off the page, read by id
        run_3["status"] = "completed"
        assert tick() == 0
        requests.clear()
        assert tick() == 0
        assert not any("/runs/3" in path for path in requests)  # forgotten once completed

    def test_followed_run_survives_a_failed_read(self, pool: PoolConfig) -> None:
        now = [100.0]
        page: dict[str, object] = {"workflow_runs": [{"id": 3, "status": "in_progress"}]}
        run_3: object = {"id": 3, "status": "in_progress"}

        def fake_get(pat: str, path: str) -> object:
            if "status=" in path:
                return {"workflow_runs": []}
            if path.endswith("runs?per_page=50"):
                return page
            if path.endswith("/runs/3"):
                return run_3
            if "runs/3/jobs" in path:
                return {"jobs": [{"id": 30, "status": "queued", "labels": ["docker"]}]}
            raise AssertionError(f"unexpected request {path}")

        client = GitHubClient(monotonic=lambda: now[0])
        client._get = fake_get  # type: ignore[method-assign]

        def tick() -> int:
            now[0] += 11
            return client.get_queued_count(pool)

        assert tick() == 1
        page = {"workflow_runs": []}
        run_3 = None  # GitHub read failed after retries
        assert tick() == 0
        run_3 = {"id": 3, "status": "in_progress"}
        assert tick() == 1  # still followed
        run_3 = None
        now[0] += 24 * 3600
        tick()  # failing for a day: given up
        run_3 = {"id": 3, "status": "in_progress"}
        assert tick() == 0

    def test_concurrent_scan_keeps_runs_another_scan_added(self, pool: PoolConfig) -> None:
        client = GitHubClient()
        token_key = (b"k", "/path")
        client._update_missed_runs(token_key, {1}, set(), 1.0)
        # A slower scan that started before run 1 was added finishes with its own result.
        client._update_missed_runs(token_key, {2}, {9}, 2.0)
        assert client._missed_runs[token_key] == {1: 1.0, 2: 2.0}
        client._update_missed_runs(token_key, set(), {1, 2}, 3.0)
        assert token_key not in client._missed_runs

    def test_recent_run_already_listed_by_status_is_counted_once(self, pool: PoolConfig) -> None:
        client = _scan_client(
            {
                "status=queued": _RUNS,
                "status=": {"workflow_runs": []},
                "runs?per_page=50": {"workflow_runs": [{"id": 1, "status": "queued"}]},
                "runs/1/jobs": _JOBS,
            }
        )

        assert client.get_queued_count(pool) == 1

    def test_failed_recent_runs_request_warns(
        self, pool: PoolConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = _scan_client(
            {"status=queued": _RUNS, "status=": {"workflow_runs": []}, "runs/1/jobs": _JOBS}
        )
        client._get = (  # type: ignore[method-assign]
            lambda pat, path, _get=client._get: (
                None if path.endswith("runs?per_page=50") else _get(pat, path)
            )
        )

        assert client.get_queued_count(pool) == 1
        assert "Queue scan incomplete" in caplog.text

    def test_run_listed_under_two_statuses_is_counted_once(self, pool: PoolConfig) -> None:
        client = _scan_client(
            {
                "status=queued": _RUNS,
                "status=pending": _RUNS,
                "status=in_progress": _RUNS,
                "runs/1/jobs": _JOBS,
            }
        )
        jobs: list[JobInfo] = []

        assert client.get_queued_count(pool, jobs) == 1
        assert [job.job_id for job in jobs] == [11]

    def test_counts_queued_jobs_in_in_progress_runs_on_later_pages(self, pool: PoolConfig) -> None:
        client = _scan_client(
            {
                "status=in_progress&per_page=50&page=2": {
                    "total_count": 51,
                    "workflow_runs": [{"id": 51}],
                },
                "status=in_progress": {
                    "total_count": 51,
                    "workflow_runs": [{"id": run_id} for run_id in range(1, 51)],
                },
                "actions/runs?": {"workflow_runs": []},
                "runs/51/jobs": {"jobs": [{"id": 510, "status": "queued", "labels": ["docker"]}]},
                "/jobs?": {"jobs": []},
            }
        )

        assert client.get_queued_count(pool) == 1

    def test_counts_later_pages_of_jobs_in_an_in_progress_run(self, pool: PoolConfig) -> None:
        client = _scan_client(
            {
                "status=in_progress": _RUNS,
                "actions/runs?": {"workflow_runs": []},
                "runs/1/jobs?filter=latest&per_page=50&page=2": {
                    "total_count": 51,
                    "jobs": [{"id": 51, "status": "queued", "labels": ["docker"]}],
                },
                "runs/1/jobs": {
                    "total_count": 51,
                    "jobs": [{"id": job_id, "status": "completed"} for job_id in range(1, 51)],
                },
            }
        )
        jobs: list[JobInfo] = []

        assert client.get_queued_count(pool, jobs) == 1
        assert [job.job_id for job in jobs] == list(range(1, 51))

    def test_failed_later_job_page_keeps_earlier_matches(
        self, pool: PoolConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = _scan_client(
            {
                "status=in_progress": _RUNS,
                "actions/runs?": {"workflow_runs": []},
                "runs/1/jobs?filter=latest&per_page=50&page=2": None,
                "runs/1/jobs": {
                    "total_count": 51,
                    "jobs": [{"id": 1, "status": "queued", "labels": ["docker"]}]
                    + [{"id": job_id, "status": "completed"} for job_id in range(2, 51)],
                },
            }
        )

        assert client.get_queued_count(pool) == 1
        assert "1 GitHub request(s) failed" in caplog.text

    def test_clean_scan_logs_no_warning(
        self, pool: PoolConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = _scan_client({"actions/runs?": {"workflow_runs": []}})

        assert client.get_queued_count(pool) == 0
        assert "lower bound" not in caplog.text

    def test_failed_runs_request_keeps_partial_count_and_warns(
        self, pool: PoolConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = _scan_client(
            {
                "status=queued": _RUNS,
                "status=pending": {},
                "status=in_progress": None,
                "runs/1/jobs": _JOBS,
            }
        )

        assert client.get_queued_count(pool) == 1
        assert "1 GitHub request(s) failed" in caplog.text
        assert "lower bound" in caplog.text

    def test_failed_jobs_request_warns(
        self, pool: PoolConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = _scan_client(
            {
                "status=queued": _RUNS,
                "status=pending": {},
                "status=in_progress": {},
                "runs/1/jobs": None,
            }
        )

        assert client.get_queued_count(pool) == 0
        assert "lower bound" in caplog.text

    def test_failed_org_repo_listing_warns(
        self, org_pool: PoolConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = _scan_client({"/orgs/": None})

        assert client.get_queued_count(org_pool) == 0
        assert "lower bound" in caplog.text

    def test_failed_personal_repo_listing_warns(
        self, personal_pool: PoolConfig, caplog: pytest.LogCaptureFixture
    ) -> None:
        client = _scan_client({"/user/repos": None})

        assert client.get_queued_count(personal_pool) == 0
        assert "lower bound" in caplog.text


class TestSharedScan:
    """Pools on one repository share a scan instead of each sending the same requests."""

    @staticmethod
    def _client(now: list[float], responses: list[object]) -> tuple[GitHubClient, list[str]]:
        client = GitHubClient(monotonic=lambda: now[0])
        calls: list[str] = []

        def fake_get(pat: str, path: str) -> object:
            calls.append(path)
            return responses[0] if "jobs" not in path else _JOBS

        client._get = fake_get  # type: ignore[method-assign]
        return client, calls

    def test_second_pool_on_same_repo_reuses_the_scan(self, pool: PoolConfig) -> None:
        now = [100.0]
        client, calls = self._client(now, [_RUNS])
        deploy_pool = replace(pool, name="deploy", runner_labels="self-hosted,linux,deploy")

        assert client.get_queued_count(pool) == 1
        first = len(calls)
        now[0] += 5
        assert client.get_queued_count(deploy_pool) == 1
        assert len(calls) == first

    def test_scan_older_than_the_window_is_fetched_again(self, pool: PoolConfig) -> None:
        now = [100.0]
        client, calls = self._client(now, [_RUNS])

        client.get_queued_count(pool)
        first = len(calls)
        now[0] += 11
        client.get_queued_count(pool)
        assert len(calls) == 2 * first

    def test_failed_request_is_not_shared(self, pool: PoolConfig) -> None:
        now = [100.0]
        client, calls = self._client(now, [None])

        client.get_queued_count(pool)
        client.get_queued_count(pool)
        assert calls.count(calls[0]) == 2

    def test_concurrent_pools_send_one_request(self, pool: PoolConfig) -> None:
        client = GitHubClient()
        release = threading.Event()
        calls: list[str] = []

        def slow_get(pat: str, path: str) -> object:
            calls.append(path)
            release.wait(2)
            return {"workflow_runs": []}

        client._get = slow_get  # type: ignore[method-assign]
        threads = [threading.Thread(target=client.get_queued_count, args=(pool,)) for _ in range(3)]
        for thread in threads:
            thread.start()
        time.sleep(0.2)
        release.set()
        for thread in threads:
            thread.join(5)

        assert len(calls) == len(set(calls)) == 4  # one per run status + recent runs, not per pool


class TestRequestConcurrency:
    """Requests overlap up to a bound; they used to share one lock across the HTTP call."""

    @staticmethod
    def _get_in_threads(client: GitHubClient, urlopen: object, count: int) -> None:
        with patch("urllib.request.urlopen", side_effect=urlopen):
            threads = [
                threading.Thread(target=client._get, args=("token", f"/repos/o/r{index}"))
                for index in range(count)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)

    def test_requests_from_different_threads_run_concurrently(self) -> None:
        client = GitHubClient(rate_limit_reserve=0, max_concurrent_requests=3)
        # Each request waits until all three are in flight together: under a
        # global request lock the barrier would time out.
        barrier = threading.Barrier(3, timeout=2)
        overlapped: list[bool] = []

        def urlopen(*_args: object, **_kwargs: object) -> MagicMock:
            barrier.wait()
            overlapped.append(True)
            return _response(b"{}", {})

        self._get_in_threads(client, urlopen, 3)

        assert overlapped == [True, True, True]

    def test_requests_in_flight_never_exceed_the_bound(self) -> None:
        client = GitHubClient(rate_limit_reserve=0, max_concurrent_requests=2)
        lock = threading.Lock()
        in_flight = 0
        peak = 0

        def urlopen(*_args: object, **_kwargs: object) -> MagicMock:
            nonlocal in_flight, peak
            with lock:
                in_flight += 1
                peak = max(peak, in_flight)
            time.sleep(0.05)
            with lock:
                in_flight -= 1
            return _response(b"{}", {})

        self._get_in_threads(client, urlopen, 6)

        assert peak == 2

    def test_mutations_stay_paced(self) -> None:
        sleeps: list[float] = []
        client = GitHubClient(rate_limit_reserve=0, sleep=sleeps.append, wall_clock=lambda: 100.0)

        with patch("urllib.request.urlopen", return_value=_response(b"", {}, status=204)):
            assert client._delete("token", "/runners/1") is True
            assert client._delete("token", "/runners/2") is True

        assert sleeps == [1.0]
