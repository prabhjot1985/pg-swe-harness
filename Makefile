# Local development. Quick start:
#   make env            # create deploy/docker-compose/.env + secrets/ placeholders, then edit them
#   make sandbox-image  # once, only needed for the Task Orchestrator (M2)
#   make up             # Postgres, migrations, API (:8080), Portal (:3000), worker, gateway, egress proxy
# `make help` lists every target.

COMPOSE_DIR := deploy/docker-compose
COMPOSE     := docker compose -f $(COMPOSE_DIR)/docker-compose.yml
ENV_FILE    := $(COMPOSE_DIR)/.env
SECRETS     := $(COMPOSE_DIR)/secrets
API         ?= http://127.0.0.1:8080
PORTAL      ?= http://127.0.0.1:3000
VENV        := .venv
PY          := $(VENV)/bin/python
HARNESS     := $(VENV)/bin/harness

# Disposable Postgres for the test suite (tests drop and recreate the public schema).
TEST_PG      := harness-test-pg
TEST_PG_PORT ?= 5433
TEST_DB_URL  := postgresql://harness:harness@localhost:$(TEST_PG_PORT)/harness_test

# Native (non-Docker) runs read the same .env and talk to the compose Postgres on :5432.
# Secret files are only passed when they are non-empty.
NATIVE_ENV = set -a; [ -f $(ENV_FILE) ] && . ./$(ENV_FILE); set +a; \
  export HARNESS_DATABASE_URL=$${HARNESS_DATABASE_URL:-postgresql://harness:harness@localhost:5432/harness}; \
  [ -s $(SECRETS)/github-app.pem ] && export HARNESS_GITHUB_PRIVATE_KEY_PATH=$(SECRETS)/github-app.pem; \
  [ -s $(SECRETS)/embedding-api-key ] && export HARNESS_EMBEDDING_API_KEY_PATH=$(SECRETS)/embedding-api-key; \
  true

.PHONY: help env install up down clean restart ps logs wait sandbox-image db \
        migrate api worker gateway egress-proxy portal portal-build doctor status \
        test-db test-db-down test test-unit lint fmt check \
        eval-guardrails eval-tasks eval-review

help: ## Show targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

# ---------------------------------------------------------------- setup

env: ## Create .env and secrets/ placeholders from the template (never overwrites)
	@[ -f $(ENV_FILE) ] && echo "$(ENV_FILE) exists" || { cp $(COMPOSE_DIR)/env.example $(ENV_FILE); echo "created $(ENV_FILE): edit it"; }
	@mkdir -p $(SECRETS)
	@[ -f $(SECRETS)/github-app.pem ] || { touch $(SECRETS)/github-app.pem; echo "created empty $(SECRETS)/github-app.pem: paste the GitHub App private key"; }
	@[ -f $(SECRETS)/embedding-api-key ] || { touch $(SECRETS)/embedding-api-key; echo "created empty $(SECRETS)/embedding-api-key: paste an OpenAI-compatible embeddings key (optional if HARNESS_LLM_PROVIDER=gemini)"; }

install: ## Create .venv and install the package with dev extras
	@[ -x $(PY) ] || python3.12 -m venv $(VENV) || python3 -m venv $(VENV)
	$(PY) -m pip install -U pip
	$(PY) -m pip install -e ".[dev]"

# ---------------------------------------------------------------- full stack (Docker)

up: env ## Build and start the whole stack (all agents + Tenant Portal); waits for API and Portal
	$(COMPOSE) up -d --build
	@$(MAKE) --no-print-directory wait

wait: ## Wait until the API (/readyz) and Tenant Portal (/healthz) answer
	@printf 'waiting for the API'; for i in $$(seq 1 90); do \
	  curl -fsS $(API)/readyz >/dev/null 2>&1 && { echo ' ready'; break; }; printf .; sleep 1; \
	  [ $$i -eq 90 ] && { echo ' timed out'; $(COMPOSE) ps; exit 1; }; done
	@printf 'waiting for the Portal'; for i in $$(seq 1 90); do \
	  curl -fsS $(PORTAL)/healthz >/dev/null 2>&1 && { echo ' ready ($(PORTAL))'; exit 0; }; printf .; sleep 1; done; \
	  echo ' timed out'; $(COMPOSE) ps; exit 1

sandbox-image: ## Build the Task Orchestrator sandbox image (pg-swe-harness/sandbox:dev)
	$(COMPOSE) --profile sandbox-image build sandbox-image

down: ## Stop the stack (keeps the database volume)
	$(COMPOSE) down

clean: ## Stop the stack and drop its volumes
	$(COMPOSE) down -v --remove-orphans

restart: down up ## Restart the stack

ps: ## Show containers
	$(COMPOSE) ps

logs: ## Follow logs (S=service to pick one, e.g. make logs S=worker)
	$(COMPOSE) logs -f --tail=100 $(S)

status: ## Operator status (needs HARNESS_ADMIN_TOKEN in .env)
	@set -a; . ./$(ENV_FILE); set +a; \
	  curl -fsS -H "Authorization: Bearer $$HARNESS_ADMIN_TOKEN" $(API)/admin/status; echo

# ---------------------------------------------------------------- native processes (iterate without rebuilding images)

db: env ## Start only Postgres from the compose stack (for native runs)
	$(COMPOSE) up -d postgres

migrate: ## Apply migrations natively against localhost:5432
	@$(NATIVE_ENV); $(HARNESS) migrate

api: ## Run the API natively on :8080 (stop the compose api first)
	@$(NATIVE_ENV); $(HARNESS) api --port 8080

worker: ## Run a worker natively: Code, Wiki, Review agents and the Task Orchestrator
	@$(NATIVE_ENV); $(HARNESS) worker

gateway: ## Run the sandbox LLM gateway natively on :8090
	@$(NATIVE_ENV); $(HARNESS) gateway --port 8090

egress-proxy: ## Run the sandbox egress allowlist proxy natively on :3128
	@$(NATIVE_ENV); $(HARNESS) egress-proxy --port 3128

portal: ## Run the Tenant Portal Vite dev server natively on :3000
	cd portal && npm run dev

portal-build: ## Typecheck and build the Tenant Portal production bundle
	cd portal && npm run build

doctor: ## Check the GitHub App grant and every installation
	@$(NATIVE_ENV); $(HARNESS) doctor github

# ---------------------------------------------------------------- tests & lint

test-db: ## Start the disposable test Postgres (default :5433, TEST_PG_PORT=...)
	@docker start $(TEST_PG) >/dev/null 2>&1 || docker run -d --name $(TEST_PG) -p $(TEST_PG_PORT):5432 \
	  -e POSTGRES_USER=harness -e POSTGRES_PASSWORD=harness -e POSTGRES_DB=harness_test pgvector/pgvector:pg17 >/dev/null
	@printf 'waiting for test postgres'; for i in $$(seq 1 60); do \
	  docker exec $(TEST_PG) pg_isready -U harness -d harness_test >/dev/null 2>&1 && { echo ' ready'; exit 0; }; printf .; sleep 1; done; \
	  echo ' timed out'; exit 1

test-db-down: ## Remove the test Postgres container
	-docker rm -f $(TEST_PG)

test: test-db ## Full test suite including database tests
	HARNESS_TEST_DATABASE_URL=$(TEST_DB_URL) $(VENV)/bin/pytest -q

test-unit: ## Tests without a database (DB tests are skipped)
	$(VENV)/bin/pytest -q

lint: ## Ruff
	$(VENV)/bin/ruff check harness tests

fmt: ## Ruff autofix + format
	$(VENV)/bin/ruff check --fix harness tests
	$(VENV)/bin/ruff format harness tests

check: lint test ## Lint + full tests (what CI runs)

# ---------------------------------------------------------------- evals

eval-guardrails: ## Task guardrail suite (deterministic, no model, must be 100%)
	@$(NATIVE_ENV); $(HARNESS) eval tasks --suite guardrails --runs 1

eval-tasks: ## All task suites (calls models: spends money; needs the sandbox image)
	@$(NATIVE_ENV); $(HARNESS) eval tasks --runs 3

eval-review: ## Review suites x 3 ablation modes x 3 runs (calls models: spends money)
	@$(NATIVE_ENV); $(HARNESS) eval run --runs 3
