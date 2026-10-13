# Self-hosted GitHub Actions runner on Raspberry Pi (ARM64)

The [deployment workflow](../.github/workflows/deploy.yml) builds and deploys
Eclipsis on every push to `main`. Use this **only for a private repository with
trusted contributors**: jobs execute code on the Pi and have access to Docker,
the production application, and local secrets.

## 1. Prepare the Pi and application directory

Use a supported **64-bit** Raspberry Pi OS / Debian / Ubuntu installation.
The runner and deployment must use the same non-root Linux account that owns
`~/eclipsis` and its existing `.env` (for example, `kubadmin`, not necessarily
`pi`). All `~` paths below mean that account's home directory.

```bash
whoami
echo "$HOME"
uname -m                         # must show aarch64, not armv7l
sudo apt-get update
sudo apt-get install -y git curl ca-certificates openssh-client
sudo systemctl enable --now docker
docker version
docker compose version
docker compose up --help         # must support --wait and --wait-timeout
```

Docker is expected to be installed, including the Compose v2 plugin. If
`docker` reports permission denied, grant the service account access:

```bash
sudo usermod -aG docker "$(id -un)"
```

Log out and back in before continuing. If a runner service already exists,
restart it after changing group membership. Membership in the Docker group
is effectively **root access**; do not run the runner itself as root.

Verify the existing deployment clone:

```bash
cd ~/eclipsis
pwd                             # e.g. /home/kubadmin/eclipsis
git status --short              # resolve tracked local changes before deploying
test -f compose.yml             # this repository uses compose.yml
test -f .env                     # keep existing production credentials
chmod 600 .env
docker compose config --quiet
```

If starting from a new checkout, copy `.env.example` to `.env` and set
`POSTGRES_PASSWORD`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_ID`, and other production values before proceeding; see
[the Compose instructions](../README.md#docker-compose-api--postgresql).
Do not overwrite an existing `.env` or delete database volumes.
Compose also discovers `docker-compose.yml`, but do not leave an old second
Compose file alongside this repository's `compose.yml`.

## 2. Enable unattended, read-only Git pulls

The workflow checks code out into the runner's `_work` directory, but builds
and deploys from the **separate existing clone at `~/eclipsis`**. Checkout
credentials are not persisted. The deployment clone therefore needs its own
noninteractive authentication. Prefer a repository-scoped, read-only SSH
deploy key rather than storing a PAT in plaintext.

As the runner account, create a dedicated key (do not overwrite an existing
key; reuse it if it has already been configured):

```bash
mkdir -p ~/.ssh
chmod 700 ~/.ssh
ssh-keygen -t ed25519 -C "eclipsis Raspberry Pi deployment" \
  -f ~/.ssh/eclipsis_deploy -N ""
cat ~/.ssh/eclipsis_deploy.pub
```

In GitHub, open **jakubskibicki/eclipsis → Settings → Deploy keys → Add deploy
key**, paste **only the public key**, and leave **Allow write access unchecked**.
The private key stays on the Pi. An empty passphrase enables unattended use;
protect the account and private key accordingly.

Add this dedicated host entry to `~/.ssh/config` using an editor, preserving
any existing configuration:

```text
Host github.com-eclipsis
    HostName github.com
    User git
    IdentityFile ~/.ssh/eclipsis_deploy
    IdentitiesOnly yes
    BatchMode yes
```

```bash
chmod 600 ~/.ssh/config ~/.ssh/eclipsis_deploy
# First connection: verify the host fingerprint before accepting it.
ssh -o BatchMode=no -T git@github.com-eclipsis
```

Compare the displayed fingerprint with
[GitHub's published SSH fingerprints](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints).
Do not disable host-key checking. A successful GitHub SSH authentication test
prints a success message but exits with status **1**, because GitHub offers
no interactive shell.

```bash
cd ~/eclipsis
git remote set-url origin git@github.com-eclipsis:jakubskibicki/eclipsis.git
git switch main
GIT_TERMINAL_PROMPT=0 git pull --ff-only origin main
```

This must work without prompts. The registration token in the next section
does **not** authenticate `git pull`.

## 3. Download and verify the ARM64 runner

In the private repository, open **Settings → Actions → Runners → New
self-hosted runner**, then select **Linux** and **ARM64**. Use the version,
download URL, and SHA-256 verification command displayed by GitHub.

Runner **v2.337.0** is the latest release at the time of writing. Version
v2.320.0 was an older setup example; prefer the current supported release.
Check [actions/runner releases](https://github.com/actions/runner/releases/latest)
and replace `RUNNER_VERSION` below if GitHub shows a newer version:

```bash
mkdir -p ~/actions-runner
cd ~/actions-runner
# Use a fresh runner directory, separate from ~/eclipsis.
RUNNER_VERSION=2.337.0
archive="actions-runner-linux-arm64-${RUNNER_VERSION}.tar.gz"
curl --fail --location --output "$archive" \
  "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/${archive}"
