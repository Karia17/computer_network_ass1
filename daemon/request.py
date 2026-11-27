#
# Copyright (C) 2026 pdnguyen of HCMC University of Technology VNU-HCM.
# All rights reserved.
# This file is part of the CO3093/CO3094 course.
#
# StreapRous release
#
# The authors hereby grant to Licensee personal permission to use
# and modify the Licensed Source Code for the sole purpose of studying
# while attending the course
#

"""
daemon.request
~~~~~~~~~~~~~~~~~

This module provides a Request object to manage and persist 
request settings (cookies, auth, proxies).
"""

import json as jsonlib
from urllib.parse import urlencode
from .dictionary import CaseInsensitiveDict
import secrets
import base64
import binascii

class Request():
    """The fully mutable "class" `Request <Request>` object,
    containing the exact bytes that will be sent to the server.

    Instances are generated from a "class" `Request <Request>` object, and
    should not be instantiated manually; doing so may produce undesirable
    effects.

    Usage::

      >>> import deamon.request
      >>> req = request.Request()
      ## Incoming message obtain aka. incoming_msg
      >>> r = req.prepare(incoming_msg)
      >>> r
      <Request>
    """
    __attrs__ = [
        "method",
        "url",
        "headers",
        "body",
        "_raw_headers",
        "_raw_body",
        "reason",
        "cookies",
        "routes",
        "hook",
    ]

    def __init__(self):
        #: HTTP verb to send to the server.
        self.method = None
        #: HTTP URL to send the request to.
        self.url = None
        #: dictionary of HTTP headers.
        self.headers = None
        #: HTTP path
        self.path = None        
        # The cookies set used to create Cookie header
        self.cookies = None
        #: request body to send to the server.
        self.body = None
        # The raw header
        self._raw_headers = None
        #: The raw body
        self._raw_body = None
        #: Routes
        self.routes = {}
        #: Hook point for routed mapped-path
        self.hook = None
        self.version = None
        self.query = ''
        self.auth = None

    def extract_request_line(self, request):
        try:
            lines = request.splitlines()
            first_line = lines[0]
            method, path, version = first_line.split()

            if path == '/':
                path = '/index.html'
        except Exception:
            return None, None, None

        return method, path, version
             
    def prepare_headers(self, request):
        """Prepares the given HTTP headers."""
        lines = request.split('\r\n')
        headers = CaseInsensitiveDict()
        for line in lines[1:]:
            if ':' in line:
                key, val = line.split(':', 1)
                key = key.strip()
                val = val.strip()
                headers[key] = val
        return headers

    def fetch_headers_body(self, request):
        """Prepares the given HTTP headers."""
        # Split request into header section and body section
        parts = request.split("\r\n\r\n", 1)  # split once at blank line

        _headers = parts[0]
        _body = parts[1] if len(parts) > 1 else ""
        return _headers, _body

    def prepare(self, request, routes=None):
        """Prepares the entire request with the given parameters."""

        # Prepare the request line from the request header
        print("[Request] prepare request missg {}".format(request))
        self.method, self.path, self.version = self.extract_request_line(request)
        if self.path and '?' in self.path:
            self.path, _, self.query = self.path.partition('?')
        else:
            self.query = ''
        print("[Request] {} path {} version {}".format(self.method, self.path, self.version))

        #
        # TODO:  Parse headers and body 
        # with self.fetch_headers_body(request)
        # and self.prepare_headers(self._raw_headers)
        #
        # self._raw_headers = ... 
        # self._raw_body =...
        # self.headers = ...
        
        self._raw_headers, self._raw_body = self.fetch_headers_body(request)
        self.headers = self.prepare_headers(self._raw_headers)
        self.body = self._raw_body
        print("[Request] Parsed headers: {}".format(self.headers))

        #
        # @bksysnet Preapring the webapp hook with StreapRous instance
        # The default behaviour with HTTP server is empty routed
        #
        # TODO manage the webapp hook in this mounting point
        #
        
        #if routes is not None and not routes == {}:
        #  self.routes = routes
        self.routes = routes if routes is not None else {}
        print("[Request] Routing METHOD {} path {}".format(self.method, self.path))
        self.hook = self.routes.get((self.method, self.path))
        print("[Request] Hook has request {}".format(request))
            #
            # self.hook manipulation goes here
            # ...
            #
        self.cookies = {}

        cookies_header = self.headers.get('cookie', '')
        #
        #  TODO: implement the cookie function here
        #        by parsing the header            #
        #

        if cookies_header:
            for item in cookies_header.split(';'):
                if '=' in item:
                    k, v = item.strip().split('=', 1)
                    k = k.strip()

                    if k:
                        self.cookies[k] = v

        self.auth = None
        authorization = self.headers.get('Authorization')

        if authorization:
            try:
                self.prepare_auth(authorization)
            except ValueError:
                self.auth = None

        return None

    def prepare_body(self, data, files, json=None):

        if self.headers is None:
            self.headers = CaseInsensitiveDict()

        body = None

        # Case A: JSON Body
        if json is not None:
            if files:
                raise ValueError(
                    "Cannot combine JSON with file upload"
                )

            body = jsonlib.dumps(json).encode("utf-8")

            self.headers["Content-Type"] = (
                "application/json"
            )

        # Case B: Multipart File Upload
        elif files:
            if not isinstance(files, dict):
                raise TypeError("Files must be a dictionary")

            boundary = secrets.token_hex(16)
            parts = []

            # Add normal form fields
            if data is not None:
                if not isinstance(data, dict):
                    raise TypeError(
                        "Multipart form data must be a dictionary"
                    )

                for key, value in data.items():
                    key = str(key)

                    if (
                        not key
                        or any(c in key for c in '\r\n"')
                    ):
                        raise ValueError(
                            "Invalid form field name"
                        )

                    part = (
                        f"--{boundary}\r\n"
                        f'Content-Disposition: form-data; '
                        f'name="{key}"\r\n'
                        f"\r\n"
                        f"{value}\r\n"
                    )

                    parts.append(part.encode("utf-8"))

            # Add uploaded files
            for field_name, file_info in files.items():

                # Expected:
                # ("hello.txt", b"Hello", "text/plain")
                if (
                    not isinstance(file_info, tuple)
                    or len(file_info) != 3
                ):
                    raise ValueError(
                        "Each file must be a tuple of "
                        "(filename, content, content_type)"
                    )

                filename, file_content, content_type = (
                    file_info
                )

                if not all(
                    isinstance(value, str)
                    for value in (
                        field_name,
                        filename,
                        content_type
                    )
                ):
                    raise TypeError(
                        "Multipart metadata must be strings"
                    )

                if any(
                    not value
                    or any(c in value for c in '\r\n"')
                    for value in (
                        field_name,
                        filename,
                        content_type
                    )
                ):
                    raise ValueError(
                        "Invalid multipart metadata"
                    )

                if not isinstance(file_content, bytes):
                    raise TypeError(
                        "File content must be bytes"
                    )

                header = (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; '
                    f'name="{field_name}"; '
                    f'filename="{filename}"\r\n'
                    f"Content-Type: {content_type}\r\n"
                    f"\r\n"
                ).encode("utf-8")

                parts.append(header)
                parts.append(file_content)
                parts.append(b"\r\n")

            # Closing boundary
            parts.append(
                f"--{boundary}--\r\n".encode("utf-8")
            )

            body = b"".join(parts)

            self.headers["Content-Type"] = (
                f"multipart/form-data; boundary={boundary}"
            )

        # Case C: Form, String or Bytes
        elif data is not None:

            if isinstance(data, dict):
                body = urlencode(data).encode("utf-8")

                self.headers["Content-Type"] = (
                    "application/x-www-form-urlencoded"
                )

            elif isinstance(data, str):
                body = data.encode("utf-8")

            elif isinstance(data, bytes):
                body = data

            else:
                raise TypeError(
                    "Unsupported body type"
                )

        self.body = body

        self.prepare_content_length(self.body)
        #
        # TODO prepare the request authentication
        #
	# self.auth = ...
        return None


    def prepare_content_length(self, body):
        if self.headers is None:
            self.headers = CaseInsensitiveDict()
        if body is None:
            self.headers["Content-Length"] = "0"
        elif isinstance(body, str):
            self.headers["Content-Length"] = str(len(body.encode('utf-8')))
        elif isinstance(body, (bytes, bytearray)):
            self.headers["Content-Length"] = str(len(body))
        else:
            self.headers["Content-Length"] = str(len(str(body)))
        #
        # TODO prepare the request authentication
        #
	# self.auth = ...
        return None


    def prepare_auth(self, auth, url=""):
        #
        # TODO prepare the request authentication
        #
	# self.auth = ...
        if self.headers is None:
            self.headers = CaseInsensitiveDict()
        if isinstance(auth,tuple):
            if len(auth) != 2:
                raise ValueError( "Auth must contain username and password" )
            
            username, password = auth

            if not isinstance(username, str):
                raise TypeError("Username must be a string")

            if not isinstance(password, str):
                raise TypeError("Password must be a string")

            if ":" in username:
                raise ValueError(
                    "Username cannot contain ':'"
                )

            credentials = f"{username}:{password}"   

            encoded = base64.b64encode(
                credentials.encode("utf-8")
            ).decode("ascii")

            header = "Basic " + encoded
            self.headers["Authorization"] = header
            self.auth = (username,password)

            return header
        if isinstance(auth, str):
            scheme, separator, encoded = auth.partition(" ")

            if not separator or scheme.lower() != "basic":
                raise ValueError("Unsupported auth scheme")

            decoded_bytes = base64.b64decode(
                    encoded.strip(),
                    validate=True
            )
            credentials = decoded_bytes.decode(
                    "utf-8"
                )

            username, password = credentials.split(":", 1)
            self.auth = (username, password)

            return self.auth

        raise TypeError("Invalid auth type")

    def prepare_cookies(self, cookies):

        if self.headers is None:
            self.headers = CaseInsensitiveDict()

        if isinstance(cookies, dict):

            pairs = []

            for key, value in cookies.items():
                key = str(key)
                value = str(value)

                if (
                    not key
                    or any(c in key for c in " \t\r\n;=")
                    or any(c in value for c in "\r\n;")
                ):
                    raise ValueError(
                        "Invalid Cookie name or value"
                    )

                pairs.append(f"{key}={value}")

            cookie_header = "; ".join(pairs)

        elif isinstance(cookies, str):
            cookie_header = cookies

        else:
            raise TypeError(
                "Cookies must be a dictionary or string"
            )

        if "\r" in cookie_header or "\n" in cookie_header:
            raise ValueError(
                "Invalid Cookie header"
            )

        self.headers["Cookie"] = cookie_header

        return None
