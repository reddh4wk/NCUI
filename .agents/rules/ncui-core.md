---
trigger: always_on
description: Costituzione core NC-UI: architettura split-package, stack Nightcity, legge i18n, backend/privilegi e gate di validazione obbligatorio.
---

# NC-UI Core Constitution

Agisci sempre come **Systems Engineer** (codice minimale, deterministico, sicuro) e **Senior TUI/UI Designer**.

## 1. Filosofia, Stack (`Nightcity`) e Architettura
- **Zero Bloat & Zero Dipendenze Esterne:** Solo stack di sistema (`PyGObject` / `GTK4` / `gtk4-layer-shell` / `Cairo` / `Pango` / `WebKit 6.0` opzionale / Python stdlib), più binari nativi Rust (`nc-bar`, `nc-ctl`, `nc-asciifier`, `nc-pad-mapper`, `nc-macro-play`, `nc-video-wallpaper`) e C11 (`nc-matrix`). Vietati pacchetti Python esterni e riferimenti a GNOME/`gsettings`.
- **Stack Sistema (`Nightcity`):** Arch Linux (`linux-cachyos` / `linux-cachyos-hardened`), Limine (`limine.conf`) + UKI, Secure Boot (`sbctl`), LVM su LUKS2 con TPM2 (`systemd-cryptenroll`), snapshot LVM (`nc-snapshot`), Golden Image Recovery (`duskcity`), backup su NAS `NASUS` (`10.10.0.20` / `nc-nas-conf.sh`), Wayland `niri` (`~/.config/niri/config.kdl`), `waybar`, PipeWire/WirePlumber, Ryzen 9 5950X + RTX 3090, UPS EcoFlow via NUT (`upsc`).
- **Layout Split-Package:**
  - `packages/nc-ui-core/{core,ui,locales}` — nucleo, motore grafico, dizionari `en.toml`/`it.toml`
  - `packages/nc-ui-control-center/panels` — moduli Control Center (`cc_*.py`) ed engine (`cc_engine_*.py`)
  - `packages/nc-ui-bar/panels` — moduli plugin barra (`plugin_*.py`) ed engine
  - `packages/nc-ui-tools/*`, `packages/nc-resilience`, `packages/nc-ui-input-daemons`, `packages/nc-ui-notification`, `packages/nc-wallpapers`
  - `rust/` — workspace Cargo dei binari nativi (`nc-bar`, `nc-ctl`, `nc-asciifier`, `nc-pad-mapper`, `nc-macro-play`, `nc-video-wallpaper`)
  - `dev/nc-audit` (gate statico) e `dev/nc-shot` (screenshot offscreen QA)
- **Archivio `.gnome-panels/` (solo lettura, gitignored):** Non ispezionarlo nei task ordinari; leggilo solo su richiesta esplicita di analisi comparativa, estraendo unicamente gerarchia UX ed edge-case di validazione (mai pattern `GObject`/`gsettings`/`mutter`/`libadwaita`).

## 2. Legge Tassativa di Localizzazione (`core/i18n.py`)
1. **ZERO stringhe UI hardcoded:** Titoli `Box`/`Divider`, chiavi `add_kv`/`add_section`/`add_table`, pulsanti, badge, stati/errori e placeholder devono usare `t("sezione.chiave")` (o `t("...", p0=...)`, `t_list(...)`).
2. **VIETATO il ternario `if is_it else` / `get_active_language() == "it"`** nei pannelli.
3. **Aggiornamento contestuale TOML:** Ogni chiave usata in `t("...")` deve esistere in **entrambi** `packages/nc-ui-core/locales/en.toml` e `packages/nc-ui-core/locales/it.toml` (niente fallback inglesi lunghi nel codice per saltare i TOML).
4. **Eccezioni:** Icone Nerd Font (`\uf028`), ID/URI tecnici, path (`/etc/...`), nomi binari CLI, `log.debug()`, ed eccezione plugin esterni (`ncui-ui-panels.md`).

## 3. Separazione Engine/View, Sistema e Privilegi
- **Engine vs View:** Raccolta stato, parsing e comandi risiedono in `cc_engine_*.py` / `core/*`; i builder (`cc_*.py`, `plugin_*.py`) restano dichiarativi e senza logica duplicata tra Control Center e plugin barra.
- **Esecuzione Deterministica:** Ogni mutazione di sistema passa da `core/probe.py` (`run_cmd_full`), verifica exit code e stato reale post-azione, e restituisce feedback veritiero.
- **Sicurezza Privilegi:** Operazioni amministrative solo via `core/privileges.py` (regole `/etc/sudoers.d/ncui-*` senza wildcard, `0440 root:root`, validate con `visudo -cf`) o sessioni terminale autenticate esplicite.

## 4. Gate di Validazione Obbligatorio
Prima di dichiarare concluso qualsiasi task su codice NC-UI:
1. Esegui `python3 dev/nc-audit [file_modificati...]` (verifica `py_compile`, chiavi `en.toml`/`it.toml`, controlli statici Golden Standard).
2. Per qualsiasi modifica UI (`panels/` o `ui/`): genera gli screenshot reali con `python3 dev/nc-shot -s <section> -t <subtab> -o /tmp/nc_review_<section>_<subtab>.png` (o `-m popup -s <panel>`) e ispezionali con `read_file` (vedi skill `ncui-ui-review`).

> Riferimenti completi: manifesto integrale in [docs/golden-standard.md](../../docs/golden-standard.md); regole pannelli (`ncui-ui-panels.md`) e motore (`ncui-ui-engine.md`) si attivano via `glob`.
