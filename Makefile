DOCKERHUB_REPO := $(shell cat ./docker_repo.var)
GIT_TAG:= $(shell cat ./git_tag.var)
DOCKER_TAG ?= $(shell git rev-parse --short HEAD)
DOCKER_IMAGE := $(DOCKERHUB_REPO):$(DOCKER_TAG)
DOCKER_IMAGE_LATEST := $(DOCKERHUB_REPO):latest
NGROK_ENV_FILE = ./server/conf/env_files/ngrok.env
OP_ENV_FILE = ./server/conf/env_files/1pass-secret-ref.env
OP_SECRET_PATH = "WMA_Developers/Core Portal Development Secrets" # change if using custom secrets.
ifeq ("$(wildcard $(NGROK_ENV_FILE))","")
    NGROK_ENV_FILE = ./server/conf/env_files/ngrok.sample.env
endif

####
# `DOCKER_IMAGE_BRANCH` tag is the git tag for the commit if it exists, else the branch on which the commit exists
DOCKER_IMAGE_BRANCH := $(DOCKERHUB_REPO):$(shell git describe --exact-match --tags 2> /dev/null || git symbolic-ref --short HEAD | sed 's/[^[:alnum:]\.\_\-]/-/g')
ifdef GIT_TAG
	DOCKER_IMAGE_BRANCH := $(DOCKERHUB_REPO):$(GIT_TAG)
endif

.PHONY: build
build:
	docker compose -f ./server/conf/docker/docker-compose.yml build

.PHONY: build-full
build-full:
	docker build -t $(DOCKER_IMAGE) --target production -f ./server/conf/docker/Dockerfile .
	docker tag $(DOCKER_IMAGE) $(DOCKER_IMAGE_BRANCH) # Note: Special chars replaced with dashes

.PHONY: publish
publish:
	docker push $(DOCKER_IMAGE)
	docker push $(DOCKER_IMAGE_BRANCH)

.PHONY: publish-latest
publish-latest:
	docker tag $(DOCKER_IMAGE) $(DOCKER_IMAGE_LATEST)
	docker push $(DOCKER_IMAGE_LATEST)

.PHONY: start
start:
	OP_SECRET_PATH=$(OP_SECRET_PATH) $(if $(shell command -v op 2>/dev/null),op run --no-masking --env-file="$(OP_ENV_FILE)" -- )docker compose --env-file "$(NGROK_ENV_FILE)" -f server/conf/docker/docker-compose-dev.all.debug.yml up

.PHONY: stop
stop:
	docker compose --env-file $(NGROK_ENV_FILE) -f server/conf/docker/docker-compose-dev.all.debug.yml down

.PHONY: stop-full
stop-v:
	docker compose --env-file $(NGROK_ENV_FILE) -f server/conf/docker/docker-compose-dev.all.debug.yml down -v

.PHONY: sync-portal-db
sync-portal-db:
	chmod +x ./bin/sync-portal-db.sh && ./bin/sync-portal-db.sh

.PHONY: sync-cms-db
sync-cms-db:
	chmod +x ./bin/sync-cms-db.sh && ./bin/sync-cms-db.sh

.PHONY: sync-cms-media
sync-cms-media:
	chmod +x ./bin/sync-cms-media.sh && ./bin/sync-cms-media.sh
