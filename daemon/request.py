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
from .dictionary import CaseInsensitiveDict
import json as jsonlib
from urllib.parse import urlencode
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
        "_raw_headers",
        "_raw_body",
        "reason",
        "cookies",
        "body",
        "routes",
        "hook",
    ]

    def __init__(self):
        #: HTTP verb to send to the server.
        self.method = None
        #: HTTP URL to send the request to.
        self.url = None
        #: dictionary of HTTP headers.
        self.headers = CaseInsensitiveDict()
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
        headers = {}
        for line in lines[1:]:
            if ': ' in line:
                key, val = line.split(': ', 1)
                headers[key.lower()] = val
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
        #DO
        self.method, raw_path, self.version = self.extract_request_line(request)
        if raw_path:
            self.path, _, self.query = raw_path.partition('?')
        else:
            self.path, self.query = None, ''
        # end DO
        print("[Request] {} path {} version {}".format(self.method, self.path, self.version))

        #
        # TODO:  Parse headers and body 
        # with self.fetch_headers_body(request)
        # and self.prepare_headers(self._raw_headers)
        # todo implement
        self._raw_headers, self._raw_body = self.fetch_headers_body(request) 
        self.headers = self.prepare_headers(self._raw_headers)  
        self.prepare_body(self._raw_body, files=None, json=None)
        # end implement
        #self.prepare_headers(self._raw_headers)
        print("[Request] Parsed headers: {}".format(self.headers))

        #
        # @bksysnet Preapring the webapp hook with StreapRous instance
        # The default behaviour with HTTP server is empty routed
        #
        # TODO manage the webapp hook in this mounting point
        #
        # implement todo
        if not (routes == {} or routes is None):  #DO: if not routes == {}: 
            self.routes = routes #DO
            if self.routes:
                route_path = (self.path or '').split('?', 1)[0] #DO
                method = (self.method or "").upper()
                print("[Request] Routing METHOD {} path {}".format(method, route_path))
                self.hook = self.routes.get(((self.method or "").upper(), self.path)) #DO
                print("[Request] Hook has request {}".format(request))
                #
            # self.hook manipulation goes here
            # ...
            #
        #end implement
        
        cookies = self.headers.get('cookie', '')
            #
            #  TODO: implement the cookie function here
            #        by parsing the header            #
        self.cookies = {}
        for cookie in cookies.split(';'):
            key, separator, value = cookie.strip().partition('=')
            if separator and key:
                self.cookies[key] = value.strip()
        return

    def prepare_body(self, data, files, json=None):
        # TODO 
        # Implement todo
        if self.headers is None:
            self.headers = CaseInsensitiveDict()

        body = None

        if json is not None:
            # JSON payload
            body = jsonlib.dumps(json).encode("utf-8")
            self.headers["Content-Type"] = "application/json"

        elif data:
            if isinstance(data, dict):
                # HTML form style: a=1&b=2
                body = urlencode(data).encode("utf-8")
                self.headers["Content-Type"] = "application/x-www-form-urlencoded"
            elif isinstance(data, str):
                body = data.encode("utf-8")
            else:
                body = data          # already bytes
        elif files:
            # Bổ sung xử lý files nếu cần thiết (ví dụ: multipart/form-data) - TODO
            pass    

        self.body = body
        self.prepare_content_length(self.body)
        # end implementation
        return


    def prepare_content_length(self, body):
        # TODO 
        #Implement todo
        print("Type of body:", type(body)) #Test debug: kiểm tra kiểu dữ liệu của body
        if isinstance(body, str):
            self.headers["Content-Length"] = str(len(body.encode('utf-8')))
        elif isinstance(body, (bytes, bytearray)): #body is bytes (check if right!)
            self.headers["Content-Length"] = str(len(body))
        elif body is None:
            self.headers["Content-Length"] = "0"
        else:
            raise TypeError("Cannot determine Content-Length for body of type {}".format(type(body)))
        return
        #End implementation

    def prepare_auth(self, auth, url=""):
        #
        # TODO prepare the request authentication
        #
	# self.auth = ...
    # Nếu dùng theo cookie thì có thể bỏ qua phần này, hoặc implement nếu ko dùng cookie
        return

    def prepare_cookies(self, cookies):
        self.headers["Cookie"] = cookies
