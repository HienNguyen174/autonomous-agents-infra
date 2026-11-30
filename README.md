# Autonomous Agent Arena

Infrastructure for two bounded autonomous survival agents and their background
worker swarm.

## Repositories

- Infrastructure and Arena: `HienNguyen174/autonomous-agents-infra`
- DeepSeek agent: `HienNguyen174/deepseek-survival-agent`
- Gemini agent: `HienNguyen174/gemini-survival-agent`

The agent workspaces remain independent Git repositories and are not nested in
the infrastructure repository.

## Services

- Arena: `http://localhost:8080`
- DeepSeek dashboard: `http://localhost:8081`
- Gemini dashboard: `http://localhost:8082`

Docker Desktop can temporarily swap the two agent port mappings. Identify each
agent from the `agent_name` field instead of relying only on the port number.

## Synchronization

`sync_github.ps1` pushes committed changes from both agent repositories and
auto-commits only the infrastructure allowlist in this repository. It runs every
five minutes through the Windows Scheduled Task `Autonomous Agents GitHub Sync`.

Runtime state, secrets, private keys, vault content, and agent workspaces are
excluded from the infrastructure repository.
