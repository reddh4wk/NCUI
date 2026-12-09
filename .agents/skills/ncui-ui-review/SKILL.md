---
name: ncui-ui-review
description: >-
  Visual QA and Golden Standard audit procedure for NC-UI Control Center panels and Waybar popups using dev/nc-audit and dev/nc-shot.
  Use when creating, modifying, or reviewing UI panels, layouts, themes, or rendering behavior.
---

# NC-UI Visual QA & Review Runbook

Esegui questa procedura ogni volta che crei, modifichi o revisioni pannelli (`cc_*.py`, `plugin_*.py`) o moduli di rendering (`ui/*.py`).

## 1. Audit Statico (`dev/nc-audit`)
```bash
python3 dev/nc-audit <file_modificati...>
```
Verifica `py_compile`, presenza di tutte le chiavi `t("...")` in `en.toml`/`it.toml` e assenza di violazioni statiche Golden Standard. Usa `--check-locales` se hai aggiunto/rimosso molte chiavi.

## 2. Cattura Screenshot Offscreen (`dev/nc-shot`)
- **Control Center:**
  ```bash
  python3 dev/nc-shot -s <section> -t <subtab> -o /tmp/nc_review_<section>_<subtab>.png
  ```
- **Popup Barra:**
  ```bash
  python3 dev/nc-shot -m popup -s <panel> -o /tmp/nc_review_plugin_<panel>.png
  ```
- **Opzioni utili per verifica edge-case:**
  - `-e` (forza vista espansa sui popup)
  - `-l en` / `-l it` (verifica traduzioni e lunghezze colonne in entrambe le lingue)
  - `--viewport` (mantiene altezza viewport reale per controllare scroll/bottom inset)
  - `--scale 1.25` / `--scale 1.5` e `--mon-size WxH` (verifica scaling HiDPI)
  - `-f <idx>` (verifica focus tastiera 2D)

## 3. Ispezione Visiva (Checklist UI Designer)
Apri ogni PNG generato con `read_file` e verifica criticamente:
1. **Canale 1 (Morfologia):** Nessun testo statico tra `[...]`; `..` solo su controlli di digitazione; `[▶ Expand]` / `[▼ Collapse]` a destra con glifo pieno in giallo (`attention`).
2. **Canale 2 (Sfondo `*_bg`):** Zero sfondi pieni su `ActionBtn` a riposo o metadati statici; sfondi presenti solo su selezioni attive, focus, `dirty` o stati vivi/allerte reali.
3. **Canale 3 (Purezza Ciano & 7 Assi):** `intent` solo su tab/selezione/slider/focus attivo; `focus_val` sui valori di lettura; `danger_soft` su azioni di stop/rimozione.
4. **Canale 4 (Geometria & Allineamento):** Cornici continue senza bordi spezzati; `highlighted=True` solo dove previsto; niente `add_section()` attaccato al bordo superiore; niente `Divider` duplicato sopra singolo `Box`; nessun troncamento imprevisto o parentesi cave `[   Txt   ]`; allineamento al fondo tra Sidebar e contenuto.

Per dubbi su casi limite o razionale teorico, consulta [docs/golden-standard.md](../../../docs/golden-standard.md).
