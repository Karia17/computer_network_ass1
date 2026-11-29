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
daemon.response
~~~~~~~~~~~~~~~~~

This module provides a :class: `Response <Response>` object to manage and persist 
response settings (cookies, auth, proxies), and to construct HTTP responses
based on incoming requests. 

The current version supports MIME type detection, content loading and header formatting
"""
import datetime
import os
import mimetypes
from .dictionary import CaseInsensitiveDict

# Get the base directory of the project
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + "/"

class Response():   
    """The :class:`Response <Response>` object, which contains a
    server's response to an HTTP request.

    Instances are generated from a :class:`Request <Request>` object, and
    should not be instantiated manually; doing so may produce undesirable
    effects.

    :class:`Response <Response>` object encapsulates headers, content, 
    status code, cookies, and metadata related to the request-response cycle.
    It is used to construct and serve HTTP responses in a custom web server.

    :attrs status_code (int): HTTP status code (e.g., 200, 404).
    :attrs headers (dict): dictionary of response headers.
    :attrs url (str): url of the response.
    :attrsencoding (str): encoding used for decoding response content.
    :attrs history (list): list of previous Response objects (for redirects).
    :attrs reason (str): textual reason for the status code (e.g., "OK", "Not Found").
    :attrs cookies (CaseInsensitiveDict): response cookies.
    :attrs elapsed (datetime.timedelta): time taken to complete the request.
    :attrs request (PreparedRequest): the original request object.

    Usage::

      >>> import Response
      >>> resp = Response()
      >>> resp.build_response(req)
      >>> resp
      <Response>
    """

    __attrs__ = [
        "_content",
        "_header",
        "status_code",
        "method",
        "headers",
        "url",
        "history",
        "encoding",
        "reason",
        "cookies",
        "elapsed",
        "request",
        "body",
        "reason",
    ]


    def __init__(self, request=None):
        """
        Initializes a new :class:`Response <Response>` object.

        : params request : The originating request object.
        """

        self._content = False
        self._content_consumed = False
        self._next = None

        #: Integer Code of responded HTTP Status, e.g. 404 or 200.
        self.status_code = None

        #: Case-insensitive Dictionary of Response Headers.
        #: For example, ``headers['content-type']`` will return the
        #: value of a ``'Content-Type'`` response header.
        self.headers = {}

        #: URL location of Response.
        self.url = None

        #: Encoding to decode with when accessing response text.
        self.encoding = None

        #: A list of :class:`Response <Response>` objects from
        #: the history of the Request.
        self.history = []

        #: Textual reason of responded HTTP Status, e.g. "Not Found" or "OK".
        self.reason = None

        #: A of Cookies the response headers.
        self.cookies = CaseInsensitiveDict()
        self._set_cookie_headers = []


        #: The amount of time elapsed between sending the request
        self.elapsed = datetime.timedelta(0)

        #: The :class:`PreparedRequest <PreparedRequest>` object to which this
        #: is a response.
        self.request = None


    def get_mime_type(self, path):
        """
        Determines the MIME type of a file based on its path.

        "params path (str): Path to the file.

        :rtype str: MIME type string (e.g., 'text/html', 'image/png').
        """

        try:
            mime_type, _ = mimetypes.guess_type(path)
        except Exception:
            return 'application/octet-stream'
        return mime_type or 'application/octet-stream'


    def prepare_content_type(self, mime_type='text/html'):
        """
        Prepares the Content-Type header and determines the base directory
        for serving the file based on its MIME type.

        :params mime_type (str): MIME type of the requested resource.

        :rtype str: Base directory path for locating the resource.

        :raises ValueError: If the MIME type is unsupported.
        """
        
        base_dir = ""

        # Validate header attr existence
        if not hasattr(self, "headers") or self.headers is None:
            self.headers = {}

        # Processing mime_type based on main_type and sub_type
        main_type, sub_type = mime_type.split('/', 1)
        print("[Response] Processing main_type={} sub_type={}".format(main_type,sub_type))
        if main_type == 'text':
            self.headers['Content-Type']='text/{}'.format(sub_type)
            if sub_type == 'plain' or sub_type == 'css':
                base_dir = BASE_DIR+"static/"
            elif sub_type == 'html':
                base_dir = BASE_DIR+"www/"
            else:
                base_dir = BASE_DIR+"static/"
        elif main_type == 'image':
            base_dir = BASE_DIR+"static/"
            self.headers['Content-Type']='image/{}'.format(sub_type)
        elif main_type == 'application':
            base_dir = BASE_DIR+"apps/"
            self.headers['Content-Type']='application/{}'.format(sub_type)
        #
        #  TODO: process other mime_type
        #        application/xml       
        #        application/zip
        #        ...
        #        text/csv
        #        text/xml
        #        ...
        #        video/mp4 
        #        video/mpeg
        #        ...
        #
        elif main_type == 'video':
            base_dir = BASE_DIR+"static/"
            self.headers['Content-Type']='video/{}'.format(sub_type)
        else:
            raise ValueError("Invalid MEME type: main_type={} sub_type={}".format(main_type,sub_type))

        return base_dir


    def build_content(self, path, base_dir):
        """
        Loads the objects file from storage space.

        :params path (str): relative path to the file.
        :params base_dir (str): base directory where the file is located.

        :rtype tuple: (int, bytes) representing content length and content data.
        """
        rel_path = path.lstrip('/')
        for prefix in ('static/', 'www/', 'apps/'):
            base_norm = base_dir.replace('\\', '/').rstrip('/')
            if base_norm.endswith(prefix.rstrip('/')) and rel_path.startswith(prefix):
                rel_path = rel_path[len(prefix):]
                break

        base_real = os.path.realpath(base_dir)
        filepath = os.path.realpath(os.path.join(base_dir,rel_path))

        print("[Response] Serving the object at location {}".format(filepath))
            #
            #  TODO: implement the step of fetch the object file
            #        store in the return value of content
            #
        try:
            if os.path.commonpath([base_real,filepath]) != base_real:
                return -1 , b""
            with open(filepath, "rb") as f:
               content = f.read()
        except Exception as e:
            print("[Response] build_content exception: {}".format(e))
            return -1, b""
        return len(content), content


    def build_response_header(self, request):
        """
        Constructs the HTTP response headers based on the class:`Request <Request>
        and internal attributes.

        :params request (class:`Request <Request>`): incoming request object.

        :rtypes bytes: encoded HTTP response header.
        """
        # Ensure _content is set
        if not hasattr(self, '_content') or self._content is None or self._content is False:
            self._content = b""
        elif isinstance(self._content,bytes):
            self._content = self._content
        elif isinstance(self._content,str):
            self._content = self._content.encode("utf-8")
        else:
            raise TypeError(
                "Response content must be bytes or string"
            ) 
        content_length = len(self._content)

        status_code = self.status_code or 200

        status_messages = {
            200: "OK",
            201: "Created",
            202: "Accepted",
            204: "No Content",
            301: "Moved Permanently",
            302: "Found",
            303: "See Other",
            304: "Not Modified",
            400: "Bad Request",
            401: "Unauthorized",
            403: "Forbidden",
            404: "Not Found",
            405: "Method Not Allowed",
            408: "Request Timeout",
            409: "Conflict",
            413: "Content Too Large",
            415: "Unsupported Media Type",
            429: "Too Many Requests",
            500: "Internal Server Error",
            502: "Bad Gateway",
            503: "Service Unavailable",
            504: "Gateway Timeout",
        }

        reason = (
            self.reason or status_messages.get(status_code, "Unknown")
        )

        status_line = f"HTTP/1.1 {status_code} {reason}\r\n"

        # Build response headers (not request headers!)
        headers = {
            "Cache-Control": "no-cache",
            "Content-Type": "{}".format(self.headers.get('Content-Type', 'text/html')),
            "Content-Length": "{}".format(content_length),
            "Date": "{}".format(datetime.datetime.utcnow().strftime("%a, %d %b %Y %H:%M:%S GMT")),
            "Connection": "close",
            "Server": "Streaprous/1.0",
        }

        # Build HTTP response header string
        for key, value in self.headers.items():
            if key.lower() not in ("content-length", "set-cookie"):
                headers[key] = value
        
        header_lines = []
        for key, value in headers.items():
            key = str(key)
            value = str(value)
            if (
                "\r" in key or "\n" in key
                or "\r" in value or "\n" in value
            ):
                raise ValueError("Invalid HTTP header")

            
            header_lines.append("{}: {}".format(key, value))

        for cookie in self._set_cookie_headers:
            if "\r" in cookie or "\n" in cookie:
                raise ValueError("Invalid Set-Cookie")

            header_lines.append(f"Set-Cookie: {cookie}")

        header_str = status_line + "\r\n".join(header_lines) + "\r\n\r\n"
        
        return header_str.encode('utf-8')


    def build_notfound(self):
        """
        Constructs a standard 404 Not Found HTTP response.

        :rtype bytes: Encoded 404 response.
        """
        return (
                "HTTP/1.1 404 Not Found\r\n"
                "Accept-Ranges: bytes\r\n"
                "Content-Type: text/html\r\n"
                "Content-Length: 13\r\n"
                "Cache-Control: max-age=86000\r\n"
                "Connection: close\r\n"
                "\r\n"
                "404 Not Found"
            ).encode('utf-8')


    def build_response(self, request, envelop_content=None):
        """
        Builds a full HTTP response including headers and content based on the request.

        :params request (class:`Request <Request>`): incoming request object.

        :rtype bytes: complete HTTP response using prepared headers and content.
        """
        if envelop_content is not None:
            import json
            if isinstance(envelop_content, bytes):
                content = envelop_content
            elif isinstance(envelop_content, str):
                content = envelop_content.encode("utf-8")
            else:
                content = json.dumps(envelop_content).encode("utf-8")

            if isinstance(envelop_content,(dict,list)):
                self.headers.setdefault(
                    "Content-Type", "application/json"
                )
            self._content = content
            return self.build_response_header(request) + content
        if not request or not request.path:
            return self.build_notfound()

        print("[Response] Start build response with req {}".format(request))


        path = request.path

        mime_type = self.get_mime_type(path)
        print("[Response] {} path {} mime_type {}".format(request.method, request.path, mime_type))

        base_dir = ""

        #If HTML, parse and serve embedded objects
        if path.endswith('.html') or mime_type == 'text/html':
            base_dir = self.prepare_content_type(mime_type = 'text/html')
        elif mime_type == 'text/css':
            base_dir = self.prepare_content_type(mime_type = 'text/css')
        elif mime_type == 'application/json' or mime_type == 'application/octet-stream':
            base_dir = self.prepare_content_type(mime_type = 'application/json')
            envelop_content = ""

        #
        # TODO: add support objects
        #
        elif mime_type.startswith('image/'):
            base_dir = self.prepare_content_type(mime_type=mime_type)
        elif mime_type.startswith('video/'):
            base_dir = self.prepare_content_type(mime_type=mime_type)
        elif mime_type.startswith('text/'):
            base_dir = self.prepare_content_type(mime_type=mime_type)
        elif mime_type.startswith('application/'):
            base_dir = self.prepare_content_type(mime_type=mime_type)
        else:
            return self.build_notfound()

        # Build content
        content_length, content = self.build_content(path, base_dir)
        
        if content_length < 0:
            return self.build_notfound()
        
        self._content = content
        
        # Build response header
        header_bytes = self.build_response_header(request)
        
        return header_bytes + content

    def set_cookie(
        self,
        name,
        value,
        max_age=None,
        http_only=True,
        secure=False,
        same_site="Lax",
        path="/"
    ):
        name = str(name)
        value = str(value)

        # Basic validation for cookie name/value
        if (
            not name
            or any(c in name for c in " \t\r\n;=,")
            or any(c in value for c in "\r\n;,")
            or any(c in path for c in "\r\n;")
        ):
            raise ValueError("Invalid Cookie")

        if same_site not in ("Strict", "Lax", "None"):
            raise ValueError("Invalid SameSite value")

        if same_site == "None" and not secure:
            raise ValueError(
                "SameSite=None requires Secure"
            )

        cookie = f"{name}={value}"
        cookie += f"; Path={path}"

        if max_age is not None:
            cookie += f"; Max-Age={int(max_age)}"

        if http_only:
            cookie += "; HttpOnly"

        if secure:
            cookie += "; Secure"

        cookie += f"; SameSite={same_site}"

        self._set_cookie_headers.append(cookie)
        self.cookies[name] = value

        return cookie

    def delete_cookie(self, name, path="/"):
        return self.set_cookie(
            name=name,
            value="",
            max_age=0,
            http_only=True,
            secure=False,
            same_site="Lax",
            path=path
        )

    def require_basic_auth(self, realm="StreapRous"):
        # Reject unsafe realm values
        if any(c in realm for c in '\r\n"\\'):
            raise ValueError("Invalid Basic realm")

        self.status_code = 401

        self.headers["WWW-Authenticate"] = (
            f'Basic realm="{realm}"'
        )

        self.headers["Cache-Control"] = "no-store"

        return None
