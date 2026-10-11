# coterminal

Demon i narzędzie CLI do automatyzacji pracy z sesjami LLM IDE (`codex`, `agy`, `claude` itp.) w terminalach systemu Ubuntu (GNOME Terminal, PyCharm, xterm, TTY/pts) oparte o architekturę **CQRS + Event Sourcing (ES)**.

Pakiet cyklicznie (domyślnie co 3 minuty / 180 s) skanuje aktywne sesje, wykrywa procesy oczekujące na odpowiedź/treść (`futex_do_wait`, `wait_woken`, `n_tty_read`) i automatycznie wpisuje odpowiedź/polecenie wznowienia (`kontynuuj`, `continue` lub dynamiczne odpowiedzi z SubLLM Gemini). Wszystkie zdarzenia zapisywane są w append-only dzienniku zdarzeń ES, skąd stan systemu może być w dowolnym momencie odtworzony (projekcja read-model).

---

## Architektura CQRS + Event Sourcing (ES)

Każde zdarzenie w systemie rejestrowane jest w pliku zdarzeń (domyślnie `~/.local/state/coterminal/events.yaml` lub ścieżka z `events_file`):

```text
uri: proc://542885/pts/24 event: InputInjected ts: 2026-10-11T15:08:12Z agent: codex app: gnome-terminal disp: :1 {"input": "continue", "cwd": "/home/tom/github/semcod/uncrash", "status": "success", "dry_run": false}
```

Format jednej linijki:
- Identyfikator zasobu (`uri: proc://<pid>/pts/<pts_num>` lub `proc://<pid>/<app>`)
- Typ zdarzenia (`event: InputInjected`, `SessionDiscovered`, `CooldownSkipped`, `BlacklistSkipped`)
- Timestamp ISO 8601 (`ts: ...`)
- Dodatkowe parametry w formacie klucz-wartość (`agent: ...`, `app: ...`, `disp: ...`)
- Payload JSON w klamrach `{ "input": "...", "status": "...", ... }`

Na bazie tych logów odtwarzany jest model projekcji stanu (`coterminal replay`, `coterminal stats`), pokazujący pełną historię interakcji z każdą sesją.

---

## Kluczowe możliwości

- **Wykrywanie procesów i tabów terminali**: skanuje `/proc`, wykrywając aktywne procesy agentów (`agy`, `codex`, `claude`), powiązane urządzenia PTY (`/dev/pts/*`), aplikacje terminalowe (`gnome-terminal`, `pycharm`, `xterm`) oraz właściwy display (`DISPLAY=:1`, `:150`, `:250`).
- **Inteligentne generowanie odpowiedzi (SubLLM)**: flaga `--subllm` generuje kontekstowe odpowiedzi w języku polskim za pośrednictwem Gemini / subactor.
- **Odporność na Wayland i Mutter**: automatyczna detekcja socketu `ydotoold` (`/tmp/.ydotool_socket`) oraz obsługa okien multi-display przez `xdotool`.
- **Dziennik zdarzeń i odtwarzanie ES**:
  - `coterminal events` / `coterminal log`: przeglądanie zarejestrowanych zdarzeń.
  - `coterminal replay`: odtwarzanie stanu z logów zdarzeń (read-model).
  - `coterminal stats`: statystyki zdarzeń ES.
  - `coterminal emit`: ręczne emitowanie zdarzeń.

---

## Instalacja

```bash
cd ~/github/semcod/coterminal
pip install -e .
```

---

## Przykłady użycia

### 1. Podgląd wykrytych sesji terminali
```bash
coterminal list
```

### 2. Testowe uruchomienie pojedynczego cyklu (dry-run z SubLLM)
```bash
coterminal once --dry-run --subllm
```

### 3. Uruchomienie ciągłego demona (co 3 minuty z cooldownem)
```bash
coterminal run --interval 180 --cooldown 300 --subllm
```

### 4. Ręczne wysłanie polecenia do konkretnej sesji
```bash
coterminal send --pid 542885 --text "echo test"
```

### 5. Przeglądanie dziennika zdarzeń (Event Sourcing)
```bash
coterminal events --tail 20
```

### 6. Odtworzenie stanu z logu ES (Replay Projection)
```bash
coterminal replay
coterminal replay --uri proc://542885/pts/24
```

### 7. Statystyki zdarzeń
```bash
coterminal stats
```

---

## Konfiguracja (`~/.config/coterminal/config.yaml`)

```yaml
interval_seconds: 180
cooldown_seconds: 300
default_reply: "kontynuuj"
events_file: "~/.local/state/coterminal/events.yaml"

agent_replies:
  agy: "kontynuuj"
  codex: "continue"
  claude: "continue"

project_rules:
  - pattern: "*semcod/uncrash*"
    reply: "kontynuuj zgodnie z planfile"
  - pattern: "*paxlet-com*"
    reply: "kontynuuj biezacy sprint"

blacklist_patterns:
  - "*production*"
  - "*secret*"
```

---

## Usługa Systemd (User)

Wygeneruj konfigurację:
```bash
coterminal service > ~/.config/systemd/user/coterminal.service
systemctl --user daemon-reload
systemctl --user enable --now coterminal.service
```
