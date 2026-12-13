"""A read-only OBD-II scanner for any CAN car.

Every byte this package sends to the adapter passes `guard.check_outgoing` inside
`elm.ElmLink._write`, the one function that writes to the serial port.
"""

from __future__ import annotations
