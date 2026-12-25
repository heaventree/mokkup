"""Local forward proxy that only connects to public internet addresses.

The screenshot browser and the page finder send all traffic through it, so a
submitted URL (or anything a page loads or redirects to) cannot reach this
server, the Docker network or cloud metadata. The address that was checked is
the address that is dialled, which also stops DNS rebinding.
"""
import asyncio, ipaddress, socket, threading
from urllib.parse import urlsplit
from . import config

_port = None
_lock = threading.Lock()


async def _resolve(host, port):
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not config.ALLOW_PRIVATE and (not ip.is_global or ip.is_multicast):
            raise PermissionError(host)
    return infos[0][4][0]


async def _pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()


async def _handle(reader, writer):
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
        line, _, rest = head.partition(b"\r\n")
        method, target, version = line.decode("latin1").split(" ", 2)
        if method == "CONNECT":
            host, _, port = target.rpartition(":")
            host, port = host.strip("[]"), int(port)
        else:
            u = urlsplit(target)
            host, port = u.hostname, u.port or 80
        if port not in (80, 443) and not config.ALLOW_PRIVATE:
            raise PermissionError(port)
        ip = await _resolve(host, port)
        r2, w2 = await asyncio.wait_for(asyncio.open_connection(ip, port), 15)
        if method == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        else:
            path = (u.path or "/") + (f"?{u.query}" if u.query else "")
            headers = [h for h in rest.split(b"\r\n") if h and not h.lower().startswith((b"proxy-", b"connection:"))]
            w2.write(f"{method} {path} {version}\r\n".encode("latin1")
                     + b"\r\n".join(headers + [b"Connection: close"]) + b"\r\n\r\n")
        await asyncio.gather(_pipe(reader, w2), _pipe(r2, writer))
    except Exception:
        try:
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        except Exception:
            pass
        writer.close()


def proxy_url() -> str:
    global _port
    with _lock:
        if _port is None:
            ready = threading.Event()

            def run():
                global _port

                async def main():
                    global _port
                    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
                    _port = server.sockets[0].getsockname()[1]
                    ready.set()
                    await server.serve_forever()

                asyncio.run(main())

            threading.Thread(target=run, daemon=True, name="guard-proxy").start()
            ready.wait(10)
    return f"http://127.0.0.1:{_port}"
