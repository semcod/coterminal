---
{
  "schema": "wellmanifest.docs/document/v1",
  "id": "terminal-interactions",
  "kind": "information",
  "version": 3,
  "title": "Odpowiedzi na pytania i sterowanie menu Claude/Codex",
  "status": "implemented",
  "owner": "semcod/coterminal",
  "created": "2026-10-12",
  "updated": "2026-10-12",
  "review_after": "2027-01-12",
  "source_revision": "a815c5523d38e17f5c926570ddc81b83b6888714",
  "affected_repositories": ["semcod/coterminal"],
  "evidence": [
    "repo://semcod/coterminal/tests/test_interaction.py#a815c5523d38e17f5c926570ddc81b83b6888714",
    "repo://semcod/coterminal/tests/test_scanner.py#a815c5523d38e17f5c926570ddc81b83b6888714",
    "repo://semcod/coterminal/crates/coterminal-rs/src/bin/inject.rs#a815c5523d38e17f5c926570ddc81b83b6888714"
  ]
}
---

# Odpowiedzi na pytania i sterowanie menu Claude/Codex

<!-- docs:section purpose -->
## Purpose

Coterminal odczytuje aktualny ekran sesji, rozpoznaje pytanie i widoczne opcje oraz wykonuje odpowiedź tekstową, wybór albo sekwencję klawiszy. Dzięki temu pytanie o format wyniku może otrzymać odpowiedź „YAML”, zamiast ogólnego `continue`.

<!-- docs:section scope -->
## Scope

Komendy `wrap`, `context`, `interact`, `key` oraz pętla `once`/`run`; transport tmux i bezpośrednie PTY; opcjonalny odczyt GNOME przez AT-SPI. Kod źródłowy zmiany jest zapisany w rewizji `source_revision` na gałęzi `ticket/002-terminal-interactions`. Lokalna instalacja działa z głównego checkoutu; publikacja do zdalnego repozytorium jest odrębną czynnością.

<!-- docs:section evidence -->
## Evidence

Na Ubuntu 2026-10-12 przeszło 138 testów Python oraz test protokołu klawiszy w Rust. Testy integracyjne uruchamiają własne terminale i sprawdzają rzeczywiste bajty: wybór „YAML” wysyła Down + Enter, a `shift+left,enter` wysyła `ESC[1;2D` + Enter. Wrapper renderuje ekran, przekazuje wejście i usuwa snapshot po wyjściu lub SIGTERM. Testy obejmują brak kontekstu, ponowne użycie PID, niezgodne PTY, niejednoznaczne dopasowanie panelu, zmianę ekranu, cooldown, walidację akcji i pomijanie tej samej obsłużonej treści.

Oba helpery Rust/C zweryfikowano dodatkowo na osobnych PTY z dziewięcioma kombinacjami klawiszy. Nieprawidłowa sekwencja `down,unknown` nie wysłała żadnego klawisza. Sprawdzono odczyt wskazanej karty GNOME oraz rzeczywiste wywołanie SubLLM na syntetycznym pytaniu — dla celu „Choose YAML” zwrócił akcję wyboru „YAML”. Te sprawdzenia nie sterowały istniejącymi sesjami Claude/Codex.

<!-- docs:section content -->
## Content

### Uruchomienie sesji z odczytem ekranu

Po instalacji `make install` uruchom narzędzie przez wrapper:

```bash
coterminal wrap -- codex
# albo
coterminal wrap -- claude
```

W drugim terminalu odczytaj PID agenta i obejrzyj kontekst:

```bash
coterminal list
coterminal context --pid 542885
```

`context` wypisuje JSON z ekranem, pytaniem, opcjami i indeksem zaznaczenia (od zera). Wrapper zapisuje prywatny render ekranu w `$XDG_STATE_HOME/coterminal/screens` lub `~/.local/state/coterminal/screens`, wiążąc go z PID, czasem startu procesu i PTY. Czytelnik obsługuje także potomków wrappera współdzielących ten PTY. Nie czyta wejścia z `/dev/pts`.

Istniejąca sesja tmux jest dopasowywana przez dokładny PTY i socket z jej środowiska. Dopasowanie przodka procesu jest stosowane tylko bez dostępnej nazwy PTY; zagnieżdżony terminal nie kieruje wejścia do panelu rodzica. `send-keys` trafia do tego panelu. Dla istniejącej karty GNOME można podać unikalny, dokładny tytuł:

```bash
coterminal context --pid 542885 --terminal-title "Mój projekt"
coterminal interact --pid 542885 --terminal-title "Mój projekt" --choice "YAML" --dry-run
```

Można też jawnie wskazać aktualizowany plik tekstowy przez `--context-file /path/screen.txt`. `context_file` w YAML obsługuje szablon `/path/{pid}.txt`. Plik i tytuł są deklaracją przypisania kontekstu do sesji przez użytkownika; coterminal nie potwierdza ich niezależnie.

### Odpowiedzi i klawisze

```bash
coterminal interact --pid 542885 --answer "Użyj istniejących testów" --dry-run
coterminal interact --pid 542885 --answer "Użyj istniejących testów"
coterminal interact --pid 542885 --choice "YAML"
coterminal interact --pid 542885 --choice 2
coterminal interact --pid 542885 --keys "shift+left,enter"
coterminal key --pid 542885 --name shift+left
coterminal key --pid 542885 --name ctrl+shift+left --repeat 3
```

