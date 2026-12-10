#!/bin/sh
# Build case sources into ELFs, on the board or anywhere clpru runs.
#
#   CMD_DIR=/path/to/linker/cmd/files build_cases.sh am335x|am62x CASE.asm...
#
# CMD_DIR holds the PRU linker command files: AM335x_PRU.cmd (TI PRU Software
# Support Package) or AM62x_PRU0.cmd / AM62x_PRU1.cmd (open-pru). Built with
# clpru 2.3.3; each CASE.asm gives CASE.out alongside.
set -e
: "${CMD_DIR:?set CMD_DIR to the directory with the PRU linker command files}"
soc=$1; shift
for a in "$@"; do
    b=${a%.asm}
    case "$soc:$(basename "$b")" in
        am335x:am62x_*|am62x:am335x_*)
                      echo "$a is not an $soc case" >&2; exit 1 ;;
    esac
    case "$soc:$b" in
        am335x:*)     clpru -v3 -q -c --obj_directory "$(dirname "$a")" "$a"
                      clpru -v3 -q -z --entry_point main "$CMD_DIR/AM335x_PRU.cmd" -o "$b.out" "$b.obj" ;;
        am62x:*pru1*) clpru -v3 -q --hardware_mac=on -c --obj_directory "$(dirname "$a")" "$a"
                      clpru -v3 -q -z --entry_point main "$CMD_DIR/AM62x_PRU1.cmd" -o "$b.out" "$b.obj" ;;
        am62x:*)      clpru -v3 -q --hardware_mac=on -c --obj_directory "$(dirname "$a")" "$a"
                      clpru -v3 -q -z --entry_point main "$CMD_DIR/AM62x_PRU0.cmd" -o "$b.out" "$b.obj" ;;
        *) echo "unknown SoC $soc" >&2; exit 1 ;;
    esac
done
