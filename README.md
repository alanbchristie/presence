# presence

![GitHub Release](https://img.shields.io/github/v/release/alanbchristie/presence?include_prereleases)
[![codecov](https://codecov.io/gh/alanbchristie/presence/branch/main/graph/badge.svg)](https://codecov.io/gh/alanbchristie/presence)

A small Django app that simulates the presence of someone in a building by toggling a configurable process between **on** and **off** with randomised durations, constrained to a daily time window. The window can be expressed either as wall-clock times in a chosen IANA timezone or relative to local sunset/sunrise.

Originally written as a way to drive lights with non-fixed schedules so a property doesn't look obviously empty when the occupants are away.

## Features

- **Per-row configuration** stored as `Presence` model instances (admin-editable):
  - `identifier` — URL-safe RFC 1123 DNS label (unique) used in the REST API path
  - `name` — human-readable label
  - `min_on_duration`, `max_on_duration`, `min_off_duration`, `max_off_duration` (≥ 1 minute each)
  - Daily active window via `window_open` / `window_close` — each edge is either a wall-clock `HH:MM`, or a signed `±HH:MM` offset from sunset (open) / sunrise (close) using astral's built-in city database (so `-01:00` opens an hour before sunset and `+00:00` is exactly sunset/sunrise)
  - Per-row IANA `timezone` (e.g. `Europe/London`)
  - `enabled` flag to pause a row without deleting it
- **Background runner** cycles each enabled row between on/off — a dedicated container under Docker Compose (`manage.py run_runner`), or an in-process thread started from `AppConfig.ready()` under plain `runserver`:
  - First action after each window open is always a randomised **off** phase, so state doesn't snap on at the boundary
  - Active "on" periods are force-truncated at the window close
  - Persists `current_state`, `state_since`, and `next_transition_at` so the admin shows live state
- **JSON REST endpoint** at `GET /api/presence/<identifier>/`:
  - Required API key via `X-API-Key` header, matched against the presence's linked **access key** (managed in the web UI)
  - Timestamps render in the row's timezone at second precision
  - Durations render as `HH:MM`, solar offsets as `±HH:MM`
- **Docker Compose** for one-command boot: PostgreSQL (`db`), the web app (`web`) and the state-machine driver (`runner`)
- **uv**-managed virtualenv and lockfile

## Quick start (Docker)

```
./docker-up.sh
```

`docker-up.sh` resolves the application version from git (see
[Version](#version-about-modal)) and runs `docker compose build` then
`up -d` with it baked in. Forward any compose options to it, e.g.
`./docker-up.sh --profile tls`. The plain equivalent (version not baked in) is:

```
docker compose up -d --build
```

Either way this builds the image (Astral's `uv` slim base) and brings up three containers:

- `db` — PostgreSQL, the shared database
- `web` — the Django app; its entrypoint runs migrations, attempts to create an `admin/admin` superuser (idempotent) and starts the HTTP server
- `runner` — the state-machine driver (`manage.py run_runner`), started once `web` is healthy (i.e. once the schema exists)

- Admin: <http://localhost:8000/admin/> &nbsp; (`admin` / `admin`)
- API: `curl http://localhost:8000/api/presence/<identifier>/`

PostgreSQL data persists in the named volume `presence-db`. `docker compose down` keeps it; `docker compose down -v` wipes it. (Deployments upgrading from the SQLite-based stack: see [Migrating from SQLite](#migrating-from-sqlite).)

## Configuration

Docker Compose reads a `.env` file in the project root (gitignored). Copy `.env.example` to `.env` and edit. Available variables:

| Variable | Default | Purpose |
| --- | --- | --- |
| `PRESENCE_SERVER` | `gunicorn` | HTTP server: `gunicorn` (production) or `runserver` (local dev only). See [HTTP server](#http-server). |
| `PRESENCE_TRUSTED_PROXIES` | `1` | How many proxies add an `X-Forwarded-For` entry in front of the app. Keep `1` for Caddy. Set `0` when clients reach port 8000 directly. See [Client IP and the rate limiter](#client-ip-and-the-rate-limiter). |
| `DJANGO_DEBUG` | `True` | `1`/`0`, `true`/`false`, `yes`/`no`, `on`/`off`. |
| `DJANGO_SECRET_KEY` | _(insecure dev key)_ | Set this for any non-dev deployment. Generate with `python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"`. |
| `PRESENCE_DB_PASSWORD` | `presence` | PostgreSQL password shared by the `db`, `web` and `runner` services. The database publishes no host port, but set a strong value for any non-dev deployment anyway. |

### TLS (Caddy sidecar)

TLS is opt-in. The compose stack ships a [Caddy](https://caddyserver.com/) service under the `tls` profile that fronts the presence container and auto-manages certificates.

```
docker compose --profile tls up -d
```

Caddy reads `PRESENCE_DOMAIN` from `.env`:

- `PRESENCE_DOMAIN=localhost` (default) → Caddy issues a cert from its [internal CA](https://caddyserver.com/docs/automatic-https#local-https). Install the root cert (`docker compose exec caddy cat /data/caddy/pki/authorities/local/root.crt`) into your OS/browser trust store to avoid the warning.
- `PRESENCE_DOMAIN=presence.example.com` → Caddy automatically requests a Let's Encrypt certificate. Requirements: the name resolves to this host and ports 80 and 443 are reachable from the internet. Let's Encrypt expiry notifications go to the `email` address configured in the `Caddyfile`.

The app continues to listen on host port 8000 (plain HTTP) for direct curl access; Caddy serves the same upstream on 443. To go TLS-only, remove the `web.ports` mapping from `docker-compose.yml`.

`PRESENCE_DOMAIN` is also appended to `DJANGO_ALLOWED_HOSTS` automatically so Django accepts the proxied requests.

### HTTP server

`PRESENCE_SERVER` chooses which HTTP server fronts the app:

- **`gunicorn`** (default) — A mature, sync WSGI server. Use it for any deployment.
- **`runserver`** — Django's development server. Use it for local development only.

Either way the web server runs **single-worker**: the failed-login/API rate limiter uses an in-process cache that is only coherent within one process. (State transitions are driven by the separate `runner` container, so they no longer pin the worker count — a shared cache backend is the remaining prerequisite for multi-worker web.)

In both modes the entrypoint runs `python manage.py collectstatic --noinput` at boot so admin/static assets are served by [whitenoise](https://whitenoise.readthedocs.io/).

### Client IP and the rate limiter

The failed-login and API rate limiter counts failures per client IP. A client can send any `X-Forwarded-For` header, so the app trusts only the entries that its own proxies add. Each proxy adds its entry on the right, so the client IP is the entry `PRESENCE_TRUSTED_PROXIES` places from the right.

- **`1`** (default) — one proxy: Caddy in the compose stack, or the ingress controller under Helm (`web.trustedProxies`).
- **`0`** — no proxy. The limiter uses the connection's address and ignores the header. Use this when clients reach port 8000 directly (`PRESENCE_WEB_BIND=0.0.0.0`).
- **`2` or more** — more proxies that append to `X-Forwarded-For`, for example a load balancer in front of Caddy.

If the header has fewer entries than this count, the request did not pass through all the proxies, and the limiter uses the connection's address. A value that is not a whole number of 0 or more stops the app.

Container-only environment baked into `docker-compose.yml`:

- `DJANGO_DB_HOST` / `DJANGO_DB_NAME` / `DJANGO_DB_USER` / `DJANGO_DB_PASSWORD` / `DJANGO_DB_PORT` — the shared PostgreSQL connection (presence of `DJANGO_DB_HOST` selects Postgres over the SQLite fallback).
- `PRESENCE_RUN_RUNNER=false` (web only) — the dedicated `runner` container owns the state-machine loop, so the web container must not also start the in-process thread.
- `PRESENCE_SERVER=runner` (runner only) — makes the entrypoint exec `manage.py run_runner` instead of an HTTP server.
- `DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,[::1]`
- `DJANGO_SUPERUSER_*` — auto-creates the `admin/admin` superuser on first boot.

## Deploying to Kubernetes (k3s)

`helm/presence` is a Helm chart for Kubernetes **v1.36 and later** (issue
#62). The published image is multi-architecture — the release workflow builds
`linux/amd64` and `linux/arm64` — so it runs unchanged on ARM k3s nodes.

Configuration goes in a values file, the same way `.env` configures the
compose stack. Copy the example, edit it, and install:

```
cp helm/values.example.yaml helm/values.yaml     # then edit it
kubectl apply -f helm/namespace.yaml
helm upgrade --install presence ./helm/presence \
  --namespace presence -f helm/values.yaml
```

`helm/values.yaml` is git-ignored, because it holds the secret key and the
database and superuser passwords. (`helm/presence/values.yaml` — the chart's
own defaults — is a different file and stays committed.)

Prefer this to a pile of `--set` flags. The file is reviewable, it keeps
secrets out of your shell history, and it is the same on every upgrade —
whereas a `--set` you forget to repeat silently reverts that value to its
default. To keep the secrets out of the file too, create the Secret yourself
and set `django.existingSecret`; the example file shows how.

A minimal file for this deployment, which is what `helm/values.example.yaml`
contains:

```yaml
image:
  tag: "3.0.2"                   # required; which published release to run
django:
  secretKey: ...                 # required; the app will not start without it
  superuser:
    password: ...                # creates the `admin` login on first boot
postgresql:
  password: ...
ingress:
  enabled: true                  # host/class already default to
  publicPort: 8443               # presence.hopto.org on traefik
  tls:
    enabled: true
    secretName: presence-tls     # cert-manager creates this, via `acme`
compression:
  enabled: true
velero:
  fileSystemBackup: true         # this cluster runs Velero; back the database up
```

Everything else comes from the chart's defaults. Overriding one value at
install time is still fine — `--set ingress.host=elsewhere.example` on top of
`-f` works, and `-f` can be repeated to layer a per-environment file over a
common one.

To move to a newer application release, change `image.tag` and upgrade. The
chart is versioned separately and does not need to change for that — see
"Upgrading" below.

That creates the web Deployment, the runner Deployment, a single-instance
PostgreSQL StatefulSet with a PVC, a Secret, a Service and (optionally) an
Ingress. `helm/presence/values.yaml` documents every value; the ones you are
most likely to change:

| Value | Default | Purpose |
| --- | --- | --- |
| `django.secretKey` | — | **Required.** The app refuses to boot without it. |
| `django.existingSecret` | `""` | Use a Secret you manage instead (keys: `django-secret-key`, `db-password`, `superuser-password`, `w3w-api-key`). |
| `django.superuser.password` | `""` | Creates the `admin` superuser on first boot. Unset means no admin login. |
| `image.tag` | — | **Required.** Which published release to run, e.g. `3.0.2`. The chart deliberately has no default, so upgrading the app is a one-line change here and never needs a new chart. |
| `ingress.enabled` / `ingress.host` | `false` / `presence.hopto.org` | Publish via the cluster ingress. The host is added to `DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS` automatically. |
| `ingress.className` | `traefik` | k3s's built-in ingress controller. |
| `ingress.publicPort` | `0` | The port of the public URL, when it is not the scheme's default. Added to `DJANGO_CSRF_TRUSTED_ORIGINS`, which must match the browser's `Origin` header exactly. |
| `ingress.tls.enabled` / `ingress.tls.secretName` | `false` / `""` | Serve HTTPS from a certificate Secret (cert-manager creates it; it need not exist beforehand). |
| `ingress.tls.clusterIssuer` | `acme` | The cert-manager `ClusterIssuer` asked to fill that Secret. Blank it to manage the certificate yourself. |
| `web.trustedProxies` | `1` | How many proxies add an `X-Forwarded-For` entry in front of the web pod. `1` is the ingress controller. See [Client IP and the rate limiter](#client-ip-and-the-rate-limiter). |
| `compression.enabled` | `false` | Compress responses via a Traefik `compress` middleware. Requires Traefik's CRDs. |
| `postgresql.enabled` | `true` | Turn off to use `externalDatabase.*` instead. |
| `postgresql.persistence.size` | `2Gi` | PVC size (k3s defaults to the `local-path` storage class). |
| `velero.fileSystemBackup` | `false` | Back the database up, as a `pg_dumpall` taken by Velero's backup hooks. Needs Velero and its node-agent on the cluster. |
| `nodeSelector` | `{}` | Pin the pods, e.g. `kubernetes.io/arch: arm64` on a mixed cluster. |

**Serve it over TLS.** With `DJANGO_DEBUG` off — the default, and the only
sane setting for a cluster — the app sets secure cookies and redirects HTTP
to HTTPS, so a plain-HTTP ingress will bounce browsers to a port nothing is
listening on. Traefik terminating TLS is enough: Django trusts its
`X-Forwarded-Proto` (`SECURE_PROXY_SSL_HEADER`), exactly as it trusts Caddy's
in the compose stack.

### Upgrading

The chart and the application are versioned independently, and `image.tag`
is what joins them. There is no `appVersion` and no default tag — the chart
never implies a version, so an application release never obliges a chart
release.

To move to a newer application version, edit `image.tag` in your values file
and upgrade:

```
helm upgrade --install presence ./helm/presence \
  --namespace presence -f helm/values.yaml
```

Both Deployments use the `Recreate` strategy, so the old pod stops before the
new one starts — no rolling window in which two runners drive one database, or
two web workers hold separate rate-limit caches. Expect a few seconds of
downtime on every upgrade; that is the deliberate trade. The PostgreSQL pod
is not restarted by an application upgrade: its pod labels carry neither the
app nor the chart version, so only a change to the database's own
configuration rolls it. Migrations run from
the web pod's entrypoint as usual, and the runner's init container waits for
them.

Leaving `image.tag` unset fails the render with a message naming it, rather
than quietly deploying something you did not choose.

### TLS and compression (replacing the Caddy sidecar)

In Kubernetes, Traefik and cert-manager between them do everything the
compose stack's Caddy sidecar does — the chart deploys no Caddy, and the
`tls` compose profile is only for the non-Kubernetes deployment.

| Caddy's job (`Caddyfile`) | Kubernetes equivalent |
| --- | --- |
| Let's Encrypt issuance and renewal | cert-manager |
| TLS termination, `reverse_proxy web:8000` | Traefik, via this chart's Ingress |
| `encode zstd gzip` | `compression.enabled=true` (see below) |

`SECURE_PROXY_SSL_HEADER` needs no change: Traefik sets `X-Forwarded-Proto`
exactly as Caddy does, so `request.is_secure()` is true and
`SECURE_SSL_REDIRECT` does not loop.

With cert-manager, name the Secret it should create; the issuer defaults to
`acme`, this cluster's `ClusterIssuer`:

```yaml
ingress:
  enabled: true
  tls:
    enabled: true
    secretName: presence-tls    # cert-manager creates this
    clusterIssuer: acme         # the default; set it if yours differs
compression:
  enabled: true
```

The chart writes that name into a `cert-manager.io/cluster-issuer`
annotation, and **it must match an issuer that already exists**. A name that
does not fails silently and completely: cert-manager parks the
`CertificateRequest` on `Referenced "ClusterIssuer" not found`, so the Secret
never appears, and Traefik then drops the entire Ingress rather than just its
TLS — leaving the site serving Traefik's self-signed default certificate with
a 404 behind it. Check both after an install:

```
kubectl -n presence get certificate,certificaterequest
kubectl -n kube-system logs deploy/traefik | grep -i 'error configuring tls'
```

Set `ingress.annotations` yourself to override the annotation entirely (for a
namespaced `Issuer`, say) — an explicit value is never overwritten — or blank
`clusterIssuer` to keep cert-manager out of it and manage the Secret by hand.

**If the site is not published on :443.** Give the chart the port the browser
actually uses:

```yaml
ingress:
  publicPort: 8443
```

This deployment's router will not forward :443, so it forwards :8443 to the
cluster instead. Django compares `CSRF_TRUSTED_ORIGINS` against the browser's
`Origin` header verbatim, and that header carries a non-default port, so
without this the login POST is rejected as a CSRF failure even though
everything else works. `ALLOWED_HOSTS` needs no port — Django strips it
before matching there.

`compression.enabled` renders a Traefik `Middleware`
(`traefik.io/v1alpha1`, the v3 API group) and references it from the Ingress
with a `traefik.ingress.kubernetes.io/router.middlewares` annotation. It is
opt-in because that CRD only exists on Traefik clusters, and it requires
`ingress.enabled` — the chart refuses to render otherwise, rather than
producing a middleware nothing uses. Any middleware reference you set
yourself is appended to, not overwritten.

Static files are compressed either way: whitenoise pre-compresses them
during `collectstatic` and serves them with the matching `Content-Encoding`.
This setting adds compression for the dynamic HTML.

### Backups (Velero)

The database is the only thing in the release worth keeping. The web and
runner pods declare no volumes at all, and the only thing they write outside
the database is `collectstatic` output, which lands in the container's own
filesystem and is rebuilt on every boot.

[Velero](https://velero.io) — already installed on this cluster — backs it
up as a **`pg_dumpall`**, not as a copy of the data directory (issues #71,
#73). Turn it on with:

```yaml
velero:
  fileSystemBackup: true
```

which annotates the PostgreSQL pod with a pair of backup hooks and the
volume they write into:

```yaml
annotations:
  backup.velero.io/backup-volumes: pg-dumpall-vol
  pre.hook.backup.velero.io/command: >-
    ["/bin/sh","-c","PGPASSWORD=\"$POSTGRES_PASSWORD\" pg_dumpall
     --username \"$POSTGRES_USER\" --clean --if-exists
     > /var/lib/postgresql/dumps/backup.sql"]
  post.hook.backup.velero.io/command: >-
    ["/bin/sh","-c","rm -f /var/lib/postgresql/dumps/backup.sql"]
```

Every backup therefore: dumps the whole cluster into `pg-dumpall-vol`, a
200Mi volume that exists only for this; copies that volume; then deletes the
dump. Velero waits for the pod's volume backups to be processed before it
runs post hooks, so the `rm` cannot beat the copy. Between backups the
volume sits empty.

**Why not just copy the data directory?** Because File System Backup reads a
volume one file at a time while PostgreSQL carries on writing to it, so the
copy can be torn *across* files — not merely crash-consistent, but a set of
files that never existed together. There is no snapshot to hide behind: the
cluster's default `local-path` storage class has no CSI snapshotter, which
is why FSB is in play at all. A `pg_dumpall` is a consistent view of the
same data, taken through a transaction, and it loads into any PostgreSQL
rather than only a byte-compatible one. So `data` is deliberately **not** in
the `backup-volumes` list.

Two more things worth knowing:

- **Velero's node-agent must be running.** It is what reads the volume;
  annotate a pod on a cluster without it and the backup finishes
  `PartiallyFailed` instead of succeeding. That is why the value defaults to
  off.
- **The hook timeout is Velero's, not the chart's.** Velero allows a hook 30
  seconds by default, which a large dump would overrun — and a pre-hook that
  times out fails the backup. The chart asks for `5m`; raise
  `velero.dump.timeout` if the database ever grows into it.
- **Turn volume snapshots off on the schedule.** Velero tries a native
  snapshot of every PVC unless told not to, and there is no cloud disk behind
  a `local-path` PV to snapshot. With the AWS plugin configured that fails the
  backup with `missing region in aws configuration` and marks it
  `PartiallyFailed` even though the dump was copied perfectly well. Set
  `spec.template.snapshotVolumes: false` on the Schedule — this backup does
  not depend on snapshots, which is the whole point of it. Supplying a region
  would only move the failure further along.

| Value | Default | Purpose |
| --- | --- | --- |
| `velero.fileSystemBackup` | `false` | Take the dump and back it up. |
| `velero.dump.size` | `200Mi` | Size of the volume the dump is written to. |
| `velero.dump.timeout` | `5m` | How long Velero allows each hook. |

The dump volume takes the database's own `storageClass` and `accessMode`,
and the whole arrangement is skipped when
`postgresql.persistence.enabled` is false — a database that dies with its
pod is not one to back up.

#### Turning it on for a release that is already running

The dump volume is a second `volumeClaimTemplate`, and Kubernetes does not
allow `volumeClaimTemplates` to change on a StatefulSet that already exists
— `helm upgrade` fails with `Forbidden: updates to statefulset spec for
fields other than 'replicas', ... are forbidden`. Delete the StatefulSet,
then upgrade:

```
kubectl -n presence delete statefulset presence-postgresql
helm upgrade --install presence ./helm/presence \
  --namespace presence -f helm/values.yaml
```

The database survives that. Deleting a StatefulSet does not delete its
claims — the chart sets no `persistentVolumeClaimRetentionPolicy`, so both
default to `Retain`, which you can confirm with:

```
kubectl -n presence get statefulset presence-postgresql \
  -o jsonpath='{.spec.persistentVolumeClaimRetentionPolicy}'
```

so `data-presence-postgresql-0` outlives it and the replacement pod mounts
the same volume it did before. The database is down between the two
commands. The same applies in reverse if you ever turn backups off.

**Do not use `--cascade=orphan` here.** Keeping the old pod alive through the
upgrade looks like the gentler option, but it wedges: the new StatefulSet
adopts a pod whose volumes no longer match its template, and a pod's volumes
cannot be changed after it is created. The controller creates the new PVC,
fails to patch the pod, and gives up before the point where it would roll
it — on every sync, indefinitely:

```
Warning  FailedUpdate  statefulset/presence-postgresql
  Update Pod presence-postgresql-0 ... failed error: Pod "presence-postgresql-0"
  is invalid: spec: Forbidden: pod updates may not change fields other than
  `spec.containers[*].image` ...
```

Meanwhile `pg-dumpall-vol-presence-postgresql-0` sits `Pending` for ever,
because `local-path` binds on first consumer and the pod that would consume
it is the one the controller cannot create. If you are already in that
state, delete the pod by hand — `kubectl -n presence delete pod
presence-postgresql-0` — and the StatefulSet builds the replacement
correctly.

#### Checking a backup actually contains something

```
velero backup describe <backup-name> --details
kubectl -n velero get podvolumebackups
```

`pg-dumpall-vol` should be listed as `Completed` with a non-zero size. A
zero-byte or missing volume means the pre-hook failed — `velero backup logs
<backup-name>` shows the hook's output.

#### Restoring

A restore is two steps, because the backup holds a dump rather than a data
directory. Velero brings the objects and the dump volume back; you load the
dump.

```
velero restore create --from-backup <backup-name> --include-namespaces presence
```

The `data` volume comes back **empty** — it is deliberately not in the
backup — so PostgreSQL initialises a new cluster on it and the web
entrypoint migrates an empty schema onto it. What matters is `backup.sql`,
which comes back in the dump volume. Stop the app, load it, start the app:

```
kubectl -n presence scale deploy/presence-web deploy/presence-runner --replicas=0
kubectl -n presence exec presence-postgresql-0 -- sh -c \
  'psql -U "$POSTGRES_USER" -d postgres -f /var/lib/postgresql/dumps/backup.sql'
kubectl -n presence scale deploy/presence-web deploy/presence-runner --replicas=1
```

Scaling the app down first matters: the dump's `DROP DATABASE presence`
cannot run while a client is connected to it. Connect to the `postgres`
database, not `presence`, for the same reason. Two errors are expected and
harmless — you are logged in as the role the dump is trying to recreate, and
`psql` carries on past both:

```
ERROR:  current user cannot be dropped
ERROR:  role "presence" already exists
```

Nothing else is needed afterwards. `pg_dumpall` carries `django_migrations`
and `auth_user` along with the application tables, so the restored database
is already at the right migration and the admin login is the one you had —
there is no `migrate` or `createsuperuser` step to run by hand.

#### Rehearsing a restore

Restore into a scratch namespace beside the live one, with
`--namespace-mappings`, and load the dump exactly as a real restore would:

```
velero restore create rehearsal \
  --from-backup <backup-name> \
  --include-namespaces presence \
  --namespace-mappings presence:presence-rehearsal \
  --exclude-resources ingresses.networking.k8s.io,middlewares.traefik.io \
  --wait
kubectl -n presence-rehearsal scale deploy --all --replicas=0

kubectl -n presence-rehearsal exec presence-postgresql-0 -- sh -c \
  'psql -U "$POSTGRES_USER" -d postgres -f /var/lib/postgresql/dumps/backup.sql'
kubectl -n presence-rehearsal exec presence-postgresql-0 -- sh -c \
  'psql -U "$POSTGRES_USER" -d presence -tAc "SELECT identifier FROM presence_presence ORDER BY identifier"'

kubectl delete namespace presence-rehearsal
velero restore delete rehearsal --confirm
```

The copy carries the same resource names as the live release, so those are
the commands you would really run. Exclude the Ingress and its middleware, or
the copy claims the live hostname; scaling the Deployments to nothing keeps
the restored app off the data while you compare it.

**Do not add `persistentvolumes` to that exclude list.** It looks like the
tidy thing to do, and it quietly guts the restore. Velero skips a PV whose
reclaim policy is `Delete` and *resets the claim* so it provisions a fresh
volume; excluding PVs skips that reset, leaving the claim pointing at the PV
the live namespace is using. The pod then never schedules, so Velero — which
creates `PodVolumeRestore`s only once the pod is scheduled — never moves the
dump, and the restore still reports `Completed`, with an empty volume and a
pod stuck at `Init:0/1` on `restore-wait`. Pre-creating the claims to work
around that only makes it worse: Velero skips them as `already exists` and
creates no `PodVolumeRestore` at all.

Check the data really moved, rather than trusting `Completed`:

```
kubectl get podvolumerestores -A
```

That should show `Completed` with the same byte count as the
`podvolumebackups` entry for the backup you are trusting. The same number
twice means you rehearsed with the same artifact, end to end.

Last rehearsed 2026-08-15 against `daily-namespaced-backup-20260815095525`:
Velero restored the 40,069-byte dump into a fresh volume, and the identifiers
and row counts came back matching the live database, with only the two errors
above.

### What the chart will not let you scale

Two replica counts are pinned to `1` in the templates rather than exposed as
working values, because raising either one breaks the application:

- **The runner.** Exactly one runner process may drive a given database;
  two would fight over every presence row's `current_state` and
  `next_transition_at`.
- **The web role.** The failed-login/API rate limiter counts attempts in an
  in-process `LocMemCache`, so a second replica would hand a caller a second
  independent budget. (This is the same constraint that keeps gunicorn at
  `--workers 1`.)

Both Deployments therefore also use the `Recreate` update strategy: the
default `RollingUpdate` briefly runs an extra pod, which is precisely what
must not happen. A shared cache backend is the prerequisite for scaling the
web role — until then, don't.

Startup ordering mirrors compose's `depends_on` conditions with init
containers, because a pod whose dependency is not ready simply dies and gets
restarted:

- the **web** pod waits for the database to accept connections, then its
  entrypoint applies the migrations, as it does under compose;
- the **runner** pod waits for those migrations using the read-only
  `manage.py migrate --check`, so `migrate` keeps the single owner it has
  under compose and no two processes ever apply it concurrently.

## Migrating from SQLite

Before issue #47 the compose stack stored everything in a SQLite file on the
`presence-data` volume. The database is now PostgreSQL (volume `presence-db`),
so existing deployments carry their data across once, using
`scripts/sqlite_to_postgres.sh` (plain Django `dumpdata`/`loaddata`):

```
# 1. Old stack still running (SQLite image/volume):
./scripts/sqlite_to_postgres.sh dump      # writes ./presence-dump.json
./scripts/sqlite_to_postgres.sh counts    # note the row counts

# 2. Update to the new compose file, then:
docker compose up -d db web               # web's entrypoint migrates Postgres

# 3. Load and verify, then start the runner:
./scripts/sqlite_to_postgres.sh load
./scripts/sqlite_to_postgres.sh counts    # must match step 1
docker compose up -d runner
```

User password hashes, access-key values and foreign keys survive verbatim.
Keep the old `presence-data` volume until the counts match — it is the
rollback. Local non-Docker development is unaffected: without `DJANGO_DB_HOST`
the app still uses SQLite (`PRESENCE_DB_PATH`, or `db.sqlite3` in the
checkout).

## Version (About modal)

The version shown on the **About** modal is `settings.VERSION`, resolved once
when the process starts (`presence_site/settings.py`):

1. If the `VERSION` environment variable is set and non-blank, that value wins.
2. Otherwise it is resolved from git, the same way CI computes it:
   `git describe --tags --exact-match` (an exact tag) falling back to
   `git rev-parse --short HEAD` (the short commit SHA).
3. If git is unavailable (no binary, no `.git`, or a shallow clone with no tag)
   it is `dev`.

So a plain `runserver` from a checkout reports the right version automatically:

| Situation | `VERSION` shown | Example |
| --- | --- | --- |
| `VERSION` env var set | that value | whatever you set |
| unset, HEAD is exactly a tag | the tag | `1.1.0` |
| unset, HEAD is *not* on a tag | short commit SHA | `8148bd0` |
| unset, git unavailable | the built-in default | `dev` |

(The exact-match step needs the tag present locally; run `git fetch --tags`
first, since creating a GitHub release only makes the tag on the remote.)

**CI** (`.github/workflows/build.yml`) computes the value and bakes it into the
image as a build arg — released images are tagged automatically, nothing to do.

**Docker, built locally** — the image has no `.git`, so the git fallback can't
run inside the container; `VERSION` must be set at **build** time (not just at
`up`). `./docker-up.sh` does this for you; the manual equivalent is:

```
VERSION=$(git describe --tags --exact-match 2>/dev/null || git rev-parse --short HEAD) \
  docker compose build
docker compose up -d
```

**`runserver` (no Docker)** — nothing required; the version is read from git in
your working tree. To override it, export `VERSION` before launching.

## Publishing images (Docker Hub)

Publishing a GitHub **Release** triggers `.github/workflows/release.yml`, which
builds a multi-architecture image (`linux/amd64` and `linux/arm64`) and pushes
it to Docker Hub as `DOCKERHUB_USERNAME/presence`, tagged with the release
version and `:latest`. The same workflow can be run manually via
**workflow_dispatch** (which publishes only the version tag, not `:latest`).

It needs two repository settings:

- `DOCKERHUB_USERNAME` — a repository **variable** (Settings → Secrets and
  variables → Actions → Variables) holding the Docker Hub account/namespace.
- `DOCKERHUB_TOKEN` — a repository **secret** holding a Docker Hub access token.

The username is a variable rather than a secret so it can gate the workflow:
when `DOCKERHUB_USERNAME` is unset the publish job is skipped entirely, so forks
without Docker Hub credentials publish nothing.

## API

`GET /api/presence/<identifier>/` returns a JSON object describing the row, where `<identifier>` is the row's RFC 1123-style identifier (e.g. `living-room`, `sequence-a`). The `X-API-Key` header must carry the value of the access key linked to that presence (create and manage keys on the **Access keys** page). Presences at the same location may share a key, but a key cannot be used at more than one location. Example:

```
$ curl -s -H "X-API-Key: my-secret" http://localhost:8000/api/presence/living-room/ | jq .
{
  "id": 1,
  "identifier": "living-room",
  "name": "Living room",
  "enabled": true,
  "access_key": "Living room key",
  "timezone": "Europe/London",
  "min_on_duration": "00:15",
  "max_on_duration": "01:30",
  "min_off_duration": "00:05",
  "max_off_duration": "00:45",
  "window_open": "-01:00",
  "window_close": "01:30",
  "city": "London",
  "state": "off",
  "state_since": "2026-05-11T18:21:30+01:00",
  "next_transition_at": "2026-05-11T19:42:11+01:00",
  "in_window": true,
  "now": "2026-05-11T18:48:02+01:00"
}
```

The same call via [HTTPie](https://httpie.io/) (header syntax is `Name:Value`):

```
$ http GET http://localhost:8000/api/presence/living-room/ X-API-Key:my-secret
HTTP/1.1 200 OK
Content-Type: application/json
...

{
    "id": 1,
    "identifier": "living-room",
    "name": "Living room",
    ...
}
```

HTTPie is in the `dev` dependency group; install it locally with `uv sync --group dev` (or run on demand with `uvx httpie`).

- Missing or wrong `X-API-Key` (it must match the presence's linked access key) → `403`.
- Unknown identifier → the same `403`, so callers cannot discover which presences exist.
- Repeated failures from one client address → `429` for a while.

## Development (without Docker)

Requires Python 3.14+ and [uv](https://docs.astral.sh/uv/).

```
uv sync                                 # create .venv, install pinned deps
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

The runner thread also boots from `runserver` (the `PRESENCE_RUN_RUNNER` gate defaults to true), so local dev stays self-contained — no second process needed. Code edits trigger Django's autoreloader, which restarts the runner cleanly.

## Project layout

```
manage.py
pyproject.toml          # uv-managed
uv.lock
Dockerfile
docker-compose.yml
entrypoint.sh           # per-role startup: web pre-steps + server / run_runner
helm/presence/          # Helm chart (Kubernetes v1.36+, ARM-friendly k3s)
scripts/                # sqlite_to_postgres.sh one-time data migration
.env.example
presence_site/          # Django project (settings, urls)
presence/               # The app
    models.py           # Presence model + window helpers (absolute and solar)
    runner.py           # State-machine loop (runner container or dev thread)
    management/         # run_runner command (the runner container's process)
    views.py            # JSON API + presence/access-key web UI
    auth.py             # X-API-Key check against a presence's access key
    forms.py            # Presence/location/access-key forms
    admin.py            # ModelAdmin with row-tz formatted columns
    migrations/
```

## Caveats

- Exactly **one** runner process may drive the state machine per database. Docker Compose satisfies this with the dedicated `runner` container (the web container's in-process thread is gated off with `PRESENCE_RUN_RUNNER=false`); the Helm chart with a one-replica `Recreate` Deployment; plain `runserver` with one in-process thread. Never run both, or scale `runner` beyond one replica — the copies race on the same rows.
- The web container stays **single-worker** because the rate limiter's in-process cache is only coherent within one process; a shared cache backend is the remaining prerequisite for multi-worker web.
- Outside Docker (no `DJANGO_DB_HOST`) the database is a local SQLite file — fine for development; deployments get PostgreSQL via compose.
- Solar windows depend on astral's built-in city database (~390 cities). Names are validated against that database when a row is saved.

## License

[MIT](./LICENSE).
