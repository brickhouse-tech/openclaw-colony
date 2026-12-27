# Changelog

All notable changes to this project will be documented in this file. See [commit-and-tag-version](https://github.com/absolute-version/commit-and-tag-version) for commit guidelines.

## [0.1.4](https://github.com/brickhouse-tech/openclaw-colony/compare/v0.1.3...v0.1.4) (2026-12-27)

## [0.1.3](https://github.com/brickhouse-tech/openclaw-colony/compare/v0.1.2...v0.1.3) (2026-12-20)

## [0.1.2](https://github.com/brickhouse-tech/openclaw-colony/compare/v0.1.1...v0.1.2) (2026-12-14)

## 0.1.1 (2026-12-11)

### Features

* **colony:** dispatcher + worker CLI — real work flows through the queue ([df72466](https://github.com/brickhouse-tech/openclaw-colony/commit/df724664741afb8298f6798bfcf977751d66107b))
* **colony:** postcondition-gated completion — close the turn-completed != work-happened gap ([105775c](https://github.com/brickhouse-tech/openclaw-colony/commit/105775c6d55daee64eb15931e7e1319109dc12b2))
* durable worker-colony pattern + 0-loss MVP ([7a83532](https://github.com/brickhouse-tech/openclaw-colony/commit/7a83532c91a4bdb04f4108cc77d79b868e1f6868))
* **reaper:** live durability core wired as an OpenClaw cron ([e755d40](https://github.com/brickhouse-tech/openclaw-colony/commit/e755d4034ef7b199afd9beda16f2cdbf6fdab8ec))

### Bug Fixes

* work with current AgentRQ (assignee=agent); add CI, Dependabot, e2e harness ([b33af67](https://github.com/brickhouse-tech/openclaw-colony/commit/b33af6763afc8b715fafc6c45ea173072cecadc5)), references [#1749](https://github.com/brickhouse-tech/openclaw-colony/issues/1749)
