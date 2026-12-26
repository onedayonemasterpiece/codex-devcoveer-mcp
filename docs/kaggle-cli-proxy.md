# Kaggle CLI proxy

The canonical DevCoveer MCP exposes the installed host Kaggle CLI through two tools:

- \`kaggle_profiles\` returns the configured account identities, credential type/presence, and project routing. It does not claim that a profile has live API access.
- \`kaggle_cli\` passes the supplied \`argv\` directly to the host \`kaggle\` executable. It returns the CLI's exit code, stdout, and stderr without parsing or rewriting them.

## Project routing

- Projects whose id is \`events-bot\` or begins with \`events-bot-\` use the \`richss777\` account (alias: \`rich\`).
- All other projects use \`zigomaro\` by default.
- An explicit \`profile\` overrides automatic project routing.

Pass \`project\` when running project-local commands such as \`kernels push\`; the MCP resolves that project and runs the CLI in its checkout. Pass \`profile\` for account-wide commands that do not require a project directory.

## Authentication boundary

Credentials stay on DevCoveer and are read from the existing local stores:

- \`richss777\`: \`KAGGLE_USERNAME\`, \`KAGGLE_KEY\`, or \`KAGGLE_API_TOKEN\` in \`/home/dev/.env\`.
- \`zigomaro\`: username/key in \`/home/dev/.local/share/devcoveer/auth/kaggle/kaggle.json\`, or a modern \`access_token\` file beside it.

The selected profile is injected only into the child CLI process. Other inherited \`KAGGLE_*\` environment values are removed first, and the CLI receives a fresh temporary \`KAGGLE_CONFIG_DIR\` so one profile cannot silently override another. No credential value is returned by \`kaggle_profiles\` or added to the result object.

Authentication subcommands (\`kaggle auth ...\`) are intentionally not exposed. They remain an operator-managed DevCoveer login/refresh task. The proxy does not start browser login flows, refresh credentials, or silently fall back to another account.

## Current live profile verification (2026-12-26)

- `richss777`: the installed Kaggle CLI completed `kernels list --mine --page-size 1 --csv` successfully and returned `richss777/parse-qtickets`.
- `zigomaro`: the local legacy `kaggle.json` username/key pair is readable, but the live API call returned Kaggle's `Authentication required to call the Kaggle API` response (exit code 1). The profile is therefore present but not currently authenticated. A fresh API token placed at `/home/dev/.local/share/devcoveer/auth/kaggle/access_token` will take precedence automatically; the owner must generate/refresh that token. The proxy does not silently substitute the `richss777` account.

## Usage

\`\`\`json
{
  "project": "regional-knowledge-base",
  "argv": ["kernels", "list", "--mine", "--csv"]
}
\`\`\`

\`\`\`json
{
  "profile": "rich",
  "argv": ["kernels", "list", "--mine", "--csv"]
}
\`\`\`

\`argv\` contains the CLI arguments after the executable name. No shell is involved; strings and argument order are passed as supplied. A non-zero CLI exit code is returned as data rather than converted into a proxy error. The only timeout handling is process termination after the requested deadline.
