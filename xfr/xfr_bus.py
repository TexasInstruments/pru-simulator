"""XFR bus providing inter-core scratchpad access (XIN/XOUT/XCHG)."""

import logging

from xfr.scratchpad import Scratchpad

log = logging.getLogger(__name__)

SPAD_BANK0 = 10
SPAD_BANK1 = 11
SPAD_BANK2 = 12
IPC_SPAD = 15


class XFRBus:
    """Models the PRU XFR bus for scratchpad-based inter-core communication."""

    def __init__(self):
        self._pads: dict[int, Scratchpad] = {
            SPAD_BANK0: Scratchpad(120),  # R0–R29, 30 × 4 bytes
            SPAD_BANK1: Scratchpad(120),
            SPAD_BANK2: Scratchpad(120),
            IPC_SPAD:   Scratchpad(32),   # R2–R9,  8 × 4 bytes
        }
        # SPRUIM2J Table 6-60 / §6.4.6.2.3.1: TX_PRU0 and TX_PRU1 each have
        # one dedicated SPAD Bank0 (ID 10, 30 x 32-bit registers) separate from
        # the PRU/RTU banks and from each other; they have no Bank1/2 or IPC.
        self._tx_pads: dict[str, Scratchpad] = {
            "TX_PRU0": Scratchpad(120),
            "TX_PRU1": Scratchpad(120),
        }
        # ICSSG_SPP_REG[1] XFR_SHIFT_EN — enables optional XIN/XOUT shift
        self.xfr_shift_en: bool = False
        # Device IDs already warned about, so a polling loop over an
        # unmodelled widget does not emit one warning per iteration.
        self._warned_unknown: set[int] = set()

    def reset(self) -> None:
        """Clear all scratchpad banks and reset XFR configuration to defaults."""
        for pad in self._pads.values():
            pad.data[:] = bytes(len(pad.data))
        for pad in self._tx_pads.values():
            pad.data[:] = bytes(len(pad.data))
        self.xfr_shift_en = False
        self._warned_unknown.clear()

    def snapshot(self) -> dict:
        """Capture shared scratchpad contents and XFR configuration."""
        return {
            "pads": {device_id: bytes(pad.data)
                     for device_id, pad in self._pads.items()},
            "tx_pads": {core_name: bytes(pad.data)
                        for core_name, pad in self._tx_pads.items()},
            "xfr_shift_en": self.xfr_shift_en,
            "warned_unknown": set(self._warned_unknown),
        }

    def restore(self, snapshot: dict) -> None:
        """Restore shared scratchpad contents and XFR configuration."""
        for device_id, data in snapshot["pads"].items():
            self._pads[device_id].data[:] = data
        for core_name, data in snapshot.get("tx_pads", {}).items():
            if core_name in self._tx_pads:
                self._tx_pads[core_name].data[:] = data
        self.xfr_shift_en = snapshot["xfr_shift_en"]
        self._warned_unknown = set(snapshot["warned_unknown"])

    def pad_for(self, device_id: int, core_name: str | None = None) -> Scratchpad | None:
        """Return the scratchpad backing *device_id* for *core_name*, or None."""
        if core_name is not None:
            tx_pad = self._tx_pads.get(core_name.upper())
            if tx_pad is not None:
                return tx_pad if device_id == SPAD_BANK0 else None
        return self._pads.get(device_id)

    def supports(self, device_id: int, core_name: str | None = None) -> bool:
        """Return whether *device_id* is a scratchpad owned by this bus.

        PRUCore also owns accelerator and shifted-SPAD dispatch. Keeping this
        query narrow lets the core recognise a transfer that reaches neither,
        and report it, while still returning the zero/no-op simulator fallback
        (unverified on hardware except for AM261x BSWAP_4_8 XIN).
        """
        return self.pad_for(device_id, core_name) is not None

    def _warn_unknown_once(self, opcode: str, device_id: int, effect: str) -> None:
        """Warn about an unmodelled *device_id*, at most once per bus instance."""
        if device_id in self._warned_unknown:
            return
        self._warned_unknown.add(device_id)
        log.warning("%s: unknown device_id %d (0x%02X), %s", opcode, device_id,
                    device_id, effect)

    def xin(self, device_id: int, offset: int, length: int,
            core_name: str | None = None) -> bytes:
        """Read *length* bytes from scratchpad *device_id* at *offset*.

        Returns zeros for unknown device IDs.
        """
        pad = self.pad_for(device_id, core_name)
        if pad is None:
            self._warn_unknown_once("XIN", device_id, "returning zeros")
            return bytes(length)
        return pad.read(offset, length)

    def xout(self, device_id: int, offset: int, data: bytes,
             core_name: str | None = None) -> None:
        """Write *data* to scratchpad *device_id* at *offset*.

        Logs a warning for unknown device IDs.
        """
        pad = self.pad_for(device_id, core_name)
        if pad is None:
            self._warn_unknown_once("XOUT", device_id, "data discarded")
            return
        pad.write(offset, data)

    def xchg(self, device_id: int, offset: int, data: bytes,
             core_name: str | None = None) -> bytes:
        """Atomically exchange *data* with scratchpad *device_id* at *offset*.

        Logs a warning and returns zeros for unknown device IDs.
        """
        pad = self.pad_for(device_id, core_name)
        if pad is None:
            self._warn_unknown_once("XCHG", device_id, "data discarded")
            return bytes(len(data))
        return pad.exchange(offset, data)
