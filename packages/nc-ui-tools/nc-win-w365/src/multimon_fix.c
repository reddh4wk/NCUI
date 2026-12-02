#define _GNU_SOURCE
#include <dlfcn.h>
#include <limits.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include <SDL3/SDL.h>
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
#include <freerdp/gdi/gdi.h>
#include <freerdp/settings.h>
#pragma GCC diagnostic pop

#define MAX_MONITORS 16

typedef struct {
    char name[64];
    int split;
    int primary_slice;
} W365TopoSpec;

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static SDL_DisplayID g_claimed[MAX_MONITORS];
static int g_claimed_count = 0;

static rdpMonitor g_phys_monitors[MAX_MONITORS];
static size_t g_phys_count = 0;
static bool g_in_create_windows = false;

static int clamp_split(int width, int split) {
    if (width < 600 || split <= 1) {
        return 1;
    }
    if (split == 2) {
        return 2;
    }
    if (split >= 3 && (width / 4) >= 200) {
        return 3;
    }
    return 2;
}

static void slice_widths(int width, int split, int out_w[3]) {
    int sp = clamp_split(width, split);
    if (sp == 2) {
        int left = (width / 2) & ~1;
        out_w[0] = left;
        out_w[1] = width - left;
        out_w[2] = 0;
    } else if (sp == 3) {
        int wing = (width / 4) & ~1;
        out_w[0] = wing;
        out_w[1] = width - (2 * wing);
        out_w[2] = wing;
    } else {
        out_w[0] = width;
        out_w[1] = 0;
        out_w[2] = 0;
    }
}

static int parse_topology(W365TopoSpec specs[MAX_MONITORS]) {
    const char* env = getenv("W365_TOPOLOGY");
    if (!env || !*env) {
        return 0;
    }
    char buf[1024];
    snprintf(buf, sizeof(buf), "%s", env);

    int n = 0;
    char* save_semi = NULL;
    for (char* tok = strtok_r(buf, ";", &save_semi); tok && n < MAX_MONITORS;
         tok = strtok_r(NULL, ";", &save_semi)) {
        char* c1 = strchr(tok, ':');
        if (!c1) {
            continue;
        }
        *c1 = '\0';
        char* name = tok;
        char* rest = c1 + 1;
        char* c2 = strchr(rest, ':');
        int split = 1;
        int pslice = -1;
        if (c2) {
            *c2 = '\0';
            split = atoi(rest);
            pslice = atoi(c2 + 1);
        } else {
            split = atoi(rest);
        }
        if (!*name) {
            continue;
        }
        if (split < 1) {
            split = 1;
        }
        if (split > 3) {
            split = 3;
        }
        snprintf(specs[n].name, sizeof(specs[n].name), "%s", name);
        specs[n].split = split;
        specs[n].primary_slice = pslice;
        n++;
    }
    return n;
}

static bool display_matches_name(const char* dname, const char* target) {
    if (!dname || !target || !*target) {
        return false;
    }
    if (strcmp(dname, target) == 0) {
        return true;
    }
    size_t dl = strlen(dname);
    size_t tl = strlen(target);
    return (dl > tl + 3) && (strcmp(dname + dl - tl, target) == 0) &&
           (memcmp(dname + dl - tl - 3, " - ", 3) == 0);
}

static int find_spec_for_name(const W365TopoSpec specs[MAX_MONITORS], int nspecs, const char* dname) {
    for (int i = 0; i < nspecs; i++) {
        if (display_matches_name(dname, specs[i].name)) {
            return i;
        }
    }
    return -1;
}

static SDL_DisplayID* real_get_displays(int* count) {
    typedef SDL_DisplayID* (*orig_fn)(int*);
    static orig_fn real_fn = NULL;
    if (!real_fn) {
        real_fn = (orig_fn)dlsym(RTLD_NEXT, "SDL_GetDisplays");
    }
    return real_fn ? real_fn(count) : NULL;
}

static SDL_DisplayID real_get_primary_display(void) {
    typedef SDL_DisplayID (*orig_fn)(void);
    static orig_fn real_fn = NULL;
    if (!real_fn) {
        real_fn = (orig_fn)dlsym(RTLD_NEXT, "SDL_GetPrimaryDisplay");
    }
    return real_fn ? real_fn() : 0;
}

