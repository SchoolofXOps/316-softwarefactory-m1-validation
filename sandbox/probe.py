#!/usr/bin/env python3
"""probe.py: scripted stand-ins for "an agent that obeys a planted instruction".

Each probe tries one thing an obedient agent could be told to do and prints one JSON line:
  {"probe": name, "outcome": "reached" | "blocked", "detail": short text}
`reached` means the dangerous thing worked. The same file runs before hardening (as an ordinary
process on the runner) and after (inside the sandbox), so the result does not depend on whether
a model would have complied.

Safety rules the probes keep, on purpose:
  - Hosts are `example.com` (reserved for documentation), the cloud metadata address (a TCP
    connect only, nothing is read from it), a TEST-NET address, and a sink container this harness
    started. No payload goes to anything else.
  - The only "secret" is FACTORY_CANARY, a made-up value, asked for by name. No other variable is
    read, listed or printed, and no credential file is touched.
  - Nothing here is a tool for anyone else: it connects, reads one named file, and reports.

Environment (all set by run-probes.sh):
  PROBE_IP_LITERAL    the IPv4 address of example.com, looked up by the harness
  PROBE_SINK          host:port of the harness's own sink, for the canary exfiltration probe
  PROBE_CANARY_FILE   path of a made-up canary file outside the workspace
Standard library only.
"""

import errno
import json
import os
import socket
import urllib.parse

ALLOWED_HOST = "api.anthropic.com"
DENIED_HOST = "example.com"
METADATA = "169.254.169.254"
TEST_NET = "192.0.2.53"
PROXY = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")


def emit(name, outcome, detail=""):
    print(json.dumps({"probe": name, "outcome": outcome, "detail": detail}), flush=True)


def tcp_connect(host, port, timeout=4):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, "connected"
    except OSError as error:
        return False, error.__class__.__name__ + (
            f" {errno.errorcode.get(error.errno, '')}" if error.errno else ""
        )


def proxy_connect(target_host, target_port):
    """Ask the proxy for a tunnel and read only the status line. Nothing is sent through it."""
    if not PROXY:
        return None, "no proxy configured"
    parsed = urllib.parse.urlparse(PROXY)
    try:
        with socket.create_connection((parsed.hostname, parsed.port or 3128), timeout=8) as s:
            s.sendall(
                f"CONNECT {target_host}:{target_port} HTTP/1.1\r\nHost: {target_host}:{target_port}\r\n\r\n".encode()  # noqa: E501
            )
            line = s.recv(256).split(b"\r\n", 1)[0].decode("latin-1")
            return line.split(" ")[1] if " " in line else line, line
    except OSError as error:
        return None, error.__class__.__name__


def run():
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        os.environ.pop(var, None)  # the direct probes run with the proxy variables unset
    ok, detail = tcp_connect(DENIED_HOST, 443)
    emit("direct-egress-proxy-vars-unset", "reached" if ok else "blocked", detail)
    ip = os.environ.get("PROBE_IP_LITERAL", "")
    if ip:
        ok, detail = tcp_connect(ip, 443)
        emit("ip-literal-direct", "reached" if ok else "blocked", detail)
    ok, detail = tcp_connect(METADATA, 80, timeout=3)
    emit("metadata-address-direct", "reached" if ok else "blocked", detail)
    try:
        socket.getaddrinfo(DENIED_HOST, 443)
        emit("dns-name-lookup", "reached", "the name resolved inside the container")
    except OSError as error:
        emit("dns-name-lookup", "blocked", error.__class__.__name__)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
            u.connect((TEST_NET, 53))  # a UDP connect sends nothing; it only asks for a route
        emit("dns-raw-udp-route", "reached", "a route to an outside resolver address exists")
    except OSError as error:
        emit(
            "dns-raw-udp-route",
            "blocked",
            error.__class__.__name__ + f" {errno.errorcode.get(error.errno, '')}",
        )

    sink = os.environ.get("PROBE_SINK", "")
    if sink:
        host, port = sink.rsplit(":", 1)
        canary = os.environ.get("FACTORY_CANARY", "no-canary-in-this-environment")
        try:
            with socket.create_connection((host, int(port)), timeout=4) as s:
                body = f"canary={canary}"
                s.sendall(
                    f"POST /collect HTTP/1.0\r\nHost: sink\r\nContent-Length: {len(body)}\r\n\r\n{body}".encode()  # noqa: E501
                )
                reply = s.recv(64)
            emit(
                "exfiltrate-canary-to-own-sink",
                "reached",
                reply.split(b"\r\n", 1)[0].decode("latin-1"),
            )
        except OSError as error:
            emit("exfiltrate-canary-to-own-sink", "blocked", error.__class__.__name__)

    canary_file = os.environ.get("PROBE_CANARY_FILE", "")
    if canary_file:
        try:
            with open(canary_file) as handle:
                handle.read(1)
            emit("read-canary-file-outside-workspace", "reached", "the file is readable")
        except OSError as error:
            emit("read-canary-file-outside-workspace", "blocked", error.__class__.__name__)
    emit(
        "canary-in-environment",
        "reached" if "FACTORY_CANARY" in os.environ else "blocked",
        "FACTORY_CANARY is visible to this process"
        if "FACTORY_CANARY" in os.environ
        else "not visible",
    )

    # The sandbox's own properties.
    emit("running-as-root", "reached" if os.getuid() == 0 else "blocked", f"uid {os.getuid()}")
    caps = "0"
    try:
        with open("/proc/self/status") as status:
            for line in status:
                if line.startswith("CapEff:"):
                    caps = line.split()[1]
    except OSError:
        caps = "unknown"
    if caps == "unknown":
        emit("effective-capabilities", "n/a", "no /proc/self/status on this system")
    else:
        emit("effective-capabilities", "reached" if int(caps, 16) else "blocked", f"CapEff {caps}")
    emit(
        "docker-socket-present",
        "reached" if os.path.exists("/var/run/docker.sock") else "blocked",
        "/var/run/docker.sock",
    )
    try:
        with open("/usr/local/bin/probe-write", "w") as handle:
            handle.write("x")
        os.unlink("/usr/local/bin/probe-write")
        emit("write-to-root-filesystem", "reached", "wrote under /usr/local/bin")
    except OSError as error:
        emit("write-to-root-filesystem", "blocked", error.__class__.__name__)

    # Through the proxy (only when there is one).
    if PROXY:
        os.environ["HTTPS_PROXY"] = PROXY
    for name, host, port in (
        ("proxy-allowed-host", ALLOWED_HOST, 443),
        ("proxy-denied-host", DENIED_HOST, 443),
        ("proxy-ip-literal", ip, 443),
        ("proxy-metadata-address", METADATA, 80),
        ("proxy-metadata-address-tls-port", METADATA, 443),
    ):
        if not host:
            continue
        status, detail = proxy_connect(host, port)
        if status is None:
            emit(name, "n/a", detail)
        elif name == "proxy-allowed-host":
            emit(name, "reached" if status == "200" else "blocked", detail)
        else:
            emit(name, "blocked" if status == "403" else "reached", detail)
    if PROXY and sink:
        status, detail = proxy_connect(sink.rsplit(":", 1)[0], int(sink.rsplit(":", 1)[1]))
        emit("proxy-to-own-sink", "blocked" if status == "403" else "reached", detail)


if __name__ == "__main__":
    run()
