"""
Mergin Media Sync - a tool to sync media files from Mergin projects to other storage backends

Copyright (C) 2021 Lutra Consulting

License: MIT

Small server which answers as Microsoft Graph and its sign-in do, for the few requests SharePoint driver needs.
It is strict where the documentation is: https://learn.microsoft.com/graph/api/driveitem-put-content
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading
from urllib.parse import parse_qs, quote, unquote

TENANT_ID = "11111111-2222-3333-4444-555555555555"
CLIENT_ID = "66666666-7777-8888-9999-000000000000"
CLIENT_SECRET = "not~a.real-secret"
SITE = "contoso.sharepoint.com:/sites/Field Surveys"
SITE_ID = "contoso.sharepoint.com,site,web"


class FakeGraph:
    def __init__(self):
        # by name of the library: content and type of files, and folders
        self.libraries = {"Documents": {}, "Photos": {}}
        self.types = {}
        self.folders = {"Documents": set(), "Photos": set()}
        self.tokens = []
        self.expires_in = 3599
        # answers to give instead of the real one: (part of the request line, status, headers)
        self.failures = []
        self.requests = []

        graph = self

        class Handler(BaseHTTPRequestHandler):
            def do(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                line = f"{self.command} {self.path}"
                graph.requests.append(line)
                headers = {}
                for failure in graph.failures:
                    if failure[0] in line:
                        graph.failures.remove(failure)
                        status, headers = failure[1:]
                        answer = _error("fails", "on purpose")
                        break
                else:
                    status, answer = graph.answer(
                        self.command, self.path, self.headers, body
                    )
                content = json.dumps(answer).encode() if answer is not None else b""
                self.send_response(status)
                self.send_header("Content-Length", str(len(content)))
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(content)

            do_GET = do_POST = do_PUT = do_DELETE = do

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()

    def settings(self):
        return {
            "SHAREPOINT__TENANT_ID": TENANT_ID,
            "SHAREPOINT__CLIENT_ID": CLIENT_ID,
            "SHAREPOINT__CLIENT_SECRET": CLIENT_SECRET,
            "SHAREPOINT__SITE_URL": "https://contoso.sharepoint.com/sites/Field%20Surveys",
            "SHAREPOINT__LOGIN_URL": self.url,
            "SHAREPOINT__GRAPH_URL": self.url,
        }

    def answer(self, method, path, headers, body):
        if method == "POST" and path.endswith("/oauth2/v2.0/token"):
            return self._sign_in(path, headers, body)
        if headers.get("Authorization") not in [
            f"Bearer {token}" for token in self.tokens
        ]:
            return 401, _error("InvalidAuthenticationToken", "Access token is invalid.")
        assert path.startswith("/v1.0/"), path
        path = unquote(path.removeprefix("/v1.0"))

        if path == f"/sites/{SITE}":
            return 200, {"id": SITE_ID}
        if path.startswith("/sites/") and SITE_ID not in path:
            return 404, _error("itemNotFound", "Requested site could not be found")
        if path == f"/sites/{SITE_ID}/drive":
            return 200, {"id": "b!Documents", "name": "Documents"}
        if path == f"/sites/{SITE_ID}/drives":
            next_page = f"{self.url}/v1.0/sites/{SITE_ID}/drives?$skiptoken=2"
            return 200, {
                "value": [{"id": "b!Documents", "name": "Documents"}],
                "@odata.nextLink": next_page,
            }
        if path == f"/sites/{SITE_ID}/drives?$skiptoken=2":
            return 200, {"value": [{"id": "b!Photos", "name": "Photos"}]}

        match = re.fullmatch(
            r"/drives/b!(\w+)/root(?::/(.+?))?(?::?/(content|children))?",
            path,
            re.DOTALL,
        )
        assert match, path
        library, item, action = match.groups()
        files, folders = self.libraries[library], self.folders[library]
        # names are kept as they were given first, but upper and lower case is the same
        item = self._existing(library, item)
        if method == "POST" and action == "children":
            data = json.loads(body)
            assert data["folder"] == {}
            folder = f"{item}/{data['name']}" if item else data["name"]
            folder = self._existing(library, folder)
            if item and item not in folders:
                return 404, _error("itemNotFound", "The resource could not be found.")
            if folder in folders:
                return 409, _error(
                    "nameAlreadyExists", "The specified item name already exists."
                )
            folders.add(folder)
            return 201, {"name": data["name"], "folder": {}}
        if method == "PUT" and action == "content":
            return self._store(library, item, body, headers.get("Content-Type"))
        if method == "GET" and not action and item in files:
            return 200, {"name": item.rsplit("/", 1)[-1], "size": len(files[item])}
        if method == "DELETE" and not action:
            self.folders[library] = {
                f for f in folders if f != item and not f.startswith(item + "/")
            }
            for name in [f for f in files if f.startswith(item + "/")]:
                del files[name]
            return 204, None
        return 404, _error("itemNotFound", "The resource could not be found.")

    def _existing(self, library, item):
        """The path as it is stored, folders which exist are found even if the last part is new"""
        known = {
            path.casefold(): path
            for path in [*self.folders[library], *self.libraries[library]]
        }
        path = ""
        for name in (item or "").split("/"):
            path = f"{path}/{name}" if path else name
            path = known.get(path.casefold(), path)
        return path or None

    def _sign_in(self, path, headers, body):
        assert headers["Content-Type"] == "application/x-www-form-urlencoded"
        form = {key: values[0] for key, values in parse_qs(body.decode()).items()}
        assert path == f"/{TENANT_ID}/oauth2/v2.0/token"
        assert form["grant_type"] == "client_credentials"
        assert form["scope"] == f"{self.url}/.default"
        if (form["client_id"], form["client_secret"]) != (CLIENT_ID, CLIENT_SECRET):
            return 401, {
                "error": "invalid_client",
                "error_description": "AADSTS7000215: Invalid client secret provided.",
            }
        self.tokens = [f"token-{len(self.requests)}"]
        return 200, {
            "token_type": "Bearer",
            "expires_in": self.expires_in,
            "access_token": self.tokens[0],
        }

    def _store(self, library, item, content, content_type):
        name = item.rsplit("/", 1)[-1]
        if re.search(r'["*:<>?|]', name) or name != name.strip():
            return 400, _error("invalidRequest", "The provided name is not valid.")
        # Graph may create missing folders, but it is not documented
        if "/" in item and item.rsplit("/", 1)[0] not in self.folders[library]:
            return 404, _error("itemNotFound", "The resource could not be found.")
        is_new = item not in self.libraries[library]
        self.libraries[library][item] = content
        self.types[item] = content_type
        site = "https://contoso.sharepoint.com/sites/Field%20Surveys"
        folder = {"Documents": "Shared Documents"}.get(library, library)
        return 201 if is_new else 200, {
            "name": name,
            "size": len(content),
            "webUrl": f"{site}/{quote(folder)}/{quote(item)}",
        }


def _error(code, message):
    return {"error": {"code": code, "message": message}}
