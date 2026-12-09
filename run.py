"""Local entry point.  `python run.py` serves on http://0.0.0.0:8000 via waitress.

If PUBLIC_BASE_URL isn't set, the machine's LAN address is used so QR codes
work for phones on the same Wi-Fi straight away (the usual venue setup).
"""
import os
import socket

from waitress import serve

from app import create_app


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packets sent; just picks the outbound interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    if os.environ.get("PUBLIC_BASE_URL"):
        base = os.environ["PUBLIC_BASE_URL"]
    elif os.environ.get("HOSTED"):
        base = "(the request's own host)"  # links come from the proxied Host header
    else:
        base = os.environ["PUBLIC_BASE_URL"] = f"http://{lan_ip()}:{port}"
    print(f"Courtside listening on port {port}; links use {base}")
    serve(create_app(), host="0.0.0.0", port=port, threads=8)
