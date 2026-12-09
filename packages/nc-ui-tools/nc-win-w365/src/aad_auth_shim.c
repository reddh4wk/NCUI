#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#define WITHOUT_FREERDP_3x_DEPRECATED 1
#include <freerdp/freerdp.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

/*
 * Intercept FreeRDP's client_failsafe_get_access_token() for ACCESS_TOKEN_TYPE_AAD
 * so RDSAAD host auth silently exchanges the saved Entra ID refresh_token (+ req_cnf)
 * via `w365 _rdsaad-token` before falling back to WebKit interactive OAuth2.
 */
static bool try_silent_rdsaad_token(const char* scope, const char* req_cnf, char** out_token) {
    const char* silent = getenv("W365_AAD_SILENT");
    const char* helper = getenv("W365_AAD_HELPER");
    if (!silent || strcmp(silent, "1") != 0 || !helper || !*helper) {
        return false;
    }

    int pfd[2];
    if (pipe(pfd) != 0) {
        return false;
    }

    pid_t pid = fork();
    if (pid < 0) {
        close(pfd[0]);
        close(pfd[1]);
        return false;
    }

    if (pid == 0) {
        close(pfd[0]);
        if (dup2(pfd[1], STDOUT_FILENO) < 0) {
            _exit(127);
        }
        close(pfd[1]);
        char* argv[] = {
            "python3",
            (char*)helper,
            "_rdsaad-token",
            (char*)scope,
            (char*)req_cnf,
            NULL,
        };
        execv("/usr/bin/python3", argv);
        _exit(127);
    }

    close(pfd[1]);
    char buf[32768];
    size_t used = 0;
    for (;;) {
        if (used >= sizeof(buf) - 1) {
            break;
        }
        ssize_t n = read(pfd[0], buf + used, sizeof(buf) - 1 - used);
        if (n > 0) {
            used += (size_t)n;
        } else if (n < 0 && errno == EINTR) {
            continue;
        } else {
            break;
        }
    }
    close(pfd[0]);

    int status = 0;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) {
            return false;
        }
    }
    if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        return false;
    }

    buf[used] = '\0';
    while (used > 0 && (buf[used - 1] == '\n' || buf[used - 1] == '\r')) {
        buf[--used] = '\0';
    }
    if (used < 20) {
        return false;
    }

    char* dup = strdup(buf);
    if (!dup) {
        return false;
    }
    *out_token = dup;
    return true;
}

FREERDP_API BOOL client_failsafe_get_access_token(freerdp* instance, AccessTokenType tokenType,
                                                  char** token, size_t count, ...) {
    typedef BOOL (*orig_fn_t)(freerdp*, AccessTokenType, char**, size_t, ...);
    static orig_fn_t real_fn = NULL;
    if (!real_fn) {
        real_fn = (orig_fn_t)dlsym(RTLD_NEXT, "client_failsafe_get_access_token");
    }

    const char* arg0 = NULL;
    const char* arg1 = NULL;
    va_list ap;
    va_start(ap, count);
    if (count >= 1) {
        arg0 = va_arg(ap, const char*);
    }
    if (count >= 2) {
        arg1 = va_arg(ap, const char*);
    }
    va_end(ap);

    if (tokenType == ACCESS_TOKEN_TYPE_AAD && count == 2 && arg0 && arg1 && token) {
        if (try_silent_rdsaad_token(arg0, arg1, token)) {
            return TRUE;
        }
    }

    if (!real_fn) {
        return FALSE;
    }
    if (count == 0) {
        return real_fn(instance, tokenType, token, 0);
    }
    if (count == 1) {
        return real_fn(instance, tokenType, token, 1, arg0);
    }
    return real_fn(instance, tokenType, token, 2, arg0, arg1);
}
