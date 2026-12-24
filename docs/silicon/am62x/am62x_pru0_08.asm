; tests/test_pru_ctrl_counter_enable.py::test_am62x_store_cost[middle2-13]
; AM62x PRU0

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
    lbbo &r26, r28, 8, 4
    ldi r25, 0x100
    lbbo &r2, r28, 12, 4
    sbbo &r26, r28, 8, 4
    sbbo &r26, r28, 8, 4
    sbbo &r26, r28, 8, 4
    lbbo &r3, r28, 12, 4
    sbco &r0, c24, 0x80, 120
    ldi32 r0, 0xC0FFEE00
    sbco &r0, c24, 0xFC, 4
    halt
