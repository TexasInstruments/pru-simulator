; tests/test_am335x_profile.py::test_am335x_gate_edges_and_partial_writes[pru1]
; AM335x PRU1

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
    zero &r0, 120
    ldi32 r0, 0x24000
    ldi r1, 0
    sbbo &r1, r0, 0x20, 4
    ldi r0, 0
    ldi32 r28, 147456
    ldi r29, 0
    lbbo &r27, r28, 0, 4
    set r27, r27, 3
    sbbo &r27, r28, 0, 4
    lbbo &r26, r28, 0, 4
    clr r26, r26, 3
    set r27, r26, 3
    sbbo &r26, r28, 0, 4
    ldi r20, 0x55
    sbbo &r20, r28, 13, 1
    lbbo &r2, r28, 12, 4
    sbbo &r27, r28, 0, 4
    lbbo &r3, r28, 12, 4
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    nop
    sbbo &r20, r28, 12, 1
    lbbo &r4, r28, 12, 4
    sbbo &r26, r28, 0, 4
    sbbo &r27, r28, 0, 4
    nop
    nop
    nop
    lbbo &r5, r28, 12, 4
    sbbo &r27, r28, 0, 4
    sbbo &r26, r28, 0, 4
    nop
    nop
    nop
    lbbo &r6, r28, 12, 4
    lbbo &r7, r28, 12, 4
    sbco &r0, c24, 0x80, 120
    ldi32 r0, 0xC0FFEE00
    sbco &r0, c24, 0xFC, 4
    halt