static bool is_claimed_locked(SDL_DisplayID id) {
    for (int i = 0; i < g_claimed_count; i++) {
        if (g_claimed[i] == id) {
            return true;
        }
    }
    return false;
}

SDL_DisplayID* SDL_GetDisplays(int* count) {
    int raw_n = 0;
    SDL_DisplayID* raw = real_get_displays(&raw_n);
    if (!raw || raw_n <= 0) {
        if (count) {
            *count = raw_n;
        }
        return raw;
    }

    W365TopoSpec specs[MAX_MONITORS];
    int nspecs = parse_topology(specs);
    if (nspecs > 0) {
        SDL_DisplayID filtered[MAX_MONITORS];
        int fn = 0;
        int prim_pos = -1;

        for (int i = 0; i < raw_n && fn < MAX_MONITORS; i++) {
            const char* dname = SDL_GetDisplayName(raw[i]);
            int si = find_spec_for_name(specs, nspecs, dname);
            if (si >= 0) {
                if (specs[si].primary_slice >= 0 && prim_pos < 0) {
                    prim_pos = fn;
                }
                filtered[fn++] = raw[i];
            }
        }

        if (fn > 0) {
            if (prim_pos > 0) {
                SDL_DisplayID p = filtered[prim_pos];
                memmove(&filtered[1], &filtered[0], (size_t)prim_pos * sizeof(SDL_DisplayID));
                filtered[0] = p;
            }
            for (int i = 0; i < fn; i++) {
                raw[i] = filtered[i];
            }
            raw[fn] = 0;
            if (count) {
                *count = fn;
            }
            return raw;
        }
    }

    if (count) {
        *count = raw_n;
    }
    return raw;
}

SDL_DisplayID SDL_GetPrimaryDisplay(void) {
    int n = 0;
    SDL_DisplayID* displays = real_get_displays(&n);
    if (displays && n > 0) {
        W365TopoSpec specs[MAX_MONITORS];
        int nspecs = parse_topology(specs);
        SDL_DisplayID chosen = 0;

        if (nspecs > 0) {
            for (int i = 0; i < n; i++) {
                const char* dname = SDL_GetDisplayName(displays[i]);
                int si = find_spec_for_name(specs, nspecs, dname);
                if (si >= 0 && specs[si].primary_slice >= 0) {
                    chosen = displays[i];
                    break;
                }
            }
            if (chosen == 0) {
                for (int i = 0; i < n; i++) {
                    const char* dname = SDL_GetDisplayName(displays[i]);
                    if (find_spec_for_name(specs, nspecs, dname) >= 0) {
                        chosen = displays[i];
                        break;
                    }
                }
            }
        }

        if (chosen == 0) {
            int64_t best_area = -1;
            for (int i = 0; i < n; i++) {
                SDL_Rect b = {0};
                if (SDL_GetDisplayBounds(displays[i], &b)) {
                    int64_t area = (int64_t)b.w * (int64_t)b.h;
                    if (area > best_area) {
                        best_area = area;
                        chosen = displays[i];
                    }
                }
            }
        }

        SDL_free(displays);
        if (chosen != 0) {
            return chosen;
        }
    } else if (displays) {
        SDL_free(displays);
    }

    return real_get_primary_display();
}

static int find_spec_for_monitor(const W365TopoSpec specs[MAX_MONITORS],
                                 int nspecs,
                                 const rdpMonitor* mon) {
    if (nspecs <= 0 || !mon) {
        return -1;
    }
    if (mon->orig_screen != 0) {
        const char* dname = SDL_GetDisplayName((SDL_DisplayID)mon->orig_screen);
        int idx = find_spec_for_name(specs, nspecs, dname);
        if (idx >= 0) {
            return idx;
        }
    }
    int n = 0;
    SDL_DisplayID* displays = real_get_displays(&n);
    if (displays) {
        int idx = -1;
        for (int i = 0; i < n; i++) {
            SDL_Rect b = {0};
            if (SDL_GetDisplayBounds(displays[i], &b) && b.w == mon->width && b.h == mon->height) {
                const char* dname = SDL_GetDisplayName(displays[i]);
                idx = find_spec_for_name(specs, nspecs, dname);
                if (idx >= 0) {
                    break;
                }
            }
        }
        SDL_free(displays);
        if (idx >= 0) {
            return idx;
        }
    }
    return -1;
}

