; AM335x PRU0: C29 with a nonzero pointer. C29's pointer is CTPPR0 bits
; 31:16; the entry should read base 0x49000000 + (pointer << 8). Each LBCO
; through C29 is matched against LBBO from that address and from the base.
; CTPPR0 = 0x00010100 (C29 0x0001), then 0x00100100 (C29 0x0010).
; Reads only (EDMA TPCC registers). CTPPR0/1 are restored before HALT.
; Results r2..r13 at data RAM 0x200, marker 0xC0FFEE00 at 0x1F0.
; Modifies: r2-r13 (results), r20/r21 (saved CTPPR0/1), r22, r24-r28.

    .sect   ".resource_table:retain", RW
    .retain
    .global ||pru_remoteproc_ResourceTable||
||pru_remoteproc_ResourceTable||:
    .bits   1,32            ; version 1, no entries
    .bits   0,32
    .bits   0,32
    .bits   0,32
    .bits   0,32

    .sect   ".text:main"
    .global ||main||
||main||:
    LDI32   r28, 0x22000            ; PRU0 CTRL
    LBCO    &r26, C4, 4, 4          ; SYSCFG: clear STANDBY_INIT for the OCP master
    CLR     r26, r26, 4
    SBCO    &r26, C4, 4, 4
    LBBO    &r20, r28, 0x28, 8      ; CTPPR0/1 as they are

    LDI32   r22, 0x00010100
    SBBO    &r22, r28, 0x28, 4
    LBCO    &r2, C29, 0, 8          ; r2/r3   C29, pointer 0x0001
    LDI32   r24, 0x49000100
    LBBO    &r4, r24, 0, 8          ; r4/r5   TPCC + 0x100 (pointer applied)
    LDI32   r24, 0x49000000
    LBBO    &r6, r24, 0, 8          ; r6/r7   TPCC + 0 (pointer ignored)

    LDI32   r22, 0x00100100
    SBBO    &r22, r28, 0x28, 4
    LBCO    &r8, C29, 4, 8          ; r8/r9   C29, pointer 0x0010, offset 4
    LDI32   r24, 0x49001004
    LBBO    &r10, r24, 0, 8         ; r10/r11 TPCC + 0x1004 (pointer applied)
    LDI32   r24, 0x49000004
    LBBO    &r12, r24, 0, 8         ; r12/r13 TPCC + 4 (pointer ignored)

    SBBO    &r20, r28, 0x28, 8      ; restore CTPPR0/1
    LDI     r25, 0x200
    SBBO    &r2, r25, 0, 48
    LDI32   r27, 0xC0FFEE00
    LDI     r25, 0x1F0
    SBBO    &r27, r25, 0, 4
    HALT
