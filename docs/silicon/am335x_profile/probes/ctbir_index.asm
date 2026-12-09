; AM335x PRU0: how many CTBIR block-index bits C24 and C25 use. Distinct words
; go to each candidate address in data RAM; C24/C25 are read with block
; indexes 0x08, 0x10 and 0x18, which an 8-bit field and a 4-bit field place
; differently (0x10 << 8 is 0x1000 with eight bits, 0 with four).
; Writes only PRU-ICSS data RAM. CTBIR0 is restored before HALT.
; Results r2..r5 at data RAM 0x200, marker 0xC0FFEE00 at 0x1F0.
; Modifies: r1-r5, r20, r22, r24, r25, r27, r28.

    .sect   ".resource_table:retain", RW
    .retain
    .global ||pru_remoteproc_ResourceTable||
||pru_remoteproc_ResourceTable||:
    .bits   1,32            ; version 1, no entries
    .bits   0,32
    .bits   0,32
    .bits   0,32
    .bits   0,32

STORE .macro addr, value
    LDI32   r24, addr
    LDI32   r1, value
    SBBO    &r1, r24, 0, 4
    .endm

    .sect   ".text:main"
    .global ||main||
||main||:
    LDI32   r28, 0x22000            ; PRU0 CTRL
    LBBO    &r20, r28, 0x20, 4      ; CTBIR0 as it is
    STORE   0x0080, 0x11111111      ; C24, index 0x10 with 4 bits
    STORE   0x1080, 0x22222222      ; C24, index 0x10 with 8 bits
    STORE   0x0880, 0x33333333      ; C24, index 0x08, or 0x18 with 4 bits
    STORE   0x1880, 0x44444444      ; C24, index 0x18 with 8 bits
    STORE   0x3080, 0x55555555      ; C25, index 0x10 with 8 bits
    STORE   0x2080, 0x66666666      ; C25, index 0x10 with 4 bits

    LDI32   r22, 0x00000008
    SBBO    &r22, r28, 0x20, 4
    LBCO    &r2, C24, 0x80, 4      ; r2  C24 index 0x08
    LDI32   r22, 0x00100010
    SBBO    &r22, r28, 0x20, 4
    LBCO    &r3, C24, 0x80, 4      ; r3  C24 index 0x10
    LBCO    &r4, C25, 0x80, 4      ; r4  C25 index 0x10
    LDI32   r22, 0x00000018
    SBBO    &r22, r28, 0x20, 4
    LBCO    &r5, C24, 0x80, 4      ; r5  C24 index 0x18

    SBBO    &r20, r28, 0x20, 4      ; restore CTBIR0
    LDI     r25, 0x200
    SBBO    &r2, r25, 0, 16
    LDI32   r27, 0xC0FFEE00
    LDI     r25, 0x1F0
    SBBO    &r27, r25, 0, 4
    HALT