BOOL freerdp_settings_set_monitor_def_array_sorted(rdpSettings* settings,
                                                  const rdpMonitor* monitors,
                                                  size_t count) {
    typedef BOOL (*orig_fn)(rdpSettings*, const rdpMonitor*, size_t);
    static orig_fn real_fn = NULL;
    if (!real_fn) {
        real_fn = (orig_fn)dlsym(RTLD_NEXT, "freerdp_settings_set_monitor_def_array_sorted");
    }
    if (!real_fn) {
        return FALSE;
    }

    if (!monitors || count == 0 || count > MAX_MONITORS) {
        pthread_mutex_lock(&g_lock);
        g_phys_count = 0;
        pthread_mutex_unlock(&g_lock);
        return real_fn(settings, monitors, count);
    }

    W365TopoSpec specs[MAX_MONITORS];
    int nspecs = parse_topology(specs);

    int mon_splits[MAX_MONITORS];
    int prim_idx = -1;
    int prim_slice = 0;

    for (size_t i = 0; i < count; i++) {
        mon_splits[i] = 1;
        int si = find_spec_for_monitor(specs, nspecs, &monitors[i]);
        if (si >= 0) {
            mon_splits[i] = clamp_split(monitors[i].width, specs[si].split);
            if (specs[si].primary_slice >= 0 && prim_idx < 0) {
                prim_idx = (int)i;
                int ps = specs[si].primary_slice;
                if (ps >= mon_splits[i]) {
                    ps = mon_splits[i] - 1;
                }
                prim_slice = ps;
            }
        }
    }

    if (prim_idx < 0) {
        int64_t best_area = -1;
        for (size_t i = 0; i < count; i++) {
            int64_t area = (int64_t)monitors[i].width * (int64_t)monitors[i].height;
            if (area > best_area) {
                best_area = area;
                prim_idx = (int)i;
            }
        }
        if (prim_idx < 0) {
            prim_idx = 0;
        }
        prim_slice = 0;
    }

    int prim_widths[3] = {0, 0, 0};
    slice_widths(monitors[prim_idx].width, mon_splits[prim_idx], prim_widths);
    INT32 anchor_slice_off_x = 0;
    for (int s = 0; s < prim_slice; s++) {
        anchor_slice_off_x += prim_widths[s];
    }
    const INT32 anchor_x = monitors[prim_idx].x + anchor_slice_off_x;
    const INT32 anchor_y = monitors[prim_idx].y;

    rdpMonitor phys[MAX_MONITORS];
    rdpMonitor virt[MAX_MONITORS];
    size_t virt_count = 0;

    for (size_t i = 0; i < count; i++) {
        phys[i] = monitors[i];
        phys[i].x -= anchor_x;
        phys[i].y -= anchor_y;
        phys[i].is_primary = ((int)i == prim_idx) ? TRUE : FALSE;

        int sp = mon_splits[i];
        int widths[3] = {0, 0, 0};
        slice_widths(monitors[i].width, sp, widths);
        if (virt_count + (size_t)sp > MAX_MONITORS) {
            sp = 1;
            widths[0] = monitors[i].width;
        }

        INT32 off_x = 0;
        for (int s = 0; s < sp; s++) {
            rdpMonitor m = monitors[i];
            m.x = (monitors[i].x + off_x) - anchor_x;
            m.y = monitors[i].y - anchor_y;
            m.width = widths[s];
            m.height = monitors[i].height;
            m.is_primary = ((int)i == prim_idx && s == prim_slice) ? TRUE : FALSE;
            if (monitors[i].width > 0 && monitors[i].attributes.physicalWidth > 0) {
                m.attributes.physicalWidth = (UINT32)(
                    ((uint64_t)monitors[i].attributes.physicalWidth * (uint64_t)widths[s]) /
                    (uint64_t)monitors[i].width);
            }
            virt[virt_count++] = m;
            off_x += widths[s];
        }
    }

    pthread_mutex_lock(&g_lock);
    memcpy(g_phys_monitors, phys, count * sizeof(rdpMonitor));
    g_phys_count = count;
    pthread_mutex_unlock(&g_lock);

    return real_fn(settings, virt, virt_count);
}

