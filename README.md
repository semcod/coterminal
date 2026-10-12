# coterminal

Demon i narzędzie CLI do automatyzacji pracy z sesjami LLM IDE (`codex`, `agy`, `claude` itp.) w terminalach systemu Ubuntu (GNOME Terminal, PyCharm, xterm, TTY/pts) oparte o architekturę **CQRS + Event Sourcing (ES)**.

Pakiet cyklicznie (domyślnie co 3 minuty / 180 s) skanuje aktywne sesje, sprawdza ich bezczynność i odczytuje ekran terminala. Na podstawie widocznego pytania wybiera odpowiedź tekstową, opcję menu lub sekwencję klawiszy. Zdarzenia trafiają do dziennika ES. Brak odczytu ekranu, zmiana pytania podczas planowania lub nierozpoznane menu powodują pominięcie akcji.

Instrukcja uruchomienia, reguły odpowiedzi i ograniczenia: [Interakcje z terminalem](docs/information/terminal-interactions.md).

---

## Architektura CQRS + Event Sourcing (ES)

Każde zdarzenie w systemie rejestrowane jest w pliku zdarzeń (domyślnie `~/.local/state/coterminal/events.yaml` lub ścieżka z `events_file`):

```text
uri: proc://542885/pts/24 event: InputInjected ts: 2026-10-11T15:08:12Z agent: codex app: gnome-terminal disp: :1 {"input": "continue", "cwd": "/home/tom/github/semcod/uncrash", "status": "success", "dry_run": false}
```

Format jednej linijki:
- Identyfikator zasobu (`uri: proc://<pid>/pts/<pts_num>` lub `proc://<pid>/<app>`)
- Typ zdarzenia (`event: InputInjected`, `KeyInjected`, `SelectInjected`, `SessionDiscovered`, `CooldownSkipped`, `BlacklistSkipped`)
- Timestamp ISO 8601 (`ts: ...`)
- Dodatkowe parametry w formacie klucz-wartość (`agent: ...`, `app: ...`, `tab: ...`, `disp: ...`)
- Payload JSON w klamrach `{ "input": "...", "status": "...", ... }`

Na bazie tych logów odtwarzany jest model projekcji stanu (`coterminal replay`, `coterminal stats`), pokazujący pełną historię interakcji z każdą sesją.

---

## Kluczowe możliwości

- **Wysokowydajny silnik w Rust (`crates/coterminal-rs`)**:
  - **`coterminal-scan`**: Natywny, wielokrotnie szybszy silnik skanowania drzewa `/proc` w Linuksie (czas skanowania zredukowany z ~1158 ms do **< 60 ms**). Wykonuje natywne mapowanie kart GNOME Terminal w pamięci (< 0.1 ms) oraz wykrywanie aktywnych podzadań roboczych.
  - **`coterminal-inject`**: Bezpieczny pamięciowo, natywny wstrzykiwacz PTY w Rust oparty o `ioctl(TIOCSTI)`.
- **Bezpośrednie wstrzykiwanie do TTY (`TIOCSTI` & `coterminal-inject`)**:
  - Dedykowana binarka Rust (z automatycznym fallbackiem do wersji C) z uprawnieniem `cap_sys_admin+ep` wstrzykuje znaki wprost do kolejki wejściowej urządzenia PTY (`/dev/pts/X`).
  - **Zero fałszywych kliknięć i brak ingerencji w aktywne okna**: nie korzysta z globalnego symulatora myszy/klawiatury ani nie kradnie fokusu GUI.
  - **Zatwierdzanie klawiszem Enter (Carriage Return `\r`)**: w interaktywnym trybie surowym (raw/cbreak) klawisz Enter to `\r` (0x0D), co natychmiast wyzwala akcję Submit/Enter.
- **Ochrona przed wpisywaniem w trakcie trwania zadania (Active Task Guard)**:
  - Automatycznie wykrywa aktywne podprocesy robocze: `bash`, `sh`, `python3`, `pytest`, `make`, `gh`, `git`, `cargo`, `docker`, `uv`, `dpkg` itp.
  - Odfiltrowuje trwałe sidecary (`twinerd-mcp`, `xtigervnc`, `openbox`, `websockify`, LSP).
  - Wykrywa wątki w stanie `R` (Running), aktywny streaming markdown w SQLite Codexa oraz spinnery Braille'a w tytule okna.
  - Sesje wykonujące zadanie są oznaczane jako `BUSY (<powód>)` i bezpiecznie pomijane.
- **Nawigacja po listach wyboru (Selectlist) i sterowanie kursorami**:
  - Kursor w górę (`\x1b[A`), w dół (`\x1b[B`), w prawo (`\x1b[C`), w lewo (`\x1b[D`), spacja i Enter.
  - Kombinacje `shift+left`, `ctrl+right`, `alt+left`, `ctrl+shift+left`, `shift+tab` oraz Home/End, PageUp/PageDown, Insert/Delete z modyfikatorami.
  - Dedykowane komendy CLI: `coterminal select` oraz `coterminal key`.
- **Odczyt konkretnej sesji**:
  - `coterminal wrap -- codex` / `coterminal wrap -- claude` zapisuje renderowany ekran powiązany z PID, czasem uruchomienia procesu i jego PTY.
  - Sesje tmux są odczytywane i sterowane przez jednoznacznie dopasowany panel. Kartę GNOME można wskazać jej dokładnym tytułem.
- **Inteligentne generowanie odpowiedzi (SubLLM)**:
  - Flaga `--subllm` przekazuje modelowi faktyczne pytanie, widoczne opcje i cel z `--goal`. Odpowiedź jest walidowana jako akcja `reply`, `select`, `keys` albo `noop`.
