; tests/test_am335x_profile.py::test_am335x_cycle_write_clears_then_counter_enable_holds_and_resumes
; AM335x PRU0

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
    ldi32 r0, 0x22000
    ldi r1, 0
    sbbo &r1, r0, 0x20, 4
    ldi r0, 0
    ldi32 r28, 139264
    ldi r29, 0
    lbbo &r27, r28, 0, 4
    set r27, r27, 3
    sbbo &r27, r28, 0, 4
    ldi32 r27, 0x1000
    sbbo &r27, r28, 12, 4
    lbbo &r2, r28, 12, 4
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
    nop
    nop
    nop
    nop
    nop
    lbbo &r3, r28, 12, 4
    lbbo &r27, r28, 0, 4
    clr r27, r27, 3
    sbbo &r27, r28, 0, 4
    lbbo &r4, r28, 12, 4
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
    nop
    nop
    nop
    nop
    nop
    lbbo &r5, r28, 12, 4
    set r27, r27, 3
    sbbo &r27, r28, 0, 4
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
    nop
    nop
    nop
    nop
    nop
    lbbo &r6, r28, 12, 4
    sbco &r0, c24, 0x80, 120
    ldi32 r0, 0xC0FFEE00
    sbco &r0, c24, 0xFC, 4
    halt
