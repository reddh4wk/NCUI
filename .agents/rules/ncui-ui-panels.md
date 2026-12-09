---
trigger: glob
globs: "**/panels/cc_*.py, **/panels/plugin_*.py, **/plugin_*.py"
description: Regole UI Golden Standard per la creazione e modifica dei pannelli Control Center (cc_*.py), plugin barra (plugin_*.py) e plugin esterni.
---

# NC-UI Golden Standard — Regole Pannelli (`cc_*.py`, `plugin_*.py`)

Ogni pannello deve rispettare i **4 Canali Visivi Ortogonali** tramite i costruttori di `ui/kit.py` (vietato scrivere `<span color='#...'>` manuali nei pannelli):
1. **Morfologia & Delimitatori:** `[...]` = controllo cliccabile; `▏...▕` = input/tab; `..` = apre digitazione; `[-]/[+]` = slider interattivo; `●`/`○` = stato/scelta.
2. **Sfondo pieno (`*_bg`):** codifica **ESCLUSIVAMENTE** persistenza di uno stato attivo (selezione utente, focus tastiera, modifica *staged*, stato vivo/allerta) — **MAI** la semplice cliccabilità o metadati statici.
3. **Tinta Testuale:** 7 Assi Semantici via `get_semantic_palette()` (`structure`, `schema`, `inactive`, `focus`/`focus_val`, `intent`, `vitality`, `attention`/`interrupt`/`fault`).
4. **Geometria & Spazio:** `Box` (`highlighted`), `TabBar` (`1.5x`), `Divider`, `add_kv` / `add_table`.

---

## 1. Matrice Sinottica (`Archetipo × Stato × Morfologia × Colore × Sfondo`)

| Archetipo | Stato | Morfologia | Testo | Sfondo (`*_bg`) |
| :--- | :--- | :--- | :--- | :--- |
| **Sidebar Icon** | Attiva / Inattiva | `Icona` | `intent` / `schema` | Nessuno |
| **Subtab (`TabBar`)** | Attiva / Inattiva | `▏ ● Nome ▕` / `▏ ○ Nome ▕` | `intent` / `schema` | `intent_bg` (`1.5x`) / `structure_bg` |
| **`SelectPill`** | Scelta / Staged / Inattiva | `[● Voce]` / `[● Voce]` / `[○ Voce]` | `intent` / `attention` / `inactive` | `intent_bg` / `attention_bg` / **Nessuno** |
| **`CyclePill`** | Filtro attivo / Default | `[↻ TCP]` / `[↻ ALL]` | `intent` / `schema` | `intent_bg` / **Nessuno** |
| **`InspectorCell`** | Ispezionata / Non sel. | `▸ Nome` / `  Nome` | `intent` / `focus` | `intent_bg` / **Nessuno** |
| **`ActionBtn` (Neutro)** | Riposo / Hover | `[Az.]` o `[✎ Az..]` | `schema` / `focus` | **MAI a riposo** |
| **`ActionBtn` (Costruttivo)** | Attivo / Nullo | `[✓ Apply]`, `[+ Add..]` | `vitality` / `inactive` | **MAI a riposo** |
| **`ActionBtn` (Cautela)** | Riposo / Hover | `[↺ Reset]`, `[Clean]` | `attention` / `focus` | **MAI a riposo** |
| **`ActionBtn` (Stop/Remove)** | Riposo / Hover | `[Disable]`, `[Remove]`, `[x]` | `interrupt_rest` / `interrupt` | **MAI a riposo** |
| **Cattura Modale** | Riposo / Armata live | `[Capture]` / `[● Capturing..]` | `schema` / `attention` o `interrupt` | **Nessuno** / `attention_bg` o `interrupt_bg` |
| **`InlineFilter` / `Field`** | Vuoto / Valore / Focus / Err | `▏ 🔍 > ... ▕` | `inactive` / `focus_val` / `focus` / `fault` | `structure_bg` / `structure_bg` / `intent_bg` / `fault_bg` |
| **`Slider` Interattivo** | Abilitato / Toggle OFF | `[-] [####----] [+]` | `intent` (`#`) / `inactive` | **Nessuno** *(hover illumina)* |
| **`ProgressBar` Passiva** | `<50` / `<75` / `<90` / `>=90%` | `[####--------]` | `vitality` / `attention` / `interrupt` / `fault` | **Nessuno** |
| **`StateBadge`** | ON sano / OFF o Standby | `● ACTIVE` / `○ OFF` | `vitality` / `inactive` | `vitality_bg` / **Nessuno** |
| **`Badge` Allerta/Fault** | Warn / Critico | `PREVIEW *` / `OFFLINE` | `attention` / `fault` | `attention_bg` / `fault_bg` |
| **Metadato / Contatore** | Sola lettura | `TXT`, `(N)` *(zero `[]`)* | `schema` | **MAI** |
| **Valore Config/Tabella** | Sola lettura | Testo puro *(zero `[]`)* | `focus_val` (`focus` in col. 0) | **MAI** |
| **`add_collapsible` / `FoldToggle`** | Chiusa / Espansa | `[▶ Expand]` / `[▼ Collapse]` *(dx, `85%`)* | `attention` (`▶`/`▼`) + `schema` (`Expand`/`Collapse`) | **MAI** |

