#include "agent.h"
#include "transport.h"

#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

static struct http *http;
static struct bus *bus;
static volatile sig_atomic_t stop;

int64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void on_signal(int number)
{
    (void)number;
    stop = 1;
}

static void on_message(void *ctx, const char *topic, const char *payload, size_t len)
{
    (void)ctx;
    bus_on_message(bus, topic, payload, len);
}

static void on_suback(void *ctx, uint16_t packet_id)
{
    (void)ctx;
    bus_on_suback(bus, packet_id);
}

int main(int argc, char **argv)
{
    static struct config cfg;
    struct pollfd fds[64];
    struct mqtt *mqtt;
    struct netcheck *netcheck;
    struct wifi *wifi;
    const char *error = "";
    bool check = argc == 3 && strcmp(argv[1], "--check-config") == 0;

    if (argc == 2 && strcmp(argv[1], "--version") == 0) {
        puts(C3X2_AGENT_VERSION);
        return 0;
    }
    bool probe = argc == 4 && !strcmp(argv[1], "--probe");
    if (!(probe || check || (argc == 3 && strcmp(argv[1], "--config") == 0))) {
        fprintf(stderr, "usage: %s --config FILE | --check-config FILE | --version\n", argv[0]);
        return 2;
    }
    if (!config_load(argv[2], &cfg, &error)) {
        fprintf(stderr, "c3x2-agent: %s\n", error);
        return 2;
    }
    if (check)
        return 0;
    signal(SIGPIPE, SIG_IGN);
    if (probe)
        return probe_agent(&cfg, argv[3]);
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);
    mqtt = mqtt_new(cfg.broker_port, on_message, on_suback, NULL);
    http = mqtt ? http_new(&cfg, mqtt, &error) : NULL;
    bus = http ? bus_new(mqtt, http_bus_reply, http_bus_event, http_bus_rpc, http) : NULL;
    if (!bus) {
        fprintf(stderr, "c3x2-agent: %s\n", *error ? error : "out of memory");
        return 1;
    }
    http_attach_bus(http, bus);
    netcheck = netcheck_new(&cfg);
    if (!netcheck) {
        fprintf(stderr, "c3x2-agent: out of memory\n");
        return 1;
    }
    http_attach_netcheck(http, netcheck);
    wifi = wifi_new(&cfg);
    if (!wifi) {
        fprintf(stderr, "c3x2-agent: out of memory\n");
        return 1;
    }
    http_attach_wifi(http, wifi);
    if (cfg.local_am)
        bus_attach_call_dispatch(bus, cfg.base_dir);
    if (!bus_attach_local_session(bus, &cfg)) {
        fprintf(stderr, "c3x2-agent: local session allocation failed\n");
        return 1;
    }
    while (!stop) {
        int count, broker = mqtt_fd(mqtt);
        int worker = local_session_fd(bus_local_session(bus));
        fds[0].fd = broker;
        fds[0].events = (short)(POLLIN | (mqtt_wants_write(mqtt) ? POLLOUT : 0));
        fds[0].revents = 0;
        fds[1] = (struct pollfd){.fd = worker, .events = POLLIN};
        fds[2] = (struct pollfd){.fd = netcheck_fd(netcheck), .events = POLLIN};
        count = http_fill_poll(http, fds + 3, 61);
        poll(fds, (nfds_t)(count + 3), 250);
        mqtt_step(mqtt, broker >= 0 && (fds[0].revents & (POLLIN | POLLHUP | POLLERR)),
                  broker >= 0 && (fds[0].revents & POLLOUT), now_ms());
        bus_tick(bus, now_ms());
        local_session_step(bus_local_session(bus), worker,
                           worker >= 0 && (fds[1].revents & (POLLIN | POLLHUP | POLLERR)),
                           now_ms());
        netcheck_step(netcheck, fds[2].fd >= 0 && (fds[2].revents & POLLIN));
        wifi_tick(wifi, now_ms());
        http_step(http, fds + 3, count, now_ms());
    }
    netcheck_shutdown(netcheck);
    local_session_shutdown(bus_local_session(bus));
    return 0;
}
