; tests/test_am335x_profile.py::test_am335x_ddr_read_isolated[64-67]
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
    lbco &r26, c4, 4, 4
    clr r26, r26, 4
    sbco &r26, c4, 4, 4
    ldi32 r24, 0x80000000
    lbbo &r20, r28, 12, 4
    lbbo &r2, r24, 0, 64
    lbbo &r21, r28, 12, 4
    sbco &r0, c24, 0x80, 120
    ldi32 r0, 0xC0FFEE00
    sbco &r0, c24, 0xFC, 4
    halt