---

## 2. Regole Tassative Morfologiche e Semantiche
- **Divieto di `[...]` su testo non cliccabile:** Vietati tag, categorie, shortcut, lingue, conteggi o note tra quadre (`[TXT]`, `[UTILS]`, `[Mod+Shift+E]`, `[0]`). I conteggi nei titoli `Box` usano tonde `(N)` (es. `Clipboard (78)`), mai `[N]` né `Badge` a destra.
- **Suffisso `..`:** Riservato **esclusivamente** ai controlli che aprono una digitazione (`InlineField`, `NcPromptBar`). I comandi immediati non usano mai `..`.
- **`StateBadge`:** Vietato `○` davanti a parole di stato attivo (`○ LIVE`, `○ ACCEPT POLICY`, `○ IDLE ACTIVE`, `○ RIGHT-HAND`). `○` indica solo spento, assente o standby.
- **Zero Ridondanza Valore + Pillola:** Se una riga `add_kv` espone lo stato con `SelectPill`, non ripetere lo stesso valore in testo libero a sinistra delle pillole (mostra testo solo per un valore custom assente dai preset).
- **`ActionBtn` (`active=False` sempre):** Zero sfondo a riposo (sfondo solo durante cattura/streaming live con `modal_active=True`). Toni:
  - `neutral`: Refresh, Copy, Edit.., Custom.., Inspect, TUI.
  - `apply`: Apply (solo se `dirty`, altrimenti `muted`/`inactive`), + Add.., + Create.., Enable, Turn On, Up, Mount, Authorize, Update, Upgrade, Save, Sync & Scan, Run.
  - `warn`: Reset, Clean Cache, Suspend, Sleep Now, TERM, Unbind.
  - `danger_soft`: **tutti** i comandi di arresto/disabilitazione/rimozione (Disable, Down, Turn Off, Remove, Delete, Clear, Wipe, KILL, Log Out, Reboot, Power Off, `[x]`).
- **Legge di Purezza del Ciano (`intent`):** Ammesso **solo** per icona sidebar attiva, tab attiva, `SelectPill(selected=True)`, `CyclePill(active=True)` non-default, giorno calendario selezionato, `InlineField` che rappresenta un valore custom attivo tra preset, monitor selezionato in mappa interattiva, `InspectorCell(selected=True)`, `Slider` abilitati, focus/cursore input e URL cliccabili. Vietato su `ActionBtn` a riposo, collassabili, `ProgressBar`, valori statici e `Badge`.
- **Dati, Telemetria & Eccezione Swatches:**
  - Valori neutri di sola lettura in `add_kv`/`add_table` (IP, path, kernel, UID, protocolli, dimensioni, durate, `%` accanto a slider) -> `focus_val` (`focus` per nome/ID primario in col. 0); assenti/N.D. (`-`, `N/D`, `unset`) -> `inactive` (mai gialli); dati anagrafici statici mai verdi.
  - Telemetria dinamica (`ProgressBar`/sensori): `<50%` / `<65°C` `vitality`, `50–75%` / `65–80°C` `attention`, `75–90%` `interrupt`, `>=90%` / `>=85°C` / UPS `<15%` `fault`. Verdetti firewall `ACCEPT` -> `vitality_bg`; `DROP`/`REJECT` attivi -> `fault_bg` (mai verdi).
  - **Color Swatches:** Unico caso di `#hex` letterale permesso: `SwatchTxt()` / `ColorSwatch()` e Theme Sandbox Preview.
