"""Visitor address for rate limits.

Forwarded headers are ignored unless the socket peer is inside
TRUSTED_PROXY_CIDRS. A spoofed X-Forwarded-For from the internet therefore
cannot choose the bucket.
"""
import ipaddress

from settings import get_settings


def _parse_ip(value):
    text = str(value or '').strip().strip('"')
    if not text or ',' in text or any(character.isspace() for character in text):
        return None
    if text.startswith('['):
        end = text.find(']')
        if end <= 1:
            return None
        text = text[1:end]
    elif text.count(':') == 1 and '.' in text:
        text = text.split(':', 1)[0]
    text = text.split('%', 1)[0]
    try:
        parsed = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped:
        return parsed.ipv4_mapped
    return parsed


def _trusted(ip, networks):
    return any(ip in network for network in networks)


def resolve_client_ip(peer, forwarded_for='', cf_connecting_ip='', *, networks, hops, trust_cf):
    """Return the visitor address, or the peer when forwarded headers are untrusted."""
    parsed_peer = _parse_ip(peer)
    if parsed_peer is None or not _trusted(parsed_peer, networks):
        if parsed_peer is not None:
            return str(parsed_peer)
        text = str(peer or '').strip()
        return text or 'unknown'
    if trust_cf:
        cloudflare_client = _parse_ip(cf_connecting_ip)
        if cloudflare_client is not None:
            return str(cloudflare_client)
    chain = []
    for piece in str(forwarded_for or '').split(','):
        parsed = _parse_ip(piece)
        if parsed is not None:
            chain.append(parsed)
    remaining = hops
    for ip in reversed(chain):
        if _trusted(ip, networks):
            continue
        if remaining > 0:
            remaining -= 1
            continue
        return str(ip)
    if chain:
        return str(chain[0])
    return str(parsed_peer)


def client_ip(request):
    config = get_settings()
    peer = request.client.host if request.client else ''
    forwarded = ','.join(request.headers.getlist('x-forwarded-for'))
    cloudflare = request.headers.get('cf-connecting-ip', '')
    return resolve_client_ip(
        peer, forwarded, cloudflare,
        networks=config.trusted_proxy_networks,
        hops=config.TRUSTED_PROXY_HOPS,
        trust_cf=config.TRUST_CF_CONNECTING_IP,
    )
