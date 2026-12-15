"""Exercise the IPv6 policy in a disposable Linux network namespace.

Run as root through ``unshare --net`` in a local test VM. Refuses the VM's
initial network namespace. Uses only Python's standard library and iproute2.
"""

import errno
import json
import os
import socket
import subprocess
import sys
from pathlib import Path


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def value(interface):
    return Path(f"/proc/sys/net/ipv6/conf/{interface}/disable_ipv6").read_text().strip()


def exchange(listener, address):
    with socket.create_connection(
        (address, listener.getsockname()[1]), timeout=2
    ) as client:
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(2)
            client.sendall(b"nestswipe")
            assert connection.recv(9) == b"nestswipe"


def main():
    if sys.platform != "linux" or os.geteuid() != 0:
        raise SystemExit("Run as root inside an isolated Linux network namespace")
    if os.readlink("/proc/self/ns/net") == os.readlink("/proc/1/ns/net"):
        raise SystemExit("Refusing the initial network namespace; use unshare --net")

    policy = Path(__file__).with_name("99-nestswipe-ipv6.conf")
    run("sysctl", "-w", "net.ipv6.conf.all.disable_ipv6=0")
    run("ip", "link", "set", "lo", "up")
    run("ip", "link", "add", "securitytest0", "type", "dummy")
    run("ip", "link", "set", "securitytest0", "up")
    run("ip", "address", "add", "192.0.2.1/24", "dev", "securitytest0")
    run("ip", "-6", "address", "add", "2001:db8::1/64", "dev", "securitytest0", "nodad")

    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        listener.settimeout(2)
        listener.bind(("::", 0))
        listener.listen(4)
        exchange(listener, "192.0.2.1")
        exchange(listener, "2001:db8::1")

        with socket.create_connection(
            ("192.0.2.1", listener.getsockname()[1]), timeout=2
        ) as existing:
            accepted, _ = listener.accept()
            with accepted:
                accepted.settimeout(2)
                for _ in range(2):
                    run("sysctl", "--load", str(policy))
                    assert value("default") == "1"
                    assert value("securitytest0") == "1"
                    assert value("lo") == "0"
                    assert not any(
                        address["family"] == "inet6"
                        for interface in json.loads(
                            run(
                                "ip",
                                "-6",
                                "-j",
                                "address",
                                "show",
                                "dev",
                                "securitytest0",
                            )
                        )
                        for address in interface["addr_info"]
                    )
                    existing.sendall(b"ok")
                    assert accepted.recv(2) == b"ok"
                    exchange(listener, "192.0.2.1")
                    exchange(listener, "::1")
                    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
                        try:
                            probe.bind(("2001:db8::1", 0))
                        except OSError as error:
                            assert error.errno == errno.EADDRNOTAVAIL
                        else:
                            raise AssertionError(
                                "Disabled interface retained IPv6 address"
                            )

    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as replacement:
        replacement.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        replacement.settimeout(2)
        replacement.bind(("::", 0))
        replacement.listen(4)
        exchange(replacement, "192.0.2.1")
        exchange(replacement, "::1")

    run("ip", "link", "add", "securitytest1", "type", "dummy")
    assert value("securitytest1") == "1"
    run("sysctl", "-w", "net.ipv6.conf.all.disable_ipv6=0")
    assert all(
        value(interface) == "0"
        for interface in ("default", "lo", "securitytest0", "securitytest1")
    )
    print(
        "PASS: existing and new IPv4 dual-stack sockets; established IPv4 connection; IPv6 loopback; disabled non-loopback IPv6; new interface inheritance; repeat application; rollback"
    )


if __name__ == "__main__":
    main()
