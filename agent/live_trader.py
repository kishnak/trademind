"""Retired CNC adapter. No legacy command may send orders or read broker credentials."""


class LiveTrader:
    def __init__(self, *args, **kwargs):
        raise RuntimeError("Legacy live trading is disabled. See the root README for TradeMind V6.")
