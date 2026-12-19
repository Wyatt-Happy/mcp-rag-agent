"""One explicit HTTPS origin behind an exact, deployment-owned proxy peer."""
import ipaddress
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponseBadRequest, HttpResponseForbidden


def https_entry_configuration(environ):
    origin = environ.get('MCP_RAG_WEB_HTTPS_ORIGIN', '')
    if not origin:
        if environ.get('MCP_RAG_WEB_HTTPS_PROXY_PEERS'):
            raise ImproperlyConfigured('MCP_RAG_WEB_HTTPS_ORIGIN is required with proxy peers')
        return None
    try:
        if (not isinstance(origin, str) or len(origin) > 300
                or any(character.isspace() or ord(character) < 32 for character in origin)):
            raise ValueError
        parsed = urlsplit(origin)
        host, port = parsed.hostname, parsed.port
        if (parsed.scheme != 'https' or not host or parsed.username is not None
                or parsed.password is not None or parsed.path or parsed.query or parsed.fragment
                or '%' in host or host.endswith('.') or port is not None and not 1 <= port <= 65535):
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None:
            if address.is_unspecified or address.is_multicast:
                raise ValueError
            authority = f'[{host}]' if address.version == 6 else host
        else:
            if (len(host) > 253 or not re.fullmatch(
                    r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', host)):
                raise ValueError
            authority = host
        if port is not None:
            authority += f':{port}'
        if origin != 'https://' + authority:
            raise ValueError
        raw_peers = environ.get('MCP_RAG_WEB_HTTPS_PROXY_PEERS', '127.0.0.1,::1').split(',')
        peers = []
        for raw in raw_peers:
            peer = ipaddress.ip_address(raw.strip())
            if (peer.is_unspecified or peer.is_multicast or peer.is_link_local
                    or not (peer.is_loopback or peer.is_private)):
                raise ValueError
            peers.append(str(peer))
        if not 1 <= len(peers) <= 8 or len(peers) != len(set(peers)):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ImproperlyConfigured('An exact HTTPS origin and private proxy peer addresses are required') from None
    return origin, host, tuple(peers)


class TrustedHTTPSProxyMiddleware:
    """Fence forwarded scheme before Django can consume SECURE_PROXY_SSL_HEADER."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(settings, 'MCP_RAG_WEB_HTTPS_ORIGIN', ''):
            try:
                peer = str(ipaddress.ip_address(request.META.get('REMOTE_ADDR', '')))
            except ValueError:
                return HttpResponseForbidden('Trusted HTTPS proxy required')
            if peer not in settings.MCP_RAG_WEB_HTTPS_PROXY_PEERS:
                return HttpResponseForbidden('Trusted HTTPS proxy required')
            if request.META.get('HTTP_X_FORWARDED_PROTO') not in {'http', 'https'}:
                return HttpResponseBadRequest('A single proxy scheme is required')
            # Host and Origin stay exactly as sent. Neither a second forwarded
            # host nor a client-supplied Forwarded header is an identity source.
            request.META.pop('HTTP_X_FORWARDED_HOST', None)
            request.META.pop('HTTP_FORWARDED', None)
        return self.get_response(request)
