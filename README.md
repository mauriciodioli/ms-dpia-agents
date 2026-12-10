# DPIA Agents

AI agent orchestration and execution service for the [DPIA platform](https://dpia.site).

## Overview

DPIA Agents coordinates structured AI workflows, separating planning, reasoning, tool execution and result delivery. It is designed to support business research and automation through configurable providers and controlled tool access.

## Architecture

- Python and Flask API and dashboard.
- Dispatcher, planner and execution manager for job orchestration.
- Background workers and Redis-based coordination.
- SQLAlchemy and MySQL persistence.
- Provider abstraction for OpenAI Responses and an experimental, opt-in Codex integration.
- Per-job provider configuration snapshots, budget checks and permission controls.
- Isolated Codex bridge using a Unix domain socket, bounded execution and sandboxing.

## Repository structure

| Path | Purpose |
| --- | --- |
| `src/agent_engine/` | Agent orchestration and integrations |
| `src/routes/` | HTTP routes |
| `src/services/` | Application services |
| `deployment/` | Deployment assets |
| `tests/` | Automated tests |
| `docs/` | Technical documentation |

## Technology stack

Python, Flask, SQLAlchemy, MySQL, Redis, Docker, JSON Schema and OpenAI integrations.

## Documentation and development

- [Provider architecture](docs/CODEX_PROVIDER_ARCHITECTURE.md)
- [Codex bridge setup](docs/CODEX_BRIDGE_SETUP.md)
- [Provider testing](docs/CODEX_PROVIDER_TESTING.md)

Dependencies are listed in [src/requirements.txt](src/requirements.txt) and [requirements-dev.txt](requirements-dev.txt). Deployment assets and the Dockerfile provide the infrastructure starting point. A configured environment and authorized provider credentials are required; never commit credentials.

## Project status

Active development. The experimental Codex provider is disabled by default. This repository represents the agent service, not the complete DPIA platform.

**Author:** Mauricio Dioli
