# Our patch for the connman init script on firmware 1.2.1: start and stop
# are skipped while connmand runs and the gateway answers.
NR == 77 {
    print "# C3X2-net (RAM): connmand runs and the gateway answers"
    print "wlan_works() {"
    print "\tpidof connmand > /dev/null || return 1"
    print "\tGATEWAY=$(ip route show default dev wlan0 | awk '{ print $3; exit }')"
    print "\t[ -n \"$GATEWAY\" ] && ping -c 3 -W 1 -I wlan0 \"$GATEWAY\" > /dev/null 2>&1"
    print "}"
    print ""
}
NR == 79 { print "\tif wlan_works; then echo \"start skipped, WLAN works\"; exit 0; fi" }
NR == 80 { print "\tdo_stop" }
NR == 83 { print "\tif wlan_works; then echo \"stop skipped, WLAN works\"; exit 0; fi" }
{ print }
