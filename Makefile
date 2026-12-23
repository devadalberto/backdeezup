SHELL := /bin/bash
DJ    := backend_django/manage.py

.PHONY: help \
        preflight \
        start stop status \
        build up down restart caddy-up caddy-down logs ps check-services compose-check config-ref config-ref-check fix-perms \
        migrate superuser shell check fix-user-migration gmail-empty-trash gmail-empty-trash-dry \
        gen-certs \
        auth \
        deploy redeploy upgrade celery-logs celery-status celery-purge \
        run docs \
        discover discover-files discover-photos \
        photos-discover photos-download photos-run photos-delete photos-progress \
        docs-discover docs-download docs-import docs-run docs-progress \
        gmail-discover gmail-incremental gmail-download gmail-verify gmail-run gmail-loop gmail-progress gmail-reconcile gmail-purge-expired gmail-watch-setup \
        pipeline pipeline-gmail pipeline-all \
        progress \
        sync-download sync-import sync-verify sync-mark-delete sync-commit-delete sync-run \
        lint test test-integration test-full test-cov \
        db-backup db-restore \
        wsl-proxy

# ── Pre-flight checks ─────────────────────────────────────────────────────────
preflight:
	@echo "Running pre-flight checks..."
	@command -v docker >/dev/null 2>&1 || { echo "FAIL: docker not found"; exit 1; }
	@docker info >/dev/null 2>&1 || { echo "FAIL: docker daemon not running — run: sudo service docker start"; exit 1; }
	@test -f .env || { echo "FAIL: .env not found — run: cp .env.sample .env and fill in values"; exit 1; }
	@test -f secrets/google_client.json || { echo "FAIL: secrets/google_client.json missing"; exit 1; }
	@python3 -c "import json; d=json.load(open('secrets/google_client.json')); t=list(d.keys())[0]; exit(0 if t=='installed' else 1)" 2>/dev/null || { echo "FAIL: google_client.json is type 'web' — must be Desktop app (installed). Download Desktop app credentials from Google Cloud Console."; exit 1; }
	@grep -q "CHANGE_ME" .env 2>/dev/null && { echo "FAIL: .env still has CHANGE_ME placeholders — fill in all values"; exit 1; } || true
	@grep -q "GOOGLE_ENCRYPTION_KEY=" .env || { echo "FAIL: GOOGLE_ENCRYPTION_KEY not set in .env"; exit 1; }
	@echo "OK: docker running"
	@echo "OK: .env present"
	@echo "OK: google_client.json is Desktop app (installed) type"
	@echo "OK: no CHANGE_ME placeholders"
	@echo "All pre-flight checks passed. Run: make build && make up && make migrate && make auth"

