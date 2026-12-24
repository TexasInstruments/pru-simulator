; AM335x PRU0: scratchpad bank 10 XCHG, and SPP.XFR_SHIFT_EN set from firmware.
; XCHG: slot 2 holds 0x11111111, r2 = 0x22222222, XCHG 10, &r2, 4.
;   r10 = r2 after the XCHG, r11 = slot 2 read back after it.
; Shift: slots 5 and 9 cleared, SPP = 2 (r12 = SPP read back), R0 = 4,
;   XOUT 10 of r5 = 0xA5A55A5A, SPP = 0 (r15 = SPP read back), then
;   r13 = slot 9 and r14 = slot 5, both read unshifted.
; SPP is restored before HALT. Results r10..r15 at data RAM 0x200,
; marker 0xC0FFEE00 at 0x1F0.

    .sect   ".resource_table:retain", RW
    .retain
    .global ||pru_remoteproc_ResourceTable||
||pru_remoteproc_ResourceTable||:
    .bits   1,32
    .bits   0,32
    .bits   0,32
    .bits   0,32
    .bits   0,32

    .sect   ".text:main"
    .global ||main||
||main||:
    LBCO    &r20, C4, 0x34, 4       ; SPP as it is
    LDI     r21, 0
    SBCO    &r21, C4, 0x34, 4       ; shift off

    LDI32   r2, 0x11111111
    XOUT    10, &r2, 4              ; slot 2 = 0x11111111
    LDI32   r2, 0x22222222
    XCHG    10, &r2, 4
    MOV     r10, r2                 ; what XCHG returned
    LDI     r2, 0
    XIN     10, &r2, 4
    MOV     r11, r2                 ; slot 2 afterwards

    LDI     r5, 0
    XOUT    10, &r5, 4              ; slot 5 = 0
    LDI     r9, 0
    XOUT    10, &r9, 4              ; slot 9 = 0
    LDI     r21, 2
    SBCO    &r21, C4, 0x34, 4       ; XFR_SHIFT_EN
    LBCO    &r12, C4, 0x34, 4
    LDI     r0, 4
    LDI32   r5, 0xA5A55A5A
    XOUT    10, &r5, 4              ; shifted by 4: slot 9
    LDI     r21, 0
    SBCO    &r21, C4, 0x34, 4
    LBCO    &r15, C4, 0x34, 4
    XIN     10, &r9, 4
    MOV     r13, r9                 ; slot 9
    XIN     10, &r5, 4
    MOV     r14, r5                 ; slot 5

    SBCO    &r20, C4, 0x34, 4       ; restore SPP
    LDI     r25, 0x200
    SBBO    &r10, r25, 0, 24
    LDI32   r27, 0xC0FFEE00
    LDI     r25, 0x1F0
    SBBO    &r27, r25, 0, 4
    HALT
