"""Payment gateway adapter: Collectra receives the buyer's money through a licensed payment provider.

Supported providers (pick ONE by setting its keys on Render; never put keys in chat or git):

  Opn Payments / Omise   COLLECTRA_OPN_SECRET_KEY        skey_test_... (test) or skey_... (live)
  Beam Checkout          COLLECTRA_BEAM_API_KEY          (+ COLLECTRA_BEAM_MERCHANT_ID if the provider gave you one)
                         COLLECTRA_BEAM_ENV=production   only when live; anything else uses the playground (test)
  Xendit (Thailand)      COLLECTRA_XENDIT_SECRET_KEY     xnd_development_... (test) or xnd_production_... (live)

  COLLECTRA_XENDIT_CHANNEL       force one Xendit channel code (normally found automatically)
  COLLECTRA_GATEWAY=off          switch the gateway off even when a key exists
  COLLECTRA_GATEWAY_PROVIDER     omise | beam | xendit   (only needed when keys for more than one are set)
  COLLECTRA_OPN_URL / COLLECTRA_BEAM_URL / COLLECTRA_XENDIT_URL   base-URL overrides (used by tests only)

A PromptPay "charge" returns a QR code; when the buyer pays, the provider marks the charge successful. We never trust a
webhook body: after any notice we fetch the charge from the provider's API ourselves and read the real status there.

Written from the providers' public API documentation and tested only against local mocks; the first run against each
provider's test mode should be treated as the real integration test.
"""
from __future__ import annotations
import base64, json, os, urllib.parse, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone

TIMEOUT = 25
QR_MINUTES = 15
try:
    import segno
except Exception:      # pragma: no cover
    segno = None


def _env(name: str) -> str: return (os.getenv(name) or '').strip()


def provider() -> str:
    """Which provider is configured ('' when none)."""
    if _env('COLLECTRA_GATEWAY').lower() == 'off': return ''
    have = [p for p, ok in (('omise', bool(_env('COLLECTRA_OPN_SECRET_KEY'))), ('beam', bool(_env('COLLECTRA_BEAM_API_KEY'))),
                            ('xendit', bool(_env('COLLECTRA_XENDIT_SECRET_KEY')))) if ok]
    if not have: return ''
    want = _env('COLLECTRA_GATEWAY_PROVIDER').lower()
    if want in have: return want
    return have[0]


def enabled() -> bool: return bool(provider())


def mode() -> str:
    p = provider()
    if not p: return 'off'
    if p == 'omise': return 'test' if _env('COLLECTRA_OPN_SECRET_KEY').startswith('skey_test') else 'live'
    if p == 'xendit': return 'live' if _env('COLLECTRA_XENDIT_SECRET_KEY').startswith('xnd_production') else 'test'
    return 'live' if _env('COLLECTRA_BEAM_ENV').lower() in ('production', 'live', 'prod') else 'test'


def _http(method, url, headers, body=None):
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header('User-Agent', 'Collectra/1.0 (+https://collectra-app.onrender.com)')     # some providers' firewalls reject Python's default agent
    for k, v in headers.items(): req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r: return r.status, json.loads(r.read().decode('utf-8', 'replace') or '{}')
    except urllib.error.HTTPError as e:
        try: b = json.loads(e.read().decode('utf-8', 'replace') or '{}')
        except Exception: b = {}
        return e.code, b
    except Exception as e:
        return 0, {'message': str(e)[:200]}


def _basic(user: str, pw: str = '') -> str: return 'Basic ' + base64.b64encode(f'{user}:{pw}'.encode()).decode()
def _err(st, body) -> str:
    if isinstance(body, dict):
        for k in ('message', 'error_description', 'error', 'detail', 'errorMessage', 'error_code'):
            v = body.get(k)
            if isinstance(v, str) and v: return v[:200]
    return f'http_{st}'


def _expiry_iso(minutes=QR_MINUTES) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime('%Y-%m-%dT%H:%M:%SZ')


def _qr_from_string(s: str) -> str:
    if not s or not segno: return ''
    return segno.make(s, error='m').svg_data_uri(scale=6, border=2)


# ---------------------------------------------------------------- Opn / Omise
def _omise(method, path, form=None):
    base = (_env('COLLECTRA_OPN_URL') or 'https://api.omise.co').rstrip('/')
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    h = {'Authorization': _basic(_env('COLLECTRA_OPN_SECRET_KEY')), 'Accept': 'application/json'}
    if data is not None: h['Content-Type'] = 'application/x-www-form-urlencoded'
    return _http(method, base + path, h, data)


def _omise_norm(c):
    img = (((c.get('source') or {}).get('scannable_code') or {}).get('image') or {})
    return {'charge_id': c.get('id', ''), 'status': c.get('status', ''), 'paid': bool(c.get('paid')) or c.get('status') == 'successful',
            'amount': round((c.get('amount') or 0) / 100.0, 2), 'currency': (c.get('currency') or '').lower(),
            'expires_at': c.get('expires_at') or '', 'qr_url': img.get('download_uri') or '', 'qr_data': '',
            'order_id': str((c.get('metadata') or {}).get('order_id', ''))}


