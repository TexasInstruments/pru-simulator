; AM335x PRU0: DDR read cost. 32 back-to-back LBBO reads of 0x80000000 for
; each of 4, 32 and 64 bytes, a CYCLE read before and after each; the delta
; (which includes one 4-cycle CYCLE read) is stored. The DDR costs quoted in
; memory_am335x.cfg subtract it: a stored 52 is a 48-cycle load. DDR is only
; read.
; Words at data RAM 0x200 onward (96), count at 0x1F4, marker at 0x1F0.

    .sect   ".resource_table:retain", RW
    .retain
    .global ||pru_remoteproc_ResourceTable||
||pru_remoteproc_ResourceTable||:
    .bits   1,32            ; version 1, no entries
    .bits   0,32
    .bits   0,32
    .bits   0,32
    .bits   0,32

; Modifies: r2-r17 (the load; 64 B fills all 16), r25, r26, and r27, which
; it advances by 4.
DELTA .macro size
    LBBO    &r25, r28, 0xC, 4
    LBBO    &r2, r24, 0, size
    LBBO    &r26, r28, 0xC, 4
    SUB     r26, r26, r25
    SBBO    &r26, r27, 0, 4
    ADD     r27, r27, 4
    .endm

    .sect   ".text:main"
    .global ||main||
||main||:
    LDI32   r28, 0x22000            ; PRU0 CTRL
    LDI     r27, 0x200              ; result pointer
    LBBO    &r26, r28, 0, 4         ; COUNTER_ENABLE on
    SET     r26, r26, 3
    SBBO    &r26, r28, 0, 4
    LBCO    &r26, C4, 4, 4          ; SYSCFG: clear STANDBY_INIT for the OCP master
    CLR     r26, r26, 4
    SBCO    &r26, C4, 4, 4
    LDI32   r24, 0x80000000
    LDI     r23, 32
ddr4:
    DELTA   4
    SUB     r23, r23, 1
    QBNE    ddr4, r23, 0
    LDI     r23, 32
ddr32:
    DELTA   32
    SUB     r23, r23, 1
    QBNE    ddr32, r23, 0
    LDI     r23, 32
ddr64:
    DELTA   64
    SUB     r23, r23, 1
    QBNE    ddr64, r23, 0
    LDI     r26, 0x1F4
    SBBO    &r27, r26, 0, 4
    LDI32   r25, 0xC0FFEE00
    LDI     r26, 0x1F0
    SBBO    &r25, r26, 0, 4
    HALT
