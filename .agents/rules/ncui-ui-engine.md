---
trigger: glob
globs: "**/packages/nc-ui-core/ui/*.py"
description: Invarianti di rendering Cairo/Pango, hit-testing, navigazione 2D, opacità, toast e guardie anti-regressione per il motore grafico ui/*.py.
---

# NC-UI Golden Standard — Invarianti Motore Grafico (`ui/*.py`)

Questo file codifica i vincoli interni dei moduli `packages/nc-ui-core/ui/*.py` su stack **GTK4 / `gtk4-layer-shell` / Cairo / Pango** (riferimento completo in `docs/golden-standard.md`). I binari nativi Rust (`nc-bar`, `nc-ctl`, `nc-asciifier`, `nc-pad-mapper`, `nc-macro-play`, `nc-video-wallpaper`) vivono in `rust/`.

## 1. Griglia Tipografica Monospace & Tabelle (`ui/canvas.py`)
- **Zero Ligature OpenType:** Tutte le superfici Pango/CSS forzano `liga=0, clig=0, dlig=0, hlig=0`.
- **Scaling Glifi Nerd Font / PUA (`62%` + `rise`):** `Canvas.sanitize_markup()` ridimensiona al `62%` (`fallback_glyph_pt`, con micro-shrink 1-cella quando `space_w < gw <= 1.25 * space_w`) e centra verticalmente via `rise` (clamped per preservare l'altezza di riga costante). *Eccezione:* i marker collassabili in `ui/kit.py` usano `_fold_glyph()` all'`85%`.
- **Allineamento Sub-Pixel:** Le righe tabellari usano solo spazi interi (`_int_spaces_for_px`); `_micro_space` è confinato alla chiusura del trattino finale `─` dei bordi `Box` su `total_px`, mentre `AsciiCard._on_draw_box_bg()` traccia in Cairo i montanti verticali continui.
- **Tabelle:** `Canvas.format_table_row()` protegge i widget atomici (`_ATOMIC_WIDGET_RE`) dal troncamento, calcola lo spanning automatico su celle vuote adiacenti e applica `uniform_row_height=True`.

## 2. Evidenziazioni Cairo, TabBar & Parità Margine Inferiore (`ui/widgets.py`, `ui/shell.py`, `ui/kit.py`)
- **Capsule Cairo (`*_bg`):** Nessun `background='...'` resta a Pango: `_extract_and_strip_bg_spans()` intercetta gli span e `_draw_bg_spans_on_layout()` dipinge rettangoli arrotondati Cairo centrati su `cap_ink_h`.
  - Altezza standard (`1.0x`): `min(cap_ink_h + 2px, line_h - 2px)` (mai sotto la baseline, mai contatto tra righe adiacenti).
  - `TabBar`: altezza **`1.5x`** con end-caps verticali `2px` in `#00f0ff` (attive) / `structure_bg` (inattive), righe di respiro sopra/sotto, centratura e bilanciamento multi-riga tramite `format_tab_bar_rows()` (es. `3 + 2`, mai `4 + 1`).
- **Parità Margine Inferiore (`get_cairo_bottom_inset_px`):** `ShellWindow._get_inner_box_margins()` compensa la discesa Pango `s_bot` (`m_bot = max(bw, bw + inner_pad - s_bot)`). Ogni superficie disegnata direttamente in Cairo (Sidebar verticale, `AsciiCard(cairo_close_bottom=True)`, `EmbeddedTuiWidget(flush=True)` e qualsiasi widget Cairo ancorato al fondo via `Gtk.DrawingArea.set_draw_func`) **NON deve mai** disegnare il bordo inferiore a `height - 0.5`: deve riservare `bot_inset = shell.get_cairo_bottom_inset_px()` (`y_bot = H - 0.5 - bot_inset`) e includere `bot_inset` nel proprio `vert_chrome`.
- **Opacità Disaccoppiate & Ombre (`core/config.py`, `ui/widgets.py`):**
  - `Window Opacity` governa il fondale finestra; `NC-Box Opacity` + `Base Surface Color` governano il riempimento Cairo degli `nc-box` (incluse protrusioni su titolo/azioni).
  - `Notification Opacity` (`toast_opacity`, default `0.95`) governa i toast (`is_toast=True`) con ombra portata strettamente esterna (`cairo.FillRule.EVEN_ODD`).
  - Gli overlay interattivi (`is_overlay=True`, es. Ricerca Globale) forzano opacità `>= 0.97` con ombra portata.

## 3. Modulazione Element-Hover, Slider, Scroll & Tastiera 2D
- **Hit-Testing per Singolo Controllo:** Vietato agganciare rotella o frecce `←`/`→` al contenitore `Box`. Il puntatore risolve al pixel il singolo controllo (`_SLIDER_META`). In hover su uno `Slider`, l'intero widget si illumina e rotella + `←`/`→` modulano solo quello `Slider`; fuori dallo `Slider` la rotella torna allo scroll della pagina.
- **Geometria & Drag Slider:** `[0..width-1]` mappa `min_val..max_val` con snap a `step`; durante `_active_drag_slider` clampa fluidamente a `min_val`/`max_val` anche oltre `[` `]`. `ShellWindow._sync_listbox_specs()` preserva le `AsciiCard` in-place per singola riga.
- **Rate-Limiting & Distinzione Mouse vs Touchpad:** Modulazioni continue passano da `allow_step_input()` (`95ms`, soppressione duplicati `SMOOTH` post-click discreto). Eventi `Gdk.ScrollDirection.SMOOTH` da rotella discreta (nessun evento discreto entro `50ms` e `delta >= 0.85`) saltano il pacing (`_is_continuous_scroll_event() == False`). Tutti i `Gtk.Label` interattivi usano `_disable_label_context_menu`.
- **Pass-through Viewport & Persistenza `tmux -L ncui` (`ui/embedded_tui.py`):** `scroll_can_up` / `scroll_can_down`, `register_scroll_zone(..., can_up=..., can_down=...)`, `_can_card_consume_scroll` e terminali embedded cedono lo scroll alla `Gtk.ScrolledWindow` esterna ai bordi o quando parzialmente fuori viewport. I terminali operativi contestuali (`start_panel_terminal`) e `Settings -> Terminal` vivono su socket isolato `tmux -L ncui` (`remain-on-exit on`, `status off`, `mouse off`, `alternate-screen off`): la chiusura della finestra Control Center effettua solo *detach* lasciando vivi i processi, e `has_tmux()` si disabilita automaticamente sotto `NC_UI_OFFSCREEN=1`; i soli monitor `btop`/`nvtop` restano PTY diretti effimeri.
- **Mappa Tastiera 2D & Ricerca Globale:** `Frecce`/`Tab` (navigazione 2D), `Invio`/`Spazio` (attiva), `Shift+←/→` (tab CC / Bar Surfing popup), `Shift+↑/↓` o `PgUp`/`PgDn` (sidebar CC / expand popup), `Ctrl+F` (promuove popup o apre `Gtk.Overlay` `is_overlay=True` ancorato con risultati live dai `locales/*.toml`), `Esc` (annulla inline/prompt -> chiude overlay ricerca -> chiude finestra).

## 4. Floating Toast (`ui/shell.py`) & Guardie `ui/kit.py`
- **Toast `NC-Box`:** Montato su `root_overlay` in basso a destra (auto-traslato sopra `NcPromptBar`), single-slot, `highlighted=True, is_overlay=True, is_toast=True`. Bordo superiore: `[ Icona Titolo ] ─── <Badge> [x]` (`ActionBtn("x", "ncui:toast_close", tone="danger_soft")`).
  - `ok`: `\uf00c`, `StateBadge(True)`, `focus_val`, auto-dismiss `2.6s` (pausa in hover + `1.2s` grazia).
  - `warn`: `\uf071`, `Badge(warn)`, `attention`, auto-dismiss `4.5s` (pausa in hover).
  - `err`: `\uf071`, `Badge(crit)`, `fault`, persistente fino a `[x]`, cambio vista o nuova azione mutante.
  - **Anti-Ghost Replay:** Tracciamento per vista (`_current_view_key()` + `_is_nav_only_uri`) impedisce replay di vecchi feedback su refresh, `[x]`, fold `ui:state:*`, Master-Detail o cambio scheda.
- **Guardie Anti-Regressione `ui/kit.py`:** Non rilassare mai i vincoli runtime di `ActionBtn` (ignora `active=True`, degrada `intent`/`info` a `neutral`, strippa `●`/`○` se `not modal_active`, clampa `min_chars`), `Badge` (blocca `intent`, strippa `[...]`), `StateBadge` (blocca `on_tone='intent'`), `Txt` (ignora `#hex` raw e `bg=True` su ruoli neutri) e `FoldIconBtn`.