# ---------------------------------------------------------------- Beam Checkout
def _beam(method, path, payload=None):
    base = (_env('COLLECTRA_BEAM_URL') or ('https://api.beamcheckout.com' if mode() == 'live' else 'https://playground.api.beamcheckout.com')).rstrip('/')
    mid, key = _env('COLLECTRA_BEAM_MERCHANT_ID'), _env('COLLECTRA_BEAM_API_KEY')
    h = {'Authorization': _basic(mid, key) if mid else _basic(key), 'Accept': 'application/json', 'Content-Type': 'application/json'}
    return _http(method, base + path, h, json.dumps(payload).encode() if payload is not None else None)


def _beam_norm(c):
    st = str(c.get('status') or '').upper()
    status = {'SUCCEEDED': 'successful', 'FAILED': 'failed', 'PENDING': 'pending'}.get(st, st.lower() or 'pending')
    img = c.get('encodedImage') or {}
    b64 = img.get('imageBase64Encoded') or ''
    if b64 and not b64.startswith('data:'):
        b64 = 'data:image/png;base64,' + b64
    amt = c.get('amount')
    return {'charge_id': c.get('chargeId') or c.get('id') or '', 'status': status, 'paid': status == 'successful',
            'amount': (round(float(amt) / 100.0, 2) if isinstance(amt, (int, float)) else None),
            'currency': (str(c.get('currency')).lower() if c.get('currency') else None),
            'expires_at': img.get('expiry') or '', 'qr_url': '', 'qr_data': b64 or _qr_from_string(img.get('rawData') or ''),
            'order_id': str(c.get('referenceId') or '').replace('collectra-order-', '').split('-')[0]}


# ---------------------------------------------------------------- Xendit
XENDIT_VERSION = '2024-11-11'
_XENDIT_OK: dict = {}      # the channel code that worked last time


def _xendit(method, path, payload=None):
    base = (_env('COLLECTRA_XENDIT_URL') or 'https://api.xendit.co').rstrip('/')
    h = {'Authorization': _basic(_env('COLLECTRA_XENDIT_SECRET_KEY')), 'Accept': 'application/json',
         'Content-Type': 'application/json', 'api-version': XENDIT_VERSION}
    return _http(method, base + path, h, json.dumps(payload).encode() if payload is not None else None)


def _xendit_norm(c):
    st = str(c.get('status') or '').upper()
    status = {'SUCCEEDED': 'successful', 'EXPIRED': 'expired', 'FAILED': 'failed', 'CANCELED': 'failed'}.get(st, 'pending')
    qr = ''
    for a in c.get('actions') or []:
        if isinstance(a, dict) and str(a.get('descriptor', '')).upper() == 'QR_STRING': qr = a.get('value') or ''
    ref = str(c.get('reference_id') or '')
    amt = c.get('request_amount')
    return {'charge_id': c.get('payment_request_id') or c.get('id') or '', 'status': status, 'paid': status == 'successful',
            'amount': (round(float(amt), 2) if isinstance(amt, (int, float)) else None),
            'currency': (str(c.get('currency')).lower() if c.get('currency') else None),
            'expires_at': str((c.get('channel_properties') or {}).get('expires_at') or ''), 'qr_url': '', 'qr_data': _qr_from_string(qr),
            'order_id': ref.replace('collectra-order-', '').split('-')[0] if ref.startswith('collectra-order-') else ''}