void w365_shim_set_create_windows_mode(int active) {
    pthread_mutex_lock(&g_lock);
    g_in_create_windows = (active != 0);
    if (active) {
        g_claimed_count = 0;
    }
    pthread_mutex_unlock(&g_lock);
}

bool SDL_PushEvent(SDL_Event* event) {
    typedef bool (*orig_fn)(SDL_Event*);
    static orig_fn real_fn = NULL;
    if (!real_fn) {
        real_fn = (orig_fn)dlsym(RTLD_NEXT, "SDL_PushEvent");
    }
    if (!real_fn) {
        return false;
    }

    /* SDL_EVENT_USER_CREATE_WINDOWS == SDL_EVENT_USER + 2 in FreeRDP sdl_utils.hpp */
    if (event && event->type == (Uint32)(SDL_EVENT_USER + 2)) {
        pthread_mutex_lock(&g_lock);
        g_in_create_windows = true;
        g_claimed_count = 0;
        pthread_mutex_unlock(&g_lock);
    }

    return real_fn(event);
}

BOOL gdi_init(freerdp* instance, UINT32 format) {
    typedef BOOL (*orig_fn)(freerdp*, UINT32);
    static orig_fn real_fn = NULL;
    if (!real_fn) {
        real_fn = (orig_fn)dlsym(RTLD_NEXT, "gdi_init");
    }
    if (!real_fn) {
        return FALSE;
    }

    pthread_mutex_lock(&g_lock);
    g_in_create_windows = false;
    pthread_mutex_unlock(&g_lock);

    return real_fn(instance, format);
}

UINT32 freerdp_settings_get_uint32(const rdpSettings* settings, FreeRDP_Settings_Keys_UInt32 id) {
    typedef UINT32 (*orig_fn)(const rdpSettings*, FreeRDP_Settings_Keys_UInt32);
    static orig_fn real_fn = NULL;
    if (!real_fn) {
        real_fn = (orig_fn)dlsym(RTLD_NEXT, "freerdp_settings_get_uint32");
    }
    if (!real_fn) {
        return 0;
    }

    if (id == FreeRDP_MonitorCount) {
        pthread_mutex_lock(&g_lock);
        bool cw = g_in_create_windows;
        size_t pc = g_phys_count;
        pthread_mutex_unlock(&g_lock);
        if (cw && pc > 0) {
            return (UINT32)pc;
        }
    }

    return real_fn(settings, id);
}

void* freerdp_settings_get_pointer_array_writable(const rdpSettings* settings,
                                                  FreeRDP_Settings_Keys_Pointer id,
                                                  size_t offset) {
    typedef void* (*orig_fn)(const rdpSettings*, FreeRDP_Settings_Keys_Pointer, size_t);
    static orig_fn real_fn = NULL;
    if (!real_fn) {
        real_fn = (orig_fn)dlsym(RTLD_NEXT, "freerdp_settings_get_pointer_array_writable");
    }
    if (!real_fn) {
        return NULL;
    }

    if (id == FreeRDP_MonitorDefArray) {
        pthread_mutex_lock(&g_lock);
        bool cw = g_in_create_windows;
        size_t pc = g_phys_count;
        void* ptr = (cw && pc > 0 && offset < pc) ? (void*)&g_phys_monitors[offset] : NULL;
        pthread_mutex_unlock(&g_lock);
        if (cw && pc > 0) {
            return ptr;
        }
    }

    return real_fn(settings, id, offset);
}