- **Collassabili (`add_collapsible`, `FoldToggle`, `FoldIconBtn`):** Allineati a destra sul bordo superiore del `Box` o barra `add_section`, sempre `[▶ Expand]` / `[▼ Collapse]` (glifo pieno all'`85%` in `attention`, etichetta in `schema`, zero sfondo, mai `intent`).

---

## 3. Cornici, Spaziature, Tabelle e Anti-Affollamento
- **Gerarchia `highlighted`:**
  - `settings` (Control Center): `highlighted=True` **solo** su Header Box in alto e overlay (`is_overlay=True`); **tutti** i `Box` di contenuto usano `highlighted=False`.
  - `popup` (Barra): `highlighted=False` su popup singoli o a sezioni paritetiche; `highlighted=True` **solo** su Header Box di filtro/riepilogo sopra card figlie (`plugin_clipboard`, `plugin_notifications`, `plugin_system`).
  - `hover_enable=True`: solo su card interamente cliccabili (`on_row_click`) o viewport `scroll_action`.
- **Spaziature `Box` & `Divider`:**
  - Margine interno `2 spazi`; `1 riga vuota` sotto il bordo superiore e sopra quello inferiore (salvo `TabBar`).
  - **Vietato `add_section()` come prima riga** di un `Box` (duplica il titolo sul bordo).
  - Azioni sul bordo superiore *all-or-nothing* (se non entrano tutte, scendono insieme in toolbar).
  - `sync_boxes_width()` su tutti i `Box` e `Divider`; widget Cairo custom sempre incorniciati dentro un `Box`.
  - `Divider` allineato a destra **solo** per separare macro-capitoli multi-`Box` (mai sopra un singolo `Box` ripetendone il titolo; sempre omesso nei popup compatti `<= 60` col.).
- **Tabelle & Liste:**
  - Usare `box.add_kv(..., key_width=None)` e `box.add_table(...)` per qualsiasi elenco con `>= 2` campi per riga (mai spazi manuali in `add_row`).
  - Liste numerate con icona (`01.  Icona  Titolo  (meta)`): colonne dedicate `widths=[3, icon_w, "flex", ...]` (`align="left"` su indice/icona), pre-troncando solo il titolo per preservare i suffissi tecnici.
  - `min_chars` stretto = lunghezza massima reale delle etichette nello slot (vietato `min_chars` sovradimensionati con parentesi cave `[     Testo     ]`).
  - Master-Detail: usare `InspectorCell` in col. 0 senza pulsanti `[Inspect]` ridondanti in `ACTIONS`.
- **Anti-Affollamento & Flusso *Staged*:**
  - Max `5–6` righe `add_kv` visibili per `Box` (altrimenti dividi o usa `add_collapsible`). Zero muri di testo; warning (`Txt(..., role="warn")`) solo dinamici quando la config attiva comporta il rischio.
  - Flusso *staged*: `PREVIEW *` (`attention_bg`), pillole con `dirty=True`, barra in fondo con `[↺ Reset]` (`warn`) e `[✓ Apply]` (`apply` se `is_dirty`, `inactive` altrimenti; sempre senza sfondo).
  - Opacità/colori live aggiornano NC-UI con `sync_waybar=False` di default (Waybar si riavvia solo su click `[✓ Apply Waybar]` / `[Apply Bar]`).

---

## 4. Input, Slider, Viewport Scorrevoli e Feedback (`Zero Layout Shift`)
- **5 Archetipi Input (conferma esclusiva su `Invio`, annulla su `Esc`, zero auto-commit su max-length, completamento via `core/completion.py`):**
  1. `CyclePill`: `<= 6` opzioni discrete in celle strette (`[↻ Val]`).
  2. `InlineFilter`: filtro live sopra/accanto lista (`▏ 🔍 > ... ▕` + `[x]`).
  3. `InlinePicker` (`add_search_box`): selezione da catalogo indicizzabile con candidate pills (`Tab`/`↑`/`↓`/`Invio`).
  4. `InlineField`: valore scalare breve (`[✎ Val..]`, validazione live `fault_bg`).
  5. `NcPromptBar`: **solo** per (a) password/segreti, (b) path/URL/comandi lunghi, (c) wizard multi-step (con `[Tab ↹]` se attivo completamento).
- **Slider:** Nel Control Center deve valere `(step / (max_val - min_val)) * width >= 1.0` (eccezione popup `<= 54` col.). Handler *zero-block*: aggiorna solo `STATE.set(..., immediate=False)` + `set_slider_meta_value()` + `request_throttled_refresh()`, delegando I/O/CLI lenti a `probe.enqueue_latest(..., debounce_ms=120-150)`.
- **Viewport Scorrevoli Interne:** Usare esclusivamente `Box.add_scroll_viewport(...)` + `handle_scroll_action(...)` + `compute_fit_scroll_rows(..., fill_window=True)` con update `immediate=False` e zero parsing/I/O per tick.
- **Terminali Embedded Contestuali (`start_panel_terminal`, UI-wide):**
  - Ogni terminale lanciato da un'azione di pannello si apre in un `nc-box` dedicato inserito **subito sotto la card sorgente** (`_find_anchor_insert_idx`), gestito tramite sessione persistente `tmux -L ncui` (`ncui_<section>_<subtab>`).
  - Altezza predefinita espansa: `max(50% altezza corpo CC, spazio residuo)` clampata a **`18..50` righe**, con toggle `[▲ Compact]` / `[▼ Expand]` a **`6` righe** (la pagina scorre normalmente se eccede la finestra).
  - Azioni standard sul bordo: stato (`RUNNING` / `DONE` / `EXIT N`), `[▲ Compact]`/`[▼ Expand]`, `[↗ Pop Out]` (stacca il client embedded e apre fuori; in pannello resta una card compatta `EXTERNAL`/`DETACHED` con `[↙ Re-attach]`), e `[Close]` con conferma a 2 click (`[Confirm Kill]` / `[Cancel]`) mentre è `RUNNING`.
  - **Eccezione monitor live (`btop`/`nvtop`):** restano PTY diretti effimeri senza `tmux` (si aprono e si chiudono con la scheda/finestra per non consumare risorse in background).
- **Feedback `Zero Layout Shift`:** Vietato inserire/rimuovere `Box` o righe di esito nel flusso verticale. Usa solo: (1) `StateBadge`/`Badge` persistente sul bordo del `Box`, (2) `fault_bg` in-place su input errato, (3) **Floating Toast** via `ShellWindow.show_toast(...)` / `FeedbackBox` (`notify-send` solo per test espliciti demone notifiche/UPS).

---

## 5. Eccezione Esclusiva Plugin Esterni (`~/.local/share/ncui/plugins/plugin_*.py` / `/usr/share/ncui/plugins/plugin_*.py`)
- Slug `custom/<slug>` e `panel_id` (`plugin_<id>.py`) devono rispettare `^[a-z0-9_]{1,15}$`; drop-in automatico senza link/unlink; validazione AST al discovery.
- **Unica eccezione i18n:** Possono includere fallback bilingue inline (`PLUGIN_META["label"]`/`"desc"` dict `{"en": ..., "it": ...}` e helper su `_I18N_FALLBACK` passato a `core.i18n.t(chiave, default=...)`) per restare file autonomi *zero-setup* compatibili con override TOML utente.

---

## 6. Standard Canonico Status Bar (`nc-bar` Rust/GTK4 & `get_bar_pill()`)
- **Contratto `.module-nc`:** Il binario nativo Rust/GTK4 `nc-bar` (`gtk4-layer-shell`, zero `LD_PRELOAD`) applica automaticamente `.module-nc` (`.module-nc-media` per `custom/media`) a ogni pillola `custom/*`; dichiararla comunque in `config/bar/config.jsonc` e `PLUGIN_META["bar"]`. Vietate liste hardcoded di `#custom-<id>` in `style.css` / `bar/config.py` per forma (`pill_style`), sfondo, padding o hover.
- **Zero Colori/Font Inline in `get_bar_pill()`:** Vietati `Txt(...)` e `<span color|foreground|font_family|rise|baseline_shift=...>` dentro `get_bar_pill()` (verificato da `dev/nc-audit`). Usa classi CSS semantiche (`.nc-dim`, `.muted`, `.online`, `.warn`, `.offline`, `.crit`, `.nc-glow*`, `.module-nc-empty`) o `<span alpha='42%'>` per sotto-icone attenuate.
- **Icone & Spaziatura:** `BarPillLabel` obbligatoria; pulsanti solo-icona = singolo glifo Nerd Font puro senza spazi; pillole icona+valore = 1 singolo spazio (`"{icon} {val}"`, percentuali stabili `{pct:2.0f}%`).
