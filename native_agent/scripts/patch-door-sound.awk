# /etc/s2c_ecnr_16kHz_lec_send.conf of firmware 1.2.1, the profile of the
# entrance sound. values: hum filter (0 off, 1 strong, 2 natural), noise reduction and gain in dB,
# level control and optionally voice presence and speech noise reduction.
BEGIN {
    n = split(values, v, ",")
    if (n != 4 && n != 6 && n != 8) exit 1
    if (v[1] !~ /^[012]$/ || v[2] > 24 || v[3] > 24 || v[4] !~ /^[01]$/) exit 1
    if (n >= 6 && (v[5] !~ /^[01]$/ || v[6] !~ /^[01]$/)) exit 1
    # Extended form adds absolute AGC target and three opt-in switches.
    if (n == 8 && (v[7] !~ /^(16|18|20)$/ || v[8] !~ /^[0-7]$/)) exit 1
    target = n == 8 ? v[7] : 18
    flags = n == 8 ? v[8] : 0
    equalize = v[1] != 0 || v[5] == 1
    # Natural keeps more of the voice between 188 and 312 Hz.
    band5 = v[1] == 2 ? -6 : -12
    band6 = v[1] == 2 ? -3 : -6
}
/^map geq set enable / && equalize { print "map geq set enable 1"; next }
/^map geq set gain / && equalize {
    gain = 0
    if (v[1] != 0 && $5 <= 6) gain = $5 < 5 ? -20 : $5 == 5 ? band5 : band6
    if (v[5] == 1 && $5 >= 12 && $5 <= 17) gain = $5 < 15 ? 1 : 2
    printf "map geq set gain %d %.2f\n", $5, gain
    next
}
/^map nr set att / {
    att = v[2]
    if (v[6] == 1 && $5 >= 8 && $5 <= 16) att = int(0.75 * att + 0.5)
    printf "map nr set att %d %d.00\n", $5, att
    next
}
/^map map set post_gain / { printf "map map set post_gain %d.00\n", v[3]; next }
/^map agc set enable / && v[4] == 1 { print "map agc set enable 1"; next }
/^map agc set ref / && v[4] == 1 { printf "map agc set ref -%d.00\n", target; next }
/^map cng set enable / && flags % 2 { print "map cng set enable 0"; next }
/^map pf set full_duplex_lev / && int(flags / 2) % 2 { print "map pf set full_duplex_lev 1"; next }
/^map pf set ai_enable / && flags >= 4 { print "map pf set ai_enable 0"; next }
{ print }