# ---------------------------------------------------------------- public API used by server.py
def create_promptpay_charge(order_id: int, amount_thb: float) -> dict:
    """Ask the provider for a PromptPay QR for this amount. Returns {'ok':True,...normalised charge} or {'ok':False,'error':...}."""
    p = provider()
    if not p: return {'ok': False, 'error': 'gateway_off'}
    amount = round(float(amount_thb), 2)
    if amount < 20: return {'ok': False, 'error': 'amount_too_small'}      # keep a safe floor above every provider's minimum
    expires = _expiry_iso()
    if p == 'omise':
        st, body = _omise('POST', '/charges', {'amount': int(round(amount * 100)), 'currency': 'thb', 'source[type]': 'promptpay',
                                               'description': f'Collectra order #{order_id}', 'metadata[order_id]': str(order_id)})
        if st != 200 or body.get('object') == 'error': return {'ok': False, 'error': _err(st, body)}
        out = _omise_norm(body)
    elif p == 'beam':
        st, body = _beam('POST', '/api/v1/charges', {
            'amount': int(round(amount * 100)), 'currency': 'THB', 'referenceId': f'collectra-order-{order_id}-{int(datetime.now().timestamp())}',
            'paymentMethod': {'paymentMethodType': 'QR_PROMPT_PAY', 'qrPromptPay': {'expiryTime': expires}}})
        if st not in (200, 201) or not (body.get('chargeId') or body.get('id')): return {'ok': False, 'error': _err(st, body)}
        out = _beam_norm(body)
        if not out['expires_at']: out['expires_at'] = expires
        out['order_id'] = str(order_id)
    else:
        # Xendit's docs disagree on the channel code for Thailand (product pages say PROMPTPAY, one API example says
        # QRPROMPTPAY), so try the likely ones in turn and remember the one that works.
        ref = f'collectra-order-{order_id}-{int(datetime.now().timestamp())}'
        forced = _env('COLLECTRA_XENDIT_CHANNEL')
        tries = [(forced, {'expires_at': expires})] if forced else [
            (_XENDIT_OK.get('code') or 'PROMPTPAY', _XENDIT_OK.get('props', {'expires_at': expires})),
            ('PROMPTPAY', {'expires_at': expires}), ('PROMPTPAY', {}),
            ('QRPROMPTPAY', {'expires_at': expires, 'qr_string_type': 'DYNAMIC'})]
        seen, errors, body, st = set(), [], {}, 0
        for code, props in tries:
            key = (code, tuple(sorted(props)))
            if key in seen: continue
            seen.add(key)
            props = {k: (expires if k == 'expires_at' else v) for k, v in props.items()}
            payload = {'reference_id': ref, 'type': 'PAY', 'country': 'TH', 'currency': 'THB', 'request_amount': amount,
                       'capture_method': 'AUTOMATIC', 'channel_code': code, 'description': f'Collectra order #{order_id}'}
            if props: payload['channel_properties'] = props
            st, body = _xendit('POST', '/v3/payment_requests', payload)
            if st in (200, 201) and (body.get('payment_request_id') or body.get('id')):
                _XENDIT_OK.update({'code': code, 'props': {k: (None if k == 'expires_at' else v) for k, v in props.items()}})
                break
            errors.append(f'{code}: {_err(st, body)}')
            if st not in (400, 404, 422): break         # a key / network / rate-limit problem: retrying other codes will not help
        else:
            return {'ok': False, 'error': ' | '.join(errors)[:300]}
        if not (st in (200, 201) and (body.get('payment_request_id') or body.get('id'))): return {'ok': False, 'error': ' | '.join(errors)[:300]}
        out = _xendit_norm(body)
        if not out['expires_at']: out['expires_at'] = expires
        out['order_id'] = str(order_id)
    if not out.get('charge_id'): return {'ok': False, 'error': 'no_charge_id'}
    out['ok'] = True
    return out


def get_charge(charge_id: str) -> dict:
    p = provider()
    if not p: return {'ok': False, 'error': 'gateway_off'}
    if not charge_id or not all(ch.isalnum() or ch in '_-' for ch in charge_id): return {'ok': False, 'error': 'bad_id'}
    if p == 'omise':
        st, body = _omise('GET', '/charges/' + charge_id)
        if st != 200 or body.get('object') == 'error': return {'ok': False, 'error': _err(st, body)}
        out = _omise_norm(body)
    elif p == 'beam':
        st, body = _beam('GET', '/api/v1/charges/' + charge_id)
        if st != 200: return {'ok': False, 'error': _err(st, body)}
        body.setdefault('chargeId', charge_id)
        out = _beam_norm(body)
    else:
        st, body = _xendit('GET', '/v3/payment_requests/' + charge_id)
        if st != 200: return {'ok': False, 'error': _err(st, body)}
        body.setdefault('payment_request_id', charge_id)
        out = _xendit_norm(body)
    out['ok'] = True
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


def charge_id_from_webhook(d) -> str:
    """Providers name the charge id differently; pull out whatever looks like one. The id is only used as a lookup key
    for a charge we created ourselves, after which we fetch its real state from the provider."""
    if not isinstance(d, dict): return ''
    data = d.get('data') if isinstance(d.get('data'), dict) else {}
    for src in (data, d):
        for k in ('id', 'chargeId', 'charge_id', 'payment_request_id', 'paymentRequestId'):
            v = src.get(k)
            if isinstance(v, str) and v: return v
    inner = data.get('charge') if isinstance(data.get('charge'), dict) else {}
    return str(inner.get('id') or inner.get('chargeId') or '')


def can_simulate() -> bool:
    """Only providers with a documented test-mode 'pretend the buyer paid' call, and only in test mode."""
    return provider() == 'xendit' and mode() == 'test'


def simulate_payment(charge_id: str, amount_thb: float) -> dict:
    """TEST MODE ONLY. Ask Xendit to pretend the buyer paid this QR. Xendit then marks the payment request successful a moment
    later; our scheduler (or the pay page) notices by asking Xendit, exactly as it would for a real payment."""
    if not can_simulate(): return {'ok': False, 'error': 'not_available'}
    if not charge_id or not all(ch.isalnum() or ch in '_-' for ch in charge_id): return {'ok': False, 'error': 'bad_id'}
    st, body = _xendit('POST', f'/v3/payment_requests/{charge_id}/simulate', {'amount': round(float(amount_thb), 2)})
    if st not in (200, 201, 202): return {'ok': False, 'error': _err(st, body)}
    return {'ok': True}
