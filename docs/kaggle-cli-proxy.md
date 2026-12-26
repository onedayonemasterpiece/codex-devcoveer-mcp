# Kaggle CLI proxy

The canonical DevCoveer MCP exposes one tool: `kaggle_cli`.

It passes `argv` directly to the installed host `kaggle` executable and returns the CLI exit code, stdout, and stderr. No shell is involved; non-zero CLI exit codes are returned as command results rather than MCP transport errors.

## Account routing

- Pass `project` for project-local commands. Projects named `events-bot` or beginning `events-bot-` use the `richss777` account.
- Other named projects use the `zigomaro` account.
- Omit `project` for account-wide commands on the default `zigomaro` account; the CLI runs from the DevCoveer home directory.

There is no separate profile-listing tool or manual profile override. The selected account is deterministic from the project; the response includes the selected profile and username.

## Authentication boundary

Credentials stay on DevCoveer and are read from the existing local stores:

- `richss777`: `KAGGLE_USERNAME`, `KAGGLE_KEY`, or `KAGGLE_API_TOKEN` in `/home/dev/.env`.
- `zigomaro` (the RKB account): `KAGGLE_RKB_USERNAME` and `KAGGLE_RKB_KEY` in `/home/dev/.env`, matching the existing RKB Kaggle CLI path.

The selected profile is injected only into the child CLI process. Other inherited `KAGGLE_*` environment values are removed first, and the CLI receives a fresh temporary `KAGGLE_CONFIG_DIR` so one profile cannot silently override another. Credential values are never returned.

Authentication subcommands (`kaggle auth ...`) are intentionally not exposed. They remain an operator-managed DevCoveer login/refresh task. The proxy does not start browser login flows, refresh credentials, or silently fall back to another account.

## Current live account verification (2026-12-26)

- `richss777`: `kernels list --mine --page-size 1 --csv` completed successfully and returned `richss777/parse-qtickets`.
- `zigomaro`: `datasets status zigomaro/rkb-pg-checkpoints --format json` returned `ready` (version 1188).

## Usage

Project-local RKB command:

```json
{
  "project": "regional-knowledge-base",
  "argv": ["datasets", "status", "zigomaro/rkb-pg-checkpoints", "--format", "json"]
}
```

Account-wide command on the default RKB account (omit `project`):

```json
{
  "argv": ["kernels", "list", "--mine", "--page-size", "1", "--csv"]
}
```

To run an account-wide Events Bot command, pass an Events Bot project such as `events-bot-new` as `project`; routing still uses the same deterministic rule.

`argv` contains the CLI arguments after the executable name. No shell is involved; strings and argument order are passed as supplied. The only timeout handling is process termination after the requested deadline.