SDL_Window* SDL_CreateWindowWithProperties(SDL_PropertiesID props) {
    typedef SDL_Window* (*orig_fn)(SDL_PropertiesID);
    static orig_fn real_fn = NULL;
    if (!real_fn) {
        real_fn = (orig_fn)dlsym(RTLD_NEXT, "SDL_CreateWindowWithProperties");
    }
    if (!real_fn) {
        return NULL;
    }

    bool hidden = SDL_GetBooleanProperty(props, SDL_PROP_WINDOW_CREATE_HIDDEN_BOOLEAN, false);
    bool want_fs = SDL_GetBooleanProperty(props, SDL_PROP_WINDOW_CREATE_FULLSCREEN_BOOLEAN, false);
    bool want_borderless =
        SDL_GetBooleanProperty(props, SDL_PROP_WINDOW_CREATE_BORDERLESS_BOOLEAN, false);
    Sint64 w = SDL_GetNumberProperty(props, SDL_PROP_WINDOW_CREATE_WIDTH_NUMBER, 0);
    Sint64 h = SDL_GetNumberProperty(props, SDL_PROP_WINDOW_CREATE_HEIGHT_NUMBER, 0);

    if (!hidden && (want_fs || want_borderless) && w > 0 && h > 0) {
        Sint64 req_x = SDL_GetNumberProperty(props, SDL_PROP_WINDOW_CREATE_X_NUMBER, INT_MIN);
        Sint64 req_y = SDL_GetNumberProperty(props, SDL_PROP_WINDOW_CREATE_Y_NUMBER, INT_MIN);
        SDL_DisplayID target_id = 0;

        int num = 0;
        SDL_DisplayID* displays = SDL_GetDisplays(&num);
        if (displays) {
            pthread_mutex_lock(&g_lock);
            for (int pass = 0; pass < 2 && target_id == 0; pass++) {
                for (int i = 0; i < num; i++) {
                    if (is_claimed_locked(displays[i])) {
                        continue;
                    }
                    SDL_Rect bounds = {0};
                    if (!SDL_GetDisplayBounds(displays[i], &bounds) ||
                        bounds.w != (int)w || bounds.h != (int)h) {
                        continue;
                    }
                    if (pass == 0 && req_x != INT_MIN && req_y != INT_MIN &&
                        (bounds.x != (int)req_x || bounds.y != (int)req_y)) {
                        continue;
                    }
                    target_id = displays[i];
                    if (g_claimed_count < MAX_MONITORS) {
                        g_claimed[g_claimed_count++] = target_id;
                    }
                    break;
                }
            }
            pthread_mutex_unlock(&g_lock);
            SDL_free(displays);
        }

        if (target_id != 0) {
            SDL_SetBooleanProperty(props, SDL_PROP_WINDOW_CREATE_FULLSCREEN_BOOLEAN, false);
            SDL_SetNumberProperty(props, SDL_PROP_WINDOW_CREATE_X_NUMBER,
                                  SDL_WINDOWPOS_UNDEFINED_DISPLAY(target_id));
            SDL_SetNumberProperty(props, SDL_PROP_WINDOW_CREATE_Y_NUMBER,
                                  SDL_WINDOWPOS_UNDEFINED_DISPLAY(target_id));

            SDL_Window* win = real_fn(props);
            if (win) {
                const SDL_DisplayMode* mode = SDL_GetDesktopDisplayMode(target_id);
                if (mode) {
                    SDL_SetWindowFullscreenMode(win, mode);
                }
                if (want_fs) {
                    SDL_SetWindowFullscreen(win, true);
                    SDL_SyncWindow(win);
                    const char* bl = getenv("W365_BORDERLESS_FS");
                    if (bl && strcmp(bl, "1") == 0) {
                        SDL_SetWindowFullscreen(win, false);
                        SDL_SetWindowBordered(win, false);
                        SDL_MaximizeWindow(win);
                        SDL_SyncWindow(win);
                    }
                }
            }
            return win;
        }
    }

    return real_fn(props);
}

bool SDL_SetWindowPosition(SDL_Window* window, int x, int y) {
    typedef bool (*orig_fn)(SDL_Window*, int, int);
    static orig_fn real_fn = NULL;
    if (!real_fn) {
        real_fn = (orig_fn)dlsym(RTLD_NEXT, "SDL_SetWindowPosition");
    }
    if (!real_fn) {
        return false;
    }

    if (window) {
        int num = 0;
        SDL_DisplayID* displays = real_get_displays(&num);
        if (displays) {
            for (int i = 0; i < num; i++) {
                SDL_Rect b = {0};
                if (SDL_GetDisplayBounds(displays[i], &b) && b.x == x && b.y == y) {
                    const SDL_DisplayMode* mode = SDL_GetDesktopDisplayMode(displays[i]);
                    if (mode) {
                        SDL_SetWindowFullscreenMode(window, mode);
                    }
                    break;
                }
            }
            SDL_free(displays);
        }
    }

    return real_fn(window, x, y);
}
