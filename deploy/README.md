# Deploy-side commit-signature verification

`scripts/deploy.sh` refuses to deploy a commit that is not SSH-signed by a
trusted key (CWE-345 fix, 2026-07). It verifies the tip of `origin/main` with
`git verify-commit` against an allow-list of signing keys before doing
`git reset --hard`. This closes the gap where anyone able to move `flyryan/main`
(a compromised token, a malicious force-push) would get their code executed on
the host at the next deploy.

## Trusted signers

`allowed_signers.example` is the tracked template listing the public keys we
trust to sign deployable commits:

- Ryan Duff — flyryan identity
- Ryan Duff — EMU identity
- AATF daily-pipeline CI bot (`PIPELINE_SIGNING_KEY` secret)

Add or rotate a signer by editing that file (and the real host copy). Use `*`
as the principal — the CI committer email contains `[bot]`, which the ssh
allowed-signers matcher treats as a glob character class, so a literal email
principal would silently fail to match.

## Host setup (one-time, per host)

The real allow-list is **git-ignored** and lives **outside** the working tree so
it survives `git reset --hard` / `git clean -fd`:

```bash
# on the host
cp /home/ubuntu/ai-news-aggregator/deploy/allowed_signers.example \
   /home/ubuntu/deploy_allowed_signers

cd /home/ubuntu/ai-news-aggregator
git config gpg.format ssh
git config gpg.ssh.allowedSignersFile /home/ubuntu/deploy_allowed_signers
```

`deploy.sh` also sets these two `git config` values itself each run, so they are
self-healing; the copy of `deploy_allowed_signers` is the only manual artifact.

## Emergency override

If a deploy must proceed with an unsigned tip (e.g. mid-migration), set
`ALLOW_UNSIGNED_DEPLOY=1` in the deploy environment. It is logged loudly in
`logs/deploy.log`. Use sparingly.

## Committing so your commits pass the gate

Commits to `main` must be SSH-signed. Locally that means:

```bash
git config --global gpg.format ssh
git config --global commit.gpgsign true
git config --global user.signingkey ~/.ssh/id_flyryan.pub   # or your EMU key
```

Once set, every `git commit` is signed automatically — no per-commit flag. CI
signs via the `PIPELINE_SIGNING_KEY` secret in the daily-pipeline workflow. If
an unsigned commit ever reaches the tip of `main`, the deploy aborts (visible in
`logs/deploy.log`) rather than shipping it.

# Admin panel service

The panel at `admin.aatf.ai` is a service on the host (`aatf-admin.service`, port 8200, loopback only). It runs from its own copy of the code, not from the checkout.

## Provision or change the host setup

```bash
# on the host
cd /home/ubuntu/ai-news-aggregator && sudo deploy/setup_admin_service.sh
```

It is safe to run again. It installs the user, folders, `sudo` rule and units, and then updates the service as described below. Run it after a change to `deploy/units/`, `deploy/aatf-admin-trigger` or `deploy/aatf-admin.sudoers`.

## Update the service

```bash
# on the host; "Update panel" on the panel's System screen starts the same unit
sudo systemctl start aatf-admin-redeploy && echo updated
journalctl -u aatf-admin-redeploy -n 20 --no-pager -o cat
```

`deploy/update_admin_service.sh` builds the new version in `/opt/aatf-admin/releases/<time>-<random>/` with its own virtualenv, imports it, and starts it on port 8201 with the real settings and an empty state folder. It must answer, and it must refuse a request that has no Access token. Only then does the link `/opt/aatf-admin/current` move to it and the service restart. If the new version fails before that, the running one is not touched. If it fails after the restart, the earlier version and its unit file are put back. In both cases the unit reports failure.

The running version and the one before it are kept. To go back:

```bash
sudo deploy/update_admin_service.sh --rollback
```

A rollback does not change the panel's database or the other units. If the earlier version does not work either, the one that was running is started again.

Before the first update of this kind, the service ran straight from `/opt/aatf-admin`. Those files (`admin_service/`, `scripts/` and `venv/` directly in that folder) stay as the version to go back to, and can be deleted after the second successful update.

## System screen

`admin.aatf.ai/admin/system` shows which versions run, and starts three units:

| Button | Unit | What it does |
|--------|------|--------------|
| Sync now | `aatf-git-sync` | Resets the checkout to the newest commit on `main`, if its signature is accepted |
| Rebuild site | `aatf-rebuild-web` | Builds the web image from the checkout, swaps the container if the build worked, and copies the pages to the panel. It does not sync first |
| Update panel | `aatf-admin-redeploy` | Installs the service from the checkout, as described above |

Each start is a numbered job in the panel's history. Its result comes from the journal of the unit, so the service user has to be in the group `systemd-journal`, which `setup_admin_service.sh` takes care of. A unit that ended without a record there is shown as unknown, not as a success. The nightly sync and the rebuild webhook start the same units. They show as running, but they are not jobs in the history.

`rebuild_web.sh` gives the build the newest commit that changed anything the pages are built from. The site and the panel serve it at `/_app/version.json`. An image that was built in another way has a time there, and the screen says that it does not know the commit. `update_admin_service.sh` keeps the commit of a release in the file `commit` of its folder.

The last deploy is read from the end of `logs/deploy.log`.

## Nightly sync

`aatf-git-sync.timer` starts `aatf-git-sync.service` at 04:00 UTC, in case a deploy did not arrive. `setup_admin_service.sh` installs it with `install_sync_timer.sh`, which then removes the `git pull` of the same hour from the crontab of `ubuntu`. It removes only that exact line, and only once the timer is on. To look at it:

```bash
systemctl list-timers aatf-git-sync.timer
journalctl -u aatf-git-sync -n 20 --no-pager -o cat
```

## Hero drafts

`aatf-hero-regen@<date>-NNN` makes a draft in `/var/lib/aatf-admin/heroes/<date>-NNN/`, and `aatf-publish-hero@<date>-NNN` publishes it as one signed commit. Both run as `ubuntu`. Drafts need the checkout's `venv` with the pipeline's requirements, and `OPENROUTER_API_KEY` in `hero.env`. The model is in `config/hero_image.yaml`.

The panel and these units have to match, so after a change to either, run `setup_admin_service.sh` rather than only the update.

## Set a key

Keys are in `/etc/aatf-admin/admin.env` (the panel) and `/etc/aatf-admin/hero.env` (hero images). From your own machine, with `AWS_HOST` set to the host's address:

```bash
ssh -t ubuntu@"$AWS_HOST" sudo /home/ubuntu/ai-news-aggregator/deploy/set_admin_key.py SOCIALDATA_API_KEY
```

Paste the value when it asks, and press Enter. Nothing appears while you paste. The value does not reach the screen, the shell history or a process list. The file keeps its owner and mode, and the admin service is restarted and checked.

Add `hero` to write to `hero.env` instead, or `admin hero` for both files:

```bash
ssh -t ubuntu@"$AWS_HOST" sudo /home/ubuntu/ai-news-aggregator/deploy/set_admin_key.py OPENROUTER_API_KEY admin hero
```

In `admin.env`, `SOCIALDATA_API_KEY`, `SCRAPECREATORS_API_KEY` and `OPENROUTER_API_KEY` let the panel read the balances. Without a key, Today says "Not connected" for that balance, and System says "Not set". `ADMIN_GITHUB_TOKEN` starts re-runs and reads logs. System shows whether GitHub accepts it and when it expires. With `PIPELINE_ALERT_TOKEN` there too, the panel sends one alert a day while the OpenRouter balance is low or empty.
