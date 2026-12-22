# On-demand media reader for verified firmware. No recorder or camera is started.
set -eu
export LC_ALL=C PATH=/usr/bin:/bin
root=/home/bticino/cfg/extra/47/messages
limit=67108864

clip_token() {
    local sig
    sig=$(stat -Lc '%d:%i:%s:%y:%z' "$1") || return 1
    sig=$(printf '%s' "$sig" | sha256sum) || return 1
    printf '%s' "${sig%% *}"
}

regular_clip() {
    [[ -d "$root" && ! -L "$root" && -d "${1%/*}" && ! -L "${1%/*}" &&
       -f "$1" && ! -L "$1" && -r "$1" ]]
}

case ${1:-} in
    list)
        [[ -d "$root" && ! -L "$root" && -r "$root" && -x "$root" ]] || exit 4
        shopt -s nullglob
        for dir in "$root"/message_*; do
            id=${dir##*/message_}
            [[ "$id" =~ ^[0-9]{1,10}$ ]] || continue
            for ext in avi mkv; do
                file=$dir/aswm.$ext
                regular_clip "$file" || continue
                meta=$(stat -Lc '%s %Y' "$file") || continue
                read -r size modified <<< "$meta"
                (( size > 12 && size <= limit )) || continue
                token=$(clip_token "$file") || continue
                printf '%s %s %s %s %s\n' "$id" "$ext" "$size" "$modified" "$token"
            done
        done ;;
    read)
        [[ ${2:-} =~ ^[0-9]{1,10}$ && ( ${3:-} == avi || ${3:-} == mkv ) &&
           ${4:-} =~ ^[0-9a-f]{64}$ ]] || exit 4
        file=$root/message_$2/aswm.$3
        regular_clip "$file" || exit 4
        exec {reader}< "$file" || exit 4
        held=/proc/$BASHPID/fd/$reader
        [[ "$held" -ef "$file" && $(clip_token "$held") == "$4" ]] || exit 4
        size=$(stat -Lc %s "$held")
        (( size > 12 && size <= limit )) || exit 4
        head -c "$size" <&"$reader"
        regular_clip "$file" && [[ "$held" -ef "$file" && $(clip_token "$held") == "$4" ]] || exit 4 ;;
    *) exit 4 ;;
esac
