# TACC Core Portal

The base Portal code for TACC WMA Workspace Portals

### Related Repositories:

- [Camino], a Docker container-based deployment scheme
- [Core CMS], the base CMS code for TACC WMA CMS Websites
- [Core Styles], the shared UI pattern code for TACC WMA CMS Websites
- [Core Portal Deployments], private repository that facilitates deployments of [Core Portal] images via [Camino] and Jenkins

# Local Development Setup

## Prerequisites for running the portal application:

- Docker > 28
- Python 3.12.x and [uv package manager](https://docs.astral.sh/uv/getting-started/installation/)
- Nodejs 24.x (LTS) and [pnpm package manager](https://pnpm.io/installation)

The Core Portal can be run using [Docker][1].

If you are on a Mac or a Windows machine, the recommended method is to install
[Docker Desktop](https://www.docker.com/products/docker-desktop), which will install both Docker and Docker Compose as well as Docker
Machine, which is required to run Docker on Mac/Windows hosts.

### Installing local CA

For your browser to open your local development environment, you need to configure your computer to accept the development environment's self-signed certificates.
Every file needed is in `conf/nginx/certificates`.

NOTE: This may require a computer restart to take effect.

#### OSX

1. Open mac's Keychain Access
2. With Default Keychains > login selected, choose File > Import Items... from the menu.
3. Navigate to `./server/conf/nginx/certificates`
4. Select `ca.pem`
5. Under the "All" or "Certificates" tab,\
   Search for CEP and double click on the certificate
6. In the Trust section, find the "When using this certificate" dropdown and select "Always Trust"
7. Close the window to save.

#### Linux

1. `$ cd ./server/conf/nginx/certificates`
2. `$ sudo mkdir /usr/local/share/ca-certificates/extra`
3. `$ sudo cp ca.pem /usr/local/share/ca-certificates/extra/cepCA.pem`
4. `$ sudo update-ca-certificates`

#### Firefox UI

1. Go to preferences
2. Search for Authorities
3. Click on "View Certificates" under "Certificates"
4. On the Certificate Manager go to the "Authorities" tab
5. Click on "Import..."
6. Browse to `./server/conf/nginx/certificates`
7. Select `ca.pem`

#### Firefox CLI (not tested)

1. `sudo apt-get install libnss3-tools` (or proper package manager)
2. `certutil -A -n "cepCA" -t "TCu,Cu,Tu" -i ca.pem -d ${DBDIR}`
3. `$DBDIR` differs from browser to browser for more info:
   Chromium: https://chromium.googlesource.com/chromium/src/+/master/docs/linux_cert_management.md
   Firefox: https://support.mozilla.org/en-US/kb/profiles-where-firefox-stores-user-data?redirectlocale=en-US&redirectslug=Profiles#How_to_find_your_profile

### Generating new Certs for Local development.

This operation should be done yearly when local certs expire, and the results committed to the repo. Typically the local CA should NOT be re=generated and added to your keychain, since we mint them to last several years. From the `server/conf/nginx/certificates` directory:

1. `openssl req -newkey rsa:2048 -noenc -keyout cep.test.key -out cep.test.csr`
2. `openssl x509 -req -CA ca.pem -CAkey ca.key -in cep.test.csr -out cep.test.crt -days 365 -CAcreateserial -extfile cep.test.ext`
   After this you will need to restart the Nginx container if it is running.

### Setup local access to the portal:

1. Add a record to your local `hosts` file for `127.0.0.1 cep.test`
   - `sudo vim /etc/hosts`

2. Do this step after going through the server and client code configuration steps in next section.

   Direct your browser to `https://cep.test`. This will display the django CMS default page. To login to the portal, point your browser to `https://cep.test/login`.

   _NOTE: If when navigating to `https://cep.test` you see a "Server not found" error while on the VPN, follow these steps and try again:_
   1. Open the Network app utility
   2. Select network connection you’re on (wifi, ethernet, etc)
   3. Go to “Advanced”
   4. Go to “TCP/IP” tab
   5. Under “Configure IPv6” dropdown, select “Link-local only”
   6. Hit “OK”
   7. Hit “Apply”

   _NOTE: When logging in, make sure that you are going through SSL (`https://cep.test/login`). After succesful login, you can use the debug server at `https://cep.test`._

   _NOTE: Evergreen browsers will no longer allow self-signed certificates. Currently Chrome and Firefox deny access to the local portal for this reason. A cert solution needs to be established in alignment with current TACC policies to resolve this._

### Code Configuration

After you clone the repository locally, there are several configuration steps required to prepare the project.

#### Create settings and secrets

##### Portal
- Install the [1Password CLI](https://1password.com/downloads/command-line). If you have access to the WMA_Developers vault, then `make start` should automatically inject the secrets into your local containers. If you need to use custom secrets, you can duplicate the "Core Portal Development Secrets" secret and copy the vault/secret names into the 
`OP_SECRET_PATH` setting in the Makefile.

- If you CANNOT use the 1Password CLI on your machine, create `server/portal/settings/settings_secret.py` containing what is in `secret` field in the `Core Portal Settings Secrets` entry in 1Password.

- Copy `server/conf/env_files/ngrok.sample.env` to `server/conf/env_files/ngrok.env`
  - _Note: [Setup ngrok](#setting-up-notifications-locally) and update `NGROK_AUTHTOKEN` and `NGROK_DOMAIN` in `ngrok.env` to enable webhook notifications locally_

##### CMS

- Copy `server/conf/cms/secrets.sample.py` to `server/conf/cms/secrets.py`

- To emulate a specific CMS project, copy https://github.com/TACC/Core-CMS-Resources/blob/main/__PROJECT_TO_EMULATE__/settings_custom.py to `server/conf/cms/settings_custom.py`

- To override any standard or custom CMS settings, create a `server/conf/cms/settings_local.py`

#### Install local Python dependencies:
    cd server
    uv sync

#### Build the image for the portal's django container:

    make build

OR

    docker compose -f ./server/conf/docker/docker-compose.yml build

#### Start the development environment:

    make start

OR

    docker compose -f ./server/conf/docker/docker-compose-dev.all.debug.yml up

#### Install client-side dependencies and bundle code:

    cd client
    pnpm ci
    pnpm run build

- _Notes: During local development you can also use `pnpm run dev` to set a live reload watch on your local system that will update the portal code in real-time. Again, make sure that you are using NodeJS LTS and not an earlier version. You will also need the port 3000 available locally._

- _Notes: If your settings.DEBUG is set to true, you will have to use `pnpm run dev` to have a functional app. In DEBUG setting, the requests are handled via [vite][2]._

#### Set up pre-commit hooks:

Install `pre-commit` on macOS via Homebrew (bash) or script:

```bash
brew install pre-commit
# or
curl https://pre-commit.com/install-local.py | python3 -
```

Or install via `pip` or `pipx`:

```bash
pip install pre-commit
# or
pipx install pre-commit
```

Enable `pre-commit` in this repository to run hooks automatically on commit:

```bash
pre-commit install
```

Optionally, run `pre-commit` against all files in the repo:

```bash
pre-commit run --all-files
```

#### Initialize the application in the `core_portal_django` container:

    docker exec -it core_portal_django /bin/bash
    python3 manage.py migrate
    python3 manage.py collectstatic --noinput
    python3 manage.py createsuperuser  # Unless you will only login with your TACC account
    python3 manage.py import_apps # Add set of example apps used in Frontera portal (optional)

#### Initialize the CMS in the `core_portal_cms` container:

    docker exec -it core_portal_cms /bin/bash
    python3 manage.py migrate
    python3 manage.py collectstatic --noinput
    python3 manage.py createsuperuser  # Unless you will only login with your TACC account

You may optionally create sample pages in the CMS at https://cep.test/.

_NOTE_: TACC VPN or physical connection to the TACC network is required to log-in to CMS using LDAP, otherwise the password set with `python3 manage.py createsuperuser` is used

### Setting up search index:

Requirements:

- At least one page in CMS (see above).
- At least [15% of free disk space](https://www.elastic.co/guide/en/elasticsearch/reference/current/index.html).
- For Mac/Windows
  - At least 4GB of RAM allocated to Docker (see Docker Desktop > Settings > Resources > Advanced).
- For Linux (Locally)
  - Run `sudo sysctl -w vm.max_map_count=2146999999` (The minimum required by [ES](https://www.elastic.co/guide/en/elasticsearch/reference/master/_maximum_map_count_check.html) is 262144 but it doesn't seem to work).
  - Run `sudo sysctl -w vm.overcommit_memory=1`.
  - Run `sudo sysctl -p` (In order to persist in `/etc/sysctl.conf`).

First, rebuild the cms search index:

    docker exec -it core_portal_cms /bin/bash
    python3 manage.py rebuild_index

Then, use the django shell in the `core_portal_django` container—

    docker exec -it core_portal_django /bin/bash
    python3 manage.py shell

—to run the following code to set up the search index:

```
from portal.libs.elasticsearch.indexes import setup_files_index, setup_projects_index, setup_allocations_index
setup_files_index(force=True)
setup_projects_index(force=True)
setup_allocations_index(force=True)
```

### Setting up notifications locally:

1. Configure ngrok

   a. Install [ngrok](https://ngrok.com/docs/getting-started/), and create an ngrok account.

   b. Copy [server/conf/env_files/ngrok.sample.env](server/conf/env_files/ngrok.sample.env) to `server/conf/env_files/ngrok.env`.

   c. In `server/conf/env_files/ngrok.env`, set the `NGROK_AUTHTOKEN` and `NGROK_DOMAIN` variables using your authtoken and static ngrok domain found in your [ngrok dashboard](https://dashboard.ngrok.com/).

```
ngrok http 443
```

3. Then, take the `https` url generated by ngrok and paste it into the `WH_BASE_URL` setting in `settings_local.py`

### Linting and Formatting Conventions

Client-side code is linted (JavaScript via `eslint`, CSS via `stylelint`), and is enforced on commits to the repo. To see a list of linting issues, in the console:

1. Navigate to `client/` directory.
1. Run `pnpm run lint`, which is the same as linting both languages independently:
   - `pnpm run lint:js`
   - `pnpm run lint:css`
   - `pnpm run prettier:check`

You may auto-fix your linting errors to conform with configured standards, for specific languages, via:

- `pnpm run lint:js -- --fix`
- `pnpm run lint:css -- --fix`
- `pnpm run prettier:fix`

Server-side Python code is formatted and linted via Ruff (configured via `.pre-commit-config.yaml` and `pyproject.toml`), and is enforced on commits to the repo. To check for server-side linting and formatting errors, run `ruff check` and `ruff format --check` from the command line.
To do so, run the following in the `core_portal_django` container:

```bash
ruff check .
ruff format --check .
```

To automatically fix linting errors and format code:

```bash
ruff check --fix .
ruff format .
```

### Testing

Server-side python testing is run through pytest. Start docker container first by `docker exec -it core_portal_django bash`, Then run `pytest -ra` from the `server` folder to run backend tests and display a report at the bottom of the output.

Client-side javascript testing is run through Jest. Run `pnpm run test`\* from the `client` folder to ensure tests are running correctly.

\* To run tests without console logging, run `pnpm run test -- --silent`.

#### Test Coverage

Coverage is sent to codecov on commits to the repo (see Github Actions for branch to see branch coverage). Ideally we only merge positive code coverage changes to `main`.

#### Production Deployment

The Core Portal runs in a Docker container as part of a set of services managed with Docker Compose.

Portal images are built by [Jenkins](https://jenkins01.tacc.utexas.edu/view/WMA%20CEP/job/Core_Portal_Build/) and published to the [Docker Hub repo](https://hub.docker.com/repository/docker/taccwma/core-portal).

To update the portal in production or dev, the corresponding [Core Portal Deployments](https://github.com/TACC/Core-Portal-Deployments) env file should be updated with a tag matching an image previously built and published to the taccwma/core-portal repo.

Deployments are initiated via [Jenkins](https://jenkins01.tacc.utexas.edu/view/WMA%20CEP/job/Core_Portal_Deploy/) and orchestrated, tracked, and directed by [Camino](https://github.com/TACC/Camino) on the target server.

### Deployment Steps

1. Build and publish portal image with [Jenkins](https://jenkins01.tacc.utexas.edu/view/WMA%20CEP/job/Core_Portal_Build/)
2. Update deployment settings, particularly the `PORTAL_TAG` environment variable in [Core Portal Deployments](https://github.com/TACC/Core-Portal-Deployments) with new tag name
3. Deploy new image with [Jenkins](https://jenkins01.tacc.utexas.edu/view/WMA%20CEP/job/Core_Portal_Deploy/)

### Contributing

#### Development Workflow

We use a modifed version of [GitFlow](https://datasift.github.io/gitflow/IntroducingGitFlow.html) as our development workflow. Our [development site](https://dev.cep.tacc.utexas.edu) (accessible behind the TACC Network) is always up-to-date with `main`, while the [production site](https://prod.cep.tacc.utexas.edu) is built to a hashed commit tag.

- "Feature branches" contain major and minor updates, bug fixes and hot fixes, and other changes with respective branch prefixes:
  - `feat/` for features and updates
  - `fix/` for bugfixes and hotfixes
  - `refactor/` for large internal changes
  - `style/` for code style changes (white-space, formatting, etc.)
  - `chore/` for no-op changes
  - `docs/` for documentation
  - `perf/` for performance improvements
  - `test/` for test case updates
  - or other "types" from [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/#summary)

#### Testing Core Styles Changes Locally

1. Clone [Core Styles] (if you haven't already).
2. Tell project to temporarily use your [Core Styles] clone:

   ```bash
   npm link path-to/Core-Styles # e.g. npm link ../../Core-Styles
   ```

3. Make changes in your [Core Styles] clone as necessary.
4. Test changes.
   - Changes to imported files during `pnpm run dev` will trigger livereload.
5. Commit successful changes to a [Core Styles] branch.

- _Note: [If you run `pnpm install` or `pnpm ci`, the link is destroyed.](https://github.com/npm/cli/issues/2380#issuecomment-1029967927) Repeat the above steps to restore it._

### Published Dataset Landing Pages and Sitemap

Published datasets get server-rendered landing pages at `/published-datasets/<PORTAL_PROJECTS_PUBLISHED_SYSTEM_PREFIX>.<project id>` (for example, `/published-datasets/drp.project.published.DRP-1149`) and a sitemap at `/published-datasets/sitemap.xml`. Past 50,000 publications (the sitemap protocol's limit for one file), that URL becomes a sitemap index listing numbered files at `/published-datasets/sitemap-1.xml`, `-2.xml` and so on, so robots.txt never needs to change. This applies when `_PORTAL_PUBLICATION_DATACITE_URL_PREFIX` points at `/published-datasets` (see below). Other portals keep their landing pages under `/public-data/`, and their DOIs resolve to `<_PORTAL_PUBLICATION_DATACITE_URL_PREFIX>/<published system id>` as before. Camino's default nginx template doesn't route `/published-datasets` to the portal, so a deployment that publishes datasets there needs its own nginx location for it. Without one, those URLs go to the CMS instead. DPMP's `publications.location.conf` in [Core Portal Deployments] is a working example:

```nginx
location ~ ^/published-datasets {
    uwsgi_read_timeout 60s;
    uwsgi_send_timeout 600s;
    uwsgi_pass  portal_core;
    include     /etc/nginx/uwsgi_params;
    # Camino's cep-headers.conf sets `sub_filter_types *`. Limiting it to HTML keeps
    # published files streamed through this route from losing their Content-Length.
    sub_filter_types text/html;
}
```

The deployment also needs to:

- Advertise the sitemap in its own robots.txt with `Sitemap: https://<host>/published-datasets/sitemap.xml`. Camino serves `/robots.txt` from `/var/www/robots.txt`, which is Camino's own `robots.txt.default` unless the deployment mounts its own file there (DPMP mounts `dpmp-<env>.robots.txt`). `server/conf/nginx/robots.txt` is only for local development.
- Keep non-production hosts out of search indexes, for example by sending an `X-Robots-Tag: noindex` header (DPMP's pprd does this).
- Set `_PORTAL_NOINDEX_APP_SHELL = True` so only the landing pages are indexed: the workbench app shell and every other page without its own robots tag are then marked `noindex, follow`. It's off by default, so other portals' pages carry no robots tag.
- Set `_PORTAL_PUBLICATION_DATACITE_URL_PREFIX` to `https://<public host>/published-datasets` (DPMP prod: `https://digitalporousmedia.org/published-datasets`). Its path selects `/published-datasets/` for landing pages, their file links and canonical URLs, and DOIs are registered at `<prefix>/<published system id>`, the same URL. With just the host, landing pages fall back to `/public-data/` and DOIs are registered at `https://<public host>/<published system id>`, which nothing serves.
- Set `_PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL` to the published files' public web mirror to list each publication's whole ZIP as a download on its landing page (at `<landing page>/archive.zip`, redirecting to the mirror). The ZIP is only listed once the archive job has stored its sha256 (archive app 0.0.3+), and never without a mirror, since ZIPs are too large to relay through the portal. Published folders are only listed in `distribution` inside the ZIP, so without a mirror they're left out. File URLs then relay bytes from Tapis instead of redirecting to the mirror. DPMP sets the mirror on prod only, so pprd can't be used to test the ZIP, the folder entries or the redirects.
- Set `_PORTAL_PUBLICATION_ARCHIVE_APP_VERSION` to 0.0.3 or later, or no file gets a checksum and no landing page claims Croissant conformance. From 0.0.4 the archive job also records each CSV/TSV file's header row, which gives it a Croissant `recordSet`.
- Optionally, let crawlers cache the sitemap, `croissant.json` and cover images by mounting a `cache-map.http.conf` over Camino's (DPMP's is in [Core Portal Deployments]). Never make a landing page or the catalog cacheable: they show the signed-in user.

`manage.py check` (also run by `migrate`) warns about the settings above that are missing on a portal whose landing pages are under `/published-datasets/` (`public_data.W001`–`W004`). Once deployed, `manage.py report_publication_indexing --problems-only` lists published datasets missing from search or Croissant conformance, and the command that fixes each.

Landing pages also carry Google Scholar's `citation_*` meta tags (title, authors, publication date, publisher, DOI and, when a dataset has exactly one PDF, `citation_pdf_url`). Scholar's [inclusion guidelines](https://scholar.google.com/intl/en/scholar/inclusion.html) are written for scholarly articles, not datasets, so Scholar may not index these pages even though the tags are correct. Google Dataset Search, which reads the page's schema.org JSON-LD, is the search engine they're aimed at.

#### Best Practices

Sign your commits ([see this link](https://help.github.com/en/github/authenticating-to-github/managing-commit-signature-verification) for help)

### Resources

- [Learn Markdown](https://bitbucket.org/tutorials/markdowndemo)
- [Tapis Project (Formerly Agave)](https://tacc-cloud.readthedocs.io/projects/agave/en/latest/)

<!-- Link Aliases -->

[Core Portal Deployments]: https://github.com/TACC/Core-Portal-Deployments
[Camino]: https://github.com/TACC/Camino
[Core CMS]: https://github.com/TACC/Core-CMS
[Core Portal]: https://github.com/TACC/Core-Portal
[Core Styles]: https://github.com/TACC/tup-ui/tree/main/libs/core-styles
[1]: https://docs.docker.com/get-docker/
[2]: https://vitejs.dev/
