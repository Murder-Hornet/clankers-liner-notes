"""org.freedesktop.ReserveDevice1: ask the desktop sound server (PipeWire or
PulseAudio) to let go of a sound card so we can open it exclusively."""

from __future__ import annotations

import time

from jeepney import DBusAddress, new_method_call
from jeepney.bus_messages import message_bus
from jeepney.io.blocking import open_dbus_connection

_ALLOW_REPLACEMENT, _REPLACE, _DO_NOT_QUEUE = 1, 2, 4
_PRIORITY = 20  # sound servers use 0 or below


class Reservation:
    """Held for as long as the object is open; the card returns to the sound
    server when the bus connection closes."""

    def __init__(self, card: int):
        self.name = f"org.freedesktop.ReserveDevice1.Audio{card}"
        self.path = f"/org/freedesktop/ReserveDevice1/Audio{card}"
        self._conn = open_dbus_connection("SESSION")

    def acquire(self) -> bool:
        if self._request(_DO_NOT_QUEUE):
            return True
        msg = new_method_call(
            DBusAddress(self.path, self.name, "org.freedesktop.ReserveDevice1"),
            "RequestRelease", "i", (_PRIORITY,))
        try:
            reply = self._conn.send_and_get_reply(msg, timeout=3)
        except TimeoutError:
            return False
        if not (reply.body and reply.body[0] is True):
            return False
        # Agreement comes before the name is actually free. Seizing it early
        # confuses WirePlumber, which then never takes the card back.
        for _ in range(30):
            if self._request(_DO_NOT_QUEUE):
                return True
            time.sleep(0.05)
        return self._request(_DO_NOT_QUEUE | _REPLACE)

    def _request(self, flags: int) -> bool:
        reply = self._conn.send_and_get_reply(message_bus.RequestName(self.name, flags), timeout=3)
        return bool(reply.body) and reply.body[0] in (1, 4)

    def close(self) -> None:
        self._conn.close()


def give_back(card: int) -> bool:
    """Make sure the sound server takes a card back after we let go of it.

    WirePlumber can miss that the name became free when it changed hands
    quickly. Seeing it taken and released once more makes it look again.
    Returns True once something owns the card.
    """
    name = f"org.freedesktop.ReserveDevice1.Audio{card}"
    for _ in range(3):
        time.sleep(0.4)
        r = Reservation(card)
        try:
            reply = r._conn.send_and_get_reply(message_bus.NameHasOwner(name), timeout=3)
            if reply.body[0]:
                return True
            if r._request(_DO_NOT_QUEUE):
                time.sleep(0.3)
        finally:
            r.close()
    return False
