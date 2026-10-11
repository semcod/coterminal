# ══════════════════════════════════════════════════════════
#  coterminal – Makefile
#  Użycie: make <cel>
# ══════════════════════════════════════════════════════════

SHELL := /bin/bash
PID_FILE ?= .coterminal.pid
LOG_FILE ?= .coterminal.log
INTERVAL ?= 180
COOLDOWN ?= 300
EXTRA_ARGS ?= --subllm

.PHONY: help up start down stop restart status run once dry-run list scan \
        events log logs replay stats test install clean service-install

# ── Domyślna pomoc ─────────────────────────────────────────
help:
	@echo ""
	@echo "  coterminal – Dostępne polecenia Makefile"
	@echo ""
	@echo "  Zarządzanie demonem:"
	@echo "    make up              uruchom demona w tle (.coterminal.pid)"
	@echo "    make start           alias dla 'make up'"
	@echo "    make down            zatrzymaj demona w tle"
	@echo "    make stop            alias dla 'make down'"
	@echo "    make restart         zrestartuj demona"
	@echo "    make status          status demona i lista aktywnych sesji"
	@echo "    make logs            śledź logi demona (tail -f $(LOG_FILE))"
	@echo ""
	@echo "  Uruchamianie bezpośrednie:"
	@echo "    make run             uruchom pętlę na pierwszym planie"
	@echo "    make once            pojedynczy cykl z wstrzyknięciem odpowiedzi"
	@echo "    make dry-run         pojedynczy cykl w trybie symulacji (bez wpisywania)"
	@echo "    make list            wyświetl tabelę wykrytych sesji terminali"
	@echo ""
	@echo "  CQRS + Event Sourcing (ES):"
	@echo "    make events          wyświetl ostatnie zdarzenia z pliku logu ES"
	@echo "    make replay          odtwórz stan systemu z historii zdarzeń ES"
	@echo "    make stats           podsumowanie i statystyki zdarzeń"
	@echo ""
	@echo "  Instalacja i testy:"
	@echo "    make install         zainstaluj paczkę w trybie editable (pip install -e .)"
	@echo "    make test            uruchom testy jednostkowe (pytest)"
	@echo "    make service-install zainstaluj i aktywuj usługę systemd --user"
	@echo "    make clean           usuń pliki tymczasowe, cache i pid"
	@echo ""

# ── Zarządzanie demonem w tle ──────────────────────────────
up:
	@if [ -f $(PID_FILE) ] && kill -0 $$(cat $(PID_FILE)) 2>/dev/null; then \
		echo "coterminal is already running (PID: $$(cat $(PID_FILE)))"; \
	else \
		setsid env PYTHONUNBUFFERED=1 coterminal run --interval $(INTERVAL) --cooldown $(COOLDOWN) $(EXTRA_ARGS) </dev/null > $(LOG_FILE) 2>&1 & echo $$! > $(PID_FILE); \
		sleep 1; \
		if kill -0 $$(cat $(PID_FILE)) 2>/dev/null; then \
			echo "coterminal started successfully (PID: $$(cat $(PID_FILE)))"; \
			echo "Log file: $(LOG_FILE)"; \
		else \
			echo "Failed to start coterminal. Check $(LOG_FILE):"; \
			cat $(LOG_FILE); \
			exit 1; \
		fi \
	fi

start: up

down:
	@if [ -f $(PID_FILE) ]; then \
		PID=$$(cat $(PID_FILE)); \
		if kill -0 $$PID 2>/dev/null; then \
			echo "Stopping coterminal daemon (PID: $$PID)..."; \
			kill $$PID 2>/dev/null || true; \
			sleep 1; \
			if kill -0 $$PID 2>/dev/null; then \
				kill -9 $$PID 2>/dev/null || true; \
			fi; \
			echo "coterminal stopped."; \
		else \
			echo "Process $$PID was not running."; \
		fi; \
		rm -f $(PID_FILE); \
	else \
		pkill -f "coterminal.*run" 2>/dev/null && echo "Killed running coterminal processes." || echo "coterminal is not running."; \
	fi

stop: down

restart: down up

status:
	@if [ -f $(PID_FILE) ] && kill -0 $$(cat $(PID_FILE)) 2>/dev/null; then \
		echo "● coterminal daemon is RUNNING (PID: $$(cat $(PID_FILE)))"; \
		echo "  Log: $(LOG_FILE)"; \
	else \
		echo "○ coterminal daemon is STOPPED"; \
	fi
	@echo ""
	@echo "Current terminal agent sessions:"
	@coterminal list

logs:
	@if [ -f $(LOG_FILE) ]; then \
		tail -f $(LOG_FILE); \
	else \
		echo "No log file $(LOG_FILE) found."; \
	fi

# ── Tryby bezpośrednie ─────────────────────────────────────
run:
	coterminal run --interval $(INTERVAL) --cooldown $(COOLDOWN) $(EXTRA_ARGS)

once:
	coterminal once $(EXTRA_ARGS)

dry-run:
	coterminal once --dry-run $(EXTRA_ARGS)

list:
	coterminal list

scan: list

# ── CQRS + Event Sourcing (ES) ─────────────────────────────
events:
	coterminal events --tail 30

log: events

replay:
	coterminal replay

stats:
	coterminal stats

build-rust:
	cargo build --release --manifest-path crates/coterminal-rs/Cargo.toml
	@mkdir -p bin
	cp crates/coterminal-rs/target/release/coterminal-inject bin/coterminal-inject
	cp crates/coterminal-rs/target/release/coterminal-scan bin/coterminal-scan

build-inject:
	@mkdir -p bin
	@if command -v cargo >/dev/null 2>&1; then \
		cargo build --release --manifest-path crates/coterminal-rs/Cargo.toml && \
		cp crates/coterminal-rs/target/release/coterminal-inject bin/coterminal-inject && \
		cp crates/coterminal-rs/target/release/coterminal-scan bin/coterminal-scan; \
	else \
		gcc -O2 src/coterminal_inject.c -o bin/coterminal-inject; \
	fi
	@sudo install -m 755 bin/coterminal-inject /usr/local/bin/coterminal-inject 2>/dev/null || true
	@sudo install -m 755 bin/coterminal-scan /usr/local/bin/coterminal-scan 2>/dev/null || true
	@sudo setcap cap_sys_admin+ep /usr/local/bin/coterminal-inject 2>/dev/null || true

install: build-inject
	pip install -e .

test:
	pytest -v

clean:
	rm -rf __pycache__ src/coterminal/__pycache__ tests/__pycache__
	rm -rf *.egg-info src/*.egg-info .pytest_cache
	rm -f $(PID_FILE) $(LOG_FILE)

service-install:
	@mkdir -p ~/.config/systemd/user
	coterminal service > ~/.config/systemd/user/coterminal.service
	systemctl --user daemon-reload
	systemctl --user enable --now coterminal.service
	@echo "Installed and started systemd user service: coterminal.service"
