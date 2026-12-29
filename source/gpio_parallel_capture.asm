; Register map: r0 = GPCFG0 config scratch; r1 = captured R31 word;
;               r31 = GPI16 clock input (polled in wait_edge) and latched GPI15:0;
;               c4 = ICSS CFG base (0x26000)
; SPRUIM2J 6.4.5.2.2.3.2: GPCFG mode 1, CLOCKIN=GPI16.
; Host supplies data 0x1234 and a rising clock; set bit2 for falling capture.
ldi r0, 1
sbco &r0, c4, 8, 4
wait_edge:
qbbc wait_edge, r31, 16
mov r1, r31
halt
