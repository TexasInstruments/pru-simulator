; AM335x PRU0: where C29, C30 and C31 point. Each entry is read through LBCO
; and the candidate address through LBBO; matching words settle the base.
; CTPPR0 = 0x00000100 (C28 0x0100, C29 0x0000),
; CTPPR1 = 0x00803000 (C30 0x3000, C31 0x0080), then C31 0x0090.
; All reads: EDMA TPCC ID registers, L3 OCMC RAM, DDR. Nothing is written
; outside the PRU-ICSS. CTPPR0/1 are restored before HALT.
; Results r2..r19 at data RAM 0x200, marker 0xC0FFEE00 at 0x1F0.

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

    LDI32   r22, 0x00000100
    LDI32   r23, 0x00803000
    SBBO    &r22, r28, 0x28, 8
    LBCO    &r2, C29, 0, 8          ; r2/r3   C29
    LDI32   r24, 0x49000000
    LBBO    &r4, r24, 0, 8          ; r4/r5   TPCC
    LBCO    &r6, C30, 0, 8          ; r6/r7   C30
    LDI32   r24, 0x40300000
    LBBO    &r8, r24, 0, 8          ; r8/r9   OCMC RAM 0x40300000
    LBCO    &r10, C31, 0, 8         ; r10/r11 C31
    LDI32   r24, 0x80008000
    LBBO    &r12, r24, 0, 8         ; r12/r13 DDR 0x80008000
    LDI32   r24, 0x80000000
    LBBO    &r14, r24, 0, 8         ; r14/r15 DDR 0x80000000 (pointer ignored)

    LDI32   r23, 0x00903000
    SBBO    &r22, r28, 0x28, 8
    LBCO    &r16, C31, 0, 8         ; r16/r17 C31, pointer 0x0090
    LDI32   r24, 0x80009000
    LBBO    &r18, r24, 0, 8         ; r18/r19 DDR 0x80009000

    SBBO    &r20, r28, 0x28, 8      ; restore CTPPR0/1
    LDI     r25, 0x200
    SBBO    &r2, r25, 0, 72
    LDI32   r27, 0xC0FFEE00
    LDI     r25, 0x1F0
    SBBO    &r27, r25, 0, 4
    HALT
