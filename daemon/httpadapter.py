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
daemon.httpadapter
~~~~~~~~~~~~~~~~~

This module provides a http adapter object to manage and persist 
http settings (headers, bodies). The adapter supports both
raw URL paths and RESTful route definitions, and integrates with
Request and Response objects to handle client-server communication.
"""

from .request import Request
from .response import Response
from .dictionary import CaseInsensitiveDict

import asyncio
import inspect
import time
import json
# Import streaprous raw connection functions
from streaprous_socket.streaprous_raw_connection import (
    run_conn_recv,
    run_conn_send,
    close_connection
)

class HttpAdapter:
    """
    A mutable :class:`HTTP adapter <HTTP adapter>` for managing client connections
    and routing requests.

    The `HttpAdapter` class encapsulates the logic for receiving HTTP requests,
    dispatching them to appropriate route handlers, and constructing responses.
    It supports RESTful routing via hooks and integrates with :class:`Request <Request>` 
    and :class:`Response <Response>` objects for full request lifecycle management.

    Attributes:
        ip (str): IP address of the client.
        port (int): Port number of the client.
        conn (socket): Active socket connection.
        connaddr (tuple): Address of the connected client.
        routes (dict): Mapping of route paths to handler functions.
        request (Request): Request object for parsing incoming data.
        response (Response): Response object for building and sending replies.
        conn_info (conn_struct): streaprous connection info for raw socket.
        raw_socket (socket): Raw socket for streaprous communication.
    """

    __attrs__ = [
        "ip",
        "port",
        "conn",
        "connaddr",
        "routes",
        "request",
        "response",
        "conn_info",
        "raw_socket",
    ]
    def __init__(self, ip=None, port=None, conn=None, connaddr=None, routes=None):
        """
        Initialize a new HttpAdapter instance.

        :param ip (str): IP address of the client.
        :param port (int): Port number of the client.
        :param conn (socket): Active socket connection.
        :param connaddr (tuple): Address of the connected client.
        :param routes (dict): Mapping of route paths to handler functions.
        """

        #: IP address.
        self.ip = ip
        #: Port.
        self.port = port
        #: Connection
        self.conn = conn
        #: Conndection address
        self.connaddr = connaddr
        #: Routes
        self.routes = routes
        #: Request
        self.request = Request()
        #: Response
        self.response = Response()
        #: streaprous connection info
        self.conn_info = None
        #: raw socket for streaprous communication
        self.raw_socket = None


    def handle_client(self, conn, addr, routes):

        self.conn = conn
        self.connaddr = addr

        req = Request()
        resp = Response(req)

        response = b""

        try:
            # Keep the original socket receiving logic
            # Receive complete HTTP Headers
            data = b""

            while b"\r\n\r\n" not in data:
                chunk = conn.recv(1024)

                if not chunk:
                    return

                data += chunk

                if len(data) > 65536 and b"\r\n\r\n" not in data:
                    raise ValueError("HTTP Headers too large")

            headers, body = data.split(b"\r\n\r\n", 1)

            # Find Content-Length
            content_length = 0
            content_lengths = []

            for line in headers.split(b"\r\n")[1:]:
                name, separator, value = line.partition(b":")

                if not separator:
                    continue

                if name.strip().lower() == b"transfer-encoding":
                    raise ValueError("Transfer-Encoding is not supported")

                if name.strip().lower() == b"content-length":
                    content_lengths.append(int(value.strip()))

            if content_lengths:
                if len(set(content_lengths)) != 1:
                    raise ValueError("Conflicting Content-Length")

                content_length = content_lengths[0]

            if content_length < 0 or content_length > 10485760:
                raise ValueError("Invalid Content-Length")

            # Receive complete HTTP Body
            while len(body) < content_length:
                chunk = conn.recv(1024)

                if not chunk:
                    conn.close()
                    return

                body += chunk

            # Prepare Request
            data = headers + b"\r\n\r\n" + body[:content_length]

            msg = data.decode("utf-8")
            req.prepare(msg, routes)

            print(
                "[HttpAdapter] Invoke handle_client "
                "connection {}".format(addr)
            )

            if req.hook:
                # Execute application route
                hook_res = req.hook(
                    req.headers,
                    req.body
                )

                if inspect.isawaitable(hook_res):
                    hook_res = asyncio.run(hook_res)

                # Default HTTP status
                status_code = 200
                extra_headers = {}

                # Support:
                # (body, status_code, headers)
                if isinstance(hook_res, tuple):
                    if len(hook_res) == 3:
                        hook_res, status_code, extra_headers = (
                            hook_res
                        )
                    elif len(hook_res) == 2:
                        hook_res, status_code = hook_res
                    else:
                        raise ValueError(
                            "Invalid hook response"
                        )

                resp.status_code = status_code

                # Preserve application headers
                for key, value in extra_headers.items():
                    if key.lower() == "set-cookie":
                        cookies = (
                            value if isinstance(
                                value, (list, tuple)
                            ) else [value]
                        )
                        for cookie in cookies:
                            if "\r" in str(cookie) or "\n" in str(cookie):
                                raise ValueError("Invalid Set-Cookie")
                            resp._set_cookie_headers.append(
                                str(cookie)
                            )
                    else:
                        resp.headers[key] = value

                # Convert route result to response body
                if isinstance(hook_res, (dict, list)):
                    body_bytes = json.dumps(
                        hook_res
                    ).encode("utf-8")

                    resp.headers.setdefault(
                        "Content-Type",
                        "application/json"
                    )

                elif isinstance(hook_res, str):
                    body_bytes = hook_res.encode("utf-8")
                    resp.headers.setdefault(
                        "Content-Type",
                        "text/plain; charset=utf-8"
                    )

                elif isinstance(hook_res, bytes):
                    body_bytes = hook_res
                    resp.headers.setdefault(
                        "Content-Type",
                        "application/octet-stream"
                    )

                elif hook_res is None:
                    body_bytes = b""

                else:
                    body_bytes = str(
                        hook_res
                    ).encode("utf-8")

                # Use Response to build HTTP message
                response = resp.build_response(
                    req,
                    envelop_content=body_bytes
                )

            else:
                # Original static-file response
                response = resp.build_response(req)

        except Exception as e:
            print(
                "[HttpAdapter] Error building response: "
                "{}".format(e)
            )

            response = b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"

        conn.sendall(response)
        conn.close()
    def handle_client_raw(self, raw_socket, conn_info, routes):
        """
        Handle an incoming client connection using streaprous raw connection.

        This method reads the request from the raw socket, prepares the request object,
        invokes the appropriate route handler if available, builds the response,
        and sends it back to the client using raw sockets.

        :param raw_socket (socket): The raw socket for communication.
        :param conn_info (conn_struct): The connection info for the client.
        :param routes (dict): The route mapping for dispatching requests.
        """
        # Request handler
        req = Request()
        # Response handler
        resp = Response(req)

        print("[HttpAdapter] Invoke handle_client_raw for {}:{}".format(conn_info.client_ip, conn_info.client_port))

        response = b""
        try:
        # Receive data using streaprous raw connection
            data = b""

            while True:
                chunk = run_conn_recv(
                    raw_socket,
                    conn_info,
                    timeout=15
                )

                if not chunk:
                    return

                data += chunk

                if b"\r\n\r\n" not in data:
                    if len(data) > 65536:
                        raise ValueError("HTTP Headers too large")
                    continue

                headers, body = data.split(b"\r\n\r\n", 1)

                if len(headers) > 65536:
                    raise ValueError("HTTP Headers too large")

                content_length = 0
                content_lengths = []

                for line in headers.split(b"\r\n")[1:]:
                    name, separator, value = line.partition(b":")

                    if not separator:
                        continue

                    if name.strip().lower() == b"transfer-encoding":
                        raise ValueError(
                            "Transfer-Encoding is not supported"
                        )

                    if name.strip().lower() == b"content-length":
                        content_lengths.append(int(value.strip()))

                if content_lengths:
                    if len(set(content_lengths)) != 1:
                        raise ValueError("Conflicting Content-Length")

                    content_length = content_lengths[0]

                if content_length < 0 or content_length > 10485760:
                    raise ValueError("Invalid Content-Length")

                if len(body) >= content_length:
                    data = (
                        headers
                        + b"\r\n\r\n"
                        + body[:content_length]
                    )
                    break

            # Prepare request
            msg = data.decode("utf-8")
            req.prepare(msg, routes)
        
            # Handle request hook
            if req.hook:
                #
                # TODO: handle for App hook here
                #
                    hook_res = req.hook(req.headers, req.body)
                    if inspect.isawaitable(hook_res):
                        hook_res = asyncio.run(hook_res)

                    status_code = 200
                    extra_headers = {}

                    if isinstance(hook_res,tuple):
                        if len(hook_res) == 3:
                            hook_res,status_code,extra_headers = (hook_res)
                        elif len(hook_res) == 2:
                            hook_res,status_code = (hook_res)
                        else:
                            raise ValueError("Invalid hook response")
                    resp.status_code = status_code

                    for key,value in extra_headers.items():
                        if key.lower() == "set-cookie":
                            cookies = (value if isinstance(value,(list,tuple)) else [value])
                            for cookie in cookies:
                                if "\r" in str(cookie) or "\n" in str(cookie):
                                    raise ValueError("Invalid Set-Cookie")
                                resp._set_cookie_headers.append(
                                    str(cookie)
                                )
                        else:
                            resp.headers[key] = value
                    if isinstance(hook_res, (dict,list)):
                        body_bytes = json.dumps(hook_res).encode("utf-8") + b"\n"
                        resp.headers.setdefault(
                            "Content-Type",
                            "application/json"
                        )
                    elif isinstance(hook_res, str):
                        body_bytes = hook_res.encode("utf-8")

                        resp.headers.setdefault(
                            "Content-Type",
                            "text/plain; charset=utf-8"
                        )

                    elif isinstance(hook_res, bytes):
                        body_bytes = hook_res
                        resp.headers.setdefault(
                            "Content-Type",
                            "application/octet-stream"
                        )
                    elif hook_res is None:
                        body_bytes = b""
                    else:
                        body_bytes = str(hook_res).encode("utf-8")
                    response = resp.build_response(
                        req,
                        envelop_content=body_bytes
                    )
            else:
                response = resp.build_response(req)
        except TimeoutError as e:
            print(f"[HttpAdapter] Request timeout: {e}")
            return
        except Exception as e:
            print(f"[HttpAdapter] Error executing hook: {e}")
            response = b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        finally:
            try:
                # Send response using streaprous raw connection
                response = response if isinstance(response, bytes) else response.encode("utf-8")
                if response:
                    print(f"[HttpAdapter] HTTP Response ({len(response)} bytes): {response[:200]}")
                    #
                    # TODO run_conn_send packet
                    # run_conn_send(..)
                    run_conn_send(raw_socket, conn_info, response)
                        
                    # Wait longer to ensure response is transmitted, client processes it, and sends ACK
                    import time
                    time.sleep(0.5)
                    
                # Close connection with FIN packet
                #
                # TODO run_conn_send packet
                # close_connection(...)
            finally:
                close_connection(raw_socket, conn_info)

    async def handle_client_coroutine(self, reader, writer):
        """
        Handle an incoming client connection using stream reader writer asynchronously.

        This method reads the request from the socket, prepares the request object,
        invokes the appropriate route handler if available, builds the response,
        and sends it back to the client.

        :param conn (socket): The client socket connection.
        :param addr (tuple): The client's address.
        :param routes (dict): The route mapping for dispatching requests.
        """
        # Request handler
        req = Request()
        # Response handler
        resp = Response(req)

        addr = writer.get_extra_info("peername")
        print("[HttpAdapter] Invoke handle_client_coroutine connection {})".format(addr))

        # TODO Handle the request asynchronously
        
# Receive complete HTTP Headers
        headers = await reader.readuntil(b"\r\n\r\n")

        if len(headers) > 65536:
            raise ValueError("HTTP Headers too large")

        # Find Content-Length
        content_length = 0
        content_lengths = []

        for line in headers.split(b"\r\n")[1:]:
            name, separator, value = line.partition(b":")

            if not separator:
                continue

            if name.strip().lower() == b"transfer-encoding":
                raise ValueError("Transfer-Encoding is not supported")

            if name.strip().lower() == b"content-length":
                content_lengths.append(int(value.strip()))

        if content_lengths:
            if len(set(content_lengths)) != 1:
                raise ValueError("Conflicting Content-Length")

            content_length = content_lengths[0]

        if content_length < 0 or content_length > 10485760:
            raise ValueError("Invalid Content-Length")

        # Receive complete HTTP Body
        body = await reader.readexactly(content_length)

        # Prepare Request
        msg = headers + body

        req.prepare(
            msg.decode("utf-8"),
            routes=self.routes
        )


        # Handle request hook
        try:
            if req.hook:
                #
                # TODO: handle for App hook here
                #
                
                    hook_res = req.hook(req.headers, req.body)
                    if inspect.isawaitable(hook_res):
                        hook_res = await hook_res

                    status_code = 200
                    extra_headers = {}

                    if isinstance(hook_res, tuple):
                        if len(hook_res) == 3:
                            hook_res,status_code,extra_headers = (hook_res)
                        elif len(hook_res) == 2:
                            hook_res,status_code = (hook_res)

                        else:
                            raise ValueError("Invalid hook response")
                    resp.status_code = int(status_code)

                    if not isinstance(extra_headers,dict):
                        raise TypeError("Response headers must be a dictionary")

                    for key,value in extra_headers.items():
                        if key.lower() == "set-cookie":
                            if isinstance(value,(list,tuple)):
                                cookies = value
                            else:
                                cookies = [value]
                            for cookie in cookies:
                                cookie = str(cookie)

                                if("\r" in cookie or "\n" in cookie):
                                    raise ValueError("Invalid Set-Cookie")
                                resp._set_cookie_headers.append(cookie)
                        else:
                            resp.headers[key] = value
                    if isinstance(hook_res, (dict,list)):
                        body_bytes = json.dumps(hook_res).encode("utf-8") + b"\n"
                        resp.headers.setdefault(
                            "Content-Type",
                            "application/json"
                        )
                    elif isinstance(hook_res, str):
                        body_bytes = hook_res.encode("utf-8")
                        resp.headers.setdefault(
                            "Content-Type",
                            "text/plain; charset=utf-8"
                        )
                    elif isinstance(hook_res, bytes):
                        body_bytes = hook_res
                        resp.headers.setdefault(
                            "Content-Type",
                            "application/octet-stream"
                        )
                    elif hook_res is None:
                        body_bytes = b""
                    else:
                        body_bytes = str(hook_res).encode("utf-8")
                    response = resp.build_response(
                        req,
                        envelop_content=body_bytes
                    )
            else:
                response = resp.build_response(req)

        except Exception as e:
            print(f"[HttpAdapter] Error executing async hook: {e}")
            response = b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            # Build response
            #print("[HttpAdapter] Start **ASYNC** build_response with type {}".format(type(req)))
        try:
        # Send all the response asynchronously
            writer.write(response)
            await writer.drain()

        finally:
            writer.close()
            await writer.wait_closed()

    def extract_cookies(self, req, resp):
        """
        Build cookies from the :class:`Request <Request>` headers.

        :param req:(Request) The :class:`Request <Request>` object.
        :param resp: (Response) The res:class:`Response <Response>` object.
        :rtype: cookies - A dictionary of cookie key-value pairs.
        """

        return dict(req.cookies or {})

    def build_response(self, req, resp):
        """Builds a :class:`Response <Response>` object 

        :param req: The :class:`Request <Request>` used to generate the response.
        :param resp: The  response object.
        :rtype: Response
        """
        response = Response(req)

        # Set encoding.
        response.encoding = resp.encoding
        response.raw = resp
        response.reason = response.raw.reason
        response.status_code = resp.status_code

        response.headers = CaseInsensitiveDict(resp.headers)
        if isinstance(req.url, bytes):
            response.url = req.url.decode("utf-8")
        else:
            response.url = req.url

        # Add new cookies from the server.
        response.cookies = resp.cookies
        response._content = resp._content

        response._set_cookie_headers = list(getattr(resp,"_set_cookie_headers",[]))
        # Give the Response some context.
        response.request = req
        response.connection = self

        return response

    def build_json_response(self, req, resp):
        """Builds a :class:`Response <Response>` object from JSON data

        :param req: The :class:`Request <Request>` used to generate the response.
        :param resp: The  response object.
        :rtype: Response
        """
        response = self.build_response(req,resp)

        response.headers["Content-Type"] = ("application/json")

        # Set encoding.

        return response


    # def get_connection(self, url, proxies=None):
        # """Returns a url connection for the given URL. 

        # :param url: The URL to connect to.
        # :param proxies: (optional) A Requests-style dictionary of proxies used on this request.
        # :rtype: int
        # """

        # proxy = select_proxy(url, proxies)

        # if proxy:
            # proxy = prepend_scheme_if_needed(proxy, "http")
            # proxy_url = parse_url(proxy)
            # if not proxy_url.host:
                # raise InvalidProxyURL(
                    # "Please check proxy URL. It is malformed "
                    # "and could be missing the host."
                # )
            # proxy_manager = self.proxy_manager_for(proxy)
            # conn = proxy_manager.connection_from_url(url)
        # else:
            # # Only scheme should be lower case
            # parsed = urlparse(url)
            # url = parsed.geturl()
            # conn = self.poolmanager.connection_from_url(url)

        # return conn


    def add_headers(self, request):
        """
        Add headers to the request.

        This method is intended to be overridden by subclasses to inject
        custom headers. It does nothing by default.

        
        :param request: :class:`Request <Request>` to add headers to.
        """
        if request.headers is None:
            request.headers = CaseInsensitiveDict()

        request.headers.setdefault(
            "User-Agent", "StreapRous/1.0"
        )

        request.headers.setdefault(
            "Accept", "*/*"
        )
        return None

    def build_proxy_headers(self, proxy):
        """Returns a dictionary of the headers to add to any request sent
        through a proxy. 

        :class:`HttpAdapter <HttpAdapter>`.

        :param proxy: The url of the proxy being used for this request.
        :rtype: dict
        """
        headers = {}
        #
        # TODO: build your authentication here
        #       username, password =...
        # we provide dummy auth here
        #
        if not isinstance(proxy,dict):
            return headers

        auth = proxy.get("auth")

        if auth is None:
            return headers

        if not isinstance(auth,tuple) or len(auth) != 2:
            raise ValueError("Proxy auth must be (username, password)")

        req = Request()
        authorization = req.prepare_auth(auth)
        headers["Proxy-Authorization"] = authorization

        return headers