# ── Default ───────────────────────────────────────────────────────────────────
help:
	@echo ""
	@echo "BackDeezUp — Makefile reference"
	@echo ""
	@echo "  Pre-flight"
	@echo "    make preflight          Check all prerequisites before deploying"
	@echo ""
	@echo "  Local Podman setup (existing containers, no docker compose)"
	@echo "    make start              Start everything; refuses if a job that deletes data is on"
	@echo "    make stop               Stop everything, letting a running download finish"
	@echo "    make status             What is running, which jobs are on, mail counts"
	@echo ""
	@echo "  Docker (production)"
	@echo "    make build              Build Docker image"
	@echo "    make up                 Start all containers (detached)"
	@echo "    make down               Stop all containers"
	@echo "    make restart            down + up"
	@echo "    make caddy-up           Start Caddy alongside nginx (opt-in HTTPS profile, Phase 48)"
	@echo "    make caddy-down         Stop the Caddy container (nginx keeps running)"
	@echo "    make redeploy           pull + build + down + migrate + up"
	@echo "    make upgrade            scripts/upgrade.sh: backup -> pull -> migrate -> up -> health check (Phase 49)"
	@echo "    make logs               Tail all logs"
	@echo "    make ps                 Show container status"
	@echo "    make check-services     Post-boot health check (state, restart policy, ports, HTTP)"
	@echo "    make compose-check      Validate docker-compose.yml (docker compose config -q)"
	@echo "    make config-ref         Regenerate the config table in docs/configuration.md"
	@echo "    make config-ref-check   Fail if that table is stale (no write)"
	@echo "    make fix-perms          One-shot chown of media/staticfiles volumes to uid 10001"
	@echo "                            (run ONCE before first start of a non-root image on an"
	@echo "                            existing install -- see docs/deployment.md)"
	@echo ""
	@echo "  Django"
	@echo "    make auth               Google OAuth — prints URL, paste code back (headless)"
	@echo "    make migrate            Run database migrations"
	@echo "    make superuser          Create Django superuser"
	@echo "    make shell              Django shell inside container"
	@echo "    make check              Django system check"
	@echo "    make fix-user-migration Apply accounts 0002 migration"
	@echo "    make gmail-empty-trash-dry  Show Gmail trash count (dry run)"
	@echo "    make gmail-empty-trash      Permanently delete Gmail trash"
	@echo ""
	@echo "  Drive / Photos pipeline"
	@echo "    make discover           Discover Drive media (images/videos)"
	@echo "    make discover-files     Discover Drive documents (PDF, Office, etc.)"
	@echo "    make discover-photos    Discover Google Photos"
	@echo "    make sync-download      Download DISCOVERED assets (limit=20)"
	@echo "    make sync-import        Import + SHA-256 hash (limit=20)"
	@echo "    make sync-verify        Verify both proofs (limit=50)"
	@echo "    make sync-run           Loop download→import→verify until done (LIMIT=100)"
	@echo "    make sync-mark-delete   Queue VERIFIED for deletion (LIMIT=100)"
	@echo "    make sync-commit-delete Execute Drive deletion (trash mode)"
	@echo ""
	@echo "  Gmail pipeline (uses management command, no HTTP auth needed)"
	@echo "    make gmail-discover     Full Gmail snapshot discovery (max 50 pages)"
	@echo "    make gmail-download     Download .eml files (LIMIT=$(LIMIT))"
	@echo "    make gmail-verify       Verify .eml files on disk (LIMIT=$(LIMIT))"
	@echo "    make gmail-run          Full pass: discover+download+verify (LIMIT=$(LIMIT))"
	@echo "    make gmail-loop         Loop download+verify until queue empty (LIMIT=$(LIMIT))"
	@echo "    make gmail-reconcile    Reconcile: check soft-deleted messages against Gmail"
	@echo "    make gmail-purge-expired  Purge expired soft-deletes (past retention window)"
	@echo ""
	@echo "  Database"
	@echo "    make db-backup          pg_dump the db container to ./backups/<timestamp>.dump"
	@echo "    make db-restore FILE=x  Restore ./backups/x into the running db (asks confirmation)"
	@echo ""
	@echo "  Local dev (uv)"
	@echo "    make run                Django dev server on :8844"
	@echo "    make docs               MkDocs dev server on :8001"
	@echo ""
	@echo "  WSL2 / Windows"
	@echo "    make wsl-proxy          Forward port 8844 from Windows to WSL2"
	@echo ""

# ── Docker ────────────────────────────────────────────────────────────────────
build:
	docker compose build

# ── Local Podman setup ────────────────────────────────────────────────────────
start stop status:
	@bash scripts/local-podman.sh $@

up:
	@docker volume create backdeezup_media >/dev/null   # external volume (docker-compose.yml) -- Compose never creates it for you; safe to re-run
	docker compose up -d

down:
	docker compose down

restart: down up

caddy-up:
	docker compose --profile caddy up -d

caddy-down:
	docker compose --profile caddy stop caddy

gen-certs:
	bash scripts/gen-dev-certs.sh

redeploy:
	git pull origin main
	docker compose build
	docker compose down
	@docker volume create backdeezup_media >/dev/null   # external volume -- safe to re-run
	docker compose run --rm web python manage.py migrate   # before `up`: celery/celerybeat only depend on db/redis being healthy, not on migrations being applied, so `up` first can crash-loop celerybeat against a not-yet-migrated schema until it happens to retry
	docker compose up -d

upgrade:
	bash scripts/upgrade.sh --dir .

celery-logs:
	docker compose logs -f --tail=100 celery celerybeat

celery-status:
	docker compose exec celery celery -A celery_app inspect active

celery-purge:
	docker compose exec celery celery -A celery_app purge -f

logs:
	docker compose logs -f --tail=100

ps:
	docker compose ps

compose-check:
	docker compose config -q && echo "OK: docker-compose.yml is valid"

config-ref:
	python3 scripts/gen_config_ref.py

