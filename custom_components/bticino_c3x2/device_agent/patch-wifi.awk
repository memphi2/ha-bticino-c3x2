# Our patch for the wifi init script on firmware 1.2.1: force-reload is
# skipped while connmand runs and the gateway answers.
NR == 37 {
    print "# C3X2-net (RAM): connmand runs and the gateway answers"
    print "wlan_works() {"
    print "\tlocal gateway"
    print "\tpidof connmand > /dev/null || return 1"
    print "\tgateway=$(ip route show default dev wlan0 | awk '{ print $3; exit }')"
    print "\t[ -n \"$gateway\" ] && ping -c 3 -W 1 -I wlan0 \"$gateway\" > /dev/null 2>&1"
    print "}"
    print ""
}
NR == 61 { print "\tif wlan_works; then echo \"force-reload skipped, WLAN works\"; exit 0; fi" }
{ print }
