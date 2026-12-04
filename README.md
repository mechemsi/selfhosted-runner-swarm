# RORCH — GitHub Actions Runner Orchestrator

Self-hosted GitHub Actions runner orchestrator that dynamically scales ephemeral runner containers based on job queue demand.

## What it does

RORCH watches your GitHub Actions job queues and automatically spins up/down Docker containers running the official GitHub Actions runner. Each runner is ephemeral — it picks up one job, executes it, and exits.

**Key features:**

- **Multi-pool support** — manage runners for different orgs, repos, or accounts from a single orchestrator
- **Auto-scaling** — spawns runners when jobs queue up, cleans up when idle
- **Resource limits** — per-runner memory and CPU caps to protect your host
- **Org, personal, or repo level** — discover personal repos automatically or target a fixed scope
- **Docker in workflows** via the host socket or a private daemon in a main-only runner
- **Ephemeral runners** — no stale state, clean environment every run
- **Stuck detection**: kills containers that fail to register within `stuck_timeout` (8 minutes), never one running a job

## Architecture

```
┌─────────────────────┐
│   Orchestrator      │     polls GitHub API
│   (Python 3.15)     │◄──── every N seconds
│                     │
│  ┌──────┐ ┌──────┐  │     spawns/kills containers
│  │Pool 1│ │Pool 2│  │────► via Docker CLI
│  └──────┘ └──────┘  │
└─────────────────────┘
         │
    Docker socket
         │
┌────────┴────────┐
│  Runner containers  │   ephemeral, one job each
│  (Ubuntu 26.04)     │   auto-register + deregister
└─────────────────────┘
```

The runner image uses Ubuntu 26.04 LTS and its standard APT and security repositories, plus deb.sury.org for PHP.

## Prerequisites

- Docker Engine with Docker Compose
- GitHub Personal Access Token (PAT) with:
  - **Actions**: read/write
  - **Administration**: read/write

## Quick start

```bash
git clone https://github.com/your-org/rorch.git
cd rorch

make setup      # scaffolds .env + config.yml
# edit .env (GITHUB_PAT, RORCH_VERSION) and config.yml (your pools)
make deploy     # pull the published images and start
make dashboard  # prints the dashboard URL
make logs       # follow the orchestrator
```

`make help` lists every target. The main ones:

| Target | Does |
|--------|------|
| `make setup` | First-time setup: scaffold config, generate a dashboard token |
| `make deploy` | Pull the images for `RORCH_VERSION` and recreate (production) |
| `make up` / `make down` / `make restart` | Compose lifecycle |
| `make logs` / `make ps` | Follow logs · list orchestrator and runner containers |
| `make rebuild` | Dev: build the runner image locally and recreate the orchestrator |
| `make update RUNNER_VERSION=x.y.z` | Dev: build a different runner agent locally and recreate |
| `make dashboard` | Print the dashboard URL including the auth token |
| `make check` | Everything CI runs: ruff, pyright, pytest |
| `make build-images` | Validate both Dockerfiles build |

<details>
<summary>Manual equivalent, without make</summary>

```bash
cp .env.example .env               # add your GITHUB_PAT, pin RORCH_VERSION
cp example.config.yml config.yml   # define your pools
docker compose pull && docker compose up -d
docker compose logs -f orchestrator
```
</details>

## Versioning, deploy and rollback

