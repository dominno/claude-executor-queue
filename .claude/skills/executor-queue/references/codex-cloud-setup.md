# Set up a Codex Cloud environment

This owner-run guide applies to any repository. Finish the web diagnostic before connecting the environment to
xq. `xq.py` means the installed helper; see [Codex Cloud tasks](codex-cloud.md) for submission and review.

## Before you start

- Choose the repository, pushed branch and checks the cloud tasks will need. Review its dependency manifests,
  lockfiles and runtime requirements so setup installs only what those checks require.
- Connect GitHub in Codex web and grant the connector access to that repository.
- Install the Codex CLI (`npm install -g @openai/codex`) and run `codex login` as the owner. Use the same ChatGPT
  workspace in the CLI and web. Installation, sign-in and network probes require the owner's authorization.
- Decide the permitted package registries and any extra domains before enabling internet access.

## Create

In Codex web, open **Settings → Environments**, or create an environment from the environment picker of a new task.
Give it a recognizable name. Environments made from a desktop-app setup chat may not be visible to `codex cloud`;
create and check the environment in the web interface.

## Repositories

Select **only the one repository** this environment serves. Confirm the GitHub owner and repository before saving.
Use a separate environment for another repository rather than expanding access incidentally.

## Install script

Install the language dependencies and tools needed by the chosen checks. Pin the package manager to the exact
version chosen by the project; use its lockfile without silently updating dependencies. An unpinned Corepack can
select a newer pnpm major whose `verify-deps-before-run` auto-install fails with `ENOENT` under
`~/.local/share/pnpm`.

Adapt this commented template to the repository and base image. Replace the pnpm version placeholder before use;
keep only relevant sections. It assumes the setup shell starts in the repository root.

```sh
#!/bin/sh
set -eu

# Prefer system packages for browsers and media tools; download hosts used by
# browser installers can be blocked by the network policy. Use the package names
# available in the base image. Omit sudo when setup already runs as root.
sudo apt-get update
sudo apt-get install -y --no-install-recommends chromium ffmpeg

# For a Python project: isolate dependencies and install from the project's
# pinned requirements (substitute its actual dependency/lockfile workflow).
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

# For a Node project: select the exact project-approved pnpm version.
# Replace this placeholder, for example from package.json's packageManager field.
PNPM_VERSION='<exact-project-pnpm-version>'
corepack enable
corepack prepare "pnpm@$PNPM_VERSION" --activate
pnpm --version
pnpm install --frozen-lockfile

# Add other language dependencies and a cheap tool/version check as needed.
# Configure the test runner to use the system browser instead of downloading one.
command -v chromium
ffmpeg -version
```

Ensure the selected runtime versions satisfy the project. Test the script in the environment; an installation
success alone does not establish that the actual checks can run. Where a system package is unavailable, choose an
explicitly permitted alternative and document its required domain instead of opening all public access.

Debian-based images ship Python without `venv`/`ensurepip`: install the `python3-venv` package before any `python3 -m venv` (a render worker's tool bootstrap failed at once without it).

## Network

Enable the **package manager domains** needed for dependency installation. Keep **all public internet access off**.
Allow only named extra domains that the setup or authorized task class needs, with their purpose recorded in the
project. Do not broaden access to work around an unexplained download failure; first check whether an apt package
can supply the tool. Verify the saved policy before publishing.

## Access and privacy

- Keep **SSH off**.
- Leave **HTTP previews** and **HTTP secrets** empty.
- Leave the **VPN key unset**. A VPN key puts the cloud inside the owner's private network.
- Set privacy to **Only me**.

## Variables and secrets

Use **no secrets by default**. The agent can read every variable available to it, and commands or dependencies it
runs can read them too; a secret field is not an isolation boundary from the agent.

If a task class truly needs credentials, keep an explicit allow-list in the project describing the variable names,
required scope and purpose (never the values). Supply only narrowly scoped credentials approved for that task
class. Never supply paid-API, publishing or backup credentials. If the task cannot run within those limits, stop
and have the owner choose another workflow. Review the allow-list whenever the task class changes.

Non-secret path variables, such as a browser executable path pointing at the installed system browser, are fine.
Keep credentials out of setup scripts, prompts, tracked files and diagnostic output.

## Publish

Review the repository, script, network, access, privacy and variables. **Save, then Publish** the environment.
Saving a draft is not enough: an unpublished environment is not visible to tasks. Re-publish changes that remain
in draft, and confirm the published environment appears in the new-task picker.

## Check with a diagnostic task

Before wiring xq, select the published environment in the **web new-task picker** and run a diagnostic task on the
intended pushed branch. Generate the smoke prompt with `xq.py codex-cloud-smoke` (provided by the companion
`xq-codex-cloud-doctor-smoke` task); use that prompt in the web task. If the installed helper does not yet expose
that command, obtain the companion update before this check.

Inspect the setup log and diagnostic result: correct repository and branch, dependency installation, pinned
package manager, language runtimes, browser/media executable paths and the project's selected checks. The prompt
must not request credential values. Retain a project-local report of the environment name, date, checks and
failures without secret values. Resolve setup failures and repeat the diagnostic before submitting real work.

## Wire into xq

`codex cloud exec --env` and `codex cloud list --env` accept the **environment name or id**. The CLI fetches the
environment list first, then matches the supplied value. Use the published environment's name or actual id;
`ccarenv_…` values from a setup chat are **instance ids**, and `/local/…` app URLs identify **chats**. Neither is an
environment id.

Merge this fragment into the project's `.agents/config.json`, preserving other settings and replacing the
placeholders with the checked environment and intended pushed branch:

```json
{"codex_cloud": {"env": "<environment name or id>", "attempts": 1, "branch": "<pushed branch>"}, "limits": {"codex-cloud": 1}}
```

Run `xq.py doctor --offline --need codex-cloud` for local checks. With authorized network access, run
`xq.py doctor --need codex-cloud` and `codex cloud list --env '<environment name or id>' --limit 1 --json`.
A successful list check establishes CLI visibility, not that dependencies or secrets are correct; the web
diagnostic above establishes readiness for the selected checks. Follow the [submission flow](codex-cloud.md#flow)
with a fresh task id and an authorized pushed brief.

## Troubleshooting

### “No cloud environments are available for this workspace”

1. Confirm the CLI is signed in to the same workspace as Codex web. The owner can run `codex logout`, then
   `codex login` to select the correct account/workspace. If needed, the owner checks and edits
   `forced_chatgpt_workspace_id` in `~/.codex/config.toml`; do not have a task rewrite the owner's configuration.
2. Confirm the environment was **published**, appears in the web picker and contains the intended repository.
   A saved draft or an environment created only through a desktop setup chat may not be available.
3. Check whether the CLI is using a different `CODEX_HOME`. Compare the setting in the owner shell and the shell
   running xq; different homes can select different login/configuration state. Do not print authentication files.
4. Check the `--env` value: use the published name or id, not an instance id or local chat URL. Listing must work
   in that workspace before changing xq's configuration will help.

### Dependencies or tools fail

- For pnpm auto-install/`ENOENT` errors, pin the approved pnpm version explicitly and re-run setup. Do not rely on
  an unpinned Corepack default.
- For blocked browser or media downloads, prefer apt packages and set the runner's non-secret executable path.
  Review named domain requirements if an additional download is unavoidable.
- If a tool exists but checks fail, inspect runtime versions, working directory, lockfile installation and the
  runner's configured executable path. Publish the correction and repeat the web diagnostic.
