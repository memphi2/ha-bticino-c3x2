#include "transport.h"

#include <arpa/inet.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#define IDENTITY "c3x2"

static unsigned key(SSL *ssl, const char *identity, unsigned char *out, unsigned cap)
{
    const struct config *cfg = SSL_CTX_get_app_data(SSL_get_SSL_CTX(ssl));
    if (!identity || strcmp(identity, IDENTITY) || cap < 64)
        return 0;
    memcpy(out, cfg->tls_psk, 64);
    return 64;
}

static unsigned client_key(SSL *ssl, const char *hint, char *id, unsigned size,
                           unsigned char *out, unsigned cap)
{
    (void)hint;
    if (size < sizeof IDENTITY)
        return 0;
    memcpy(id, IDENTITY, sizeof IDENTITY);
    return key(ssl, id, out, cap);
}

static SSL_CTX *context(const struct config *cfg, const SSL_METHOD *method)
{
    SSL_CTX *ctx = SSL_CTX_new(method);
    if (!ctx || !SSL_CTX_set_min_proto_version(ctx, TLS1_3_VERSION) ||
        !SSL_CTX_set_max_proto_version(ctx, TLS1_3_VERSION) ||
        !SSL_CTX_set_ciphersuites(ctx, "TLS_AES_128_GCM_SHA256") ||
        !SSL_CTX_set1_groups_list(ctx, "X25519") ||
        !SSL_CTX_set_app_data(ctx, (void *)cfg)) {
        SSL_CTX_free(ctx);
        return NULL;
    }
    SSL_CTX_set_options(ctx, SSL_OP_NO_TICKET);
    SSL_CTX_set_session_cache_mode(ctx, SSL_SESS_CACHE_OFF);
    return ctx;
}

SSL_CTX *server_context(const struct config *cfg)
{
    SSL_CTX *ctx = context(cfg, TLS_server_method());
    if (ctx) {
        SSL_CTX_set_num_tickets(ctx, 0);
        SSL_CTX_set_psk_server_callback(ctx, key);
    }
    return ctx;
}

/* The installer tests the same listener as HA. Secrets stay out of argv. */
int probe_agent(const struct config *cfg, const char *path)
{
    if (strcmp(path, "health") && strcmp(path, "capabilities"))
        return 1;
    alarm(2);
    SSL_CTX *ctx = context(cfg, TLS_client_method());
    if (!ctx)
        return 1;
    SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER, NULL);
    SSL_CTX_set_psk_client_callback(ctx, client_key);
    SSL *s = SSL_new(ctx);
    struct sockaddr_in addr = {.sin_family = AF_INET, .sin_port = htons(cfg->listen_port),
                               .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    int fd = socket(AF_INET, SOCK_STREAM, 0), rc = 1;
    char req[512], reply[1024];
    int len = snprintf(req, sizeof req,
        "GET /api/v1/%s HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
        "Authorization: Bearer %s\r\n\r\n", path, cfg->token);
    if (s && fd >= 0 && connect(fd, (struct sockaddr *)&addr, sizeof addr) == 0 &&
        SSL_set_fd(s, fd) && SSL_connect(s) == 1 && SSL_write(s, req, len) == len) {
        int n, used = 0;
        while ((n = SSL_read(s, reply + used, sizeof reply - 1 - used)) > 0)
            used += n;
        reply[used] = 0;
        char *body = strstr(reply, "\r\n\r\n");
        if (body && !strncmp(reply, "HTTP/1.1 200 ", 13) &&
            json_valid(body + 4, strlen(body + 4))) {
            puts(body + 4);
            rc = 0;
        }
    }
    SSL_free(s);
    SSL_CTX_free(ctx);
    if (fd >= 0)
        close(fd);
    return rc;
}
