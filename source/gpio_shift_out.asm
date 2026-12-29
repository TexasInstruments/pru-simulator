; Register map: r0 = GPCFG0 config scratch; r1 = R30 load/enable command scratch;
;               r2 = down-counter (live across wait_bits);
;               r30 = shadow load (bits 29/30) and shift enable (bit 31);
;               c4 = ICSS CFG base (0x26000)
; SPRUIM2J 6.4.5.2.2.3.4.2: GPO divider 2 * 1.5 = 3, free clock.
; Load two known shadow words and enable; host connects GPO0 to a receiver.
ldi32 r0, 0x00114000
sbco &r0, c4, 8, 4
ldi32 r1, 0x2000A55A
mov r30, r1
ldi32 r1, 0x40003CC3
mov r30, r1
ldi32 r1, 0x80000000
mov r30, r1
ldi r2, 240
wait_bits:
sub r2, r2, 1
qbne wait_bits, r2, 0
halt
