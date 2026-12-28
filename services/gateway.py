"""Payment gateway adapter: Collectra receives the buyer's money through a licensed payment provider.

Provider: Opn Payments (formerly Omise). A PromptPay "charge" returns a QR code; when the buyer pays, the provider marks
the charge successful. We never trust a webhook body: after any notice we fetch the charge from the provider's API
ourselves and read the real status and amount from there.

Environment (set on Render, never in chat or in git):
  COLLECTRA_OPN_SECRET_KEY   secret key, starts with skey_test_ (test mode) or skey_ (live)
  COLLECTRA_GATEWAY          set to "off" to switch it off even when a key exists
  COLLECTRA_OPN_URL          test override of https://api.omise.co (tests only)

Written from the provider's public API documentation and tested only against a local mock; the first run against the
provider's test mode should be treated as the real integration test.
"""
from __future__ import annotations
import base64, json, os, urllib.parse, urllib.request, urllib.error

TIMEOUT = 25


def _base() -> str: return (os.getenv('COLLECTRA_OPN_URL') or 'https://api.omise.co').rstrip('/')
def _key() -> str: return (os.getenv('COLLECTRA_OPN_SECRET_KEY') or '').strip()


def enabled() -> bool:
    return (os.getenv('COLLECTRA_GATEWAY') or '').strip().lower() != 'off' and bool(_key())


def mode() -> str:
    k = _key()
    return 'off' if not enabled() else ('test' if k.startswith('skey_test') else 'live')


def _call(method: str, path: str, form: dict | None = None):
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    req = urllib.request.Request(_base() + path, data=data, method=method)
    req.add_header('Authorization', 'Basic ' + base64.b64encode((_key() + ':').encode()).decode())
    req.add_header('Accept', 'application/json')
    if data is not None: req.add_header('Content-Type', 'application/x-www-form-urlencoded')
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r: return r.status, json.loads(r.read().decode('utf-8', 'replace') or '{}')
    except urllib.error.HTTPError as e:
        try: body = json.loads(e.read().decode('utf-8', 'replace') or '{}')
        except Exception: body = {}
        return e.code, body
    except Exception as e:
        return 0, {'message': str(e)[:200]}


def _norm(c: dict) -> dict:
    img = (((c.get('source') or {}).get('scannable_code') or {}).get('image') or {})
    return {'charge_id': c.get('id', ''), 'status': c.get('status', ''), 'paid': bool(c.get('paid')) or c.get('status') == 'successful',
            'amount': round((c.get('amount') or 0) / 100.0, 2), 'currency': (c.get('currency') or '').lower(),
            'expires_at': c.get('expires_at') or '', 'qr_url': img.get('download_uri') or '',
            'order_id': str((c.get('metadata') or {}).get('order_id', ''))}


def create_promptpay_charge(order_id: int, amount_thb: float) -> dict:
    """Ask the provider for a PromptPay QR for this amount. Returns {'ok':True,...normalised charge} or {'ok':False,'error':...}."""
    if not enabled(): return {'ok': False, 'error': 'gateway_off'}
    satang = int(round(float(amount_thb) * 100))
    if satang < 2000: return {'ok': False, 'error': 'amount_too_small'}    # providers set a minimum charge; keep a safe floor
    st, body = _call('POST', '/charges', {'amount': satang, 'currency': 'thb', 'source[type]': 'promptpay',
                                          'description': f'Collectra order #{order_id}', 'metadata[order_id]': str(order_id)})
    if st != 200 or body.get('object') == 'error':
        return {'ok': False, 'error': (body.get('message') or f'http_{st}')[:200]}
    out = _norm(body); out['ok'] = True
    return out


def get_charge(charge_id: str) -> dict:
    if not enabled(): return {'ok': False, 'error': 'gateway_off'}
    if not charge_id or not all(ch.isalnum() or ch in '_-' for ch in charge_id): return {'ok': False, 'error': 'bad_id'}
    st, body = _call('GET', '/charges/' + charge_id)
    if st != 200 or body.get('object') == 'error':
        return {'ok': False, 'error': (body.get('message') or f'http_{st}')[:200]}
    out = _norm(body); out['ok'] = True
    return out


def fetch_qr_data_uri(url: str) -> str:
    """Download the QR picture and return it as a data: URI, so the page can show it (and save it as a picture) without
    loading anything from another host."""
    if not url.lower().startswith(('https://', 'http://')): return ''
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=TIMEOUT) as r:
            blob = r.read(400_000); mime = (r.headers.get_content_type() or '').lower()
    except Exception:
        return ''
    if mime not in ('image/png', 'image/svg+xml', 'image/jpeg'):
        mime = 'image/svg+xml' if blob.lstrip()[:5] in (b'<?xml', b'<svg ') else 'image/png'
    return f'data:{mime};base64,' + base64.b64encode(blob).decode()