rorch is released with [semantic-release](https://semantic-release.gitbook.io/). Every
merge to `main` that passes CI runs `.github/workflows/release.yml`, which reads the
Conventional Commit subjects since the last tag and decides the version:

| Commit subject | Release |
|---|---|
| `fix: ...`, `perf: ...` | patch (`v1.0.1`) |
| `feat: ...` | minor (`v1.1.0`) |
| `feat!: ...` or a `BREAKING CHANGE:` footer | major (`v2.0.0`) |
| `docs:`, `chore:`, `ci:`, `refactor:`, `test:`, ... | no release |

A release creates the tag `vX.Y.Z`, a GitHub Release with the notes, and a
`chore(release)` commit that updates `CHANGELOG.md`, `orchestrator/pyproject.toml` and
`dashboard/package.json` (+ lock). The tag points at that commit, so a tag checkout always
knows its own version.

PRs are squash-merged and the PR title becomes the commit subject, so the `pr-title`
check enforces the Conventional Commits format on titles. Allowed types: `feat`, `fix`,
`perf`, `refactor`, `docs`, `test`, `build`, `ci`, `chore`, `revert`, `style`. There is no
`security` type: use `fix(security): ...`.

The running version is visible in three places: the orchestrator's startup banner, the
`version` field of `GET /api/health` (unauthenticated) and `/api/state`, and the dashboard
header.

### Published images

Each release builds, scans and pushes three images to GHCR from the release tag, on
GitHub-hosted runners. The host never builds anything:

| Image | Used by |
|---|---|
| `ghcr.io/mechemsi/rorch-orchestrator` | `orchestrator` service |
| `ghcr.io/mechemsi/rorch-dashboard` | `dashboard` service |
| `ghcr.io/mechemsi/rorch-runner` | every runner container (`runner_image`) |

Tags: `X.Y.Z`, `vX.Y.Z`, `X.Y`, `latest` and `sha-<commit>`. The release notes list each
image's `@sha256:` digest, which is the reference to use when you want to pin bytes rather
than a tag. Each image also carries a build provenance attestation
(`gh attestation verify oci://ghcr.io/mechemsi/rorch-runner:X.Y.Z -R mechemsi/selfhosted-runner-swarm`).

For ordinary pools, the runner entrypoint starts as root, reads the GID of the
mounted `/var/run/docker.sock`, adds the `runner` user to a group with that GID and
re-executes itself as `runner` before registering. The default `runner_image`,
`ghcr.io/mechemsi/rorch-runner:{version}`, follows the orchestrator's own version, so a
deploy or rollback of the orchestrator moves the runners with it. The orchestrator pulls a
missing registry image on first spawn; it only builds bare local names such as
`gh-runner:latest` (see *Runner agent versions*).

### Deploy a release

Pin the version in `.env` and pull. Nothing is built on the host:

```bash
cd /opt/gh-runner
git fetch --tags && git checkout vX.Y.Z    # compose file and docs for that release
sed -i 's/^RORCH_VERSION=.*/RORCH_VERSION=vX.Y.Z/' .env
docker compose pull orchestrator dashboard
docker compose up -d
docker compose exec orchestrator python3 -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/health'))['version'])"
```

The last command should print `X.Y.Z`. `make deploy` runs the pull and `up` steps.

### Roll back

Before downgrading to a release without main-only pool support:

1. Enable **drain** for every trusted pool in the dashboard, then clear any pool
   or global pause so RORCH can finish draining.
2. Block new GitHub Actions job assignments to the trusted runners before waiting
   for active jobs to finish. For example, remove the opted-in repository's access
   to each trusted runner group under **Settings > Actions > Runner groups**.
   Keep assignments blocked throughout the rollback. Drain disables provisioning
   on subsequent ticks, and registered runners can still accept jobs until GitHub
   blocks assignments. [GitHub runner group access settings](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/manage-access#changing-which-repositories-can-access-a-runner-group)
3. Check GitHub Actions and let active jobs on the trusted runners finish. In
   **Runner containers**, use **stop** on each remaining idle trusted runner.
   If the dashboard asks you to abort a job, decline and let it finish. The prompt
   is best effort because it uses the last GitHub poll. A stale idle status can
   cause **stop** to kill a job without prompting.
4. On the trusted Docker host, check the live inventory for each trusted pool.
   The **Pools** table shows a scaler snapshot that can miss newly spawned runners.
   Substitute the pool's container prefix, including the instance name if configured
   (for example, `gh-runner-pve3-main-ci`). Escape any dots in the prefix as `\.`:

   ```bash
   docker ps --all --filter 'name=^gh-runner-main-ci-' --format '{{.Names}} {{.Status}}'
   ```

   Once each check succeeds with no matches, run `docker compose stop orchestrator`.
   Repeat the inventory checks after it stops, since a tick already in progress when
   drain was enabled may still have spawned a runner. If either check finds
   containers, let active jobs finish, remove any idle or exited containers, and
   check again. Use Docker for removal after shutdown. Start the older release
   only after all checks succeed with no matches.
5. Restore a pre-feature `config.yml` with no trusted pools and remove the
   trusted PAT from both the configuration and the environment supplied to RORCH
   (including `.env`). If the dedicated instance has no pre-feature
   configuration, leave it stopped.

Older versions ignore the `main_*` settings and can register a leftover trusted
pool as ordinary repository runners with the host Docker socket and trusted PAT.

For an affected instance, proceed only after restoring the pre-feature
configuration and removing the trusted PAT. Select the previous version:

```bash
git tag --sort=-v:refname | head -3      # find the previous release
git checkout vX.Y.(Z-1)
sed -i 's/^RORCH_VERSION=.*/RORCH_VERSION=vX.Y.(Z-1)/' .env
docker compose pull orchestrator dashboard && docker compose up -d
```

The previous images are still in the registry, so a rollback is a pull, not a rebuild.
With the default `runner_image`, new runners use the previous runner image as well.

Code rolls back; the database schema does not. The store only ever creates tables
and indexes with `CREATE ... IF NOT EXISTS`, so an older orchestrator runs against a newer
schema; check the release notes before rolling back across a release that says otherwise.

## Dashboard

The orchestrator serves a web dashboard and JSON API on `127.0.0.1:8080`.

```bash
make dashboard      # prints http://127.0.0.1:8080/?token=…
```

It shows every pool (containers, online, idle, busy, queued, last tick), every runner
container with what GitHub reports for it, the global cap and GitHub rate budget,
lifecycle events, and history charts. From it you can stop or restart a runner, pause /
resume / drain a pool, nudge a pool ±1, pause all provisioning, and edit pool limits —
all applied on the next tick with no restart.

> **⚠️ This port is root-equivalent on the host.** The orchestrator mounts
> `/var/run/docker.sock`, so anything that can reach the API can start privileged
> containers. `docker-compose.yml` publishes it on `127.0.0.1` only, the server refuses
> to bind a non-loopback address without `RORCH_API_TOKEN`, and every mutating request is
> recorded in an audit log. Put a real reverse proxy with its own auth in front before
> exposing it beyond the host.

The API is served by [waitress](https://docs.pylonsproject.org/projects/waitress/), a
production WSGI server, from 8 threads inside the orchestrator process: it reads the
scaling loop's live state, so it cannot run as separate worker processes. Successful
requests are logged at `DEBUG`, so dashboard polling stays out of `make logs`; client
errors (a bad token, an unknown pool) are logged at `INFO` and server errors at `WARNING`.
`docker stop` sends `SIGTERM`, which stops the loop and the server cleanly; the process
exits as soon as any tick already in progress returns.

### API

Authenticate with `Authorization: Bearer $RORCH_API_TOKEN`.

| Endpoint | Purpose |
|----------|---------|
| `GET /api/state` | Pools, containers, globals, rate budget, recent events |
| `GET /api/history?hours=6` | Snapshot series and event counts for charts |
| `GET /api/events` · `GET /api/audit` | Lifecycle events · who changed what |
| `GET /metrics` | Prometheus text exposition (no client library needed) |
| `POST /api/containers/{name}/stop\|restart` | Stop a runner (`confirm: true` required if busy) |
| `POST /api/containers/{name}/protect` | Exempt a runner from the lifetime reaper |
| `POST /api/pools/{name}/state` | `{paused, draining}` |
| `POST /api/pools/{name}/scale` | `{delta: 1 \| -1}` |
| `POST /api/pause` | Pause all provisioning |
| `GET /api/config` · `PATCH /api/config/pools/{name}` | Read · override pool settings |
| `DELETE /api/config/pools/{name}/overrides` | Revert a pool to `config.yml` |
| `POST /api/config/pools` · `DELETE /api/config/pools/{name}` | Add · remove a pool |
| `PATCH /api/config/globals` | `max_total_runners`, `max_runner_lifetime`, `paused` |
| `GET /api/config/export` | Effective config as YAML, to copy back into `config.yml` |

Send `Idempotency-Key: <uuid>` on any POST; a retry with the same key replays the first
response instead of provisioning a second runner.

**Token scopes.** `RORCH_API_TOKEN` grants everything. `RORCH_API_READONLY_TOKEN` grants
every `GET` but returns `403` on any control action or config change, so a dashboard can be
shared without handing over container control. After 10 bad tokens a client IP is locked out
for 5 minutes with `429` + `Retry-After` — the token is the only credential, so unlimited
guessing would be the whole attack.

PATs are never stored in the database and never appear in any response.

### config.yml stays the default

Settings changed from the dashboard are stored as an **overlay** in
`/app/data/rorch.db` (the `rorch-data` volume). `config.yml` remains the baseline:

- No override for a field → the `config.yml` value is used.
- **Reset** in the UI (or `DELETE …/overrides`) drops the override row.
- Deleting the database file reverts the orchestrator to exactly its `config.yml` behaviour.
- Running with `RORCH_DB=off` disables the store and dashboard entirely.

Pools created through the API name an environment variable for their PAT (`pat_env`), so
secrets stay in `.env`.

## Configuration

### Environment variables (`.env`)

| Variable | Default | Description |
|----------|---------|-------------|
| `GITHUB_PAT` | — | Primary GitHub PAT (required) |
| `POLL_INTERVAL` | `15` | Main loop wake-up interval |
| `POOL_TICK_WORKERS` | one per pool, at least `8` | Pools that can tick at the same time (1-64) |
| `GITHUB_MAX_CONCURRENT_REQUESTS` | `8` | GitHub requests in flight at once, across all pools (1-32) |
| `REPO_DISCOVERY_TTL` | `600` | Personal repository-list cache lifetime in seconds |
| `GITHUB_POLL_INTERVAL` | `60` | Minimum seconds between GitHub scans for each pool |
| `GITHUB_RATE_LIMIT_RESERVE` | `100` | Stop before consuming the final PAT requests |
| `REPO_CHECK_WORKERS` | `6` | Maximum repositories inspected concurrently |
| `RUNNER_OPERATION_WORKERS` | `4` | Maximum concurrent runner removals and provisions |
| `RORCH_API_TOKEN` | generated | Dashboard/API control token. If unset while bound off-loopback, one is generated **and stored**, so it survives restarts |
| `RORCH_API_READONLY_TOKEN` | — | Optional token: every read endpoint, no control actions |
| `RORCH_API_PORT` | `8080` | Dashboard port, published on `127.0.0.1` |
| `HISTORY_RETENTION_DAYS` | `14` | Days of dashboard history kept (`0` disables pruning) |
| `RORCH_DB` | — | Set to `off` to run without the store and dashboard |
| `RUNNER_NETWORK_MODE` | `host` | Runner network namespace — `host` or `bridge` |
| `RUNNER_WORK_TMPFS_SIZE` | `auto` | tmpfs size for the runner work dir (`0` = off) |
| `STUCK_TIMEOUT` | `8` | Minutes a runner may take to come online before it is killed as stuck |
| `CI_CONTAINER_MAX_AGE` | `360` | Minutes before leftover CI job containers are removed (`0` = off) |
| `CI_CONTAINER_PATTERNS` | none | Comma-separated name globs or `label=KEY` marking extra CI containers |

Additional PATs can be defined for pools serving different accounts.

### Pool configuration (`config.yml`)

```yaml
defaults:
  runner_image: gh-runner:latest
  runner_labels: self-hosted,linux,x64,docker
  max_runners: 3
  min_idle: 1
  github_poll_interval: 60
  repo_check_workers: 6
  runner_operation_workers: 4
  memory_limit: 10g
  cpu_limit: 0          # 0 = unlimited
  work_tmpfs_size: auto # half of memory_limit; 0 = off

pools:
  - name: my-org
    owner: my-org
    # repo: my-repo     # omit for org-level (all repos)
    pat: "${GITHUB_PAT}"
    max_runners: 10
    min_idle: 2
```

**Pool types:**

| Type | Config | Serves |
|------|--------|--------|
| Org-level | `owner` only | All repos in the org |
| Personal all-repos | `owner` + `scope: personal` | All accessible repos owned by the personal account |
| Repo-level | `owner` + `repo` | Single repository |

Personal pools cache repository discovery for 10 minutes by default while continuing to poll
known repositories every `github_poll_interval`. Set `repo_discovery_ttl` per pool, or set it to `0`
to disable caching. If a refresh fails, RORCH continues with the last successful list. The cache
is in memory and starts empty after a restart. GitHub runners remain repository-scoped, but
RORCH chooses the repository automatically and applies `max_runners` across the whole pool.
Because an idle runner cannot serve arbitrary personal repositories, personal pools default
`min_idle` to `0`.

Repository checks are I/O-bound and run concurrently through a bounded worker pool. Runner
state is fetched once per repository and reused for cleanup and scaling. After all checks finish,
RORCH makes one account-wide capacity decision, then removes stale runners and provisions new
ones through a separate bounded worker pool. This preserves `max_runners` while avoiding serial
waits across large personal accounts. Set `repo_check_workers` and `runner_operation_workers`
per pool to tune concurrency; limits are 32 and 16 respectively.

If a GitHub runner inspection fails, the other repositories can still scale. The failed
repository's running containers count toward `max_runners`. If Docker cannot confirm the
running count, RORCH defers provisioning for that personal pool until the next tick.

The dashboard Events table keeps the newest `repository_inspection_failed` event for each
exact pool name and reason before applying its 25-row limit. `/api/events` retains the full
event history, and `/metrics` counts each failure in
`rorch_events_24h{event="repository_inspection_failed"}`. For runner listing failures, check the
matching GitHub API error in the orchestrator logs for the HTTP status and response message.

### Pools tick independently

Each pool ticks on its own lane. The main loop wakes every `POLL_INTERVAL`, starts a tick for
every pool whose previous tick has finished, and goes back to sleep without waiting for any of
them, so a pool whose GitHub scan takes 40 seconds delays only itself. A pool is never ticked
twice at once: if its last tick is still running it is skipped that round (and logged as stalled
after 10 minutes). Aged-runner cleanup, network pruning and periodic housekeeping run on a
separate executor, so busy pools cannot starve them.

`max_total_runners` still holds while pools spawn concurrently: counting the running containers
and granting spawn slots is one atomic step, and granted slots stay reserved until their
`docker run` returns, so two pools deciding at the same moment cannot both claim the last slot.

### GitHub API rate budget

RORCH limits each pool to one GitHub scan per `github_poll_interval` (60 seconds by default),
even when the main loop wakes every 15 seconds. Authenticated GET responses are cached with
their `ETag`; unchanged `304 Not Modified` responses do not consume GitHub's primary rate limit.
At most `GITHUB_MAX_CONCURRENT_REQUESTS` GitHub requests are in flight at once (well under
GitHub's documented limit of 100 concurrent requests), and mutating requests (runner
deregistration) stay strictly serial, at least one second apart, as GitHub recommends. A repo
check costs three requests when nothing is running (runners, queued runs, in-progress runs) plus
one jobs request per active run.

Pools that serve the same repository (a CI pool, a heavy lane, a deploy lane) share its scan:
a run or jobs response fetched less than 10 seconds ago is reused and concurrent requests for
it are merged, while each pool still counts only the queued jobs its labels can run. A lane
pool for a repository therefore adds its runners request and nothing more, which leaves room
to lower `github_poll_interval` for repositories whose jobs should start sooner.

A second orchestrator on another host can serve the same pools as overflow: set `instance: pve3`
at the top of its `config.yml` (runner names become `gh-runner-pve3-<pool>-...`, so neither host
counts or deregisters the other's runners), `queued_min_age: 120` and `min_idle: 0` in `defaults`,
and a `max_total_runners` that fits the host. Workflows change nothing. It starts runners only for
jobs the first host left waiting that long, so `queued_min_age` must exceed its normal start-up time.
Both hosts share a token's request budget. A job can still be taken by a first-host runner just as
the overflow runner starts. The spare can take the next job until it reaches `max_runner_lifetime`.

Two or more hosts can instead run as **equal peers** with a `federation:` block (see
`example.config.yml` and [ADR 002](claudedocs/decisions/002-peer-federation-split-not-leader.md)).
Each orchestrator publishes a read-only snapshot on port 8081 (cores, load, memory, CPU temperature,
per-pool running/busy) behind `RORCH_PEER_TOKEN`, fetches its peers' snapshots every tick, and runs
the same deterministic split: queued jobs go to the host with the most free cores per job already
given, a host at or above `max_temp_c` takes none, and each host spawns only its own share.
`queued_min_age` is ignored for federated pools; jobs older than `rescue_after_seconds` count on
every host. An unreachable or stale peer drops out and the host scales exactly as it would alone.
Personal pools are never federated. The dashboard's Hosts panel shows every peer; temperature reads
"unknown" when the host has no readable sensor.

Every response updates the token's remaining/reset budget. RORCH stops when
`GITHUB_RATE_LIMIT_RESERVE` requests remain, resumes after `X-RateLimit-Reset`, and honors
`Retry-After` for secondary limits. During a cooldown, scaling is skipped rather than interpreting
failed API calls as zero queued jobs. Conditional-response caching is in memory, bounded to 2,048
entries, and cleared on restart.

See [`example.config.yml`](example.config.yml) for detailed examples with comments.

### Resource limits

| Setting | Description |
|---------|-------------|
| `memory_limit` | Hard memory cap per runner (e.g., `10g`, `512m`) |
| `cpu_limit` | CPU cores per runner (`0` = unlimited) |
| `work_tmpfs_size` | tmpfs over the runner work dir, `/home/runner/actions-runner/_work` (`auto` = half of `memory_limit`, a size such as `4g`, or `0` = off) |

All runners also get `--pids-limit 512` to prevent fork bombs.

The work dir holds checkouts, `node_modules` and build output, and is rewritten by every job.
Without the tmpfs it lands in the container's writable layer, i.e. on the host disk. tmpfs pages
are charged to the runner's memory cgroup, so the workspace and the job's processes share
`memory_limit`: a job that fills its workspace past that is OOM-killed, one that fills a fixed
`work_tmpfs_size` gets "No space left on device". RORCH warns at startup if `work_tmpfs_size` is
not below `memory_limit`. The work dir was never bind-mounted from the host, so jobs could not
pass `$GITHUB_WORKSPACE` paths to sibling containers before either; the tmpfs changes nothing there.

### Leftover CI containers

A job's `services:` and any `docker run` in its steps go through the host Docker socket, so they
are siblings of the runner rather than children. When a job is cancelled the runner container
dies before its cleanup step and those siblings keep running. Every ~15 minutes RORCH removes
containers older than `ci_container_max_age` minutes (default `360`, GitHub's default job
timeout; `0` disables) that are either:

- on a `github_network_*` network, i.e. a runner-created `services:` or container-job container, or
- matched by a `ci_container_patterns` entry: a name glob (`my-app-ci-*`) or `label=KEY`.

`gh-runner-*` and `rorch-*` containers are never removed, whatever the patterns say.

```yaml
ci_container_max_age: 360
ci_container_patterns:
  - my-app-ci-*
  - label=my-app-ci
```

### Runner agent versions

The published `rorch-runner` image carries the agent version that release was built with
(the `RUNNER_VERSION` default in `runner-image/Dockerfile`). For development, or to run a
different agent, build locally; local images are tagged by version, and `gh-runner:latest`
follows the newest:

```bash
./scripts/build-runner.sh                          # newest → gh-runner:2.338.2 + gh-runner:latest
RUNNER_VERSION=2.328.0 ./scripts/build-runner.sh   # older  → gh-runner:2.328.0 only
```

Pools default to the published image. A pool needing an older agent pins a local build:

```yaml
- name: legacy-ci
  owner: acme
  runner_image: gh-runner:2.328.0   # this pool only
```

If a bare-named image is missing, the orchestrator's auto-build (from the mounted
`runner-image/` context) reads the version back out of the tag and passes it to the build,
so a pinned pool never silently gets a different agent. Registry images are pulled and
never built locally.

> **The agent must be ≥ 2.327** for actions on the Node24 runtime (current `actions/*`,
> `shivammathur/setup-php@v2`). Older agents fail with
> `'using: node24' is not supported`. CI asserts this on every image build, and a weekly
> job opens an issue when upstream moves ahead of the pinned version.

### PHP in the runner image

`shivammathur/setup-php` on a self-hosted runner installs PHP with apt from the ondrej/php
PPA on Launchpad, in every job, because every runner is a fresh container. When Launchpad
is slow that one step takes 25 minutes. The runner image therefore ships PHP 8.3, 8.4 and
8.5 (default 8.4) from deb.sury.org, the same builds, with setup-php's own package set and
the extensions our workflows request (amqp, bcmath, curl, gd, gmp, igbinary, intl,
mbstring, mysql, opcache, pgsql, redis, soap, sqlite3, xml, zip; pcov and xdebug installed
but off until a job sets `coverage:`). setup-php finds the requested version installed and
reports `Switched to PHP x.y.z` or `Found PHP x.y.z` without touching apt. Workflows need
no change, but must not set `update: true`, which installs the newest PHP again in every
job. Anything not baked in (another series or extension) still installs, from deb.sury.org.

`runner-image/php-versions` names the minimum patch release per series; the build fails if
it gets an older one. `.github/workflows/php-refresh.yml` checks deb.sury.org daily (its signed `InRelease`,
verified against the vendored key `runner-image/sury-php.asc`) and, when a newer patch
release is out, opens a `fix(runner): PHP ...` PR, runs CI on it, merges it when green and
runs CI on `main`, so a PHP security release becomes a rorch patch release on its own. The
hosts take it like any release (*Deploy a release*). `./scripts/php-versions.sh check`
shows pinned against newest.

### Which repositories a pool covers

`scope: personal` and org-level pools discover repositories automatically. Two settings
control what they pick up:

```yaml
- name: personal
  owner: you
  scope: personal
  include_public_repos: false     # default — public repos are skipped
  exclude_repos:                  # list form
    - scratch
    - legacy-*
  # exclude_repos: scratch, legacy-*   # or comma-separated, same thing
```

> **Public repositories are skipped by default, and should stay that way.** A fork PR
> carries its own workflow file and chooses its own `runs-on` labels, so a self-hosted
> runner registered to a public repo lets anyone who can open a PR execute code on the
> host — the one holding `/var/run/docker.sock` and every PAT in your config. GitHub's
> own guidance is not to use self-hosted runners with public repositories. A
> fork-approval policy helps but is not a boundary: it stops first-time contributors,
> not anyone with a merged PR already.

Skipped and excluded repositories are named in the startup log, so a pool that provisions
nothing is diagnosable rather than mysterious. `exclude_repos` is editable from the
dashboard; `include_public_repos` deliberately is not — it is a posture decision that
belongs in `config.yml`.

### Runner networking and host port collisions

Runners use the host network namespace by default. That means a job's `services:` containers
bind **host** ports, so a workflow mapping `5432:5432` fails with
`Bind for :::5432 failed: port is already allocated` if the host already runs Postgres.

Three ways out, cheapest first:

1. **Map around it in the workflow** — give the service a free host port
   (`ports: ["0:5432"]` and read the assigned port), which is what most repos should do.
2. **Isolate the pool** — `network_mode: bridge` gives its runners their own namespace, so
   service containers no longer touch host ports. The trade-off: jobs can no longer reach
   host services over `localhost`.
3. **Dedicate a host** to that pool.

```yaml
- name: needs-services
  owner: acme
  network_mode: bridge      # default is "host"
```

### Gated pools: labels plus a job-started hook

A pool scales only for queued jobs whose `runs-on` labels are a subset of its runners' labels
(`runner_labels` plus the `self-hosted`, `linux` and `x64` that `config.sh` always adds), so two
pools on one repository never start runners for each other's jobs.

A label is no boundary by itself: anyone who can edit a workflow can ask for it. For a pool
that holds secrets (a deploy runner), set `job_started_hook` to a script on the host. rorch
mounts it read-only into each runner and sets `ACTIONS_RUNNER_HOOK_JOB_STARTED`, so the runner
runs it before the job's first step and a non-zero exit fails the job. Keep the script outside
any directory a job can write. It is `config.yml` only, not a dashboard tunable.

```yaml
- name: deploy-myapp          # its container prefix must not start with another pool's
  owner: acme
  repo: myapp
  runner_labels: self-hosted,linux,myapp-deploy
  max_runners: 1
  min_idle: 0
  job_started_hook: /opt/rorch-hooks/myapp-deploy.sh
```

Jobs on the ordinary pool must then ask for a label the gated runner lacks (e.g. `docker`):
`[self-hosted, linux]` alone also matches the gated runner, whose hook would fail the job.

### Isolated pools: deploy runners on a host of their own

A gated pool still shares the host with every other pool: its runners get the host Docker
socket, the pool's package caches and the toolcache, and `GITHUB_PAT`. Any job with that socket
can `docker inspect` or `docker exec` into the deploy runner and read its secrets. An isolated
pool (`isolated: true`) closes that:

- no host Docker socket, no Docker at all in the runner (`RORCH_NO_DOCKER=1`), not privileged;
- no `/opt/runner-cache` or `/opt/hostedtoolcache` mounts;
- no PAT in the runner: rorch registers each runner just in time (`generate-jitconfig`, default
  runner group, every label sent) and passes only that one-job config;
- `network_mode: bridge`, a `job_started_hook` and a `repo` are required; labels, network and
  image are fixed in `config.yml` (the dashboard cannot override them or add pools).

Run isolated pools on their own Docker host with their own orchestrator: rorch refuses a config
that mixes them with ordinary pools. The orchestrator's PAT is the only credential on that host;
make it a fine-grained token for the one repository (Administration: write for runner
registration, Actions: read for the queue).

```yaml
- name: deploy-myapp
  owner: acme
  repo: myapp
  isolated: true
  runner_labels: self-hosted,linux,myapp-deploy
  network_mode: bridge
  max_runners: 1
  min_idle: 1                   # one registered runner waiting, so a deploy starts at once
  job_started_hook: /opt/rorch-hooks/myapp-deploy.sh
```

A job that needs Docker (building images) does not belong on an isolated pool.

### Docker proxy pools: Docker for jobs, without the host socket

`docker_proxy: true` (per pool, or under `defaults:`) keeps Docker in the job, at host speed,
but takes the raw `/var/run/docker.sock` away. The `rorch-docker-proxy` service
(`orchestrator/rorch/dockerproxy`, started by `docker compose up` with the orchestrator) opens
one socket per runner in `/run/rorch-docker/<runner>/`; the runner sees it as
`/var/run/docker.sock` and `DOCKER_HOST`. The socket a call arrives on names the runner, and:

- everything the runner creates (containers, networks, volumes) gets the label
  `rorch.owner=<runner>`; exec, attach, inspect, logs, cp, export, commit, kill, stop, rm,
  connect and volume mounts are refused on objects without that runner's label, so a job cannot
  reach the orchestrator, another job or a deploy runner on the same host;
- refused outright: privileged, capabilities beyond Docker's default set, host network, PID,
  IPC, UTS, user or cgroup namespace, devices and GPUs, `seccomp`/`apparmor`/`systempaths`
  unconfined, other runtimes, cgroup parents, volume drivers and bind-type volume options,
  non-bridge networks or subnets inside 192.168.0.0/16, plugins, swarm, and every endpoint not
  in the allow list (`policy.py`);
- bind mounts only of what the GitHub runner itself mounts into `container:` jobs and Docker
  actions: `/var/run/docker.sock` becomes the runner's own proxy socket, the work dir a subpath
  of the runner's work volume (`rorch-work-<runner>`, tmpfs if `work_tmpfs_size` is set; Docker
  resolves volume subpaths without following symlinks out of it), `externals` a read-only image
  mount of the runner image, and the exact host dirs the runner container has (toolcache, pool
  caches). Any other host path is refused;
- lists, prunes and events are filtered to the runner's own objects; images, builds (BuildKit
  through `/grpc` and `/session`), pulls and pushes pass.

The runner registers with a one-job JIT config made by the orchestrator, as on isolated pools,
so no PAT enters it. A Gitea pool keeps its registration token (gitea-runner has no JIT mode).
When a runner container is gone, the proxy closes its socket and removes what still carries its
label. Without the proxy running, a docker_proxy pool starts no runners (`docker proxy not
running` in the event log); set `docker_proxy: false` to go back to the host socket.

Images: the store stays shared for reading (CI images pulled or built by one job are reused by
the next, which is where the speed comes from), but a job writes only inside its own namespace
`rorch-job/<runner name>/...` (`$RUNNER_NAME` in the job), as Docker normalizes names: tag,
commit, stdin import, `/build` `t=` and `outputs` names, and deletes. Deletes and tag sources are
resolved by inspect, and refused if any of the image's names is outside the namespace or it carries
`rorch.keep`. Image loads, URL imports, and pulls, pushes or logins to non-public registries are
refused. Proxied runners start by the registry digest of their image (`rorch/registry.py`,
re-checked every 10 minutes, last known digest kept through a registry outage), and a
`docker_proxy` pool with a local runner image tag fails config validation.
Every endpoint, query key and body field the proxy forwards is listed in
`rorch/dockerproxy/policy.py` (routes) and `schema.py`; anything else is refused. `/info` is
trimmed and `/system/df` refused. The toolcache is per pool (`/opt/runner-cache/<pool>/toolcache`).

What it does not cover: jobs of one pool share that pool's caches; BuildKit (`/grpc`) carries a
build's tags, exports, remote context and network mode inside gRPC, out of the proxy's sight, so
`docker build -t <any name>` and compose builds are not namespace-checked (pin what you run by
digest) and set
`"builder": {"entitlements": {"network-host": false, "device": false}}` in daemon.json;
`docker buildx create --driver docker-container` (setup-buildx-action's default) needs a
privileged container and is refused, use `driver: docker`.
`scripts/docker-escape-probes.sh` tries each escape through a proxy socket.

### Main-only runner pools

Use a dedicated Docker host or VM for main-only pools. RORCH rejects mixing these
pools with ordinary pools in one config and disables dashboard pool creation on
the trusted instance. Ordinary PR runners with a host socket can control their own
host. Keep its Docker storage, API access and credentials separate from the trusted
instance. In particular, credentials available to PR jobs must not be able to edit
the trusted runner group, Actions policy or protected `main` branch.

For a private repository in a GitHub organization with runner group and Actions
policy support, create a dedicated runner group (for example `ci-main`). Set
**Selected repositories** to the opted-in repo, disable public repository access
and restrict **Selected workflows** to just
`acme/myapp/.github/workflows/main-ci.yml@refs/heads/main`. Also create an
[organization Actions policy](https://docs.github.com/en/rest/actions/policies?apiVersion=2026-03-10#create-an-organization-actions-policy)
with active enforcement, a `repository_name` include of `myapp` and a
`workflow_path` include of `.github/workflows/main-ci.yml`, both with empty
exclude lists. Its `restrict_action_events` rule must allow only `push`.
Use a new workflow path and set these rules before the first run.

Use the organization runner group and policy IDs in the trusted instance's
`config.yml`. Its PAT needs repository Actions read and organization
Self-hosted runners and Administration write permissions.

```yaml
pools:
  - name: main-ci
    owner: acme
    repo: myapp
    pat: "${GITHUB_MAIN_PAT}"
    main_workflow: .github/workflows/main-ci.yml
    main_runner_group_id: 42
    main_actions_policy_id: 17
    runner_labels: main-trusted
    min_idle: 0
    max_runners: 2
    network_mode: bridge
```

In `.github/workflows/main-ci.yml`, put the jobs that should run on every push or
merge to `main`. Use the actual group name from GitHub.

```yaml
on:
  push:
    branches: [main]
jobs:
  build:
    runs-on:
      group: ci-main
      labels: main-trusted
    steps:
      - uses: actions/checkout@v4
      - run: docker info
```

RORCH counts eligible pushes and verifies the GitHub restrictions and selected
repository before each just-in-time registration. GitHub enforces the
restrictions when it schedules jobs, even while a runner is already online.
Pause and drain the pool before editing its GitHub restrictions. Follow the
[rollback steps](#roll-back) before downgrading to a version without this mode.

Each trusted runner starts its own Docker daemon on a Unix socket inside its
container. It uses privileged Docker-in-Docker on the dedicated host, with no
host socket or shared cache mounts. The runner's Docker images and build cache
disappear when RORCH removes the runner container. For reuse across jobs, pull
from a registry that PR jobs cannot write to.

## Scaling logic

```
desired_runners = min(max_runners, max(min_idle, busy + queued))
```

With federation on and a fresh peer, `queued` is this host's share of the queue (see above).

- Always keeps at least `min_idle` runners warm
- Spawns enough runners to cover all queued jobs
- Never exceeds `max_runners`
- Runners auto-deregister after completing one job

### Runner age limits

When `max_runner_lifetime` is positive, RORCH reaps idle runners at that age in minutes.
Busy runners have a separate 360-minute limit. Both limits use the container's age.
Gitea's ephemeral runner consumes its registration when it accepts a job, so RORCH
can identify assigned jobs even between steps.
If Docker cannot inspect an old runner's processes, RORCH waits until its next inspection.
Two failed inspections past the applicable limit trigger removal. Runners the aged reaper
previously saw running a job get the 360-minute limit while inspection is unavailable.
Each sweep checks up to four candidates and waits at most 15 seconds before network
pruning can proceed.
Set `max_runner_lifetime` to `0` to disable both age limits.

`/api/events` records `aged_busy_spared` when an aged runner is first spared for running
a job, `aged_busy_kill` when a busy runner reaches its limit, and `aged_kill` for other
age-based removals.

## Project structure

```
rorch/
├── docker-compose.yml       # Orchestrator, docker proxy, dashboard, MariaDB
├── .env.example             # Environment template
├── example.config.yml       # Pool config with examples
├── scripts/docker-escape-probes.sh  # tries every escape through a docker proxy socket
├── orchestrator/
│   ├── Dockerfile           # Orchestrator image (python:3.15-slim)
│   └── rorch/               # Python package; dockerproxy/ = the per-runner Docker socket filter
└── runner-image/
    ├── Dockerfile           # Runner image (ubuntu:26.04 LTS + actions-runner + PHP)
    ├── install-php.sh       # Bakes PHP for setup-php (see "PHP in the runner image")
    ├── php-versions         # Minimum PHP patch release per series
    ├── sury-php.asc         # deb.sury.org signing key (only that key)
    └── entrypoint.sh        # Registration and lifecycle script
```

## Troubleshooting

**Runners not registering:**
- Verify PAT permissions (Actions + Administration, read/write)
- Check if the PAT has access to the target org/repo
- Look at runner container logs: `docker logs gh-runner-<pool>-<id>`

**Runners killed as stuck:**
- A runner container that GitHub does not list as online or busy after `stuck_timeout` minutes
  (default 8) is killed, unless a `Runner.Worker` process is alive in it (checked with
  `docker top`; the listener only forks a worker for an accepted job). Under heavy load GitHub
  can report working runners offline, so GitHub's flags alone are not trusted to kill.
- If Docker cannot list a container's processes, stuck cleanup skips it for that tick.
  The [runner age limits](#runner-age-limits) are the backstop.
- Slow registration (busy host, slow network, rate-limited APIs) needs a higher `stuck_timeout`,
  per pool or under `defaults`
- Check orchestrator logs for "Stuck" (killed) and "sparing it" (protected) messages

**GitHub API rate limited:**
- RORCH pauses automatically until GitHub's reset or retry time
- Increase `github_poll_interval` for accounts with many repositories
- Keep `GITHUB_RATE_LIMIT_RESERVE` above zero when a PAT is shared with other tools

**Docker socket errors:**
- Ensure Docker socket is at `/var/run/docker.sock`
- Current runner images (label `rorch.docker_gid=runtime`) join the socket's group at start; the log shows `Docker socket GID <n>: runner joined group <name>`. If that line is missing, the image predates this and was built for one host's GID; switch to the published image or rebuild with `./scripts/build-runner.sh`.
- Symptom of a GID problem: runners exit immediately with `Cannot connect to Docker socket at /var/run/docker.sock` in the container logs.

## Auto-start on server boot

The orchestrator container has `restart: unless-stopped`, so once started it will survive Docker daemon restarts. To bring the compose project up automatically after a host reboot, install a systemd unit.

Create `/etc/systemd/system/rorch.service` (adjust `WorkingDirectory` to your checkout path):

```ini
[Unit]
Description=RORCH orchestrator
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=/home/domas/pr/rorch
ExecStart=/usr/bin/docker compose up -d
ExecStop=/usr/bin/docker compose down

[Install]
WantedBy=multi-user.target
```

Enable and start it:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now rorch.service
sudo systemctl status rorch.service
```

After a reboot, `docker compose ps` should show the orchestrator running without manual intervention.

## License

MIT
