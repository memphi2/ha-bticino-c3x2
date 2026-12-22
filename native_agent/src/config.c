#include "agent.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static bool text(const char *json, size_t len, const char *key, char *out, size_t cap,
                 const char *fallback)
{
    const char *const path[] = {key, NULL};
    if (json_string(json, len, path, out, cap))
        return true;
    if (!fallback)
        return false;
    snprintf(out, cap, "%s", fallback);
    return true;
}

static bool port(const char *json, size_t len, const char *key, int fallback, int *out)
{
    char value[8];
    char *end;
    long n;
    if (!text(json, len, key, value, sizeof value, NULL)) {
        *out = fallback;
        return true;
    }
    n = strtol(value, &end, 10);
    if (*end || n < 1 || n > 65535)
        return false;
    *out = (int)n;
    return true;
}

bool config_load(const char *path, struct config *out, const char **error)
{
    static char json[4096];
    size_t len;
    FILE *file = fopen(path, "r");
    if (!file) {
        *error = "config file cannot be read";
        return false;
    }
    len = fread(json, 1, sizeof json, file);
    fclose(file);
    if (len == sizeof json || !json_valid(json, len)) {
        *error = "config is not a JSON object of at most 4 KiB";
        return false;
    }
    memset(out, 0, sizeof *out);
    if (!text(json, len, "token", out->token, sizeof out->token, NULL) ||
        strlen(out->token) < 32) {
        *error = "token must be a string of 32 to 128 characters";
        return false;
    }
    if (!text(json, len, "tls_psk", out->tls_psk, sizeof out->tls_psk, NULL) ||
        strlen(out->tls_psk) != 64 || strspn(out->tls_psk, "0123456789abcdef") != 64 ||
        !strcmp(out->tls_psk, out->token)) {
        *error = "missing or invalid TLS key";
        return false;
    }
    text(json, len, "listen_host", out->listen_host, sizeof out->listen_host, "0.0.0.0");
    text(json, len, "model_file", out->model_file, sizeof out->model_file,
         "/home/bticino/sp/dbfiles_ws.xml");
    text(json, len, "identity_file", out->identity_file, sizeof out->identity_file,
         "/sys/class/net/wlan0/address");
    if (!text(json, len, "script_dir", out->script_dir, sizeof out->script_dir, NULL)) {
        ssize_t n = readlink("/proc/self/exe", out->script_dir, sizeof out->script_dir - 1);
        char *slash;
        out->script_dir[n > 0 ? n : 0] = '\0';
        slash = strrchr(out->script_dir, '/');
        if (!slash) {
            *error = "script_dir is not set and the executable path is unknown";
            return false;
        }
        *slash = '\0';
    }
    text(json, len, "shell", out->shell, sizeof out->shell, "/bin/bash");
    text(json, len, "maintenance_token", out->maintenance_token,
         sizeof out->maintenance_token, "");
    if (out->maintenance_token[0] && (strlen(out->maintenance_token) < 32 ||
                                      !strcmp(out->maintenance_token, out->tls_psk) ||
                                      !strcmp(out->maintenance_token, out->token))) {
        *error = "maintenance_token must differ from token and have 32 to 128 characters";
        return false;
    }
    out->local_am = json_true(json, len, "local_am");
    text(json, len, "state_root", out->state_root, sizeof out->state_root, "");
    if (!port(json, len, "netcheck_port", 80, &out->netcheck_port)) {
        *error = "netcheck_port must be a port number";
        return false;
    }
    {
        /* The installation is the directory that holds the configuration. */
        char cwd[128] = "", *slash;
        int n;
        if (path[0] != '/' && !getcwd(cwd, sizeof cwd)) {
            *error = "working directory is unknown";
            return false;
        }
        n = snprintf(out->config_path, sizeof out->config_path, "%s%s%s", cwd,
                     path[0] == '/' ? "" : "/", path);
        if (n < 0 || (size_t)n >= sizeof out->config_path) {
            *error = "config path is too long";
            return false;
        }
        if (!text(json, len, "base_dir", out->base_dir, sizeof out->base_dir, NULL)) {
            size_t dir;
            slash = strrchr(out->config_path, '/');
            dir = slash == out->config_path ? 1 : (size_t)(slash - out->config_path);
            if (dir >= sizeof out->base_dir) {
                *error = "config path is too long";
                return false;
            }
            memcpy(out->base_dir, out->config_path, dir);
            out->base_dir[dir] = '\0';
        }
    }
    if (!port(json, len, "listen_port", 8477, &out->listen_port) ||
        !port(json, len, "broker_port", 60000, &out->broker_port)) {
        *error = "ports must be strings holding 1 to 65535";
        return false;
    }
    return true;
}