config-ref-check:
	python3 scripts/gen_config_ref.py --check

fix-perms:
	@echo "Chowning media/ and staticfiles/ volumes to uid:gid 10001 (the non-root"
	@echo "container user, Phase 41). Safe to re-run. Run this ONCE before the first"
	@echo "start of the non-root image on an existing install, then 'make up'."
	docker compose run --rm --no-deps --user root --entrypoint sh web -c \
		"chown -R 10001:10001 /app/media /app/staticfiles && echo 'fix-perms: done'"

check-services:
	@echo "=== backdeezup post-boot health check ==="
	@PASS=0; FAIL=0; WARN=0; \
	check() { \
		label="$$1"; result="$$2"; \
		if [ "$$result" = "ok" ]; then echo "  PASS  $$label"; PASS=$$((PASS+1)); \
		elif [ "$$result" = "warn" ]; then echo "  WARN  $$3"; WARN=$$((WARN+1)); \
		else echo "  FAIL  $$label — $$3"; FAIL=$$((FAIL+1)); fi; \
	}; \
	\
	if ! docker info >/dev/null 2>&1; then \
		echo "  FAIL  Docker daemon not running"; exit 1; \
	fi; \
	echo "  PASS  Docker daemon running"; \
	\
	for svc in db redis web celery celerybeat nginx; do \
		state=$$(docker inspect backdeezup-$${svc}-1 --format '{{.State.Status}}' 2>/dev/null || echo missing); \
		policy=$$(docker inspect backdeezup-$${svc}-1 --format '{{.HostConfig.RestartPolicy.Name}}' 2>/dev/null || echo missing); \
		if [ "$$state" = "running" ] || [ "$$state" = "healthy" ]; then \
			stateok="ok"; statemsg=""; \
		else \
			stateok="fail"; statemsg="state=$$state"; \
		fi; \
		if [ "$$policy" = "unless-stopped" ]; then \
			policyok="ok"; policymsg=""; \
		else \
			policyok="fail"; policymsg="restart=$$policy (expected unless-stopped)"; \
		fi; \
		check "$$svc running ($$state)" "$$stateok" "$$statemsg"; \
		check "$$svc restart policy" "$$policyok" "$$policymsg"; \
	done; \
	\
	for port in $(WEB_PORT) $(NGINX_HTTP_PORT); do \
		if python3 -c "import socket; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('0.0.0.0',$$port)); s.close()" 2>/dev/null; then \
			check "port $$port bound" "warn" "port $$port is NOT bound — Windows port exclusion may be blocking it (see GOALS.md Phase R1)"; \
		else \
			check "port $$port bound" "ok" ""; \
		fi; \
	done; \
	\
	http_code=$$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 http://localhost:$(NGINX_HTTP_PORT)/ 2>/dev/null); \
	if [ "$$http_code" = "200" ] || [ "$$http_code" = "301" ] || [ "$$http_code" = "302" ]; then \
		check "HTTP :$(NGINX_HTTP_PORT)/ (nginx) responds ($$http_code)" "ok" ""; \
	else \
		check "HTTP :$(NGINX_HTTP_PORT)/ (nginx) responds" "fail" "got HTTP $$http_code ($(WEB_PORT) direct has WSL2 bug — nginx on $(NGINX_HTTP_PORT) is the real access path)"; \
	fi; \
	\
	echo ""; \
	echo "  Result: $$PASS passed, $$WARN warnings, $$FAIL failed"; \
	[ "$$FAIL" -eq 0 ]

# ── Django ────────────────────────────────────────────────────────────────────
auth:
	@echo "Starting OAuth on port 18444..."
	@echo "Add http://localhost:18444/ to your Google OAuth client redirect URIs first."
	@echo "Then open the printed URL in your browser."
	docker compose exec -it web python manage.py shell -c "from google_media_backup.services_google import start_oauth_local; start_oauth_local()"

migrate:
	docker compose exec web python manage.py migrate

seed-rules:
	docker compose exec web python manage.py seed_rules

seed-inbox-rules:
	docker compose exec web python manage.py seed_inbox_rules

vault-setup:
	docker compose exec web python manage.py vault_setup

import-media:
	docker compose exec web python manage.py import_media $(ARGS)

import-media-dry:
	docker compose exec web python manage.py import_media --dry-run

