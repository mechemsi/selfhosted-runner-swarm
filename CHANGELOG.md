## [1.8.7](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.8.6...v1.8.7) (2026-12-18)

### Bug Fixes

* **runner:** PHP 8.3.38, 8.4.29, 8.5.14 ([#81](https://github.com/mechemsi/selfhosted-runner-swarm/issues/81)) ([f3fe5fc](https://github.com/mechemsi/selfhosted-runner-swarm/commit/f3fe5fc828349ee3b191f7268e1eb95e58f8d732))

## [1.8.6](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.8.5...v1.8.6) (2026-12-16)

### Bug Fixes

* **runner:** bump agent to 2.339.0 ([#79](https://github.com/mechemsi/selfhosted-runner-swarm/issues/79)) ([d82a84f](https://github.com/mechemsi/selfhosted-runner-swarm/commit/d82a84fbc5f4d4d292220164d52ca75e5cc93f3d)), closes [actions/runner#4836](https://github.com/actions/runner/issues/4836) [#77](https://github.com/mechemsi/selfhosted-runner-swarm/issues/77)

## [1.8.5](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.8.4...v1.8.5) (2026-12-13)

### Bug Fixes

* revert private toolcache per runner ([#74](https://github.com/mechemsi/selfhosted-runner-swarm/issues/74)) ([1589585](https://github.com/mechemsi/selfhosted-runner-swarm/commit/1589585e82bc63518c4bfe4f59b366372e79b549))

## [1.8.4](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.8.3...v1.8.4) (2026-12-12)

### Bug Fixes

* **runner:** give each runner a private toolcache over the shared one ([#74](https://github.com/mechemsi/selfhosted-runner-swarm/issues/74)) ([659205a](https://github.com/mechemsi/selfhosted-runner-swarm/commit/659205a2e73cd374b1b83605394d4fb493f83646))

## [1.8.3](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.8.2...v1.8.3) (2026-12-12)

### Bug Fixes

* **scan:** ignore linux-libc-dev in the image scans until 2027-03-12 ([#72](https://github.com/mechemsi/selfhosted-runner-swarm/issues/72)) ([62b7c1a](https://github.com/mechemsi/selfhosted-runner-swarm/commit/62b7c1a299acd817b8dbf16e2d35ca5778edaa59))

## [1.8.2](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.8.1...v1.8.2) (2026-12-11)

### Bug Fixes

* **scan:** also scan the newest runs GitHub's status listings leave out ([#71](https://github.com/mechemsi/selfhosted-runner-swarm/issues/71)) ([da42e64](https://github.com/mechemsi/selfhosted-runner-swarm/commit/da42e645a5b9d22b2a82ac938cc09fb7a38afe2e))

## [1.8.1](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.8.0...v1.8.1) (2026-12-06)

### Bug Fixes

* **runner:** protect revisioned Node toolcache refresh (CF-284) ([#64](https://github.com/mechemsi/selfhosted-runner-swarm/issues/64)) ([e44ae64](https://github.com/mechemsi/selfhosted-runner-swarm/commit/e44ae64a53d6139a5ffe4702dfca3798c83124d9))

## [1.8.0](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.7.0...v1.8.0) (2026-12-04)

### Features

* **pools:** jit registration for socket pools, remote host metrics ([#67](https://github.com/mechemsi/selfhosted-runner-swarm/issues/67)) ([34d637e](https://github.com/mechemsi/selfhosted-runner-swarm/commit/34d637eb29797f77347a68f8800a7b3ce3b873a0))

## [1.7.0](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.6.4...v1.7.0) (2026-12-03)

### Features

* **pools:** isolated pools for deploy runners ([#63](https://github.com/mechemsi/selfhosted-runner-swarm/issues/63)) ([d8c7c23](https://github.com/mechemsi/selfhosted-runner-swarm/commit/d8c7c2311eb3a1456825bc58164972ee5482512e))

## [1.6.4](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.6.3...v1.6.4) (2026-12-03)

### Bug Fixes

* **reaper:** preserve busy runners during inspection failures (CF-270) ([#61](https://github.com/mechemsi/selfhosted-runner-swarm/issues/61)) ([4594da7](https://github.com/mechemsi/selfhosted-runner-swarm/commit/4594da7559e90fb73fbd1c5d61dfb3b9e880a84b))

## [1.6.3](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.6.2...v1.6.3) (2026-11-30)

### Bug Fixes

* **dashboard:** preserve distinct inspection failures (CF-118) ([#60](https://github.com/mechemsi/selfhosted-runner-swarm/issues/60)) ([50a808a](https://github.com/mechemsi/selfhosted-runner-swarm/commit/50a808ad80b2e676f815e463cc62c14a2511e4a0))

## [1.6.2](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.6.1...v1.6.2) (2026-11-26)

### Bug Fixes

* **scaling:** reject inconsistent trusted runner inventories (CF-205) ([#56](https://github.com/mechemsi/selfhosted-runner-swarm/issues/56)) ([84217ea](https://github.com/mechemsi/selfhosted-runner-swarm/commit/84217ea3df1366ffea81360bda97dbffd60bdae7))

## [1.6.1](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.6.0...v1.6.1) (2026-11-26)

### Bug Fixes

* **scaling:** isolate unreadable repositories in personal pools (CF-95) ([#54](https://github.com/mechemsi/selfhosted-runner-swarm/issues/54)) ([1848713](https://github.com/mechemsi/selfhosted-runner-swarm/commit/18487132da8f543f5f2c3642ce814ab4623a3ac7))

## [1.6.0](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.5.2...v1.6.0) (2026-11-26)

### Features

* **runner:** isolate main-only pools (CF-147) ([#55](https://github.com/mechemsi/selfhosted-runner-swarm/issues/55)) ([e4aeb56](https://github.com/mechemsi/selfhosted-runner-swarm/commit/e4aeb56e915e43d9cdef33bea5761cbe1d860e58))

## [1.5.2](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.5.1...v1.5.2) (2026-11-23)

### Bug Fixes

* **runner:** bake PHP into the runner image, back on Ubuntu 26.04 LTS ([#53](https://github.com/mechemsi/selfhosted-runner-swarm/issues/53)) ([c926f2a](https://github.com/mechemsi/selfhosted-runner-swarm/commit/c926f2aa51f888c63427ed156835c2f73658ec21))

### Reverts

* **deps:** mariadb 13 -> 11 (database majors are prepared, not merged) ([#50](https://github.com/mechemsi/selfhosted-runner-swarm/issues/50)) ([83a0225](https://github.com/mechemsi/selfhosted-runner-swarm/commit/83a0225ce1708f58248223997683b7c2f887faf9))

## [1.5.1](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.5.0...v1.5.1) (2026-11-06)

### Bug Fixes

* **runner:** bump agent to 2.338.2 and keep one open audit issue ([#41](https://github.com/mechemsi/selfhosted-runner-swarm/issues/41)) ([b1dd9f1](https://github.com/mechemsi/selfhosted-runner-swarm/commit/b1dd9f15e9d76e0b0b501ad0a732dc81db672d5f)), closes [#31](https://github.com/mechemsi/selfhosted-runner-swarm/issues/31) [#35](https://github.com/mechemsi/selfhosted-runner-swarm/issues/35) [#37](https://github.com/mechemsi/selfhosted-runner-swarm/issues/37) [#37](https://github.com/mechemsi/selfhosted-runner-swarm/issues/37)

## [1.5.0](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.4.0...v1.5.0) (2026-11-06)

### Features

* **federation:** equal-peer scaling across orchestrators ([#40](https://github.com/mechemsi/selfhosted-runner-swarm/issues/40)) ([556be98](https://github.com/mechemsi/selfhosted-runner-swarm/commit/556be98da55bdfbceac47fa313a6576b1127074b))

## [1.4.0](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.3.0...v1.4.0) (2026-11-04)

### Features

* **pools:** overflow host support with instance and queued_min_age ([#39](https://github.com/mechemsi/selfhosted-runner-swarm/issues/39)) ([5e52d86](https://github.com/mechemsi/selfhosted-runner-swarm/commit/5e52d8614021bdc91a74113e653d69ea7f97e703))

## [1.3.0](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.2.5...v1.3.0) (2026-11-02)

### Features

* **pools:** add a gitea provider for Gitea Actions runners ([#38](https://github.com/mechemsi/selfhosted-runner-swarm/issues/38)) ([8de1a6e](https://github.com/mechemsi/selfhosted-runner-swarm/commit/8de1a6e105fd7d18167cbbd01d5c5ed2e306a8f1))

## [1.2.5](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.2.4...v1.2.5) (2026-11-01)

### Bug Fixes

* **deps:** bump flask to 3.1.3, pymysql to 1.2.3, pyyaml to 6.0.3 ([#36](https://github.com/mechemsi/selfhosted-runner-swarm/issues/36)) ([45e8bd8](https://github.com/mechemsi/selfhosted-runner-swarm/commit/45e8bd885c444a8d9d6c896c3b44fd48a7f2eecd))

## [1.2.4](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.2.3...v1.2.4) (2026-10-24)

### Performance Improvements

* **github:** share one queue scan between pools on the same repository ([#34](https://github.com/mechemsi/selfhosted-runner-swarm/issues/34)) ([3d11401](https://github.com/mechemsi/selfhosted-runner-swarm/commit/3d1140155fbfa480bb4f253e4fdbd82c3a9cb7ca))

## [1.2.3](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.2.2...v1.2.3) (2026-10-23)

### Bug Fixes

* **dashboard:** upgrade next to 16.4.1 for two critical advisories ([#33](https://github.com/mechemsi/selfhosted-runner-swarm/issues/33)) ([881e868](https://github.com/mechemsi/selfhosted-runner-swarm/commit/881e868cf301d52421b45d55d7061c309c174887))

## [1.2.2](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.2.1...v1.2.2) (2026-10-23)

### Bug Fixes

* **github:** count queued jobs in pending workflow runs ([#32](https://github.com/mechemsi/selfhosted-runner-swarm/issues/32)) ([97c9de7](https://github.com/mechemsi/selfhosted-runner-swarm/commit/97c9de75a5d74505ce99f27267db087229a96fda))

## [1.2.1](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.2.0...v1.2.1) (2026-10-06)

### Bug Fixes

* **scaler:** count only the pool's own runners as busy or idle ([#30](https://github.com/mechemsi/selfhosted-runner-swarm/issues/30)) ([e0a7d42](https://github.com/mechemsi/selfhosted-runner-swarm/commit/e0a7d4292b90068057759b11b4fe58123549a4e8))

## [1.2.0](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.1.2...v1.2.0) (2026-10-06)

### Features

* **pools:** label-aware scaling and a per-pool job-started hook ([#29](https://github.com/mechemsi/selfhosted-runner-swarm/issues/29)) ([8986699](https://github.com/mechemsi/selfhosted-runner-swarm/commit/8986699b5d3c8625f18ca18ba9fcadb9f0dd6c6f))

## [1.1.2](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.1.1...v1.1.2) (2026-10-04)

### Bug Fixes

* **security:** clear fixable Trivy findings in the published images ([#28](https://github.com/mechemsi/selfhosted-runner-swarm/issues/28)) ([aaa7ac0](https://github.com/mechemsi/selfhosted-runner-swarm/commit/aaa7ac00617aa4ad7c736f9ac04ff3b586fb9126))

## [1.1.1](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.1.0...v1.1.1) (2026-10-04)

### Bug Fixes

* **server:** serve the API with waitress instead of the Flask dev server ([#27](https://github.com/mechemsi/selfhosted-runner-swarm/issues/27)) ([2ee4d67](https://github.com/mechemsi/selfhosted-runner-swarm/commit/2ee4d67bb019a5381280c59f461ae6532fcc9969))

## [1.1.0](https://github.com/mechemsi/selfhosted-runner-swarm/compare/v1.0.0...v1.1.0) (2026-10-04)

### Features

* publish images to GHCR on release and pull them on the host ([#26](https://github.com/mechemsi/selfhosted-runner-swarm/issues/26)) ([949d358](https://github.com/mechemsi/selfhosted-runner-swarm/commit/949d35864e03cfba4eb1a9fad333ca1330e9ec9c))

## 1.0.0 (2026-10-04)

### Features

* add max_runner_lifetime backstop to reap leaked/hung runners ([0dc3fa6](https://github.com/mechemsi/selfhosted-runner-swarm/commit/0dc3fa61756f084ac34cb310c956b1688ec5288e))
* add max_total_runners global ceiling across all pools ([f62f5ad](https://github.com/mechemsi/selfhosted-runner-swarm/commit/f62f5ad7249661520f7ff0be5c56b6f89c09ead4))
* harden the API for network exposure — scoped tokens, brute-force guard, stable token ([#5](https://github.com/mechemsi/selfhosted-runner-swarm/issues/5)) ([12d1c3f](https://github.com/mechemsi/selfhosted-runner-swarm/commit/12d1c3f38e09b2262883bd15e9170596cb9fc5d8))
* MariaDB store and a Next.js gateway so the dashboard can face the network ([#6](https://github.com/mechemsi/selfhosted-runner-swarm/issues/6)) ([d3acae1](https://github.com/mechemsi/selfhosted-runner-swarm/commit/d3acae15fd14f1f19653245d97fe53b99ced37c5))
* release with semantic-release and report the running version ([#25](https://github.com/mechemsi/selfhosted-runner-swarm/issues/25)) ([334b8cc](https://github.com/mechemsi/selfhosted-runner-swarm/commit/334b8cc4fa84c29729aa23a94ed3d779a2a932b0))
* support personal account runner pools ([8cff22c](https://github.com/mechemsi/selfhosted-runner-swarm/commit/8cff22c68f0b8dae7dc7b109b97c5d6bd3146d1f))

### Bug Fixes

* build the runner image for the host's docker GID ([6492297](https://github.com/mechemsi/selfhosted-runner-swarm/commit/6492297e4c60274a42da8b67ff790a3d4670ccc8))
* **docker:** prune networks no container uses, every tick ([#19](https://github.com/mechemsi/selfhosted-runner-swarm/issues/19)) ([32cedfa](https://github.com/mechemsi/selfhosted-runner-swarm/commit/32cedfadcb060c09fd2c9a85092a58848461c336))
* enforce GitHub API rate budget ([8aa76f0](https://github.com/mechemsi/selfhosted-runner-swarm/commit/8aa76f0cc498df616ea1e39d06f3397f86b74390))
* flag incomplete queue scans; keep typed pool limits on a failed save ([#13](https://github.com/mechemsi/selfhosted-runner-swarm/issues/13)) ([cdf2bcd](https://github.com/mechemsi/selfhosted-runner-swarm/commit/cdf2bcdb0bf81947b9a1a3984092dc9237fc91a2))
* rebuild the runner image when it goes missing ([7c5e7b5](https://github.com/mechemsi/selfhosted-runner-swarm/commit/7c5e7b5d9515ccc27867346cb80d5a489bdb5750))
* recover the dashboard API after a host reboot ([#11](https://github.com/mechemsi/selfhosted-runner-swarm/issues/11)) ([7f5fbc3](https://github.com/mechemsi/selfhosted-runner-swarm/commit/7f5fbc35a309adca1f632bc7d93753e99f444a9f))
* **runner:** add build-essential (gcc) for CGO / go test -race ([#2](https://github.com/mechemsi/selfhosted-runner-swarm/issues/2)) ([71744f7](https://github.com/mechemsi/selfhosted-runner-swarm/commit/71744f7036c2fc5ae7fdec596bbcca93bdd13127))
* **runner:** bump RUNNER_VERSION 2.323.0 -> 2.335.1 for node24 support ([#1](https://github.com/mechemsi/selfhosted-runner-swarm/issues/1)) ([1541b13](https://github.com/mechemsi/selfhosted-runner-swarm/commit/1541b131bc40376d399b5991ee7ee554109d4aee))
* **runner:** keep build-essential instead of installing it twice ([#3](https://github.com/mechemsi/selfhosted-runner-swarm/issues/3)) ([fe82853](https://github.com/mechemsi/selfhosted-runner-swarm/commit/fe82853dd416c9948ba7f8931ec05978c1952aab)), closes [#2](https://github.com/mechemsi/selfhosted-runner-swarm/issues/2)
* satisfy CI source checks ([b6333fa](https://github.com/mechemsi/selfhosted-runner-swarm/commit/b6333fa77f1761e909ab05731d67a257e0510a93))
* **scaler:** never reap a runner that is running a job as stuck ([#22](https://github.com/mechemsi/selfhosted-runner-swarm/issues/22)) ([94b70d6](https://github.com/mechemsi/selfhosted-runner-swarm/commit/94b70d6c04e524bca681208ac31c714d4950adb8))
* **security:** stop logging the first 20 characters of every PAT ([#16](https://github.com/mechemsi/selfhosted-runner-swarm/issues/16)) ([09cefcb](https://github.com/mechemsi/selfhosted-runner-swarm/commit/09cefcb6d30a8282a51c75bbf623edb72433a167))

### Performance Improvements

* cache personal repository discovery ([1e521f4](https://github.com/mechemsi/selfhosted-runner-swarm/commit/1e521f41728af61841216763c20e569a9e15fbe7))
* **docker:** share runner image layers across agent versions ([#21](https://github.com/mechemsi/selfhosted-runner-swarm/issues/21)) ([32f8f87](https://github.com/mechemsi/selfhosted-runner-swarm/commit/32f8f87d275807fa733b86d0707f1163ea806f88))
* **orchestrator:** default to one tick worker per pool ([#24](https://github.com/mechemsi/selfhosted-runner-swarm/issues/24)) ([b22ee9b](https://github.com/mechemsi/selfhosted-runner-swarm/commit/b22ee9bd1de9fe58887f32b89d6c2f25ffb6e0bd))
* parallelize repository orchestration ([f981ad4](https://github.com/mechemsi/selfhosted-runner-swarm/commit/f981ad4767dec07c2ea622830709e70305309dc0))
* **runner:** mount the work dir as tmpfs and reap leftover CI containers ([#20](https://github.com/mechemsi/selfhosted-runner-swarm/issues/20)) ([fd5df14](https://github.com/mechemsi/selfhosted-runner-swarm/commit/fd5df1424cfb6082a30f37947050c6530807e59d))
* **store:** index tick_snapshots on (pool, id) ([#18](https://github.com/mechemsi/selfhosted-runner-swarm/issues/18)) ([ddc7349](https://github.com/mechemsi/selfhosted-runner-swarm/commit/ddc7349f611a041e5d608082e89ee31a27c37319))
* tick pools independently and stop serialising every GitHub request ([#23](https://github.com/mechemsi/selfhosted-runner-swarm/issues/23)) ([14280ac](https://github.com/mechemsi/selfhosted-runner-swarm/commit/14280accb52afa7c1a1a1210f310160d9fdb6d07))
