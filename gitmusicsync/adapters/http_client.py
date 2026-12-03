"""Send authenticated catalog and track requests to a visible Tailscale peer."""

from contextlib import contextmanager
from http.client import HTTPException
import json
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .config import checked_port
from .tailscale import checked_tailscale_ip, connected_status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RemoteLibrary:
    def __init__(self, settings):
        host = checked_tailscale_ip(settings["host"])
        status = connected_status()
        if not any(host in peer.get("TailscaleIPs", []) and peer.get("InNetworkMap")
                   for peer in (status.get("Peer") or {}).values()):
            raise ValueError("The host address is not a visible Tailscale peer")
        self.url = f"http://{host}:{checked_port(settings['port'])}"
        # The bearer token is valid only for this peer. Disable redirects and
        # environment-configured proxies before attaching the Authorization header.
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.headers = {"Authorization": f"Bearer {settings['token']}"}

    def _get(self, route, timeout):
        return self.opener.open(Request(self.url + route, headers=self.headers), timeout=timeout)

    def read_manifest(self, source, mode, saved):
        route = f"/manifest/{source}/{mode}"
        if saved:
            route += f"/{saved[0]}/{saved[1]}"
        with self._get(route, timeout=1800) as response:
            return json.load(response)

    @contextmanager
    def open_track(self, source, name, sha):
        try:
            with self._get(f"/files/{source}/{sha}/{quote(name)}", timeout=60) as response:
                yield response
        except HTTPException as error:
            raise OSError(str(error)) from error