show-hidden-photos:
	@test -f "$(FILE)" || { echo "FAIL: FILE=... required, a list of picture ids, one per line"; exit 1; }
	docker compose exec -T web python manage.py show_hidden_photos - $(ARGS) < "$(FILE)"

cleanup-dry:
	docker compose exec web python manage.py run_cleanup --dry-run $(ARGS)

cleanup-run:
	docker compose exec web python manage.py run_cleanup --execute --confirm $(ARGS)

gmail-empty-trash-dry:
	docker compose exec web python manage.py empty_gmail_trash

gmail-empty-trash:
	docker compose exec web python manage.py empty_gmail_trash --confirm

seed-smart-rules:
	docker compose exec web python manage.py seed_smart_rules

analyze-mail-patterns:
	docker compose exec web python manage.py analyze_mail_patterns $(ARGS)

superuser:
	docker compose exec web python manage.py createsuperuser

shell:
	docker compose exec web python manage.py shell

check:
	docker compose exec web python manage.py check

fix-user-migration:
	docker compose exec web python manage.py migrate accounts

# ── Database backup / restore (Phase 38) ──────────────────────────────────────
db-backup:
	@mkdir -p backups
	@TS=$$(date +%Y%m%d-%H%M%S); \
	FILE=backups/backdeezup-$$TS.dump; \
	docker compose exec -T db sh -c 'pg_dump -Fc -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"' > $$FILE; \
	echo "Backup written to $$FILE ($$(du -h $$FILE | cut -f1))"

db-restore:
	@test -n "$(FILE)" || { echo "FAIL: FILE=... required, e.g. make db-restore FILE=backups/backdeezup-20260101-000000.dump"; exit 1; }
	@test -f "$(FILE)" || { echo "FAIL: $(FILE) not found"; exit 1; }
	@echo "This will DROP and recreate objects in the running database from $(FILE)."
	@read -p "Type 'yes' to continue: " CONFIRM; [ "$$CONFIRM" = "yes" ] || { echo "Aborted."; exit 1; }
	docker compose exec -T db sh -c 'pg_restore -U "$$POSTGRES_USER" -d "$$POSTGRES_DB" --clean --if-exists' < $(FILE)
	@echo "Restore complete."

# ── Drive / Photos pipeline ───────────────────────────────────────────────────
# HOST (and check-services' port checks) default to this deployment's actual
# ports (read from .env if present, else the standard defaults) instead of
# hardcoded ports -- customized NGINX_HTTP_PORT/NGINX_HTTPS_PORT/WEB_PORT
# (Phase 53/58) used to be silently ignored here (Phase 59).
NGINX_HTTPS_PORT := $(shell grep -E '^NGINX_HTTPS_PORT=' .env 2>/dev/null | tail -1 | cut -d= -f2)
NGINX_HTTPS_PORT := $(if $(NGINX_HTTPS_PORT),$(NGINX_HTTPS_PORT),8445)
NGINX_HTTP_PORT := $(shell grep -E '^NGINX_HTTP_PORT=' .env 2>/dev/null | tail -1 | cut -d= -f2)
NGINX_HTTP_PORT := $(if $(NGINX_HTTP_PORT),$(NGINX_HTTP_PORT),8844)
WEB_PORT := $(shell grep -E '^WEB_PORT=' .env 2>/dev/null | tail -1 | cut -d= -f2)
WEB_PORT := $(if $(WEB_PORT),$(WEB_PORT),8845)
HOST  ?= https://localhost:$(NGINX_HTTPS_PORT)
LIMIT ?= 100

discover:
	docker compose exec web python manage.py drive_pipeline discover --max-pages 20 --page-size 200

discover-files:
	docker compose exec web python manage.py drive_pipeline discover-files --max-pages 20 --page-size 200

discover-photos:
	docker compose exec web python manage.py drive_pipeline discover-photos --max-pages 50 --page-size 100

# ── Photos pipeline ──────────────────────────────────────────────────────────
photos-discover:
	docker compose exec web python manage.py drive_pipeline discover-photos --max-pages 50 --page-size 100

photos-download:
	docker compose exec web python manage.py drive_pipeline download-photos --limit $(LIMIT)

photos-run:
	@echo "Photos pipeline: discover → download → verify → import"
	docker compose exec web python manage.py drive_pipeline discover-photos --max-pages 50 --page-size 100
	docker compose exec web python manage.py drive_pipeline download-photos --limit $(LIMIT)
	docker compose exec web python manage.py drive_pipeline verify --limit $(LIMIT)