read -r -p "Paste the SHA-256 for this ARM64 release from GitHub: " RUNNER_SHA256
printf '%s  %s\n' "$RUNNER_SHA256" "$archive" | sha256sum --check - && \
  tar xzf "$archive"
# Continue only if the checksum matched and extraction succeeded.
sudo ./bin/installdependencies.sh
rm "$archive"
```

Never extract an unverified archive. Do not unpack over an existing registered
runner; follow GitHub's update instructions instead. Keep automatic runner
updates enabled (do not use `--disableupdate`).

## 4. Register using GitHub's one-time token

On the **New self-hosted runner** page, GitHub provides a short-lived,
one-time registration token (expires after one hour). Generate a new one if it
expires. Configure as the normal runner account, **without `sudo`**:

```bash
cd ~/actions-runner
./config.sh --url https://github.com/jakubskibicki/eclipsis \
  --name gothampi-runner
```

At the token prompt, paste the token from GitHub. This avoids putting it in
shell history. Do not commit, share, or log it. Accept the default runner
group, default labels, and default work folder (`_work`). The default labels
must include **self-hosted**, **Linux**, and **ARM64**; label matching is
case-insensitive, so the workflow's `linux` label matches `Linux`.
Only register this workflow's matching runners on the intended deployment Pi,
not on other machines without the production clone.

Test interactively:

```bash
./run.sh
```

Expect **Listening for Jobs** and an **Idle** runner in repository settings.
Press `Ctrl+C` before installing the service; do not run two copies.

## 5. Install the systemd service for reboot auto-start

Use the runner's supplied service installer; no hard-coded `/home/pi` paths
or custom unit are needed:

```bash
cd ~/actions-runner
sudo ./svc.sh install "$(id -un)"
sudo ./svc.sh start
sudo ./svc.sh status
```

`svc.sh install` creates and enables the `actions.runner.*.service` unit;
`start` starts it immediately. Check the installed unit:

```bash
unit="$(cat ~/actions-runner/.service)"
systemctl is-enabled "$unit"     # enabled
systemctl is-active "$unit"      # active
sudo journalctl -u "$unit" -n 50 --no-pager
```

This runner service is separate from `eclipsis-telegram.service`. The deploy
workflow intentionally restarts that user service after updating the host
virtualenv; it does not run `docker compose down`, so the API/database volumes
and containers remain intact. The Telegram service inherits the GUI environment
from the same user's systemd manager and must not run without `DISPLAY` or
`WAYLAND_DISPLAY`.

Reboot when safe (`sudo reboot`), reconnect, and verify the runner service is
active, GitHub shows **Idle**, and `docker compose ps` in `~/eclipsis` shows
healthy containers.

## 6. Verify automatic deployment

Merge the workflow to `main` and push a normal trusted change to `main`.
Under **Actions → Deploy to Raspberry Pi**, verify these steps:

1. Checkout into `_work` with `contents: read` and no persisted credentials.
2. Switch `~/eclipsis` to `main` and pull with `--ff-only`.
3. Stop any legacy Compose Telegram poller and install host Python dependencies
   into `~/eclipsis/.venv`.
4. Build and run the default Compose services only:
   `docker compose build --no-cache` and
   `docker compose up -d --wait --wait-timeout 180`. This preserves volumes and
   leaves the `telegram` Compose profile stopped.
5. Verify **exactly HTTP 200** from both `/health` and `/db-check`. The workflow
   discovers the published API binding/port, so `API_HOST_PORT` overrides work.
6. Install and restart `eclipsis-telegram.service` with `systemctl --user`.
   The user manager must have `DISPLAY` or `WAYLAND_DISPLAY`; otherwise deploy
   fails instead of starting a GUI-dependent browser without a display.
7. Append a UTC timestamp, deployed commit, and Actions run URL to
   `~/eclipsis/deploy.log` on success. On failure, append an `ERROR` entry with
   the run URL; detailed errors remain in that run's step logs.

The Telegram poller runs on the Pi host, as the repository owner, so Selenium
can use the authenticated Chromium profile and desktop session. Check it with
`systemctl --user status eclipsis-telegram.service` and
`journalctl --user -u eclipsis-telegram.service`. Do not start a second poller
with the same Telegram token.

Deployments are serialized and running deployments are not cancelled.
Because the workflow pulls the **latest main**, it may deploy a newer commit
than the triggering push; the success log records the actual deployed commit.
GitHub may replace pending runs with newer pending runs. This workflow is
independent of the test workflow; it does not wait for CI. Protect `main`
with required tests/reviews before merging.

```bash
cd ~/eclipsis
docker compose ps
# Adjust port/bind address if overridden in .env.
curl --silent --show-error --output /dev/null --write-out '%{http_code}\n' \
  http://127.0.0.1:8000/health
