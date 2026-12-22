#ifndef C3X2_TRANSPORT_H
#define C3X2_TRANSPORT_H

#include "agent.h"
#include <openssl/ssl.h>

SSL_CTX *server_context(const struct config *cfg);
int probe_agent(const struct config *cfg, const char *path);

#endif
