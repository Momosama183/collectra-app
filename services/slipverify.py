"""Automatic payment-slip verification against the bank (EasySlip or SlipOK).

Money never passes through Collectra. The buyer pays the seller's PromptPay, uploads the slip, and this module asks a
slip-verification service to read the slip's QR and confirm it with the bank. We then compare amount, receiver and date
ourselves. If anything is unclear the order stays in manual review - nothing is ever auto-rejected.

Environment (set on Render, never in chat or in git):
  COLLECTRA_SLIP_PROVIDER   easyslip | slipok | off   (default: easyslip if a key exists, else off)
  COLLECTRA_EASYSLIP_KEY    EasySlip API key
  COLLECTRA_SLIPOK_KEY      SlipOK API key        COLLECTRA_SLIPOK_BRANCH  SlipOK branch id
"""
from __future__ import annotations
import json, os, re, uuid, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta

TIMEOUT = 25
EASYSLIP_URL = os.getenv('COLLECTRA_EASYSLIP_URL') or 'https://api.easyslip.com/v1/verify'
SLIPOK_URL = 'https://api.slipok.com/api/line/apikey/%s'


def provider() -> str:
    p = (os.getenv('COLLECTRA_SLIP_PROVIDER') or '').strip().lower()
    if p == 'off': return 'off'
    if p == 'slipok': return 'slipok' if os.getenv('COLLECTRA_SLIPOK_KEY') and os.getenv('COLLECTRA_SLIPOK_BRANCH') else 'off'
    if p == 'easyslip' or not p: return 'easyslip' if os.getenv('COLLECTRA_EASYSLIP_KEY') else ('slipok' if (not p and os.getenv('COLLECTRA_SLIPOK_KEY') and os.getenv('COLLECTRA_SLIPOK_BRANCH')) else 'off')
    return 'off'


def enabled() -> bool: return provider() != 'off'


def _multipart(fields: dict, file_field: str, filename: str, mime: str, blob: bytes):
    b = uuid.uuid4().hex; out = []
    for k, v in fields.items():
        out.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    out.append(f'--{b}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n'.encode() + blob + b'\r\n')
    out.append(f'--{b}--\r\n'.encode())
    return b''.join(out), f'multipart/form-data; boundary={b}'


def _post(url, headers, body, ctype):
    req = urllib.request.Request(url, data=body, method='POST', headers={**headers, 'Content-Type': ctype, 'User-Agent': 'collectra/1.0'})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r: return r.status, json.loads(r.read().decode('utf-8') or '{}')
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read().decode('utf-8') or '{}')
        except Exception: return e.code, {}
    except Exception as e:
        return 0, {'message': 'network_error', 'detail': str(e)[:120]}


def _num(v):
    try: return round(float(v), 2)
    except Exception: return None


def _g(d, *path):
    for k in path:
        if not isinstance(d, dict): return None
        d = d.get(k)
    return d


def _parse_date(s):
    if not s: return None
    try:
        d = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
        return d if d.tzinfo else d.replace(tzinfo=timezone(timedelta(hours=7)))
    except Exception: return None


def _norm_easyslip(status, js):
    """Normalised result: ok, code, trans_ref, amount, date, receiver (list of masked strings), receiver_name, raw."""
    if status == 200 and isinstance(js.get('data'), dict):
        d = js['data']; rc = d.get('receiver') or {}
        cands = [_g(rc, 'account', 'proxy', 'account'), _g(rc, 'account', 'bank', 'account'), _g(rc, 'merchantId')]
        return {'ok': True, 'code': 'ok', 'trans_ref': str(d.get('transRef') or ''), 'amount': _num(_g(d, 'amount', 'amount')),
                'date': _parse_date(d.get('date')), 'receiver': [str(c) for c in cands if c],
                'receiver_name': str(_g(rc, 'account', 'name', 'th') or _g(rc, 'account', 'name', 'en') or ''),
                'sender_name': str(_g(d, 'sender', 'account', 'name', 'th') or ''), 'bank': str(_g(rc, 'bank', 'short') or '')}
    code = str(js.get('message') or ('network_error' if status == 0 else f'http_{status}'))
    out = {'ok': False, 'code': code}
    if code == 'duplicate_slip' and isinstance(js.get('data'), dict): out['trans_ref'] = str(js['data'].get('transRef') or '')
    return out


