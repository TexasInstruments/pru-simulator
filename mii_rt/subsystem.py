"""MiiRt: ports, registers and RX paths for one ICSS instance."""

from __future__ import annotations

from fractions import Fraction

from mii_rt import constants as K
from mii_rt.intc import NullIntc
from mii_rt.l2 import RxL2Bank0, RxL2Bank1, RxL2Done
from mii_rt.port import MiiPort
from mii_rt.registers import MiiRtConfig
from mii_rt.rx_path import RxPath


class MiiRt:
    """Receive half of MII_RT: two ports, two RX paths (PRU0 / PRU1)."""

    def __init__(self, target_family: str = "icssg", intc=None,
                 rx_profile: str = K.RX_PROFILE_DEFAULT) -> None:
        if target_family not in ("icssg", "icssm"):
            raise ValueError("target_family must be 'icssg' or 'icssm'")
        if rx_profile not in K.RX_PROFILES:
            raise ValueError(f"rx_profile must be one of {K.RX_PROFILES}")
        self.family = target_family
        self.rx_profile = rx_profile
        self.intc = intc if intc is not None else NullIntc()
        self.config = MiiRtConfig(target_family, rx_profile,
                                  rx_fifo_level=lambda pru: len(self.rx[pru].l1))
        self.ports = (MiiPort(0), MiiPort(1))
        self.rx = (RxPath(0, self.config, self.ports, self.intc, device=target_family,
                          profile=rx_profile),
                   RxPath(1, self.config, self.ports, self.intc, device=target_family,
                          profile=rx_profile))
        for path in self.rx:
            for port in self.ports:
                port.sinks.append(path)

    def set_intc(self, intc) -> None:
        self.intc = intc
        for path in self.rx:
            path.intc = intc

    def port(self, index: int) -> MiiPort:
        return self.ports[index]

    def set_link_speed(self, port: int, mbps: int) -> None:
        if mbps == 1000 and self.family != "icssg":
            raise ValueError("1 Gbit/s needs RGMII, which ICSSM does not have")
        if mbps == 1000 and self.rx_profile != K.RX_PROFILE_DEFAULT:
            raise ValueError("the older PRU-ICSS has MII only (10/100 Mbit/s)")
        self.ports[port].set_speed(mbps)

    def attach(self, core, pru: int, clock_mhz=None) -> RxPath:
        """Wire PRU *pru*'s R31 and XFR IDs 20/21 on *core* to its RX path."""
        path = self.rx[pru]
        core.io_port.mii_rx = path
        core.accelerators[K.RX_L2_BANK0_ID] = RxL2Bank0(path)
        core.accelerators[K.RX_L2_BANK1_ID] = RxL2Bank1(path)
        if (self.rx_profile == K.RX_PROFILE_DEFAULT
                and K.RX_L2_DONE_ID in core.capabilities.broadside_ids):
            core.accelerators[K.RX_L2_DONE_ID] = RxL2Done(path)   # RX_L2_DONE
        path.cycle_time_ns = lambda cycles, _c=core: Fraction(cycles) * 1000 / Fraction(_c.clock_mhz)
        return path

    def regions(self):
        return self.config.regions()

    def reset_ports(self) -> None:
        for port in self.ports:
            port.rewind()