photos-delete:
	docker compose exec web python manage.py drive_pipeline mark-delete --source photos --limit $(LIMIT)
	docker compose exec web python manage.py drive_pipeline commit-delete --source photos --limit $(LIMIT)

photos-progress:
	@docker compose exec -T web python manage.py shell --verbosity 0 -c "from google_media_backup.models import DriveAsset; from django.db.models import Count; qs=DriveAsset.objects.filter(drive_id__startswith='photos:'); total=qs.count(); states=dict(qs.values_list('state').annotate(n=Count('id'))); print(f'Photos: {total} total | {states}')"

# ── Documents pipeline ───────────────────────────────────────────────────────
docs-discover:
	docker compose exec web python manage.py drive_pipeline discover-files --max-pages 50 --page-size 200

docs-download:
	docker compose exec web python manage.py drive_pipeline download-docs --limit $(LIMIT)

docs-import:
	docker compose exec web python manage.py import_media --source drive --limit $(LIMIT)

docs-run:
	@echo "Documents pipeline: discover → download → verify → import"
	docker compose exec web python manage.py drive_pipeline discover-files --max-pages 50 --page-size 200
	docker compose exec web python manage.py drive_pipeline download-docs --limit $(LIMIT)
	docker compose exec web python manage.py drive_pipeline verify --limit $(LIMIT)
	docker compose exec web python manage.py import_media --source drive --limit $(LIMIT)

docs-progress:
	@docker compose exec -T web python manage.py shell --verbosity 0 -c "from google_media_backup.models import DriveAsset; from django.db.models import Count; qs=DriveAsset.objects.exclude(drive_id__startswith='photos:').exclude(mime_type__startswith='image/').exclude(mime_type__startswith='video/'); total=qs.count(); states=dict(qs.values_list('state').annotate(n=Count('id'))); print(f'Documents: {total} total | {states}')"

pipeline:
	uv run python run_pipeline.py drive --limit $(LIMIT)

pipeline-gmail:
	uv run python run_pipeline.py gmail --limit $(LIMIT)

pipeline-all:
	uv run python run_pipeline.py all --limit $(LIMIT)

progress:
	curl -skS "$(HOST)/api/progress" | python3 -m json.tool || true

sync-download:
	curl -skS -X POST "$(HOST)/api/sync/download?limit=$(LIMIT)" | python3 -m json.tool || true

sync-run:
	@bash -c '\
	HOST=$(HOST); LIMIT=$(LIMIT); \
	show_progress() { \
		p=$$(curl -sk "$$HOST/api/progress" 2>/dev/null); \
		pct=$$(echo "$$p" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d[\"pct\"])" 2>/dev/null || echo 0); \
		done_n=$$(echo "$$p" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d[\"done\"])" 2>/dev/null || echo 0); \
		total=$$(echo "$$p" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d[\"total\"])" 2>/dev/null || echo 0); \
		filled=$$(python3 -c "print(int(float(\"$$pct\") / 5))" 2>/dev/null || echo 0); \
		bar=$$(python3 -c "f=$$filled; print(\"=\"*f + \"-\"*(20-f))" 2>/dev/null); \
		echo "  [$$bar] $$pct% ($$done_n/$$total verified)"; \
	}; \
	echo "Running full pipeline: download -> import -> verify (single pass)"; \
	dl=0; imp=0; ver=0; \
	result=$$(curl -sk -X POST "$$HOST/api/sync/download?limit=$$LIMIT"); \
	dl=$$(echo "$$result" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get(\"downloaded\",0))" 2>/dev/null || echo 0); \
	echo "  download: $$dl"; show_progress; \
	result=$$(curl -sk -X POST "$$HOST/api/sync/import?limit=$$LIMIT"); \
	imp=$$(echo "$$result" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get(\"imported\",0))" 2>/dev/null || echo 0); \
	echo "  import: $$imp"; show_progress; \
	result=$$(curl -sk -X POST "$$HOST/api/sync/verify?limit=$$LIMIT"); \
	ver=$$(echo "$$result" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get(\"verified\",0))" 2>/dev/null || echo 0); \
	echo "  verify: $$ver"; show_progress; \
	echo "Pass done (dl=$$dl imp=$$imp ver=$$ver). Run again or use: while make sync-run | grep -q \"dl=0 imp=0 ver=0\"; do break; done"; \
	[ "$$dl" -gt 0 ] || [ "$$imp" -gt 0 ] || [ "$$ver" -gt 0 ]'