- **Dziennik zdarzeń i odtwarzanie ES**:
  - `coterminal events` / `coterminal log`: przeglądanie zarejestrowanych zdarzeń.
  - `coterminal replay`: odtwarzanie stanu z logów zdarzeń (read-model).
  - `coterminal stats`: statystyki zdarzeń ES.
  - `coterminal emit`: ręczne emitowanie zdarzeń.

---

## Instalacja

```bash
cd ~/github/semcod/coterminal
make install
```

Komenda `make install` automatycznie kompiluje narzędzia w Rust (`coterminal-scan`, `coterminal-inject`), nadaje uprawnienie `cap_sys_admin+ep` i instaluje paczkę w trybie editable (`pip install -e .`). Dostępny jest także cel `make build-rust`.

---

## Zarządzanie za pomocą Makefile

```bash
make up          # Uruchomienie demona w tle (zapisuje .coterminal.pid i loguje do .coterminal.log)
make status      # Status demona i tabela aktualnych sesji z wykrywaniem stanu WAITING / BUSY
make logs        # Śledzenie logów demona w czasie rzeczywistym
make restart     # Restart demona
make stop        # Zatrzymanie wszystkich demonów coterminal oraz usług i timerów systemd na PC
make down        # Alias make stop
make test        # Uruchomienie pełnego zestawu testów jednostkowych i integracyjnych
make verify      # Testy Python, protokół Rust i kompilacja C; niezależne kontrole uruchamia równolegle
make replay      # Odtworzenie stanu z dziennika CQRS+ES
make stats       # Podsumowanie i metryki zdarzeń
```

To samo zatrzymanie działa z dowolnego katalogu:

```bash
coterminal stop
```

Polecenie zatrzymuje usługi systemd użytkownika i systemowe, w tym powiązane
timery, sockety i jednostki path, a następnie wszystkie procesy demona
(`coterminal run`, `coterminal daemon`, `python -m coterminal` i starszy
`terminal-reply-agent`). Nie wymaga pliku PID. Najpierw wysyła SIGTERM;
po 3 sekundach wymusza zakończenie pozostałych procesów przez SIGKILL.
Zwykłe sesje terminalowe i agenci LLM pozostają otwarte.

Zatrzymana usługa nie jest automatycznie wznawiana przez `Restart=always`.
Komenda nie wyłącza autostartu po ponownym uruchomieniu komputera.
Jeśli brakuje uprawnień do usługi systemowej lub procesu innego użytkownika,
polecenie wypisuje błąd i zwraca kod niezerowy. Uruchom `sudo systemctl stop`
dla wskazanych jednostek systemowych; procesy innych użytkowników mogą
wymagać `sudo coterminal stop`. Ponowne uruchomienie własnego demona: `make start`.

---

## Przykłady użycia CLI

### 1. Podgląd wykrytych sesji terminali
```bash
coterminal list
coterminal list --waiting-only
coterminal list --agent agy
coterminal list --cwd coterminal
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
# Wysłanie tekstu z zatwierdzeniem Enter
coterminal send --pid 542885 --text "echo test"

# Wpisanie tekstu bez wciskania Enter
coterminal send --pid 542885 --text "komenda" --no-enter
```

### 5. Nawigacja po menu wyboru (Selectlist)
```bash
# Wybór 2 pozycje w dół i zatwierdzenie klawiszem Enter:
coterminal select --pid 542885 --down 2 --confirm

# Nawigacja: 1 w dół, przełączenie spacją (checkbox) i Enter:
coterminal select --pid 542885 --down 1 --space --confirm
```

### 6. Wysłanie pojedynczego klawisza sterującego
```bash
coterminal key --pid 542885 --name enter
coterminal key --pid 542885 --name down --repeat 3
coterminal key --pid 542885 --name space
coterminal key --pid 542885 --name esc
coterminal key --pid 542885 --name shift+left
coterminal key --pid 542885 --name ctrl+shift+left --repeat 3
```

### 7. Przeglądanie dziennika zdarzeń (Event Sourcing)
```bash
coterminal events --tail 20
```

### 8. Odtworzenie stanu z logu ES (Replay Projection)
```bash
coterminal replay
coterminal replay --uri proc://542885/pts/24
```

### 9. Statystyki zdarzeń
```bash
coterminal stats
```

### 10. Odpowiedź na aktualne pytanie lub wybór opcji

Uruchom narzędzie przez wrapper, a w drugim terminalu odczytaj PID z `coterminal list`:

```bash
coterminal wrap -- codex
# Alternatywnie: coterminal wrap -- claude

coterminal context --pid 542885
coterminal interact --pid 542885 --choice "YAML" --dry-run
coterminal interact --pid 542885 --choice "YAML"
coterminal interact --pid 542885 --answer "Użyj istniejących testów"
coterminal interact --pid 542885 --keys "shift+left,enter"
coterminal interact --pid 542885 --subllm --goal "Zapisz wynik w YAML" --dry-run
```

Automatyczna odpowiedź wymaga skonfigurowanego SubLLM lub pasującej reguły `interaction_rules`. `continue` jest dopuszczone wyłącznie przy rozpoznanym pustym promptcie. Ekran z wyczerpaną kwotą jest pomijany. Uruchomienie `wrap`, `context` lub `interact` nie uruchamia demona.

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

Wygeneruj i uruchom usługę systemd dla zalogowanego użytkownika:
```bash
make service-install
```
Lub ręcznie:
```bash
coterminal service > ~/.config/systemd/user/coterminal.service
systemctl --user daemon-reload
systemctl --user enable --now coterminal.service
```
