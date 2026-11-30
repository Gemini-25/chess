"""Addresses of this PC for phones on the same Wi-Fi (docs/m5-spectator.md 9.7).

1. A UDP socket "connected" to a documentation address (192.0.2.1:9) tells
   the address of the default route (no packet is sent). Without a default
   route (a Wi-Fi without internet) this fails and the next step decides.
2. Every IPv4 address of the host name.
3. Loopback, link-local and 0.0.0.0 are dropped; the order is: the default
   route's address, 192.168.*, 10.*, 172.16-31.*, the rest (Hyper-V and WSL
   adapters, often 172.*, go behind the Wi-Fi).
"""

import ipaddress
import socket
import time


def default_route_address():
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return None
    try:
        sock.connect(("192.0.2.1", 9))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def host_addresses():
    out = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return out
    for info in infos:
        address = info[4][0]
        if address not in out:
            out.append(address)
    return out


def usable(address):
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.version != 4)


def _rank(address, primary):
    if address == primary:
        return 0
    if address.startswith("192.168."):
        return 1
    if address.startswith("10."):
        return 2
    if ipaddress.ip_address(address) in ipaddress.ip_network("172.16.0.0/12"):
        return 3
    return 4


def phone_addresses():
    """IPv4 addresses for phones, best first."""
    primary = default_route_address()
    candidates = ([primary] if primary else []) + host_addresses()
    seen = []
    for address in candidates:
        if address and usable(address) and address not in seen:
            seen.append(address)
    return sorted(seen, key=lambda a: (_rank(a, primary), seen.index(a)))


class LocalAddresses:
    """This PC's own addresses (control is allowed from them), read again
    every 30 s."""

    def __init__(self, refresh_s=30.0, clock=time.monotonic):
        self.refresh_s = refresh_s
        self.clock = clock
        self._at = None
        self._addresses = set()

    def get(self):
        now = self.clock()
        if self._at is None or now - self._at >= self.refresh_s:
            found = {"127.0.0.1", "::1"}
            found.update(host_addresses())
            primary = default_route_address()
            if primary:
                found.add(primary)
            self._addresses = found
            self._at = now
        return self._addresses

    def is_local(self, address):
        address = (address or "").split("%")[0]
        if address.startswith("::ffff:"):
            address = address[7:]
        try:
            if ipaddress.ip_address(address).is_loopback:
                return True
        except ValueError:
            return False
        return address in self.get()