def _norm_slipok(status, js):
    d = js.get('data') if isinstance(js.get('data'), dict) else None
    if status == 200 and js.get('success') is not False and d:
        rc = d.get('receiver') or {}
        cands = [_g(rc, 'proxy', 'value'), _g(rc, 'account', 'value')]
        dt = None
        td, tt = str(d.get('transDate') or ''), str(d.get('transTime') or '')
        if re.fullmatch(r'\d{8}', td):
            try: dt = datetime.strptime(td + (tt[:8] if tt else '000000').replace(':', ''), '%Y%m%d%H%M%S').replace(tzinfo=timezone(timedelta(hours=7)))
            except Exception: dt = None
        if not dt: dt = _parse_date(d.get('transTimestamp'))
        return {'ok': True, 'code': 'ok', 'trans_ref': str(d.get('transRef') or ''), 'amount': _num(d.get('amount')), 'date': dt,
                'receiver': [str(c) for c in cands if c], 'receiver_name': str(rc.get('displayName') or rc.get('name') or ''),
                'sender_name': str(_g(d, 'sender', 'displayName') or ''), 'bank': str(d.get('receivingBank') or '')}
    # SlipOK errors: {"code":1012,"message":"..."} - 1012 duplicate, 1010 pending, 1006/1007 bad image/no QR, 1013/1014 mismatch
    c = js.get('code')
    mapping = {1012: 'duplicate_slip', 1010: 'slip_pending', 1006: 'invalid_image', 1007: 'qrcode_not_found', 1008: 'qrcode_not_found', 1009: 'slip_not_found', 1011: 'slip_not_found'}
    code = mapping.get(c) or ('network_error' if status == 0 else ('unauthorized' if status in (401, 403) else (f'slipok_{c}' if c else f'http_{status}')))
    return {'ok': False, 'code': code}


def verify(blob: bytes, mime: str, filename: str = 'slip.jpg') -> dict:
    """Ask the provider to verify one slip image. Never raises."""
    p = provider()
    if p == 'off': return {'ok': False, 'code': 'disabled'}
    if len(blob) > 4 * 1024 * 1024: return {'ok': False, 'code': 'image_size_too_large'}
    try:
        if p == 'easyslip':
            body, ct = _multipart({'checkDuplicate': 'false'}, 'file', filename, mime, blob)
            st, js = _post(EASYSLIP_URL, {'Authorization': 'Bearer ' + os.environ['COLLECTRA_EASYSLIP_KEY']}, body, ct)
            return _norm_easyslip(st, js)
        body, ct = _multipart({'log': 'false'}, 'files', filename, mime, blob)
        st, js = _post(SLIPOK_URL % os.environ['COLLECTRA_SLIPOK_BRANCH'], {'x-authorization': os.environ['COLLECTRA_SLIPOK_KEY']}, body, ct)
        return _norm_slipok(st, js)
    except Exception as e:
        return {'ok': False, 'code': 'error', 'detail': str(e)[:120]}


def receiver_matches(candidates, pid: str) -> bool:
    """Slips mask part of the receiver's number (e.g. xxx-xxx-1234). Compare what is visible with the seller's PromptPay ID."""
    pid = re.sub(r'\D', '', pid or '')
    if not pid: return False
    for c in candidates:
        s = re.sub(r'[^0-9xX*]', '', str(c)).lower().replace('*', 'x')
        digits = re.sub(r'\D', '', s)
        if len(digits) < 3: continue
        if len(s) == len(pid):
            if all(a == 'x' or a == b for a, b in zip(s, pid)): return True
            continue
        if len(s) == 9 and len(pid) == 10 and pid.startswith('0'):   # some banks drop the leading 0 of a mobile number
            if all(a == 'x' or a == b for a, b in zip(s, pid[1:])): return True
            continue
        if len(digits) >= 4 and digits in pid: return True
    return False


