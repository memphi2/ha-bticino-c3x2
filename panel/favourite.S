/* Local launcher for the reserved Smart Home tile. The station supplies
 * the first instruction. Only our own datagram sender is packaged. */
.text
.p2align 2
launch:
    ldur x16, [x4, #39]
    add x17, x27, #9, lsl #12
    ldr x17, [x17, #0x5e0]
    cmp x16, x17
    b.ne other
    ldur x16, [x4, #7]
    adr x17, message
    cmp x16, #95
    b.eq send
    cmp x16, #95
    b.ne other
    add x17, x17, #2

send:
    mov x0, #1
    mov x1, #0x802
    movk x1, #8, lsl #16
    mov x2, #0
    mov x8, #198
    svc #0
    tbnz x0, #63, unavailable
    mov x9, x0
    mov x1, x17
    mov x2, #2
    mov x3, #0
    adr x4, address
    mov x5, #(message-address)
    mov x8, #206
    svc #0
    mov x10, x0
    mov x0, x9
    mov x8, #57
    svc #0
    cmp x10, #2
    b.eq success
unavailable:
    add x0, x22, #0x30
    b done
success:
    add x0, x22, #0x20
done:
    .word 0x14000000 | (((0x9a6620 - 0x9d0234 - (. - launch)) / 4) & 0x3ffffff)
other:
    .word 0x14000000 | (((0x9a6570 - 0x9d0234 - (. - launch)) / 4) & 0x3ffffff)
address:
    .hword 1
    .asciz "/run/bticino-c3x2-panel/open.sock"
message:
    .ascii "shal"

/* Only a live window holds the exclusive display lease. A missing file,
 * an available lock or an unexpected error leaves standby unchanged. */
.org 192
display_lease:
    mov x9, x1
    mov x0, #-100
    adr x1, lease_path
    mov x2, #0xa0000
    mov x3, #0
    mov x8, #56
    svc #0
    tbnz x0, #63, sleep_now
    mov x10, x0
    mov x1, #5
    mov x8, #32
    svc #0
    mov x11, x0
    mov x0, x10
    mov x8, #57
    svc #0
    cmn x11, #11
    b.ne sleep_now
    mov x1, x9
    ldr x4, [x27, #0x418]
    .word 0x14000000 | (((0x6fee78 - 0x9d0234 - (. - launch)) / 4) & 0x3ffffff)
sleep_now:
    mov x1, x9
    .word 0x14000000 | (((0x703a08 - 0x9d0234 - (. - launch)) / 4) & 0x3ffffff)
lease_path:
    .asciz "/run/bticino-c3x2-favourite/active"
.p2align 2
