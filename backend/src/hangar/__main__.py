"""``python -m hangar`` — the one launcher, binding exactly ``HANGAR_HOST:HANGAR_PORT``.

The startup gate (:func:`hangar.config.validate_startup`) decides whether a bind is safe
from ``HANGAR_HOST``. Starting uvicorn with its own ``--host`` let the socket and the gate
disagree (the image bound 0.0.0.0 while the gate checked the 127.0.0.1 default). Launching
through here makes them the same value (spec 003 FR-005).
"""

from __future__ import annotations

from typing import Any

import uvicorn

from hangar.config import get_settings


def server_options() -> dict[str, Any]:
    """The uvicorn options, derived only from settings (unit-tested).

    ``proxy_headers`` is off on purpose: uvicorn's handling rewrites the connection's client
    address in place before the app runs, which would hide the direct peer the forward-auth
    trust check must see. The app applies ``HANGAR_FORWARDED_ALLOW_IPS`` itself, after
    recording that peer (``hangar.auth.client_address.ClientAddressMiddleware``).
    """
    settings = get_settings()
    return {"host": settings.host, "port": settings.port, "proxy_headers": False}


def main() -> None:
    uvicorn.run("hangar.main:app", **server_options())


if __name__ == "__main__":
    main()
