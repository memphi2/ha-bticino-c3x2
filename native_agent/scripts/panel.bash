# The backlight this script reads. The kernel's power mode stays untouched.
panel_active() {
    local backlight=/sys/class/backlight/backlight power max raw actual
    [[ -w "$backlight/brightness" ]] &&
        read -r power < "$backlight/bl_power" && [[ "$power" == 0 ]] &&
        read -r max < "$backlight/max_brightness" &&
        read -r raw < "$backlight/brightness" &&
        read -r actual < "$backlight/actual_brightness" &&
        [[ "$max" =~ ^[1-9][0-9]{0,8}$ && "$raw" =~ ^[1-9][0-9]{0,8}$ && "$actual" =~ ^[1-9][0-9]{0,8}$ ]] &&
        (( raw <= max && actual <= max )) || return 1
    printf '%s %s\n' "$raw" "$max"
}

panel_write() {
    local requested=$1 state before max raw echo_value
    [[ "$requested" =~ ^([1-9][0-9]?|100)$ ]] || return 1
    state=$(panel_active) || return 1
    read -r before max <<< "$state"
    raw=$(( (requested * max + 50) / 100 ))
    (( raw > 0 )) || raw=1
    if (( before != raw )); then
        printf '%s\n' "$raw" > /sys/class/backlight/backlight/brightness || return 1
    fi
    read -r echo_value < /sys/class/backlight/backlight/brightness && [[ "$echo_value" == "$raw" ]]
}
