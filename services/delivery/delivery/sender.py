"""A single HTTP attempt.

Uses libcurl with the same options as hc.lib.curl in the monolith, so that receivers
see the same requests: redirects, User-Agent, header encoding, private IP blocking.

"""

from __future__ import annotations

import ipaddress
import socket
from io import BytesIO

import pycurl

ERRORS: dict[object, str] = {
    pycurl.E_OPERATION_TIMEDOUT: "Connection timed out",
    pycurl.E_COULDNT_RESOLVE_HOST: "Could not resolve host",
    pycurl.E_COULDNT_CONNECT: "Connection failed",
    pycurl.E_TOO_MANY_REDIRECTS: "Too many redirects",
    pycurl.E_SSL_CONNECT_ERROR: "TLS handshake failed",
    pycurl.E_PEER_FAILED_VERIFICATION: "TLS handshake failed",
}


class SendError(Exception):
    pass


def send(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    *,
    timeout: int,
    allow_private_ips: bool,
) -> tuple[int, bytes]:
    rejected = []

    def opensocket(purpose: int, address) -> socket.socket | int:  # type: ignore
        family, socktype, protocol, sockaddr = address
        # This runs after DNS resolution and on every redirect, so a public
        # hostname that points to an internal address is blocked too.
        if not allow_private_ips and ipaddress.ip_address(sockaddr[0]).is_private:
            rejected.append(sockaddr[0])
            return pycurl.SOCKET_BAD
        return socket.socket(family, socktype, protocol)

    if not any(k.lower() == "user-agent" for k in headers):
        headers = {**headers, "User-Agent": "healthchecks.io"}

    buffer = BytesIO()
    c = pycurl.Curl()
    c.setopt(pycurl.NOSIGNAL, 1)
    c.setopt(pycurl.PROTOCOLS, pycurl.PROTO_HTTP | pycurl.PROTO_HTTPS)
    c.setopt(pycurl.OPENSOCKETFUNCTION, opensocket)
    c.setopt(pycurl.FOLLOWLOCATION, True)
    c.setopt(pycurl.MAXREDIRS, 3)
    c.setopt(pycurl.TIMEOUT, timeout)
    c.setopt(pycurl.URL, url.encode())
    c.setopt(
        pycurl.HTTPHEADER,
        [k.encode() + b":" + v.encode("latin-1") for k, v in headers.items()],
    )
    if method in ("post", "put"):
        if body is not None:
            c.setopt(pycurl.UPLOAD, 1)
            c.setopt(pycurl.INFILESIZE, len(body))
            c.setopt(pycurl.READDATA, BytesIO(body))
        c.setopt(pycurl.CUSTOMREQUEST, method.upper())
    c.setopt(pycurl.WRITEDATA, buffer)

    try:
        c.perform()
        return c.getinfo(pycurl.RESPONSE_CODE), buffer.getvalue()
    except pycurl.error as e:
        if rejected:
            raise SendError("Connections to private IP addresses are not allowed")
        code = e.args[0]
        raise SendError(ERRORS.get(code, f"HTTP request failed, code: {code}"))
    finally:
        c.close()
