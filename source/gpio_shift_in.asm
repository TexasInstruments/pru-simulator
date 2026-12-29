; Register map: r0 = GPCFG0/GPECFG0 config scratch; r1 = captured R31 shift word;
;               r31 = CNT16 flag (bit 28, polled in wait_sample), SB (bit 29), data [27:0];
;               c4 = ICSS CFG base (0x26000)
; SPRUIM2J 6.4.5.2.2.3.3: mode 2, input divider 2 * 1.5 = 3.
; Host supplies DATAIN on GPI0; stop after the first 16 samples after SB.
ldi r0, 0
sbco &r0, c4, 20, 4
ldi r0, 0x2112
sbco &r0, c4, 8, 4
ldi r0, 3
sbco &r0, c4, 20, 4
wait_sample:
qbbc wait_sample, r31, 28
mov r1, r31
ldi r0, 1
sbco &r0, c4, 20, 4
halt
