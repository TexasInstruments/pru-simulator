; tests/test_pru_ctrl_counter_enable.py::test_am62x_wait_to_cycle_target[275-285]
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
    ldi r27, 275
    sbbo &r27, r29, 0x10, 4
    ldi32 r25, 0x22000
    lbbo &r24, r25, 0, 4
    clr r24, r24, 3
    sbbo &r24, r25, 0, 4
    set r24, r24, 3
    sbbo &r24, r25, 0, 4
    ldi r24, 0
    sbbo &r24, r25, 12, 4
    ldi32 r24, 0x22000
    lbbo &r25, r24, 12, 4
    lbco &r24, c24, 0x10, 4
    max r24, r25, r24
    sub r24, r24, r25
    loop done, r24
    nop
done:
    lbbo &r2, r28, 12, 4
    sbco &r0, c24, 0x80, 120
    ldi32 r0, 0xC0FFEE00
    sbco &r0, c24, 0xFC, 4
    halt
