"""HTTP transport shared by local control clients."""
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request_path(identity):
    encoded = quote(identity, safe="")
    if "/" in identity or identity in (".", ".."):
        return "requests?identity=" + encoded
    return "requests/" + encoded


def open_control(instance, path, *, method="GET", body=None, timeout=8):
    request = Request(f"http://127.0.0.1:{int(instance['controlPort'])}/v1/{path}", data=body,
                      headers={"Authorization": "Bearer " + instance["token"], "Content-Type": "application/json"},
                      method=method)
    return build_opener(ProxyHandler({}), LocalOnly()).open(request, timeout=timeout)
