# Deployment

Canonical guide for building, configuring and upgrading a private growbook installation.
Accounts and day-to-day administration are in [Administration](administration.md); backup
and restore are in [Backup and recovery](backup-and-recovery.md).

## SQLite runtime

Development, tests and production run in Linux containers with checksum-pinned SQLite
3.51.3 built from source. Application checks reject runtimes without the WAL-reset fix;
recognized fixed backports are 3.50.7 and 3.44.6 within their release series. Installing a
newer Python package alone does not establish SQLite safety. Native Windows execution is
unsupported; see [Container development](development.md#container-development).

Connections use WAL, `synchronous=FULL`, a 10-second busy timeout and `IMMEDIATE` for
explicit transactions. Image processing and file copying happen outside short database
writes. Keep the data directory on a filesystem local to the application host.

## Build and run with Docker

The Dockerfile builds a Linux production image with Waitress. Compose runs one application
process with two threads behind an existing private HTTPS reverse proxy. A running Docker
daemon is required; verify the build and deployment on the target platform.

### Build an image

```sh
docker build --tag growbook:local .
```

The multi-stage Dockerfile pins image inputs by digest, verifies native source checksums,
installs hash-pinned Python dependencies exported from `uv.lock`, compiles translations and
collects static assets. It builds SQLite and a decoder-only HEIC library chain; pip is
removed from the final runtime image. Build-time checks initialize WSGI as the default
non-root user to catch unreadable collected assets. No local databases, photos, `.env`
files or virtual environments enter the build context. The image ships the committed
`static/css/app.css`: the build copies `static/` and collects it, and no stage runs
Tailwind, so a stale stylesheet is caught by CI rather than at deploy time.

See [Dependency updates](development.md#dependency-updates) for lockfile maintenance. The
HEIC packaging boundary is described in the
[dependency notices](../third_party/README.md#heic-packaging-boundary).

### Application version and update check

Published images contain their release tag in `GROWBOOK_VERSION`. Local builds default to
**Development** and skip update checks. To stamp an unmodified release checkout built
locally:

```sh
docker build --build-arg GROWBOOK_VERSION=X.Y.Z --tag growbook:X.Y.Z .
```

Local development runs detect the checkout's Git version at startup when
`GROWBOOK_VERSION` is unset. A clean release checkout shows its tag; tracked local changes
append `-dirty`, and commits after a tag include their distance and commit hash. The footer
shows the base version and keeps the exact identifier in its tooltip. Restart the server
after changing the checkout to refresh its version. The static package version is not a
deployed release version.

Signed-in pages then request release status from the application server. The server
contacts GitHub's public latest-release API without credentials or garden data and caches
valid metadata for six hours per process; errors and rate limits are cached for one hour
and the indicator stays hidden while status is unknown. Checks use a three-second timeout
and run separately from page rendering. Set `GROWBOOK_UPDATE_CHECK=false` to disable
outbound checks; the footer links remain. Updates are installed manually, see
[Upgrade an existing installation](#upgrade-an-existing-installation).

### Configure the private installation

Copy `.env.example` to an untracked `.env` (`cp .env.example .env`, or
`Copy-Item .env.example .env` in PowerShell). Replace every placeholder; the example is
deliberately not runnable production configuration.

Generate a secret, for example:

```sh
docker run --rm growbook:local python -c "import secrets; print(secrets.token_urlsafe(64))"
```

| Setting | Meaning |
|---|---|
| `GROWBOOK_SECRET_KEY` | Random secret, at least 50 characters; keep private and preserve for recovery. |
| `GROWBOOK_SECRET_KEY_FILE` | Read the secret from a mounted file instead, for Docker or Podman secrets. The environment value wins when both are set. |
| `GROWBOOK_ALLOWED_HOSTS` | Comma-separated exact hostnames, without schemes; no wildcard. |
| `GROWBOOK_CSRF_TRUSTED_ORIGINS` | Comma-separated trusted HTTPS origins. |
| `GROWBOOK_TIME_ZONE` | Garden timezone as an IANA name; defaults to `Europe/Stockholm`. An invalid name stops startup. |
| `GROWBOOK_UPDATE_CHECK` | Check public stable release metadata; defaults to `true`. |
| `GROWBOOK_MIGRATE_ON_START` | Apply pending migrations at startup; defaults to `true`. |
| `GROWBOOK_TRUSTED_PROXY` | TCP peer IP seen by Waitress inside the container, or `*` for any peer. An empty value (the default) disables proxy header trust. |
| `PUID`, `PGID` | Non-root numeric process IDs the container runs as, and that must own `APP_DATA_PATH`. |
| `APP_DATA_PATH` | Absolute private directory on the application host's local filesystem. |
| `PROXY_NETWORK` | Existing private Docker network used by the managed reverse proxy. |
| `GROWBOOK_HOST_PORT` | Loopback port for a proxy running on the host; used only with `compose.host-port.yaml`. |

Create the data directory and give the configured UID/GID access **before** starting
containers. Compose sets the process user from `PUID`/`PGID`; the image does not implement
them itself. Compose mounts that directory at
`/data`, sets production settings, uses a read-only root filesystem and temporary scratch
storage, and limits log retention. Startup stops with the path and the ownership fix when
the directory is not writable.

Configure the existing reverse proxy to reach the application on container port `8000`
over the private network. When the proxy terminates HTTPS, set `GROWBOOK_TRUSTED_PROXY`
as described below. The proxy must discard visitor-supplied `X-Forwarded-Proto` and
`X-Forwarded-For` values and set both itself. Waitress uses those headers to recognize
HTTPS and resolve the client address for the sign-in limit. It removes host and port
forwarding headers.

With `GROWBOOK_TRUSTED_PROXY=*` proxy trust applies to every peer that can reach the
application port; a specific address trusts only that peer. Keep the port private and
limit access to the trusted proxy and trusted network peers. With proxy trust disabled
(the variable empty), forwarding headers are removed and cannot mark an HTTP request as
HTTPS. Secure cookies and HTTPS redirects stay enabled in either mode.

There are **no published host ports or bundled proxy** in `compose.yaml`. Keep access
private through LAN/VPN and HTTPS; never add public DNS exposure or router port forwarding.
Sign-in attempts are limited by the application itself, per username and connection
address, which the server resolves from the proxy header, so the proxy needs no rate
limiting of its own; see [Sign-in rate limiting](#sign-in-rate-limiting).

#### Proxy in a container (default)

Compose attaches the application to the existing private proxy network named by
`PROXY_NETWORK`. Point the proxy at `http://growbook:8000` and set
`GROWBOOK_TRUSTED_PROXY` to the proxy container's IP on that network.

```nginx
location / {
    proxy_pass http://growbook:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
}
```

#### Proxy on the host

For a proxy installed on the host, such as a NAS proxy package or a native nginx or Caddy,
publish the port on loopback with the optional override:

```sh
PUID=1000 PGID=1000 APP_DATA_PATH=/var/lib/growbook-data PROXY_NETWORK=proxy \
  docker compose -f compose.yaml -f compose.host-port.yaml up -d
```

The override binds only to `127.0.0.1:${GROWBOOK_HOST_PORT:-8000}`. With the default port,
point the proxy at `http://127.0.0.1:8000`. Set `GROWBOOK_TRUSTED_PROXY` to the TCP peer IP
that Waitress sees inside the container. When Docker forwards the connection from the
bridge gateway, use the gateway IP on that Docker network.

This Caddy site block uses the container network.

```caddyfile
garden.example.internal {
    reverse_proxy growbook:8000
}
```

A host-run Caddy uses `reverse_proxy 127.0.0.1:8000` instead; nginx and Traefik need
`X-Forwarded-Proto` set explicitly, while Caddy forwards it on its own.

#### Sign-in rate limiting

Repeated sign-in failures are limited in the application, not in the proxy: five failures
for the same username from the same connection address lock that pair out of the sign-in
page and **Operator** for up to one hour, and a successful sign-in clears the count. Every
address is counted separately, so a stranger failing sign-ins cannot lock the account owner
out, and a retry while locked out does not restart the cooloff. Counting keeps one row per
username, address and user agent: each counted failure updates that row's timestamp, every
failure in the row ages out together one hour after the row's most recent counted failure,
so a lockout can end sooner than the full hour. The address is the connection address:
behind the proxy the server resolves it from the `X-Forwarded-For` value the trusted proxy
sets when `GROWBOOK_TRUSTED_PROXY` names the proxy, and the limit itself never reads a
request header.
While a username and address are locked out, a sign-in POST is answered with a bare 429 page
instead of the form.

That row is the only authentication record Axes keeps under these settings:
`AXES_ENABLE_ACCESS_FAILURE_LOG = False` keeps no per-attempt failure table, and
`AXES_DISABLE_ACCESS_LOG = True` leaves no row for a successful sign-in. The row holds the
failure count and the filtered request data Axes records; it is removed when it expires
during later authentication activity, or earlier with `manage.py axes_reset`
(`axes_reset_username` and `axes_reset_ip` for one account or address), so a backup taken
while a lockout is active can still contain it. Successful sign-ins are still logged: Axes
emits an INFO event that the `axes` logger writes to the rotating container log, where
failed attempts and lockouts appear as well.

This says nothing about the rest of the database: Django still stores sign-in sessions and
each account's `last_login` timestamp. The retention statement above covers Axes records
only.

The CSRF cookie stays readable by the application's own JavaScript
(`CSRF_COOKIE_HTTPONLY` stays `False`) because `static/js/capture-actions.js` and
`static/js/form-feedback.js` read the `csrftoken` cookie to send their requests. The
session cookie keeps `HttpOnly`, and the content security policy keeps other scripts out.

### Initialize and start

```sh
docker compose config --quiet
docker compose build growbook
docker compose run --rm growbook python manage.py migrate --noinput
docker compose run --rm growbook python manage.py createsuperuser
docker compose run --rm growbook python manage.py check --deploy --database default
docker compose up -d growbook
docker compose logs --tail=100 growbook
```

The explicit `migrate` initializes the schema before `createsuperuser`. Later starts apply
pending migrations automatically when `GROWBOOK_MIGRATE_ON_START` is enabled.

Production settings deliberately leave HSTS include-subdomains and preload disabled;
`check --deploy` reports W005/W021 because this private installation does not claim control
of sibling domains or enroll in public preload. Other security warnings need investigation.

Then follow the [first-run checklist](administration.md#first-run-checklist): create
accounts, verify login/logout and denial of anonymous access through the configured HTTPS
hostname on the intended devices, and take a verified backup before recording real data.

### Upgrade an existing installation

The server applies pending migrations to the mounted database at startup, so an image
update does not need a separate `migrate` command. Create and verify a backup first, with
the application stopped; see [Backup and recovery](backup-and-recovery.md).

Stopping the container ends in-flight requests immediately: Waitress does not drain, so
`docker compose stop` interrupts an upload that is still being processed. That save fails
visibly in the browser and can be retried. Stop the application when it is idle if that
matters, and never stop or restart it while a backup or restore is running.

The crop-category migration removes the former free-text **Category** field on varieties
and discards its values without creating crop categories. Preserve any values you need
before upgrading, and keep the verified pre-upgrade backup. Migrated cycles get an initial
status that can be corrected through **Edit cycle**.

The month-note migration removes the shared **Month note** that earlier releases kept in
the calendar's side column, and it deletes the stored note bodies and their save receipts
as it runs, without asking. Copy anything you want to keep out of **Month note** before
you stop the container; the pre-upgrade backup preserves it until you go back to it.

The `GROWBOOK_CURRENCY` environment variable is no longer read. The currency label now
follows each browser's **Region** setting in the account menu (Swedish → SEK, English (UK)
→ GBP, English (US) → USD). Amounts are never converted, so stored numbers are unchanged,
but their currency label changes. After upgrading, pick the region whose currency matches
the one you recorded amounts in.

```sh
docker compose build growbook
docker compose stop growbook
# Create and verify a backup before continuing.
docker compose up -d growbook
docker compose logs --tail=100 growbook
docker compose run --rm growbook python manage.py migrate --check
docker compose run --rm growbook python manage.py showmigrations core diary garden economy
```

Use `docker compose pull growbook` instead of `build` when the service uses the published
image. Startup migration is serialized with a lock in `GROWBOOK_DATA_DIR`; if it fails, the
server does not start. `showmigrations` must show `[X]` for every migration and
`migrate --check` must succeed.

To run migrations separately, for example with several replicas or an external migration
job, set `GROWBOOK_MIGRATE_ON_START=false`. Then stop the application, run and verify the
migration step, and start the new image:

```sh
docker compose stop growbook
docker compose run --rm growbook python manage.py migrate --noinput
docker compose run --rm growbook python manage.py migrate --check
docker compose up -d growbook
```

With startup migration disabled, the server refuses to start while migrations are pending.

If a page returns a 500 after an upgrade and the log reports a missing column or table, the
image and the mounted database disagree. Confirm both commands use the intended data
directory, apply the migrations and restart. Do not delete the database, use `--fake` or
edit the schema by hand.

To publish a release, see [Release images](development.md#release-images).