MESSAGES = {  # code -> (Thai, English) shown to the buyer
    'duplicate_slip': ('สลิปนี้ถูกใช้ไปแล้ว', 'This slip has already been used.'),
    'slip_pending': ('ธนาคารยังไม่อัปเดตรายการ กรุณารอ 2-5 นาทีแล้วอัปโหลดสลิปอีกครั้ง', 'The bank has not posted this transfer yet. Wait 2-5 minutes and upload again.'),
    'qrcode_not_found': ('อ่าน QR บนสลิปไม่ได้ ลองอัปโหลดภาพสลิปที่คมชัดและเห็น QR ครบ (ภาพสลิปต้นฉบับจากแอปธนาคาร)', 'Could not read the QR on the slip. Upload the original, sharp slip image showing the whole QR.'),
    'invalid_image': ('ไฟล์ภาพไม่ถูกต้อง', 'The image file is not valid.'),
    'image_size_too_large': ('ไฟล์ใหญ่เกิน 4 MB กรุณาลดขนาดภาพ', 'Image is larger than 4 MB. Please use a smaller file.'),
    'slip_not_found': ('ไม่พบรายการโอนนี้ในระบบธนาคาร ส่งให้ทีมงานตรวจสอบแล้ว', 'The bank has no record of this slip. Sent for manual review.'),
    'amount_mismatch': ('ยอดในสลิปไม่ตรงกับยอดที่ต้องชำระ ส่งให้ทีมงานตรวจสอบแล้ว', 'The slip amount does not match what you owe. Sent for manual review.'),
    'receiver_mismatch': ('บัญชีผู้รับในสลิปไม่ตรงกับร้านค้า ส่งให้ทีมงานตรวจสอบแล้ว', 'The slip receiver does not match the shop. Sent for manual review.'),
    'too_old': ('สลิปนี้ทำรายการก่อนที่คุณจะสั่งซื้อ ส่งให้ทีมงานตรวจสอบแล้ว', 'This transfer was made before the order. Sent for manual review.'),
    'already_paid': ('ร้านนี้ชำระเงินครบแล้ว', 'This shop is already paid.'),
    'unavailable': ('ระบบตรวจสลิปอัตโนมัติใช้ไม่ได้ชั่วคราว ส่งให้ทีมงานตรวจสอบแล้ว', 'Automatic slip checking is unavailable right now. Sent for manual review.'),
    'rate_limited': ('ตรวจสลิปบ่อยเกินไป กรุณารอสักครู่', 'Too many checks. Please wait a little.'),
    'disabled': ('ส่งสลิปให้ทีมงานตรวจสอบแล้ว', 'Slip sent for manual review.'),
    'ok': ('ชำระเงินสำเร็จ ระบบยืนยันกับธนาคารแล้ว', 'Payment confirmed with the bank.'),
}


def message(code: str) -> dict:
    th, en = MESSAGES.get(code) or MESSAGES['unavailable']
    return {'th': th, 'en': en}


def judge(res: dict, groups: list, order_created: str, seen_ref_owner=None) -> dict:
    """Decide what a verified slip means. groups: [{'store_id','amount','pid','paid'}]. Returns {'code', 'group'|None}."""
    if not res.get('ok'): return {'code': res.get('code', 'unavailable'), 'group': None}
    if seen_ref_owner is not None: return {'code': 'duplicate_slip', 'group': None}
    amt = res.get('amount')
    open_groups = [g for g in groups if not g.get('paid')]
    if not open_groups: return {'code': 'already_paid', 'group': None}
    same_amount = [g for g in open_groups if amt is not None and abs(g['amount'] - amt) <= 0.01]
    if not same_amount: return {'code': 'amount_mismatch', 'group': None}
    hit = next((g for g in same_amount if receiver_matches(res.get('receiver') or [], g.get('pid') or '')), None)
    if not hit: return {'code': 'receiver_mismatch', 'group': None}
    d, oc = res.get('date'), _parse_date(order_created)
    if d and oc and d < oc - timedelta(minutes=5): return {'code': 'too_old', 'group': None}
    return {'code': 'ok', 'group': hit}
