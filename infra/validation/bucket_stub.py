"""Loopback S3 subset for synthetic ciphertext. Never record request headers."""

import hashlib
import re
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer


class BucketStub:
    def __init__(self):
        self.objects = {}
        self.calls = []
        self.suspended = False
        self.lose_reply = False
        self.corrupt = None
        self.after_put = None
        self.fail_delete = False

    @contextmanager
    def serve(self):
        store = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, code, body=b"", tag=None):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                if tag:
                    self.send_header("ETag", tag)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def dispatch(self):
                match = re.fullmatch(
                    r"/synthetic-bucket/([a-f0-9]{32})\.sealed",
                    self.path.partition("?")[0],
                )
                if not match or not self.headers.get("Authorization", "").startswith(
                    "AWS4-HMAC-SHA256 "
                ):
                    return self.respond(400)
                key = match[1]
                store.calls.append(self.command)
                if store.suspended:
                    return self.respond(403)
                if self.command == "PUT":
                    if self.headers.get("If-None-Match") != "*":
                        return self.respond(400)
                    if key in store.objects:
                        return self.respond(412)
                    size = int(self.headers["Content-Length"])
                    if size > 20_000_048:
                        return self.respond(400)
                    store.objects[key] = self.rfile.read(size)
                    if store.after_put:
                        store.after_put()
                    if store.lose_reply:
                        self.close_connection = True
                        return
                    return self.respond(200)
                if key not in store.objects:
                    return self.respond(404, b"<Error><Code>NoSuchKey</Code></Error>")
                payload = store.objects[key]
                tag = '"' + hashlib.sha256(payload).hexdigest() + '"'
                if self.command == "GET":
                    body = store.corrupt(payload) if store.corrupt else payload
                    return self.respond(200, body, tag)
                if store.fail_delete:
                    return self.respond(503)
                if self.headers.get("If-Match") != tag:
                    return self.respond(412)
                del store.objects[key]
                return self.respond(204)

            do_PUT = do_GET = do_DELETE = dispatch

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            try:
                yield server.server_port
            finally:
                server.shutdown()
                thread.join()
