"""Event interface shared with the INTC model.

Event interface: sim.intc.raise_event / sim.intc.clear_event.

The real INTC is implemented elsewhere.  Until it is merged, ``NullIntc``
accepts and counts events so the RX model has one stable call to make; the
rebase onto the real INTC replaces the single ``sim.intc = NullIntc()`` line.
"""


class NullIntc:
    """No-op INTC: records raised events so tests can observe them."""

    def __init__(self) -> None:
        self.raised: list[int] = []
        self.cleared: list[int] = []

    def raise_event(self, event: int) -> None:
        self.raised.append(event)

    def clear_event(self, event: int) -> None:
        self.cleared.append(event)