sync-import:
	curl -skS -X POST "$(HOST)/api/sync/import?limit=$(LIMIT)" | python3 -m json.tool || true

sync-verify:
	curl -skS -X POST "$(HOST)/api/sync/verify?limit=$(LIMIT)" | python3 -m json.tool || true

sync-mark-delete:
	curl -skS -X POST "$(HOST)/api/sync/mark-delete?limit=$(LIMIT)" | python3 -m json.tool || true

sync-commit-delete:
	curl -skS -X POST "$(HOST)/api/sync/commit-delete?limit=$(LIMIT)" | python3 -m json.tool || true

# ── Gmail pipeline ────────────────────────────────────────────────────────────
gmail-discover:
	docker compose exec web python manage.py gmail_pipeline discover --max-pages 50 --page-size 500

gmail-incremental:
	curl -skS -X POST "$(HOST)/api/gmail/sync/incremental" | python3 -m json.tool || true

WORKERS ?= 10

gmail-download:
	docker compose exec web python manage.py gmail_pipeline download --limit $(LIMIT) --workers $(WORKERS)

gmail-verify:
	docker compose exec web python manage.py gmail_pipeline verify --limit $(LIMIT)

gmail-extract-attachments:
	docker compose exec web python manage.py extract_attachments --workers 8

gmail-extract-attachments-dry:
	docker compose exec web python manage.py extract_attachments --dry-run

gmail-extract-all:
	docker compose exec web python manage.py extract_attachments --all --workers 8

gmail-loop:
	@echo "Looping download+verify until DISCOVERED queue is empty (Ctrl+C to stop)..."
	@while true; do \
		docker compose exec web python manage.py gmail_pipeline download --limit $(LIMIT) --workers $(WORKERS); \
		docker compose exec web python manage.py gmail_pipeline verify --limit $(LIMIT); \
		remaining=$$(docker compose exec -T web python manage.py shell --verbosity 0 -c \
			"from google_gmail_backup.models import GmailMessage; print(GmailMessage.objects.filter(state='DISCOVERED').count())" 2>/dev/null | tail -1 | tr -d '\r'); \
		echo "=== DISCOVERED remaining: $$remaining ==="; \
		[ "$$remaining" = "0" ] && { echo "Queue empty — done."; break; }; \
	done

gmail-progress:
	curl -skS "$(HOST)/api/gmail/progress" | python3 -m json.tool || true

gmail-reconcile:
	docker compose exec web bash -c "cd /app/backend_django && python manage.py shell -c \"from google_gmail_backup.tasks import task_gmail_reconcile; print(task_gmail_reconcile())\""

gmail-purge-expired:
	docker compose exec web bash -c "cd /app/backend_django && python manage.py shell -c \"from google_gmail_backup.tasks import task_purge_expired_soft_deletes; print(task_purge_expired_soft_deletes())\""

gmail-watch-setup:
	docker compose exec web python manage.py setup_gmail_watch

gmail-run:
	docker compose exec web python manage.py gmail_pipeline all --limit $(LIMIT)

# ── Local dev ─────────────────────────────────────────────────────────────────
run:
	python $(DJ) runserver 0.0.0.0:8844

docs:
	mkdocs serve -a 0.0.0.0:8001

lint:
	uv run ruff check backend_django/ --select E,F,W --ignore E501,E701,E702

test:
	cd backend_django && DATABASE_URL="" uv run pytest -m "unit or smoke" --tb=short -q

test-integration:
	cd backend_django && DATABASE_URL="" uv run pytest -m "integration" --tb=short

test-full: lint test test-integration

test-cov:
	cd backend_django && DATABASE_URL="" uv run pytest --cov --cov-report=html --cov-report=term-missing

# ── WSL2 / Windows (run in PowerShell as admin) ───────────────────────────────
wsl-proxy:
	@WSL_IP=$$(wsl hostname -I | awk '{print $$1}'); \
	echo "WSL IP: $$WSL_IP"; \
	powershell.exe -Command "netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 listenport=8844 connectaddress=$$WSL_IP connectport=8844"
