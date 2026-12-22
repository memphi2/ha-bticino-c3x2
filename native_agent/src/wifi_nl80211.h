#ifndef C3X2_WIFI_NL80211_H
#define C3X2_WIFI_NL80211_H

/* The station's Wi-Fi interface and its power save state as nl80211
 * reports them. Network names and addresses are never read into it. */
struct c3x2_wifi_link {
    int present;
    int ifindex;
    /* -1 unknown, 0 off, 1 on. */
    int power_save;
};

/* These calls block for as long as the driver does: the kernel runs its
 * handlers inside send() and recvmsg(), and SO_RCVTIMEO does not bound that.
 * Only the Wi-Fi worker calls them. */
/* Interface and power save. */
int c3x2_wifi_read_power_save(struct c3x2_wifi_link *link);
/* Sets power save on the station interface and reads the result back. */
int c3x2_wifi_set_power_save(int enabled, struct c3x2_wifi_link *link);
#endif
