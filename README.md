# terminal-reply-agent

Demon i narzędzie CLI do automatyzacji pracy z sesjami LLM IDE (`codex`, `agy`, `claude` itp.) w terminalach systemu Ubuntu (GNOME Terminal, xterm, TTY/pts).

Pakiet cyklicznie (domyślnie co 3 minuty / 180 s) skanuje aktywne sesje, wykrywa procesy oczekujące na odpowiedź/treść (oczekiwanie na `stdin` / `futex_do_wait` / `wait_woken` / `n_tty_read`) i automatycznie wpisuje odpowiedź/polecenie wznowienia (`kontynuuj`, `continue` lub reguły dopasowane do projektu).

## Kluczowe możliwości

- **Wykrywanie procesów i tabów terminali**: skanuje deskryptory `/proc`, wykrywając aktywne procesy agentów (`agy`, `codex`, `claude`), powiązane urządzenia PTY (`/dev/pts/*`), katalogi robocze (`cwd`) oraz okna GUI (X11 / Wayland).
- **Reguły i konfiguracja YAML**:
  - Domyślne odpowiedzi per agent (`agy` -> `kontynuuj`, `codex` -> `continue`, `claude` -> `continue`).
  - Reguły per projekt na podstawie wzorców katalogów (`project_rules`).
  - Czarna lista katalogów (`blacklist_patterns`), które nie powinny otrzymywać automatycznych odpowiedzi.
  - Ochrona przed spamowaniem (`cooldown_seconds`, domyślnie 300 s).
- **Wstrzykiwanie wejścia**:
  - Obsługa aktywacji okna i wpisywania tekstu przez `xdotool`.
  - Fallback dla Wayland przez `wtype` oraz `ydotool`.
- **Wygodny interfejs CLI**:
  - `terminal-reply-agent list`: przejrzysta tabela wszystkich wykrytych sesji agentów, stanów i powiązanych okien.
  - `terminal-reply-agent run`: ciągła pętla sprawdzająca (daemon).
  - `terminal-reply-agent once`: pojedynczy cykl (przydatny w cron lub skryptach).
  - `terminal-reply-agent send --pid <PID> --text "<tekst>"`: ręczne wysłanie tekstu do konkretnej sesji.
  - `terminal-reply-agent service`: generowanie unitu `systemd --user`.

---

## Instalacja

```bash
cd ~/github/semcod/terminal-reply-agent
pip install -e .
```

---

## Przykłady użycia

### 1. Podgląd wykrytych sesji terminali
```bash
terminal-reply-agent list
```
Przykładowy wynik:
```
PID      AGENT    TTY          STATE  WCHAN            WAITING  CWD                            WINDOW
-------------------------------------------------------------------------------------------------------------------------
381588   codex    /dev/pts/4   S      futex_do_wait    YES      ~/github/semcod/uncrash        -
553147   agy      /dev/pts/20  S      futex_do_wait    YES      ~/github/paxlet-com            -
559726   agy      /dev/pts/27  S      futex_do_wait    YES      ~/github/semcod/fixos          -
567983   agy      /dev/pts/29  S      futex_do_wait    YES      ~/github/semcod/search         -
```

### 2. Testowe uruchomienie pojedynczego cyklu (dry-run)
```bash
terminal-reply-agent once --dry-run
```

### 3. Uruchomienie ciągłego demona (co 3 minuty z cooldownem)
```bash
terminal-reply-agent run --interval 180 --cooldown 300
```

### 4. Ręczne wysłanie polecenia do konkretnej sesji
```bash
terminal-reply-agent send --pid 567983 --text "uruchom testy i sprawdz wynik"
```

---

## Konfiguracja (`~/.config/terminal-reply-agent/config.yaml`)

Możesz stworzyć plik konfiguracyjny z własnymi regułami:

```yaml
interval_seconds: 180
cooldown_seconds: 300
default_reply: "kontynuuj"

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

## Uruchomienie w tle jako usługa Systemd (User)

Wygeneruj konfigurację:
```bash
terminal-reply-agent service > ~/.config/systemd/user/terminal-reply-agent.service
systemctl --user daemon-reload
systemctl --user enable --now terminal-reply-agent
```