curl --silent --show-error --output /dev/null --write-out '%{http_code}\n' \
  http://127.0.0.1:8000/db-check
tail -n 20 deploy.log
```

Both requests should print `200`. The log is excluded from Git and Docker
build contexts. Rotate it locally as needed. Deployment failure does not
automatically roll back; inspect the run and containers before retrying.

The deployment includes the Telegram polling service. Configure its token and
allowed user ID in the Pi's existing `.env` before deploying. `--wait` checks
API/database health and that the bot is running, not Telegram connectivity;
verify `/start` and `/health` in the authorized user's private Telegram chat.

## Security checklist

- **Private repositories only.** Never expose this production runner to
  public pull requests, forks, or untrusted code. Private visibility alone
  is insufficient: restrict collaborators and who can modify workflows.
- Protect `main` and require review of workflow, Dockerfile, and application
  changes. Do not add `pull_request`/`pull_request_target` deployment triggers.
- Keep `permissions: contents: read`, pinned checkout, and the deploy key
  read-only. Restrict any organization runner groups to this repository.
- Protect `.env`, SSH keys, runner credentials, and backups. Avoid plaintext
  PAT credential storage, printing `docker compose config` with secrets, or
  uploading unredacted logs. Revoke deploy keys/remove the runner if compromised.
- Keep OS, Docker, and runner updated. The Docker group bypasses normal host
  isolation; prefer a dedicated Pi with no unrelated sensitive workloads.
- The runner needs outbound HTTPS to GitHub and registries and SSH to GitHub
  for pulls, not inbound access from GitHub. Restrict API access to a trusted
  LAN; do not port-forward it to the Internet. See the README's API security
  warning. Back up PostgreSQL before deployment; never use `down -v`.

## Troubleshooting

| Symptom | Checks / action |
|---|---|
| Job queued / runner offline | Check `svc.sh status`, `journalctl`, GitHub runner status, and the `self-hosted`, `Linux`, `ARM64` labels. Confirm Actions is enabled and outbound connectivity works. |
| `Exec format error` | `uname -m` must be `aarch64`; use 64-bit OS and the `linux-arm64` archive, not x64/ARM32. |
| Registration token rejected | Generate a fresh token from this repository's runner settings. Registration tokens are short-lived and are not PATs or deploy keys. |
| Missing libraries / unsupported OS | Run `sudo ./bin/installdependencies.sh` and check the current runner's supported OS requirements. Upgrade the OS if needed. |
| Docker permission denied | Add the actual service user to `docker`, log in again, and restart the runner service. Do not solve this by running the runner as root or making the socket world-writable. |
| `docker compose` or `--wait` unknown | Install/update the Docker Compose v2 plugin; legacy `docker-compose` is not used. |
| `CHDIR` / Compose file not found | Check the service account's `$HOME`, clone ownership, and `~/eclipsis/compose.yml`. Use the real user's home, not `/home/pi` on a `kubadmin` installation. |
| Git prompts / `Permission denied (publickey)` | Verify the read-only deploy key, SSH alias, remote URL, key permissions, and known host fingerprint as the service user. Test `GIT_TERMINAL_PROMPT=0 git pull --ff-only origin main`. |
| Pull fails with divergence/local changes | Inspect `git status` and branch history. Resolve changes deliberately; the workflow does not force-reset or discard local work. Keep `.env` and logs untracked. |
| Unhealthy container / HTTP other than 200 | Inspect `docker compose ps` and `docker compose logs --tail=100 api db` locally; redact secrets before sharing. Check `.env`, port conflicts, database credentials, and migrations. `/db-check` tests real PostgreSQL connectivity. |
| Build timeout / disk full | Check `df -h`, `free -h`, and `docker system df`. No-cache ARM64 builds take time; adjust the job timeout if needed. Do not prune production database volumes. |
| No failure log | Check `~/eclipsis` exists and the service user can append `deploy.log`. Offline/queued jobs cannot log locally, and cancellation/power loss may prevent the failure step from running. |

Runner diagnostic files are in `~/actions-runner/_diag`; treat them as
sensitive. Workflow execution errors are in the Actions run linked from
`deploy.log`.