`--choice` wymaga rozpoznanych opcji i jednoznacznego zaznaczenia kursorem. Numer jest liczony od 1; etykieta musi dokładnie odpowiadać opcji, z pominięciem wielkości liter i końcowego `(Recommended)`. Coterminal oblicza ruch względem aktualnego zaznaczenia i wysyła Enter. `interact` wymaga odczytu ekranu i sprawdza bezczynność procesu przed wysłaniem. Niskopoziomowe `key`, `send`, `select` działają bez rozpoznawania pytania.

Obsługiwane są strzałki, Home/End, PageUp/PageDown i Insert/Delete z kombinacjami Shift, Ctrl, Alt, a także `shift+tab`, `ctrl+c`, `ctrl+a`, `alt+x` i zwykłe Enter/Tab/Esc/Space/Backspace. Protokół terminalowy nie zapewnia każdej kombinacji dostępnej w GUI; np. Ctrl+Shift+litera jest odrzucana. Zastosowano kody [xterm](https://invisible-island.net/xterm/ctlseqs/ctlseqs.html), a transport paneli używa [tmux](https://man.openbsd.org/tmux.1).

### Reguły i SubLLM

Przykład `~/.config/coterminal/config.yaml`:

```yaml
user_goal: "Używaj YAML i istniejących testów projektu"
interaction_rules:
  - agent: codex
    match: "Which output format?"
    action:
      type: select
      choice: "YAML"
  - agent: claude
    match: "What should the file be named?"
    action:
      type: reply
      text: "result.yaml"
# Opcjonalne przypisanie istniejącej karty:
terminal_titles:
  "/dev/pts/27": "Mój projekt"
```

Reguły sprawdzają treść rozpoznanego pytania lub ostatnich linii ekranu, zamiast szukać w całej historii. Pierwsza pasująca reguła ma pierwszeństwo. Bez reguły można użyć zainstalowanego i skonfigurowanego SubLLM:

```bash
coterminal interact --pid 542885 --subllm --goal "Zapisz wynik w YAML" --dry-run
coterminal once --subllm --goal "Używaj YAML i istniejących testów" --dry-run
coterminal run --subllm --goal "Używaj YAML i istniejących testów" --interval 180
```

Model dostaje bieżący ekran, pytanie, opcje i cel. Zwraca walidowany JSON akcji `reply`, `select`, `keys` lub `noop`. Błędna odpowiedź modelu kończy się pominięciem akcji. Ogólne `continue`/`kontynuuj` nie jest akceptowane jako odpowiedź modelu na pytanie. Przy menu model musi wybrać opcję lub klawisze. Dialog zgody wymaga jawnej odpowiedzi użytkownika albo skonfigurowanej reguły.

Pętla ponownie sprawdza ekran i stan procesu przed wysłaniem. Pomija brak kontekstu, wyczerpaną kwotę, zajętą sesję, zmianę pytania oraz już obsłużony niezmieniony ekran. Komunikaty „Individual quota reached”, „You've hit your limit”, „quota exhausted”, „quota exceeded” oraz „Too many requests” są pomijane przed wywołaniem SubLLM. Zachowuje cooldown i blacklistę. Zapamiętanie obsłużonego ekranu działa w czasie życia danej pętli. `continue` z konfiguracji trafia tylko do rozpoznanego pustego promptu. Plan, wynik i powód pominięcia są zapisywane jako zdarzenia.

`interact` zwraca 0 po udanej akcji/symulacji, 2 dla `noop`, 1 przy braku kontekstu lub błędzie. `wrap`, `context` i `interact` nie uruchamiają demona. `make stop` i `coterminal stop` nadal zatrzymują watcher i jego usługi.

<!-- docs:section limitations -->
## Limitations

Rozpoznawanie menu obejmuje tekstowe listy numerowane lub checkboxy ze znacznikiem aktywnej pozycji. Nierozpoznane menu można obsłużyć jawnie podaną sekwencją klawiszy. Wrapper używa emulatora pyte; nie każda rozszerzona funkcja terminala lub protokół klawiatury narzędzia ma pełne odwzorowanie. AT-SPI wymaga dostępnego systemowego Python/GI i właściwego tytułu, a wiele pasujących terminali powoduje pominięcie odczytu. Plik kontekstu musi być aktualizowany przez dostawcę; stabilna treść sama nie dowodzi jego świeżości.

Dobór odpowiedzi przez SubLLM zależy od podanego celu oraz dostępności dostawcy. Testy potwierdzają wymianę z izolowanym interfejsem i kontrakt akcji; nie zastępują sprawdzenia konkretnej wersji Claude/Codex z jej układem ekranu.

<!-- docs:section next_actions -->
## Next actions

Przy nowej sesji użyj `wrap`, sprawdź pytanie przez `context`, a pierwszą regułę lub akcję SubLLM obejrzyj z `--dry-run`. Zatrzymany wcześniej demon pozostaje zatrzymany do świadomego `make start` lub `coterminal run`.
