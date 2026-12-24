# Hosting Scout for several people

One small server can answer for several people's vaults, each person reading only their own. This page is for whoever
runs that server: what it needs, how to set it up, watch it, back it up, go back a version, and what it costs. The
server itself, its tools and its accounts file are described in [mcp-server.md](mcp-server.md#many-vaults-on-one-server-an-accounts-file).

**What it is not.** It serves notes that each owner's own Scout already pushed to a private GitHub mirror. It runs no
scheduled runs for anyone, and as set up here it is read-only: agents can't propose changes through it.

**Not tried on a real host yet.** [What was tested](#what-was-tested) says what was, and how.

## What you need

| | |
|---|---|
| A machine | 1 GB of memory and 10 GB of disk for about ten people ([sizes](#size)). One machine: nothing here runs on two |
| HTTPS | a host that provides it, or a reverse proxy in front of `127.0.0.1:8080` |
| A mirror per person | the private GitHub repository their Scout pushes with `scoutctl delegate sync` |
| A GitHub token per mirror | fine-grained, **Contents: read** on that one repository, made by its owner |
| A release tag | v0.18.39 or later, the first with accounts. Letting people sign in needs v0.18.40 |

The person who runs the machine can read every note on it, as plain files. Each owner should know that before they
hand over a token, and can take it back by deleting the token on GitHub.

## The pieces

Everything is in `plugin/engine/deploy/mcp/`. The image is the one a single mirror uses; `accounts` as its command
makes it run `accounts.sh`, which is `scout-mcp-accounts` inside the container.

| What | Where | Lost with the machine? |
|---|---|---|
| Mirrors file: `<account> <owner>/<mirror> <token>` lines | `/run/secrets/scout-mirrors` | the only secret; keep it in your password manager |
| Accounts file: who may read what, as token **hashes** | `/srv/scout/config/accounts.yaml` | back it up |
| Audit logs: which agent called what, and when | `/srv/scout/vaults/<account>/.scout-logs/` | back them up |
| The notes | `/srv/scout/vaults/<account>` | cloned again from GitHub |

`scout-mcp-accounts` clones each mirror (with git set to check out no symlinks), updates them every ten minutes
(`SCOUT_MIRROR_REFRESH`, in seconds) and serves them. After a restart it serves the copies on disk at once and
updates them behind it. While something is missing it waits and logs what, so there is
always a running container to put it right in.

## Set it up

### On a machine with Docker

From `plugin/engine/deploy/mcp/` in a clone of this repository:

1. Write the mirrors file. The container's user is uid 10001.

   ```bash
   mkdir -m 0700 secrets
   printf 'alex example-org/alex-mirror %s\n' "<GitHub token>" > secrets/scout-mirrors
   sudo chown -R 10001 secrets && sudo chmod 0400 secrets/scout-mirrors
   ```

2. Start it, then clone the mirrors:

   ```bash
   export SCOUT_REF=v0.18.40
   docker compose -f compose.accounts.yaml up -d --build
   docker compose -f compose.accounts.yaml exec -T scout-mcp scout-mcp-accounts sync
   ```

3. Make each person's token with `scoutctl mcp token duet` (`duet` is the delegate their mirror was made for). Give
   them the token, and put its hash in an `accounts.yaml` on your own computer. `vault` is `/srv/scout/vaults/<account>`.
4. Put the file in place. The same command replaces it later; a file that doesn't load is refused and the old one
   stays:

   ```bash
   docker compose -f compose.accounts.yaml exec -T scout-mcp scout-mcp-accounts apply < accounts.yaml
   ```

5. Put HTTPS in front. With [Caddy](https://caddyserver.com), the whole configuration is:

   ```
   scout.example.com {
     reverse_proxy 127.0.0.1:8080
   }
   ```

   **Keep request paths out of the proxy's log.** A client that can't send a header has its token in the address.
   Caddy logs no requests unless told to; nginx does by default (`access_log off;`).

The compose file runs the container as an ordinary user with a read-only disk, no Linux capabilities, 1 GB of memory
and logs that are cut at 50 MB.

### On Fly.io

1. Copy `fly.accounts.toml.example` to `fly.toml` and set `app`.
2. `fly launch --no-deploy --copy-config`, then set the one secret from a mirrors file on your computer:
   `fly secrets set --stage SCOUT_MIRRORS_B64="$(base64 < mirrors | tr -d '\n')"`.
3. `fly deploy`. The first one is reported unhealthy, because there is no accounts file yet. Read `fly logs`: if it
   waits for `/srv/scout must belong to uid 10001`, run `fly ssh console -C "chown scout:scout /srv/scout"` once.
4. Run the other commands on this page as `fly ssh console --user scout -C "scout-mcp-accounts sync"`.

A Fly volume lives on one server and isn't copied anywhere else, so the backups below matter there too.

## People

- **Add one:** their line in the mirrors file, `sync`, their account in `accounts.yaml`, `apply`. No restart. (On Fly,
  setting the secret restarts the machine.)
- **Cut a client off:** set `revoked: true` on its token and `apply`. It holds from the next request.
- **Remove one:** take their account out and `apply`, take out their line, then delete `/srv/scout/vaults/<account>`.
  Their audit log stays in older backups, and their notes in any snapshot your host keeps.

## Secrets

- The mirrors file is the only one. It is mounted read-only, and the script never copies it: a token isn't in the
  image, the data folder, a clone's `.git/config`, a command's arguments, a log line or a backup. It is in the
  environment of the one `git` command that uses it. The server process runs as the same user, so it could read the
  file; it is not given it.
- Replace the file by renaming a new one over it. The next sync reads it.
- A GitHub token expires on the date its owner chose. That person's notes then stop updating, and `check` says so.
- `accounts.yaml` holds hashes, so nobody can sign in with a stolen copy. Whoever can **write** it decides who reads
  what, which is why the engine refuses one that others can write.
- If the machine may have been read by someone else, every mirror token has to be replaced by its owner, and every
  client token by you.

## Is it healthy?

Two checks, because they answer different questions:

| Check | Fails when | Use it for |
|---|---|---|
| `GET /healthz` | the server isn't running | the host's own check (both files here set it) and an outside monitor |
| `scout-mcp-accounts check [seconds]` | the accounts file doesn't load, or a mirror hasn't synced for an hour (or the seconds you give) | a job on the machine every 15 minutes that alerts you |

**`/healthz` stays green while everyone is refused.** A broken accounts file answers `503` to every call, and a
restart wouldn't help, so it isn't a health failure. Run the second check too.

An accounts file is loaded whole: after a restart, one account whose clone is missing or no longer a mirror stops
everyone. The log names it. Fix it, or `apply` a file without it.

## Backups

```bash
docker compose -f compose.accounts.yaml exec -T scout-mcp scout-mcp-accounts backup > scout-$(date +%F).tar.gz
```

Run it every day and keep the file on another machine, encrypted. It holds the accounts file, the audit logs and the
list of which account reads which mirror. It holds no token and no notes.

**Restore**, onto the same machine or a new one:

1. Start the container with an empty data folder and the mirrors file.
2. `docker compose -f compose.accounts.yaml exec -T scout-mcp scout-mcp-accounts restore < scout-2027-01-31.tar.gz`.
   It clones every mirror, puts the audit logs back, checks the accounts file and only then puts it in place. It
   refuses a data folder that already has one.
3. **Revoke again whatever you revoked after that backup was made.** An older accounts file brings those tokens back.

Try a restore on another machine before you give anyone a token, and after you change this setup.

## Updating, and going back

1. Take a backup.
2. `SCOUT_REF=<new tag> docker compose -f compose.accounts.yaml up -d --build`. Calls fail for a few seconds.
3. Run `check`, and one real call as yourself.

To go back, run the same with the old tag and **without** `--build`: `SCOUT_REF=<old tag> docker compose -f
compose.accounts.yaml up -d`. That starts the image you ran before. Building it again could pick up newer Python
packages, since a release doesn't pin them, so don't delete the last image until the new one has proved itself. On
Fly, `fly releases --image` lists the images and `fly deploy --image <that one>` goes back; Fly may remove old ones.

Going back doesn't touch the data folder:

- The accounts file stays as it is, revocations included. Take out any setting the older engine doesn't know, or it
  refuses the file.
- The caches in the vaults are rebuilt when the engine's version changes, so each person's first search is slower.
- v0.18.39 is as far back as accounts go.

## Size

Measured on a 4-core machine: twelve accounts, ten of them with 2,000 made-up notes.

| | |
|---|---|
| Memory, all of them searched | about 400 MB, file cache included |
| Disk | about 20 MB per 2,000 short notes. It grows with a mirror's history |
| First search after a start or a new engine | 2 to 5 seconds, then about 1 |
| Ten people's first searches at the same moment | the last answered after about 20 seconds: four calls run at once, for everyone |

A shared CPU will be slower. Past about 25 people, or with much larger vaults, start with 2 GB and look at the timings
in the log.

## Cost

List prices without tax, read on 2026-12-23. Check them again before you decide.

| | About ten people | About 25 people |
|---|---|---|
| **Fly.io** ([prices](https://fly.io/docs/about/pricing/), Ashburn or Secaucus) | shared-cpu-1x with 1 GB, $6.70 | shared-cpu-2x with 2 GB, $13.39 |
| 3 GB or 10 GB volume at $0.15 per GB | $0.45 | $1.50 |
| Certificate for a domain of your own | $0.10 | $0.10 |
| **Fly.io, a month** | **about $7** | **about $15** |
| **DigitalOcean** ([prices](https://www.digitalocean.com/pricing/droplets), Basic Regular) | 1 GB, $6.00 | 2 GB, $12.00 |
| Weekly backups of the machine, 20% | $1.20 | $2.40 |
| **DigitalOcean, a month** | **about $7** | **about $14** |

Traffic adds cents: answers are text, $0.02 per GB on Fly and included on DigitalOcean. Fly's first 10 GB of volume
snapshots are free. Not included: a domain name, a place for the backups, an outside monitor, a sign-in provider, and
anyone's time. The server calls no model, so there is no AI usage to pay for.

## What was tested

On 2026-12-23, with the container built from the `Dockerfile` here and started with `compose.accounts.yaml`:

- two people's tokens each read only their own notes; an unknown token and a revoked one got a `401`;
- a push and a rewritten history reached the server; with GitHub unreachable, the last copy was still served;
- a symlink committed to the accounts file arrived as a plain text file;
- no GitHub token was found in the data folder, the server's log or any process that was still running;
- a container stopped with git locks left behind started and synced again;
- the data volume was deleted and restored from a backup into a new one: the same eight calls gave the same bytes, the
  audit logs came back whole, and the revoked token stayed revoked. It took 4 seconds with two tiny vaults;
- the engine was switched from the current one to v0.18.39 and back on the same data, with the same answers.

**The two download steps were stand-ins.** The base image, Debian's packages and the engine's Python packages were not
downloaded: a local copy of Python 3.13, git and ripgrep took their place, and a small stand-in for the `typer`
library read the command line. GitHub was a local server that checks tokens the way GitHub does. So the image as it
will really be built, a real mirror, Fly.io, HTTPS and a real client are all still to be tried.

`plugin/engine/tests/unit/test_mcp_deploy.py` keeps syncing, `apply`, `backup` and `restore` under test on Linux.

## Still open

- **[Letting people sign in](mcp-server.md#let-people-sign-in)** instead of holding a token: the image has the package
  it needs, but nobody has tried it with this setup.
- **Refusing a clone that checks out symlinks** is #1208. The clones made here already pass.
- **Proposing changes** needs an inbox clone per account that can push. The image has no SSH client and the script
  sets up no inbox, and a proposal that hasn't been pushed would have to be in the backup.
- **Running Scout for people**, not only serving their notes, needs a sandbox for runs on Linux: #1205 is a draft of
  its design.
