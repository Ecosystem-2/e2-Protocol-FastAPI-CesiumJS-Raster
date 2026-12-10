# Deployment

Running the service with Docker, locally or on a public host.

## Prerequisites

- Docker and Docker Compose 20.10 or newer
- A MongoDB instance ([Atlas free tier](https://www.mongodb.com/cloud/atlas) is sufficient)
- A GCS service-account key at `data/gcs_credentials.json` — see
  [GCS credentials](gcs-credentials.md)

## Quick start

```bash
# 1. Confirm the credentials file is in place
ls -la data/gcs_credentials.json

# 2. Configure the environment
cp .env.example .env
$EDITOR .env

# 3. Build and start
docker compose up -d

# 4. Watch it come up
docker compose logs -f
```

The minimum you must set in `.env`:

```bash
MONGO_URI=mongodb+srv://username:password@cluster.mongodb.net/
GCS_BUCKET=your-bucket-name
DEMO_API_BASE=http://localhost:8080/api/climate-indices
CESIUM_ION_TOKEN=your-cesium-ion-token
```

Once running:

- API documentation — <http://localhost:8080/docs>
- Demo workflow — <http://localhost:8080/demo/>

Stop with `docker compose down`.

## The image

A multi-stage build on `python:3.13-slim`. The builder stage installs GDAL and the Python
dependencies with uv; the runtime stage copies only what is needed. Roughly 400–500 MB, mostly
GDAL.

It runs as a **non-root user**, and the GCS key is expected as a **read-only volume mount**,
never baked into the image:

```bash
docker build -t e2-protocol-fastapi-cesiumjs-raster:latest .

docker run -d \
  -p 8080:8080 \
  --env-file .env \
  -v $(pwd)/data/gcs_credentials.json:/app/data/gcs_credentials.json:ro \
  e2-protocol-fastapi-cesiumjs-raster:latest
```

`GOOGLE_APPLICATION_CREDENTIALS` is adjusted to the container path automatically, so the same
`.env` works locally and in Docker.

## Deploying to a public host

### `DEMO_API_BASE` must be the public URL

This is the step that catches people. `DEMO_API_BASE` is fetched by JavaScript running in the
**user's browser**, not by the container. If it says `localhost`, the browser resolves that to
the user's own machine and the demo silently fails.

| Component | Runs where | URL to use |
|---|---|---|
| Container healthcheck | Inside the container | `localhost:8080` |
| Demo frontend | The user's browser | The public URL |

So on a public host:

```bash
DEMO_API_BASE=https://climate.your-domain.com/api/climate-indices
CESIUM_ION_TOKEN=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...
```

Restart and verify from a machine that is not the server:

```bash
docker compose down && docker compose up -d
curl https://climate.your-domain.com/api/climate-indices/config
```

Leave the healthcheck URLs in `Dockerfile` and `docker-compose.yml` as `localhost:8080` — they
run inside the container.

### Open the port

```bash
# ufw
sudo ufw allow 8080/tcp

# firewalld
sudo firewall-cmd --permanent --add-port=8080/tcp && sudo firewall-cmd --reload
```

### Terminate TLS with a reverse proxy

```nginx
server {
    listen 443 ssl;
    server_name climate.your-domain.com;

    ssl_certificate     /path/to/cert.pem;
    ssl_certificate_key /path/to/key.pem;

    location / {
        proxy_pass http://localhost:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
```

The bundled `docker-compose.yml` assumes Traefik for routing and certificates. Any reverse
proxy works, or you can expose the port directly — though see the warning below before doing
that.

## Before you expose an instance publicly

Two things are wide open by default and are your responsibility to close.

**There is no authentication.** No API keys, no sessions, no authorisation checks. Anyone who
can reach the service can upload rasters, consume your GCS quota and delete stored selections.
Put authentication in front of it — reverse-proxy auth, an API gateway, or a private network.

**CORS allows all origins.** `app/core/middleware.py` sets `allow_origins=["*"]`, which is
convenient in development and wrong in production. Restrict it to your frontend's origin.

Beyond those: uploads are validated for content type and size, MongoDB connections use TLS via
`certifi`, and the container runs as a non-root user. Those are handled.

## Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `MONGO_URI` | Yes | MongoDB connection string |
| `MONGO_DB` | No | Database name, defaults to `climate_indices` |
| `MONGO_ASSETS_COLLECTION` | No | Defaults to `assets` |
| `GCS_BUCKET` | Yes | Bucket for rasters |
| `GCS_PREFIX` | No | Key prefix within the bucket |
| `GOOGLE_APPLICATION_CREDENTIALS` | Yes | Path to the service-account key |
| `DEMO_API_BASE` | For remote hosts | Public API URL, used by the browser |
| `CESIUM_ION_TOKEN` | For the demo globe | Cesium Ion access token |
| `LOG_LEVEL` | No | Defaults to `INFO` |
| `WEB_CONCURRENCY` | No | Uvicorn worker processes. Set it to the number of CPU cores available. The image defaults to `2`; see below |
| `SOURCE_URL` | Yes, if network-facing | Where users can get the Corresponding Source. AGPL section 13 is unmet without it |
| `SOURCE_REVISION` | No | The commit the image was built from. Baked in by CI, not set by hand |
| `GDAL_DISABLE_READDIR_ON_OPEN` | Recommended | Set to `EMPTY_DIR`; see below |
| `VSI_CACHE` | Recommended | Set to `FALSE`; see below |

### GDAL tile-visibility settings

If freshly uploaded rasters return "file not found" from the tile endpoint, GDAL is caching a
negative lookup. Set these in the container environment:

```yaml
environment:
  GDAL_DISABLE_READDIR_ON_OPEN: "EMPTY_DIR"
  VSI_CACHE: "FALSE"
```

Do **not** use `CPL_VSIL_CURL_CACHE_SIZE=0` — GDAL 3.10.x rejects that value and silently
falls back to its minimum cache size, so it does not do what it appears to.
[Troubleshooting](troubleshooting.md#newly-uploaded-files-return-file-not-found-when-serving-tiles)
covers the symptom in full.

### Workers

Uvicorn reads `WEB_CONCURRENCY` as its number of worker processes. Set it to the number of CPU
cores available where the service runs; the image defaults to `2`. Each worker loads GDAL and the
app on its own, at roughly 200 to 400 MB, so check there's memory for them. Set it in the compose `environment`
to override it without rebuilding.

Each worker keeps its own GDAL `/vsigs/` cache. A worker that's served a raster remembers its
COG checksum, and clears its cache when the checksum in Mongo changes, so a re-upload through
one worker doesn't leave the other serving the old file.

### Converting old uploads to COGs

Uploads before the COG conversion stored a byte copy of the raw file as `.cog.tif`, with no
internal tiling or overviews. `app/climate_indices/backfill_cogs.py` converts them. It runs
locally, with a `.env` pointing at production (`MONGO_URI`, `MONGO_DB`, `GCS_BUCKET`,
`GCS_PREFIX`, `GOOGLE_APPLICATION_CREDENTIALS`):

```bash
uv run python -m app.climate_indices.backfill_cogs                          # dry run, lists what it would convert
uv run python -m app.climate_indices.backfill_cogs --raster-id <uuid> --apply
uv run python -m app.climate_indices.backfill_cogs --limit 5 --apply
uv run python -m app.climate_indices.backfill_cogs --apply
```

It picks assets whose `storage.raw.checksum` matches `storage.cog.checksum`, so a rerun only
picks up what's left. The dry run prints each raster's stored and real CRS and the total bytes
it would download; anything not really in EPSG:4326 is marked, since its polygon stats change
once its COG is reprojected. It also counts assets with no `storage.cog` at all, which it
can't select or convert. With `--apply` it downloads the raw file, converts it, replaces
the `.cog.tif`, then updates `storage.cog` and corrects `storage.raw.crs`. It refuses to write
an asset whose `storage.cog.uri` doesn't match the bucket and `GCS_PREFIX` in the `.env`, and
exits non-zero if anything failed.

## Branches and images

| Branch | Purpose | Image build |
|---|---|---|
| `development` | Active development | Manual |
| `testing` | UAT and staging | Automatic on push |
| `deployment` | Production | Requires a release tag |

Feature work branches from `development`. Anything likely to be unstable should get its own
branch and merge back when it settles. The workflows are in `.github/workflows/`.

## Publishing images

The workflows push to Docker Hub as `$DOCKER_USERNAME/<stage>-visengine-middleware`, where the
stage comes from `REPO_STAGE` at the top of each workflow file. They authenticate with two
repository secrets, `DOCKER_USERNAME` and `DOCKER_PASSWORD`. Both are already set on this
repository, so the setup below is only needed on a fork or when a token is rotated.

### Creating a Docker Hub access token

Use an access token rather than your account password, since a token can be scoped and revoked
on its own.

1. Logged into Docker Hub, select the downward triangle next to your username at the far right.

    ![Docker Hub navigation bar](https://github.com/E2-RJ/Assets_ecosystem2/blob/main/Screenshot_Dockerhub-NavBar.png?raw=true)

2. In the dropdown, enter your **account settings**.

    ![Docker Hub account dropdown](https://github.com/E2-RJ/Assets_ecosystem2/blob/main/Screenshot_Dockerhub-Dropdown.png?raw=true)

3. In the left sidebar, select **Security**.

    ![Docker Hub security settings](https://github.com/E2-RJ/Assets_ecosystem2/blob/main/Screenshot_Dockerhub-Security.png?raw=true)

4. To the right of the Access Tokens heading, click the blue **New Access Token** button.

    ![Docker Hub new access token button](https://github.com/E2-RJ/Assets_ecosystem2/blob/main/Screenshot_Dockerhub-AddToken.png?raw=true)

5. Set the description and permissions. Read and Write is enough, since the workflows only push.

    ![Docker Hub token permissions](https://github.com/E2-RJ/Assets_ecosystem2/blob/main/Screenshot_Dockerhub-NewToken.png?raw=true)

6. Copy the token now. Docker Hub shows it once and will not show it again.

    ![Docker Hub generated token](https://github.com/E2-RJ/Assets_ecosystem2/blob/main/Screenshot_Dockerhub-Token.png?raw=true)

### Storing it as a repository secret

1. In the navigation bar below the repository name, select **Settings**.

    ![GitHub repository navigation bar](https://github.com/E2-RJ/Assets_ecosystem2/blob/main/Screenshot_Repo-Bar.png?raw=true)

2. In the sidebar, select **Secrets and variables**.

    ![GitHub repository settings sidebar](https://github.com/E2-RJ/Assets_ecosystem2/blob/main/Screenshot_RepoSettings-Sidebar.png?raw=true)

3. With the subsection expanded, select **Actions**.

    ![GitHub Actions secrets](https://github.com/E2-RJ/Assets_ecosystem2/blob/main/Screenshot_Repo-Secrets.png?raw=true)

4. There should already be two repository secrets, `DOCKER_USERNAME` and `DOCKER_PASSWORD`. Add
   them if not. `DOCKER_PASSWORD` holds the access token, not the account password.

    ![Existing Docker credentials](https://github.com/E2-RJ/Assets_ecosystem2/blob/main/Screenshot_Docker_Credentials.png?raw=true)

5. To replace an existing value, select the pencil icon against that secret. GitHub will not
   show you the current value, only let you overwrite it.

### Cutting a production release

Pushes to `testing` and `unstable` build automatically. Production does not: it waits for a
published release, so nothing reaches the production tag by merging alone.

1. In the left sidebar of the repository, select **Releases**, then **Draft a new release**.
2. Type a [version number](https://semver.org/) into the tag field and choose "Create new tag
   on publish".
3. Set the target branch to `deployment`.
4. Write the title and description, or select "Generate release notes".
5. Press **Publish release**, then watch the build finish under Actions.

## Operating it

```bash
docker compose ps                              # status
docker compose logs -f                         # follow logs
docker compose exec api bash                   # shell in the container
docker compose up -d --build                   # rebuild and restart
docker compose build --no-cache                # rebuild ignoring cache
docker compose down                            # stop
```

Raise the log level while diagnosing:

```bash
LOG_LEVEL=DEBUG docker compose up
```

## When the container will not start

Check `docker compose logs` first. The three common causes:

**`FileNotFoundError: data/gcs_credentials.json`** — the key is missing or the volume mount
path is wrong. See [GCS credentials](gcs-credentials.md).

**`ServerSelectionTimeoutError`** — MongoDB is unreachable. Verify `MONGO_URI`, and check the
IP allowlist under Network Access in Atlas. The server's public IP must be allowed, not your
laptop's.

**`port 8080 is already allocated`** — remap in `docker-compose.yml`:

```yaml
ports:
  - "8081:8080"
```

To test each dependency from inside the container:

```bash
docker compose exec api python -c "from google.cloud import storage; storage.Client()"
docker compose exec api ls -la /app/data/
```

Anything not covered here is in [Troubleshooting](troubleshooting.md).
