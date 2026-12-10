; tests/test_pru_ctrl_counter_enable.py::test_ctrl_burst_cost[lbbo &r8, r28, 0, 32-18]
; tests/test_pru_ctrl_counter_enable.py::test_ctrl_burst_samples_cycle_per_word[lbbo &r8, r28, 0, 32-3]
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
    lbbo &r4, r28, 0x20, 16
    lbbo &r2, r28, 12, 4
    lbbo &r8, r28, 0, 32
    lbbo &r3, r28, 12, 4
    sbco &r0, c24, 0x80, 120
    ldi32 r0, 0xC0FFEE00
    sbco &r0, c24, 0xFC, 4
    halt
