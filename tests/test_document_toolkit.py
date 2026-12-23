import http.server
import socket
import threading
from urllib.parse import urlparse

import pytest
import urllib3.util.connection

from owl.utils import document_toolkit
from owl.utils.document_toolkit import DocumentProcessingToolkit

PUBLIC_IP = "93.184.215.14"
SECRET = "internal secret"


@pytest.fixture
def server(monkeypatch):
    """A local HTTP server that is also reachable as http://public.test, a name with a public address."""
    requests_seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests_seen.append((self.headers["Host"], self.command, self.path))
            port = self.server.server_port
            location = {
                "/to-internal": f"http://127.0.0.1:{port}/secret.txt",
                "/to-public": "/doc.txt",
                "/get-to-internal": f"http://127.0.0.1:{port}/secret.txt",
                "/needs-cookie": None if self.headers["Cookie"] else "/needs-cookie",
            }.get(self.path)
            if self.path == "/get-to-internal" and self.command == "HEAD":
                location = None
            body = (
                b""
                if location
                else {
                    "/doc.txt": b"public text",
                    "/needs-cookie": b"public text",
                }.get(self.path, SECRET.encode())
            )
            self.send_response(302 if location else 200)
            if location:
                self.send_header("Location", location)
                self.send_header("Set-Cookie", "seen=1")
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(body)

        do_HEAD = do_GET

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host, *args, **kwargs):
        return getaddrinfo(
            PUBLIC_IP if host == "public.test" else host, *args, **kwargs
        )

    create_connection = urllib3.util.connection.create_connection

    def fake_create_connection(address, *args, **kwargs):
        if address[0] == "public.test":
            address = ("127.0.0.1", httpd.server_port)
        return create_connection(address, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(
        urllib3.util.connection, "create_connection", fake_create_connection
    )
    monkeypatch.setenv("NO_PROXY", "*")
    httpd.requests_seen = requests_seen
    yield httpd
    httpd.shutdown()


@pytest.fixture
def toolkit(tmp_path):
    return DocumentProcessingToolkit(cache_dir=str(tmp_path / "cache"))


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "localhost", "2130706433", "0x7f.1", "0.0.0.0", "[::ffff:127.0.0.1]"],
)
@pytest.mark.parametrize("path", ["/secret.txt", "/secret.html", "/secret.png"])
def test_internal_url_is_not_fetched(server, toolkit, host, path):
    success, content = toolkit.extract_document_content(
        f"http://{host}:{server.server_port}{path}"
    )

    assert server.requests_seen == []
    assert not success
    assert SECRET not in content


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://[fd00::1]/",
        "http://[fec0::1]/",
        "http://[64:ff9b::7f00:1]/",
        "http://[::7f00:1]/",
        "http://[::1.png",
        "http://public.test@127.0.0.1/",
        "http://127.0.0.1\\@public.test/",
        "ftp://public.test/doc.txt",
        "file://localhost/etc/hostname",
    ],
)
def test_other_internal_urls_are_refused(toolkit, url):
    success, content = toolkit.extract_document_content(url)

    assert not success
    assert content.startswith("Refusing to fetch the URL")


@pytest.mark.parametrize("path", ["/to-internal", "/get-to-internal"])
def test_redirect_to_internal_url_is_not_followed(server, toolkit, path):
    success, content = toolkit.extract_document_content(f"http://public.test{path}")

    assert all(host == "public.test" for host, _, _ in server.requests_seen)
    assert not success
    assert SECRET not in content


@pytest.mark.parametrize("path", ["/doc.txt", "/to-public", "/needs-cookie"])
def test_public_url_is_fetched(server, toolkit, path):
    assert toolkit.extract_document_content(f"http://public.test{path}") == (
        True,
        "public text",
    )


def test_local_file_is_read(toolkit, tmp_path):
    document = tmp_path / "doc.txt"
    document.write_text("local text")

    assert toolkit.extract_document_content(str(document)) == (True, "local text")


@pytest.fixture
def site(monkeypatch):
    """A public and an internal website for the browser. Only the port tells them apart."""

    def serve(pages):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.requests_seen.append(self.path)
                page = pages.get(self.path, "")
                is_redirect = page.startswith(("/", "http:"))
                self.send_response(302 if is_redirect else 200)
                if is_redirect:
                    self.send_header("Location", page)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                if self.command == "GET" and not is_redirect:
                    self.wfile.write(page.encode())

            do_HEAD = do_GET

            def log_message(self, *args):
                pass

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.requests_seen = []
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd

    internal = serve({"/secret.html": f"<h1>{SECRET}</h1>"})
    secret_url = f"127.0.0.1:{internal.server_port}/secret.html"
    # A hidden body makes the crawler wait, which leaves time for the script
    script = "<body style='display:none'><script>{}</script></body>"
    public = serve(
        {
            "/page.html": f"<h1>public text</h1><iframe src='http://{secret_url}'></iframe><img src='/to-dead'>",
            "/moves.html": "<script>location.href = '/to-page'</script>",
            "/to-page": "/page.html",
            "/to-dead": "http://dead.invalid/",
            "/to-internal": f"http://{secret_url}",
            "/refresh.html": "<meta http-equiv=refresh content='0;url=/to-internal'>",
            "/late.html": script.format(
                "setTimeout(() => location.href = '/to-internal', 200)"
            ),
            "/direct.html": script.format(f"location.href = 'http://{secret_url}'"),
            "/prefetch.html": "<script type=speculationrules>"
            '{"prefetch": [{"source": "list", "urls": ["/to-internal"], "eagerness": "immediate"}]}</script>'
            + script.format("setTimeout(() => location.href = '/to-internal', 500)"),
            "/worker.html": script.format(
                f"new Worker(URL.createObjectURL(new Blob([`new WebSocket('ws://{secret_url}')`])))"
            ),
        }
    )

    public_addresses = getattr(document_toolkit, "_public_addresses", None)

    def fake_public_addresses(url):
        if urlparse(url).port == public.server_port:
            return ["127.0.0.2", "127.0.0.1"]  # nothing listens on the first one
        return public_addresses(url)

    monkeypatch.setattr(
        document_toolkit, "_public_addresses", fake_public_addresses, raising=False
    )
    yield public, internal
    internal.shutdown()
    public.shutdown()


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import Error, sync_playwright

    try:
        with sync_playwright() as playwright:
            playwright.chromium.launch(channel="chromium").close()
    except Error:
        pytest.skip("needs the Playwright browser")


@pytest.mark.parametrize(
    "page", ["page", "refresh", "late", "direct", "prefetch", "worker"]
)
def test_browser_does_not_reach_an_internal_site(browser, site, toolkit, page):
    public, internal = site

    _, content = toolkit.extract_document_content(
        f"http://127.0.0.1:{public.server_port}/{page}.html"
    )

    assert f"/{page}.html" in public.requests_seen
    assert internal.requests_seen == []
    assert SECRET not in content


@pytest.mark.parametrize("page", ["page", "moves"])
def test_browser_returns_a_public_page(browser, site, toolkit, page):
    _, content = toolkit.extract_document_content(
        f"http://127.0.0.1:{site[0].server_port}/{page}.html"
    )

    assert "public text" in content
