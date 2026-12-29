from __future__ import annotations
import json, os, sqlite3, mimetypes, secrets, socket, sys, traceback, shutil, tempfile, hashlib, hmac, re, time, threading, smtplib
from email.message import EmailMessage
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
from email.parser import BytesParser
from email.policy import default
from datetime import datetime, timezone, timedelta

ROOT=Path(__file__).resolve().parent
PUBLIC=ROOT/'public'
DATA=Path(os.getenv('COLLECTRA_DATA_DIR') or (ROOT/'data'))   # on Render: point this at the persistent disk
UPLOADS=DATA/'uploads'
REFERENCES=DATA/'references'
ID_DIR=DATA/'private'/'ids'   # national-ID photos live here, never under a publicly served folder
from services.db import init_db, connect, now_iso
from services.ai_service import AIService
from services import id_check
from services import slipverify
from services import gateway


def load_env():
    p=ROOT/'.env'
    if p.exists():
        for line in p.read_text(encoding='utf-8').splitlines():
            if '=' in line and not line.strip().startswith('#'):
                k,v=line.split('=',1); os.environ.setdefault(k.strip(),v.strip().strip('"').strip("'"))
load_env()
ADMIN_KEY_FROM_ENV=bool(os.getenv('COLLECTRA_ADMIN_KEY'))
ADMIN_KEY=os.getenv('COLLECTRA_ADMIN_KEY') or secrets.token_urlsafe(18)   # no well-known default: it guards seller ID photos
MAX_UPLOAD_BYTES=int(os.getenv('COLLECTRA_MAX_UPLOAD_MB','150'))*1024*1024
def load_ai():
    """The AI lives behind one object. Set COLLECTRA_AI_CLASS="package.module:ClassName" to plug in a different
    implementation (same methods, see AI_INTEGRATION.md) without editing this file."""
    spec=os.getenv('COLLECTRA_AI_CLASS','').strip()
    if spec:
        import importlib; mod,_,cls=spec.partition(':'); return getattr(importlib.import_module(mod),cls)(ROOT)
    return AIService(ROOT)
AI=load_ai()
_UNAVAILABLE='The AI service is unavailable right now, so this was sent to manual review.'
AI_FALLBACKS={
    'card':{'verdict':'Needs Manual Review','confidence':0,'summary':_UNAVAILABLE,'details':{'error':'ai_unavailable'},'provider':'unavailable'},
    'review':{'status':'Needs Review','confidence':0,'summary':_UNAVAILABLE,'checks':[],'warnings':['AI unavailable.']},
    'unboxing':{'status':'Needs Review','confidence':0,'summary':_UNAVAILABLE,'checks':[],'warnings':['AI unavailable.'],'matches_packing_card':None,'authenticity_status':'Needs Manual Review','authenticity_confidence':0},
    'step':{'ok':True,'message':''},
    'chat':'Our assistant is unavailable right now. Please tap Request Human Admin and a person will help you.',
}
def ai_call(fn,fallback,*a):
    """Whatever the AI does (error, timeout, bad output), the site keeps working and the item goes to manual review."""
    try:
        out=fn(*a)
        return out if out is not None else fallback
    except Exception:
        traceback.print_exc(); return fallback


class HttpErr(Exception):
    def __init__(self,status,msg,code=''): self.status=status; self.msg=msg; self.code=code

def json_bytes(obj): return json.dumps(obj,ensure_ascii=False).encode('utf-8')

def safe_filename(name:str)->str:
    name=Path(name or 'upload.bin').name
    base=''.join(c for c in name if c.isalnum() or c in '._-')[:80]
    return f"{secrets.token_hex(7)}_{base or 'upload.bin'}"

def save_upload(filename:str, data:bytes, folder=UPLOADS):
    folder.mkdir(parents=True,exist_ok=True)
    fn=safe_filename(filename); path=folder/fn; path.write_bytes(data)
    web_prefix='/references/' if folder==REFERENCES else '/uploads/'
    return path, web_prefix+fn

def parse_multipart(handler):
    ctype=handler.headers.get('Content-Type','')
    length=int(handler.headers.get('Content-Length','0') or 0)
    body=handler.rfile.read(length)
    raw=(f'Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n').encode()+body
    msg=BytesParser(policy=default).parsebytes(raw)
    fields={}; files={}
    if not msg.is_multipart(): return fields, files
    for part in msg.iter_parts():
        cd=part.get('Content-Disposition','')
        params=dict(part.get_params(header='content-disposition',failobj=[]))
        name=params.get('name'); filename=params.get('filename')
        if not name: continue
        payload=part.get_payload(decode=True) or b''
        if filename: files[name]=(filename,payload,part.get_content_type())
        else: fields[name]=payload.decode(part.get_content_charset() or 'utf-8',errors='replace')
    return fields,files

def store_with_rating(row, con):
    d=dict(row)
    stats=con.execute('SELECT ROUND(AVG(rating),1) rating, COUNT(*) review_count FROM reviews WHERE store_id=?',(row['id'],)).fetchone()
    d['rating']=stats['rating'] or 0; d['review_count']=stats['review_count'] or 0
    return d


# ---------------- trust layer (phase 1: no money handled) ----------------
CAP_PRICE=1000      # a new seller may list items up to this price (THB) ...
CAP_ORDERS=5        # ... until this many orders have shipped
REPORT_SLA_HOURS=24
REPORT_REASONS=('fake','not_as_described','no_shipment','other')
SRC_RE=re.compile(r'^[a-z0-9_-]{1,20}$')
TRACK_LOG={}; REPORT_LOG={}

def shipped_orders(con,store_id):
    return con.execute('''SELECT COUNT(DISTINCT o.id) c FROM orders o JOIN order_items oi ON oi.order_id=o.id
        JOIN products p ON p.id=oi.product_id WHERE p.store_id=? AND o.payment_status NOT IN ('pending','rejected','cancelled') AND o.tracking_number!=''
        ''',(store_id,)).fetchone()['c']

SLIP_LOG={}
def order_groups(con,oid):
    """One payment line per shop in an order (created on demand for orders made before this feature)."""
    for r in con.execute('''SELECT p.store_id, SUM(oi.unit_price*oi.qty) amt FROM order_items oi JOIN products p ON p.id=oi.product_id
        WHERE oi.order_id=? GROUP BY p.store_id''',(oid,)).fetchall():
        con.execute('INSERT OR IGNORE INTO order_payments(order_id,store_id,amount) VALUES(?,?,?)',(oid,r['store_id'],round(r['amt'],2)))
    out=[]
    for r in con.execute('''SELECT op.*,s.name store_name,s.promptpay_id pid FROM order_payments op LEFT JOIN stores s ON s.id=op.store_id
        WHERE op.order_id=? ORDER BY op.store_id''',(oid,)).fetchall():
        out.append({'store_id':r['store_id'],'store_name':r['store_name'] or '-','amount':r['amount'],'pid':r['pid'] or '','paid':r['status']=='paid','status':r['status'],'trans_ref':r['trans_ref'],'escrow':r['escrow']})
    return out

def refresh_order_payment(con,oid):
    gs=order_groups(con,oid); paid=[g for g in gs if g['paid']]
    if gs and len(paid)==len(gs): con.execute("UPDATE orders SET payment_status='paid',status=CASE WHEN status='Awaiting Payment' THEN 'Paid' ELSE status END WHERE id=?",(oid,))
    elif paid: con.execute("UPDATE orders SET payment_status='partially_paid' WHERE id=?",(oid,))
    return gs

# ---------------- escrow: Collectra holds the buyer's money until the buyer confirms ----------------
RELEASE_DAYS=int(os.getenv('COLLECTRA_RELEASE_DAYS','7'))      # auto-release this many days after the seller adds tracking
FEE_PCT=float(os.getenv('COLLECTRA_FEE_PCT','0'))               # Collectra's commission in percent (0 during launch)
MIN_PAYOUT=float(os.getenv('COLLECTRA_MIN_PAYOUT','100'))
DISPUTE_REASONS=('fake','not_as_described','not_received','other')
GW_LOCK=threading.Lock()
GW_FAIL={}
GW_BACKOFF=int(os.getenv('COLLECTRA_GW_BACKOFF','20') or 20)
BANKS=('KBANK','SCB','KTB','BBL','BAY','TTB','GSB','CIMB','UOB','KKP','LH','BAAC','GHB','ICBC','TISCO','OTHER')

def gateway_expired(iso):
    try: return datetime.fromisoformat(str(iso).replace('Z','+00:00'))<datetime.now(timezone.utc)-timedelta(seconds=30)
    except Exception: return False

def gateway_mark_paid(con,oid,ch):
    """ch is a charge we just fetched from the provider's API (never a webhook body). Marks every shop line of the order paid and held."""
    o=con.execute('SELECT total FROM orders WHERE id=?',(oid,)).fetchone()
    if not o or not ch.get('ok') or not ch.get('paid'): return False
    if con.execute("SELECT 1 FROM orders WHERE id=? AND status='Cancelled'",(oid,)).fetchone(): return False     # paid after we cancelled: goes to admin as a mismatch so it can be refunded
    row=con.execute('SELECT order_id,amount FROM gateway_charges WHERE charge_id=?',(ch['charge_id'],)).fetchone()
    if not row or row['order_id']!=oid or abs(float(row['amount'])-round(o['total'],2))>0.01: return False   # a charge we created ourselves, for exactly this order total
    if ch.get('amount') is not None and abs(float(ch['amount'])-round(o['total'],2))>0.01: return False   # and the provider agrees on the amount, when it reports one
    if (ch.get('currency') or 'thb')!='thb': return False
    if ch.get('order_id') and str(ch['order_id'])!=str(oid): return False
    now=now_iso(); order_groups(con,oid)
    rc=con.execute("UPDATE order_payments SET status='paid',method='gateway',trans_ref=?,paid_at=?,escrow='held',held_at=? WHERE order_id=? AND status!='paid'",(ch['charge_id'],now,now,oid))
    con.execute("UPDATE gateway_charges SET status='successful' WHERE charge_id=?",(ch['charge_id'],))
    refresh_order_payment(con,oid)
    if rc.rowcount: ev_paid(con,oid)
    return True

def release_line(con,oid,sid,allow=('held',)):
    r=con.execute('SELECT * FROM order_payments WHERE order_id=? AND store_id=?',(oid,sid)).fetchone()
    if not r or r['escrow'] not in allow: return False
    fee=round(r['amount']*FEE_PCT/100.0,2); now=now_iso()
    con.execute("UPDATE order_payments SET escrow='released',released_at=?,fee=? WHERE order_id=? AND store_id=?",(now,fee,oid,sid))
    con.execute('INSERT OR IGNORE INTO seller_ledger(store_id,order_id,kind,amount,note,created_at) VALUES(?,?,?,?,?,?)',(sid,oid,'sale',r['amount'],'',now))
    if fee>0: con.execute('INSERT OR IGNORE INTO seller_ledger(store_id,order_id,kind,amount,note,created_at) VALUES(?,?,?,?,?,?)',(sid,oid,'fee',-fee,'commission',now))
    ev_released(con,oid,sid,round(r['amount']-fee,2))
    return True

def run_auto_release(con):
    cut=(datetime.now(timezone.utc)-timedelta(days=RELEASE_DAYS)).isoformat(timespec='seconds')
    rows=con.execute("SELECT op.order_id,op.store_id FROM order_payments op JOIN orders o ON o.id=op.order_id WHERE op.escrow='held' AND o.shipped_at!='' AND o.shipped_at<?",(cut,)).fetchall()
    for r in rows: release_line(con,r['order_id'],r['store_id'])
    if rows: con.commit()
    return len(rows)

# ---------------------------------------------------------------- automation: notifications, scheduler, admin attention
SCHED={'last_tick':'','ticks':0,'last_error':'','last_run':{}}
DIGEST_HOUR=int(os.getenv('COLLECTRA_DIGEST_HOUR','8') or 8)
SHIP_NUDGE_HOURS=48
LATE_SHIP_HOURS=72
BKK=timezone(timedelta(hours=7))

def site_url(): return os.getenv('COLLECTRA_PUBLIC_URL','').rstrip('/') or 'https://collectra-app.onrender.com'
def bi(th,en,path=''):
    link=f'\n\n{site_url()}/{path}' if path else ''
    return f'{th}{link}\n\n---\n\n{en}{link}\n\nCollectra'

def queue_mail(con,to,subject,body,kind,ref):
    """Put an email in the outbox (a row per kind+ref+recipient, so it can never be sent twice). The scheduler sends it."""
    to=(to or '').strip()
    if not to: return False
    con.execute('INSERT OR IGNORE INTO outbox(to_addr,subject,body,kind,ref,created_at) VALUES(?,?,?,?,?,?)',(to,subject[:200],body,kind,str(ref),now_iso()))
    return True

def buyer_email(con,oid):
    r=con.execute("SELECT b.email FROM orders o JOIN buyers b ON ('buyer:'||b.id)=o.device_id WHERE o.id=?",(oid,)).fetchone()
    return r['email'] if r else ''
def store_emails(con,sid): return [r['email'] for r in con.execute("SELECT email FROM sellers WHERE store_id=? AND status='approved'",(sid,)).fetchall()]
def mail_buyer(con,oid,subject,body,kind,ref=None): queue_mail(con,buyer_email(con,oid),subject,body,kind,ref if ref is not None else oid)
def mail_store(con,sid,subject,body,kind,ref):
    for e in store_emails(con,sid): queue_mail(con,e,subject,body,kind,ref)
def mail_admin(con,subject,body,kind,ref): queue_mail(con,os.getenv('ADMIN_NOTIFY_EMAIL',''),subject,body,kind,ref)
def baht(n): return '฿{:,.2f}'.format(float(n))

def ev_paid(con,oid):
    gs=order_groups(con,oid); total=sum(g['amount'] for g in gs)
    mail_buyer(con,oid,f'Collectra: payment received for order #{oid} / ได้รับเงินออเดอร์ #{oid} แล้ว',
        bi(f'เราได้รับเงิน {baht(total)} สำหรับออเดอร์ #{oid} แล้ว Collectra พักเงินไว้อย่างปลอดภัยและจะโอนให้ร้านหลังคุณกดยืนยันว่าได้รับของ ร้านจะจัดส่งให้เร็วๆ นี้',
           f'We received {baht(total)} for order #{oid}. Collectra holds the money safely and pays the shop only after you confirm you received the items. The shop will ship soon.','#orders'),'paid',oid)
    for g in gs:
        mail_store(con,g['store_id'],f'Collectra: order #{oid} is paid, please ship / ออเดอร์ #{oid} จ่ายเงินแล้ว กรุณาจัดส่ง',
            bi(f'ออเดอร์ #{oid} จ่ายเงินแล้ว ยอดของร้านคุณ {baht(g["amount"])} กรุณาแพ็คของ อัดวิดีโอแพ็ค และใส่เลขพัสดุภายใน 2 วัน เงินจะเข้ายอดถอนได้หลังผู้ซื้อกดรับของ หรือ {RELEASE_DAYS} วันหลังคุณใส่เลขพัสดุ',
               f'Order #{oid} is paid. Your share is {baht(g["amount"])}. Please pack it, record the packing video and add the tracking number within 2 days. The money becomes withdrawable when the buyer confirms receipt, or {RELEASE_DAYS} days after you add tracking.','#seller'),'paid_seller',f'{oid}:{g["store_id"]}')

def ev_shipped(con,oid,tn):
    mail_buyer(con,oid,f'Collectra: order #{oid} has shipped / ออเดอร์ #{oid} จัดส่งแล้ว',
        bi(f'ร้านจัดส่งออเดอร์ #{oid} แล้ว เลขพัสดุ {tn} เมื่อได้รับของ กรุณาอัดวิดีโอแกะกล่อง แล้วกด "ยืนยันรับของ" ถ้ามีปัญหาให้กด "แจ้งปัญหา" ก่อนครบ {RELEASE_DAYS} วัน ไม่เช่นนั้นระบบจะโอนเงินให้ร้านอัตโนมัติ',
           f'The shop shipped order #{oid}. Tracking: {tn}. When it arrives, record an unboxing video and tap "Confirm received". If there is a problem, tap "Report a problem" within {RELEASE_DAYS} days; otherwise the money is paid to the shop automatically.','#orders'),'shipped',oid)

def ev_released(con,oid,sid,net):
    mail_store(con,sid,f'Collectra: {baht(net)} is now available / เงิน {baht(net)} พร้อมถอนแล้ว',
        bi(f'เงินจากออเดอร์ #{oid} จำนวน {baht(net)} (หลังหักค่าธรรมเนียม) เข้ายอดถอนได้แล้ว กดขอถอนได้ที่หน้าร้านของคุณ',
           f'{baht(net)} from order #{oid} (after fees) is now available. Request a payout from your seller dashboard.','#seller'),'released',f'{oid}:{sid}')

def ev_dispute_open(con,oid,sid,reason):
    mail_store(con,sid,f'Collectra: a buyer reported order #{oid} / ผู้ซื้อแจ้งปัญหาออเดอร์ #{oid}',
        bi(f'ผู้ซื้อแจ้งปัญหาออเดอร์ #{oid} ({reason}) เงินถูกพักไว้จนกว่าทีมงานจะตรวจสอบ กรุณาเตรียมหลักฐาน (วิดีโอแพ็ค เลขพัสดุ รูปสินค้า) ทีมงานจะติดต่อกลับ',
           f'A buyer reported order #{oid} ({reason}). The money is on hold until the team reviews it. Please keep your evidence ready (packing video, tracking, photos).','#seller'),'dispute_seller',f'{oid}:{sid}')
    mail_admin(con,f'Collectra: new dispute on order #{oid}',f'Order #{oid} / shop {sid}: {reason}. Open Admin > Escrow to decide.','dispute_admin',f'{oid}:{sid}')

def ev_dispute_done(con,dp,out):
    oid,sid=dp['order_id'],dp['store_id']
    if out=='release':
        th_b,en_b='ทีมงานตรวจแล้วและตัดสินให้เงินไปที่ร้าน','The team reviewed the case and decided to pay the shop.'
        th_s,en_s='ทีมงานตรวจแล้วและตัดสินให้ร้านได้รับเงิน เงินเข้ายอดถอนได้แล้ว','The team reviewed the case and decided in your favour. The money is now available.'
    else:
        th_b,en_b='ทีมงานตรวจแล้วและตัดสินให้คืนเงินคุณ ทีมงานจะโอนเงินคืนและแจ้งอีกครั้ง','The team reviewed the case and decided to refund you. We will transfer the refund and tell you again.'
        th_s,en_s='ทีมงานตรวจแล้วและตัดสินให้คืนเงินผู้ซื้อ','The team reviewed the case and decided to refund the buyer.'
    mail_buyer(con,oid,f'Collectra: decision on order #{oid} / ผลการตรวจออเดอร์ #{oid}',bi(f'ออเดอร์ #{oid}: {th_b}',f'Order #{oid}: {en_b}','#orders'),'dispute_done_buyer',f'{oid}:{sid}')
    mail_store(con,sid,f'Collectra: decision on order #{oid} / ผลการตรวจออเดอร์ #{oid}',bi(f'ออเดอร์ #{oid}: {th_s}',f'Order #{oid}: {en_s}','#seller'),'dispute_done_seller',f'{oid}:{sid}')

def ev_refunded(con,oid,sid):
    mail_buyer(con,oid,f'Collectra: refund sent for order #{oid} / โอนเงินคืนออเดอร์ #{oid} แล้ว',
        bi(f'ทีมงานโอนเงินคืนออเดอร์ #{oid} ให้คุณแล้ว',f'We have sent your refund for order #{oid}.','#orders'),'refunded',f'{oid}:{sid}')

def ev_payout(con,pr,act):
    if act=='paid':
        mail_store(con,pr['store_id'],f'Collectra: payout {baht(pr["amount"])} sent / โอนเงิน {baht(pr["amount"])} แล้ว',
            bi(f'เราโอนเงิน {baht(pr["amount"])} เข้าบัญชีที่คุณผูกไว้แล้ว',f'We transferred {baht(pr["amount"])} to your saved bank account.','#seller'),'payout',pr['id'])
    else:
        mail_store(con,pr['store_id'],f'Collectra: payout request not approved / คำขอถอนเงินไม่ผ่าน',
            bi('คำขอถอนเงินของคุณไม่ผ่านการอนุมัติ เงินถูกคืนเข้ายอดถอนได้แล้ว หากมีข้อสงสัยติดต่อทีมงาน','Your payout request was not approved. The money is back in your available balance. Contact the team if you have questions.','#seller'),'payout',pr['id'])

def state_get(con,k,default=''):
    r=con.execute('SELECT v FROM automation_state WHERE k=?',(k,)).fetchone(); return r['v'] if r else default
def state_set(con,k,v): con.execute('INSERT INTO automation_state(k,v,updated_at) VALUES(?,?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v,updated_at=excluded.updated_at',(k,v,now_iso()))

def flush_outbox(con,limit=15):
    """Send queued emails. Without SMTP they are marked 'skipped' (not kept for later, so a mail server set up next month does not
    suddenly send month-old news)."""
    if not smtp_configured():
        n=con.execute("UPDATE outbox SET status='skipped' WHERE status='pending'").rowcount; con.commit(); return {'sent':0,'skipped':n,'failed':0}
    sent=failed=0
    for r in con.execute("SELECT * FROM outbox WHERE status='pending' ORDER BY id LIMIT ?",(limit,)).fetchall():
        try:
            send_mail(r['to_addr'],r['subject'],r['body'])
            con.execute("UPDATE outbox SET status='sent',sent_at=?,attempts=attempts+1 WHERE id=?",(now_iso(),r['id'])); sent+=1
        except Exception as ex:
            at=r['attempts']+1
            con.execute("UPDATE outbox SET attempts=?,error=?,status=? WHERE id=?",(at,str(ex)[:200],'failed' if at>=3 else 'pending',r['id'])); failed+=1
        con.commit()
    return {'sent':sent,'skipped':0,'failed':failed}

def sched_poll_charges(con):
    """Ask the provider about every charge still waiting, so a buyer who paid and closed the page is still recorded (no need for webhooks)."""
    cut=(datetime.now(timezone.utc)-timedelta(hours=36)).isoformat(timespec='seconds'); n=0
    if not gateway.enabled(): return 0
    for ch in con.execute("SELECT charge_id,order_id FROM gateway_charges WHERE status='pending' AND created_at>? ORDER BY created_at DESC LIMIT 40",(cut,)).fetchall():
        with GW_LOCK:
            cur=con.execute('SELECT * FROM gateway_charges WHERE charge_id=?',(ch['charge_id'],)).fetchone()
            if not cur or cur['status']!='pending': continue
            res=gateway.get_charge(ch['charge_id'])
            if not res.get('ok'): continue
            if res['paid']:
                if gateway_mark_paid(con,ch['order_id'],res): n+=1
                else: con.execute("UPDATE gateway_charges SET status='mismatch' WHERE charge_id=?",(ch['charge_id'],))
            elif res['status'] in ('expired','failed','reversed') or gateway_expired(cur['expires_at']):
                con.execute("UPDATE gateway_charges SET status=? WHERE charge_id=?",(res['status'] if res['status']!='pending' else 'expired',ch['charge_id']))
            con.commit()
    return n

UNPAID_HOURS=float(os.getenv('COLLECTRA_UNPAID_HOURS','24') or 24)    # an order nobody pays within this many hours is cancelled and its stock goes back on the shelf

def cancel_unpaid_order(con,oid,reason='expired'):
    """Cancel an order that has not been paid at all and put its stock back. Returns 'cancelled', 'paid' (it was paid after all) or 'no'.
    Never touches an order with any payment, a slip waiting for review, or a charge that has just been paid at the provider."""
    o=con.execute('SELECT * FROM orders WHERE id=?',(oid,)).fetchone()
    if not o or o['status']!='Awaiting Payment' or o['payment_status']!='pending': return 'no'
    if con.execute("SELECT 1 FROM order_payments WHERE order_id=? AND status!='unpaid'",(oid,)).fetchone(): return 'no'
    if gateway.enabled():
        for ch in con.execute("SELECT * FROM gateway_charges WHERE order_id=? AND status='pending'",(oid,)).fetchall():
            res=gateway.get_charge(ch['charge_id'])
            if res.get('ok') and res.get('paid'):
                if gateway_mark_paid(con,oid,res): return 'paid'
                con.execute("UPDATE gateway_charges SET status='mismatch' WHERE charge_id=?",(ch['charge_id'],)); return 'no'
            if not res.get('ok'): return 'no'                      # cannot tell whether it was paid: leave it for the next pass
        con.execute("UPDATE gateway_charges SET status='cancelled' WHERE order_id=? AND status='pending'",(oid,))
    for it in con.execute('SELECT product_id,qty FROM order_items WHERE order_id=?',(oid,)).fetchall():
        con.execute('UPDATE products SET stock=stock+? WHERE id=?',(it['qty'],it['product_id']))
    con.execute("UPDATE orders SET status='Cancelled',payment_status='cancelled' WHERE id=?",(oid,))
    con.execute("UPDATE order_payments SET status='cancelled' WHERE order_id=?",(oid,))
    if reason=='expired':
        mail_buyer(con,oid,f'Collectra: order #{oid} was cancelled / ยกเลิกออเดอร์ #{oid} แล้ว',
            bi(f'ออเดอร์ #{oid} ถูกยกเลิกเพราะยังไม่ได้ชำระเงินภายใน {int(UNPAID_HOURS)} ชั่วโมง สินค้าถูกคืนเข้าร้านแล้ว หากยังต้องการ สั่งซื้อใหม่ได้เลย',
               f'Order #{oid} was cancelled because it was not paid within {int(UNPAID_HOURS)} hours. The items are back on sale; you can order again any time.','#home'),'unpaid_cancel',oid)
    return 'cancelled'

def sched_cancel_unpaid(con,hours=None):
    h=UNPAID_HOURS if hours is None else hours
    if h<0: return 0
    cut=(datetime.now(timezone.utc)-timedelta(hours=h)+timedelta(seconds=5 if h==0 else 0)).isoformat(timespec='seconds'); n=0
    for r in con.execute("SELECT id FROM orders WHERE status='Awaiting Payment' AND payment_status='pending' AND created_at<? ORDER BY id LIMIT 200",(cut,)).fetchall():
        with GW_LOCK:
            if cancel_unpaid_order(con,r['id'])=='cancelled': n+=1
            con.commit()
    return n

def sched_reminders(con):
    n=0; now=datetime.now(timezone.utc)
    if RELEASE_DAYS>2:
        cut=(now-timedelta(days=RELEASE_DAYS-2)).isoformat(timespec='seconds')
        for r in con.execute("SELECT op.order_id,op.store_id,op.amount FROM order_payments op JOIN orders o ON o.id=op.order_id WHERE op.escrow='held' AND o.shipped_at!='' AND o.shipped_at<?",(cut,)).fetchall():
            if queue_mail(con,buyer_email(con,r['order_id']),f'Collectra: money for order #{r["order_id"]} is released in 2 days / เงินออเดอร์ #{r["order_id"]} จะถูกโอนให้ร้านใน 2 วัน',
                bi(f'ถ้าคุณได้รับของครบและถูกต้องแล้ว ไม่ต้องทำอะไร ระบบจะโอนเงินให้ร้านเองใน 2 วัน หากมีปัญหา กรุณากด "แจ้งปัญหา" ในหน้าคำสั่งซื้อก่อนหน้านั้น',
                   'If you received everything and it is right, you do not need to do anything; the money goes to the shop automatically in 2 days. If something is wrong, tap "Report a problem" on your orders page before then.','#orders'),'release_soon',f'{r["order_id"]}:{r["store_id"]}'): n+=1
    cut=(now-timedelta(hours=SHIP_NUDGE_HOURS)).isoformat(timespec='seconds')
    for r in con.execute("SELECT op.order_id,op.store_id FROM order_payments op JOIN orders o ON o.id=op.order_id WHERE op.escrow='held' AND o.shipped_at='' AND op.held_at!='' AND op.held_at<?",(cut,)).fetchall():
        mail_store(con,r['store_id'],f'Collectra: please ship order #{r["order_id"]} / กรุณาจัดส่งออเดอร์ #{r["order_id"]}',
            bi(f'ออเดอร์ #{r["order_id"]} จ่ายเงินมาเกิน 2 วันแล้ว แต่ยังไม่มีเลขพัสดุ กรุณาจัดส่งและใส่เลขพัสดุ การส่งช้าทำให้คะแนนความน่าเชื่อถือของร้านลดลง',
               f'Order #{r["order_id"]} was paid over 2 days ago but has no tracking number yet. Please ship it and add the number. Late shipping lowers your trust score.','#seller'),'ship_nudge',f'{r["order_id"]}:{r["store_id"]}'); n+=1
    return n

def admin_attention(con):
    """Everything that needs a human, with counts. Zero-count items are left out."""
    now=datetime.now(timezone.utc); late=(now-timedelta(hours=LATE_SHIP_HOURS)).isoformat(timespec='seconds')
    def c(sql,*a): return con.execute(sql,a).fetchone()[0]
    gwe=None
    try:
        g=json.loads(state_get(con,'gw_error') or 'null')
        if g and datetime.fromisoformat(g['at'])>now-timedelta(hours=6): gwe=g['msg']
    except Exception: gwe=None
    mf=con.execute("SELECT COUNT(*) n,MAX(id) m FROM outbox WHERE status='failed' AND created_at>?",((now-timedelta(hours=48)).isoformat(timespec='seconds'),)).fetchone()
    mferr=''
    if mf['n']:
        r=con.execute('SELECT error FROM outbox WHERE id=?',(mf['m'],)).fetchone(); mferr=(r['error'] if r else '')[:140]
    items=[
      ('mailfail','Emails that could not be sent (last error: '+mferr+'). Use "Send test email" to check the settings.','อีเมลที่ส่งไม่ออก (ข้อผิดพลาดล่าสุด: '+mferr+') กด "ส่งอีเมลทดสอบ" เพื่อเช็กการตั้งค่า',mf['n'],'danger'),
      ('gateway','Payment provider refused to create a QR code: '+str(gwe),'ผู้ให้บริการชำระเงินไม่ยอมสร้าง QR: '+str(gwe),1 if gwe else 0,'danger'),
      ('mismatch','Payments that do not match an order (money received, check the provider dashboard)','เงินเข้าแต่ไม่ตรงออเดอร์ ต้องตรวจในหน้าผู้ให้บริการ',c("SELECT COUNT(*) FROM gateway_charges WHERE status='mismatch'"),'danger'),
      ('disputes','Open disputes to decide','ข้อพิพาทที่รอตัดสิน',c("SELECT COUNT(*) FROM disputes WHERE status='open'"),'warn'),
      ('refunds','Refunds to transfer to buyers','เงินที่ต้องโอนคืนผู้ซื้อ',c("SELECT COUNT(*) FROM order_payments WHERE escrow='refund_due'"),'warn'),
      ('payouts','Seller payout requests waiting','คำขอถอนเงินของร้านที่รอโอน',c("SELECT COUNT(*) FROM payouts WHERE status='requested'"),'warn'),
      ('slips','Slips that could not be confirmed automatically','สลิปที่ระบบยืนยันเองไม่ได้',c("SELECT COUNT(*) FROM orders WHERE payment_status IN ('slip_uploaded','partially_paid')"),'warn'),
      ('sellers','Seller applications waiting for review','ใบสมัครร้านค้าที่รอตรวจ',c("SELECT COUNT(*) FROM sellers WHERE status='pending'"),'info'),
      ('reports','Open reports','รายงานที่ยังไม่ปิด',c("SELECT COUNT(*) FROM reports WHERE status='open'"),'warn'),
      ('tickets','Open support tickets','ตั๋วขอความช่วยเหลือที่ยังเปิด',c("SELECT COUNT(*) FROM support_tickets WHERE status='open'"),'info'),
      ('late','Paid orders not shipped after %d hours'%LATE_SHIP_HOURS,'ออเดอร์ที่จ่ายแล้วแต่ยังไม่ส่งเกิน %d ชั่วโมง'%LATE_SHIP_HOURS,c("SELECT COUNT(*) FROM order_payments op JOIN orders o ON o.id=op.order_id WHERE op.escrow='held' AND o.shipped_at='' AND op.held_at!='' AND op.held_at<?",late),'info'),
    ]
    return [{'key':k,'en':en,'th':th,'count':n,'level':lv} for k,en,th,n,lv in items if n]

def build_digest(con):
    since=(datetime.now(timezone.utc)-timedelta(hours=24)).isoformat(timespec='seconds')
    att=admin_attention(con)
    paid=con.execute("SELECT COUNT(*) n,COALESCE(SUM(amount),0) a FROM order_payments WHERE method='gateway' AND paid_at>=?",(since,)).fetchone()
    rel=con.execute("SELECT COALESCE(SUM(amount),0) a FROM seller_ledger WHERE kind='sale' AND created_at>=?",(since,)).fetchone()['a']
    newd=con.execute("SELECT COUNT(*) FROM disputes WHERE created_at>=?",(since,)).fetchone()[0]
    news=con.execute("SELECT COUNT(*) FROM sellers WHERE created_at>=?",(since,)).fetchone()[0]
    if not att and not paid['n'] and not rel and not newd and not news: return None
    lines=['Collectra daily summary / สรุปประจำวัน','',f'Last 24 hours / 24 ชั่วโมงที่ผ่านมา: paid shop-lines {paid["n"]} ({baht(paid["a"])}), released to sellers {baht(rel)}, new disputes {newd}, new seller applications {news}','']
    if att:
        lines.append('Needs a human / ต้องมีคนดู:')
        lines+= [f'- {a["count"]} × {a["en"]} / {a["th"]}' for a in att]
    else: lines.append('Nothing needs a human right now. / ตอนนี้ไม่มีอะไรต้องให้คนดู')
    lines+=['',f'{site_url()}/#admin']
    return '\n'.join(lines)

def sched_digest(con):
    now=datetime.now(BKK); today=now.strftime('%Y-%m-%d')
    if now.hour<DIGEST_HOUR or state_get(con,'digest_date')==today: return False
    to=os.getenv('ADMIN_NOTIFY_EMAIL','')
    if not to: return False
    body=build_digest(con); state_set(con,'digest_date',today)
    if body: queue_mail(con,to,f'Collectra daily summary {today} / สรุปประจำวัน',body,'digest',today)
    return bool(body)

BACKUP_DIR=DATA/'backups'
BACKUP_KEEP=max(1,int(os.getenv('COLLECTRA_BACKUP_KEEP','7') or 7))

def make_backup():
    """Consistent copy of the database (SQLite online-backup API, safe while the site is running). Keeps the newest BACKUP_KEEP copies."""
    BACKUP_DIR.mkdir(parents=True,exist_ok=True)
    dest=BACKUP_DIR/('collectra-'+datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')+'.db')
    src=connect(); dst=sqlite3.connect(dest)
    try: src.backup(dst)
    finally: dst.close(); src.close()
    old=sorted(BACKUP_DIR.glob('collectra-*.db'))
    for f in old[:-BACKUP_KEEP]:
        try: f.unlink()
        except OSError: pass
    return dest

def last_backup():
    fs=sorted(BACKUP_DIR.glob('collectra-*.db')) if BACKUP_DIR.exists() else []
    if not fs: return None
    return {'file':fs[-1].name,'at':datetime.fromtimestamp(fs[-1].stat().st_mtime,timezone.utc).isoformat(timespec='seconds'),'count':len(fs),'mb':round(fs[-1].stat().st_size/1048576,2)}

def sched_backup(con):
    """Once a day (when the newest copy is older than 20 hours)."""
    lb=last_backup()
    if lb and (datetime.now(timezone.utc)-datetime.fromisoformat(lb['at'])).total_seconds()<20*3600: return 'fresh'
    return make_backup().name

def scheduler_tick():
    """One pass of every background job. Safe to run any time and as often as you like: each job only does work that is due."""
    con=connect(); out={}
    try:
        for name,fn in (('release',run_auto_release),('charges',sched_poll_charges),('unpaid',sched_cancel_unpaid),('reminders',sched_reminders),('digest',sched_digest),('backup',sched_backup),('mail',flush_outbox)):
            try: out[name]=fn(con); con.commit()
            except Exception as ex:
                traceback.print_exc(); out[name]='error: '+str(ex)[:120]; SCHED['last_error']=f'{name}: {str(ex)[:150]}'
        SCHED['last_tick']=now_iso(); SCHED['ticks']+=1; SCHED['last_run']=out
    finally: con.close()
    return out

def scheduler_loop():
    time.sleep(5); every=max(10,int(os.getenv('COLLECTRA_SCHED_SECONDS','60') or 60))
    while True:
        try: scheduler_tick()
        except Exception: traceback.print_exc()
        time.sleep(every)

def automation_status(con):
    mail={r['status']:r['n'] for r in con.execute('SELECT status,COUNT(*) n FROM outbox GROUP BY status').fetchall()}
    return {'scheduler':os.getenv('COLLECTRA_SCHEDULER','on').lower()!='off','last_tick':SCHED['last_tick'],'ticks':SCHED['ticks'],'last_error':SCHED['last_error'],
            'smtp':smtp_configured(),'admin_email':bool(os.getenv('ADMIN_NOTIFY_EMAIL')),'mail':mail,'digest_hour':DIGEST_HOUR,'backup':last_backup()}

def seller_balance(con,sid):
    avail=con.execute('SELECT COALESCE(SUM(amount),0) a FROM seller_ledger WHERE store_id=?',(sid,)).fetchone()['a']
    pend=con.execute("SELECT COALESCE(SUM(amount),0) a FROM order_payments WHERE store_id=? AND escrow IN ('held','disputed')",(sid,)).fetchone()['a']
    return round(avail,2),round(pend,2)

def mask_acct(a): return ('x'*max(0,len(a)-4)+a[-4:]) if a else ''

def months_since(iso):
    try:
        t=datetime.fromisoformat(iso)
        if t.tzinfo is None: t=t.replace(tzinfo=timezone.utc)
        return max(0,(datetime.now(timezone.utc)-t).days/30.0)
    except Exception: return 0

def trust_for(st,con):
    """Trust score 0-100 built only from facts we hold. Weights: identity 30, shipped orders 30 (full at 30),
    reviews 25 (scaled by count up to 5), no strikes 10 (-5 each), shop age 5 (full at 6 months)."""
    sid=st['id']
    sel=con.execute("SELECT 1 FROM sellers WHERE store_id=? AND status='approved' AND email_verified=1",(sid,)).fetchone()
    orders=shipped_orders(con,sid)
    rv=con.execute('SELECT AVG(rating) a, COUNT(*) c FROM reviews WHERE store_id=?',(sid,)).fetchone()
    avg=rv['a'] or 0; cnt=rv['c'] or 0
    strikes=con.execute('SELECT COUNT(*) c FROM strikes WHERE store_id=?',(sid,)).fetchone()['c']
    parts=[('identity',30 if (sel and st['verified']) else 0,30),
           ('sales',min(orders,30)/30*30,30),
           ('reviews',(max(0,(avg-3)/2)*25*min(1,cnt/5)) if cnt else 0,25),
           ('clean',max(0,10-5*strikes),10),
           ('age',min(months_since(st['created_at']),6)/6*5,5)]
    total=round(sum(x[1] for x in parts))
    suspended=bool(st['suspended']) if 'suspended' in st.keys() else False
    tier='suspended' if suspended else ('unverified' if not parts[0][1] else ('high' if total>=75 else 'ok' if total>=50 else 'new'))
    return {'total':total,'tier':tier,'orders':orders,'strikes':strikes,'new_seller':orders<CAP_ORDERS,'cap_price':CAP_PRICE,'cap_orders':CAP_ORDERS,
            'parts':[{'key':k,'score':round(v,1),'max':m} for k,v,m in parts]}

def link_stats(con,store_id=None):
    q='SELECT store_id,src,kind,COUNT(*) c FROM link_events'+(' WHERE store_id=?' if store_id else '')+' GROUP BY store_id,src,kind'
    out={}
    for r in con.execute(q,(store_id,) if store_id else ()).fetchall():
        o=out.setdefault(r['src'],{'src':r['src'],'views':0,'orders':0}); o['views' if r['kind']=='view' else 'orders']+=r['c']
    return sorted(out.values(),key=lambda x:-x['views'])

def rate_ok(log,key,limit,window=3600):
    now=time.time(); log[key]=[t for t in log.get(key,[]) if t>now-window]
    if len(log[key])>=limit: return False
    log[key].append(now); return True

# ---------------- phase 2: profiles, addresses, chat, PromptPay QR ----------------
try:
    import segno
except Exception:
    segno=None
import io
from PIL import Image, ImageOps
Image.MAX_IMAGE_PIXELS=40_000_000

def crc16_ccitt(data:bytes)->int:
    crc=0xFFFF
    for b in data:
        crc^=b<<8
        for _ in range(8): crc=((crc<<1)^0x1021)&0xFFFF if crc&0x8000 else (crc<<1)&0xFFFF
    return crc

def _tlv(tag,val): return f'{tag}{len(val):02d}{val}'

def valid_promptpay(v):
    """Returns the cleaned PromptPay ID (10-digit mobile number or 13-digit national/tax ID) or None."""
    d=re.sub(r'\D','',v or '')
    if re.fullmatch(r'0[689]\d{8}',d) or valid_thai_id(d): return d
    return None

def promptpay_payload(pid,amount):
    """Thai QR Payment (EMVCo) string for a PromptPay mobile number or national/tax ID with a fixed amount."""
    if len(pid)==10: acct=_tlv('01','0066'+pid[1:])
    else: acct=_tlv('02',pid)
    body=_tlv('00','01')+_tlv('01','12')+_tlv('29',_tlv('00','A000000677010111')+acct)+_tlv('53','764')+_tlv('54','%.2f'%amount)+_tlv('58','TH')+'6304'
    return body+'%04X'%crc16_ccitt(body.encode())

def qr_data_uri(payload):
    if not segno: return ''
    return segno.make(payload,error='m').svg_data_uri(scale=6,border=2)

def mask_pid(pid): return (pid[:3]+'-xxx-'+pid[-4:]) if len(pid)==10 else ('x-xxxx-xxxxx-'+pid[-3:-1]+'-'+pid[-1])

def public_name(b):
    return (b['nickname'] or '').strip() or display_name(b['full_name'])

def clean_text(v,maxlen,multiline=False):
    v=re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]','',str(v or '')).strip()
    if multiline: v=re.sub(r'\n{3,}','\n\n',v)
    else: v=re.sub(r'\s+',' ',v)
    return v[:maxlen]

def save_square_image(blob,prefix,size):
    """Re-encode an uploaded photo as a small square JPEG (drops EXIF/location data and any non-image payload)."""
    im=Image.open(io.BytesIO(blob)); im=ImageOps.exif_transpose(im).convert('RGB')
    im=ImageOps.fit(im,(size,size),Image.LANCZOS)
    fn=f'{prefix}_{secrets.token_hex(6)}.jpg'; UPLOADS.mkdir(parents=True,exist_ok=True)
    im.save(UPLOADS/fn,'JPEG',quality=85)
    return '/uploads/'+fn

ADDR_REQ=(('label',40),('name',80),('phone',20),('line1',200),('city',80),('province',80),('postal',10))
def addr_clean(d):
    out={}
    for k,m in ADDR_REQ:
        out[k]=clean_text(d.get(k),m)
        if not out[k]: return None,f'Please fill in: {k}'
    out['district']=clean_text(d.get('district'),80)
    ph=re.sub(r'[^\d+]','',out['phone'])
    if not 8<=len(ph.lstrip('+'))<=15: return None,'Enter a valid phone number'
    out['phone']=ph
    if not re.fullmatch(r'\d{5}',out['postal']): return None,'Postal code must be 5 digits'
    return out,None

CHAT_LOG={}; CHAT_FLAG_LOG={}; CHAT_LAST={}
CHAT_MAX=500
def chat_muted(con,author):
    r=con.execute('SELECT until FROM chat_mutes WHERE author=?',(author,)).fetchone()
    return bool(r and r['until']>time.time())

def kill_sessions(con,kind,acct_id,keep_hash=None):
    tbl,col=('buyer_sessions','buyer_id') if kind=='buyer' else ('seller_sessions','seller_id')
    if keep_hash: con.execute(f'DELETE FROM {tbl} WHERE {col}=? AND token_hash!=?',(acct_id,keep_hash))
    else: con.execute(f'DELETE FROM {tbl} WHERE {col}=?',(acct_id,))

# ---------------- seller accounts ----------------
LOGIN_FAILS={}          # "email|ip" -> [count, locked_until]
MAX_FAILS=5; LOCK_SECONDS=300
SESSION_DAYS=30
EMAIL_RE=re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')

def sha(x:str)->str: return hashlib.sha256(x.encode()).hexdigest()

def hash_password(pw:str, salt:bytes|None=None):
    salt=salt or secrets.token_bytes(16)
    h=hashlib.scrypt(pw.encode('utf-8'),salt=salt,n=2**14,r=8,p=1,dklen=32)
    return h.hex(), salt.hex()

def check_password(pw:str, h:str, salt:str)->bool:
    try: calc,_=hash_password(pw, bytes.fromhex(salt))
    except Exception: return False
    return hmac.compare_digest(calc,h)

def valid_thai_id(n:str)->bool:
    """13 digits with the official Thai national-ID check digit."""
    if not re.fullmatch(r'\d{13}',n or ''): return False
    total=sum(int(n[i])*(13-i) for i in range(12))
    return (11-total%11)%10==int(n[12])

def new_session(con, seller_id):
    tok=secrets.token_urlsafe(32)
    con.execute('INSERT INTO seller_sessions(token_hash,seller_id,expires_at,created_at) VALUES(?,?,?,?)',
        (sha(tok),seller_id,int(time.time())+SESSION_DAYS*86400,now_iso()))
    return tok

def save_private_id(seller_id, label, fn, blob):
    ID_DIR.mkdir(parents=True,exist_ok=True)
    ext=Path(fn or '').suffix.lower()
    if ext not in ('.jpg','.jpeg','.png','.webp','.heic'): ext='.jpg'
    path=ID_DIR/f'{seller_id}_{label}_{secrets.token_hex(6)}{ext}'
    path.write_bytes(blob); return path.name


CHALLENGE_SECRET=os.getenv('COLLECTRA_SECRET') or secrets.token_hex(32)   # signs the one-time selfie codes
CHALLENGE_MAX_AGE=1800
NEED_LOGIN='Please log in to continue'
REG_LOG={}   # ip -> recent buyer sign-up times
ANON_LOG={}; ANON_DAY=[]   # anonymous card checks: per-visitor and all-visitors timestamps (only used when COLLECTRA_ANON_VERIFY=on)
ANON_MAX_BYTES=int(os.getenv('COLLECTRA_ANON_MAX_MB','12'))*1024*1024
def anon_over_limit(ip):
    """Free checks without login cost real AI money, so they are capped per visitor per hour and for everyone per day."""
    now=time.time(); per_hour=int(os.getenv('COLLECTRA_ANON_PER_HOUR','8')); per_day=int(os.getenv('COLLECTRA_ANON_PER_DAY','50'))
    ANON_DAY[:]=[t for t in ANON_DAY if t>now-86400]; ANON_LOG[ip]=[t for t in ANON_LOG.get(ip,[]) if t>now-3600]
    if len(ANON_LOG[ip])>=per_hour: return 'You have used the free checks for this hour. Log in to keep checking, or try again later.'
    if len(ANON_DAY)>=per_day: return 'The free checks are full for today. Log in to check your card, or try again tomorrow.'
    return None
def anon_count(ip):
    now=time.time(); ANON_LOG.setdefault(ip,[]).append(now); ANON_DAY.append(now)
ADMIN_FAILS={}
RESET_FAILS={}   # email -> list of request timestamps (limits reset emails to 3 per hour)

def make_challenge():
    code=f'{secrets.randbelow(10000):04d}'; ts=int(time.time())
    sig=hmac.new(CHALLENGE_SECRET.encode(),f'{code}.{ts}'.encode(),'sha256').hexdigest()
    return {'code':code,'ts':ts,'sig':sig}

def challenge_ok(code,ts,sig)->bool:
    try: ts=int(ts)
    except Exception: return False
    if time.time()-ts>CHALLENGE_MAX_AGE or ts>time.time()+60: return False
    good=hmac.new(CHALLENGE_SECRET.encode(),f'{code}.{ts}'.encode(),'sha256').hexdigest()
    return hmac.compare_digest(good,sig or '')

def new_reset_token(con,seller_id,ttl):
    tok=secrets.token_urlsafe(32)
    con.execute('INSERT INTO seller_resets(token_hash,seller_id,expires_at,used,created_at) VALUES(?,?,?,0,?)',(sha(tok),seller_id,int(time.time())+ttl,now_iso()))
    return tok

def smtp_configured(): return bool(os.getenv('SMTP_HOST') or os.getenv('BREVO_API_KEY'))

def send_mail_api(to,subject,body):
    """Sends through Brevo's HTTPS API (no SMTP ports). Key lives only in the BREVO_API_KEY env var on Render."""
    import urllib.request, urllib.error
    from email.utils import parseaddr
    name,addr=parseaddr(os.getenv('BREVO_SENDER') or os.getenv('SMTP_FROM') or os.getenv('SMTP_USER') or '')
    if not addr: raise RuntimeError('Set SMTP_FROM (or BREVO_SENDER) to your verified sender address')
    payload={'sender':{'name':name or 'Collectra','email':addr},'to':[{'email':to}],'subject':subject,'textContent':body}
    req=urllib.request.Request(os.getenv('COLLECTRA_BREVO_URL','https://api.brevo.com/v3/smtp/email'),data=json.dumps(payload).encode('utf-8'),
        headers={'api-key':os.getenv('BREVO_API_KEY','').strip(),'content-type':'application/json','accept':'application/json'},method='POST')
    try:
        with urllib.request.urlopen(req,timeout=20) as r: r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError('Brevo HTTP %s: %s'%(e.code,e.read().decode('utf-8','replace')[:150]))

def send_mail(to,subject,body):
    if os.getenv('BREVO_API_KEY','').strip(): return send_mail_api(to,subject,body)
    msg=EmailMessage(); msg['Subject']=subject
    msg['From']=os.getenv('SMTP_FROM') or os.getenv('SMTP_USER') or 'no-reply@collectra.local'; msg['To']=to
    msg.set_content(body)
    port=int(os.getenv('SMTP_PORT','587'))
    host=os.getenv('SMTP_HOST','').strip()
    # port 465 speaks TLS from the first byte (SMTP_SSL); 587 starts plain and upgrades (STARTTLS). Mixing them gives "Connection unexpectedly closed".
    cm=smtplib.SMTP_SSL(host,port,timeout=15) if port==465 else smtplib.SMTP(host,port,timeout=15)
    with cm as sm:
        if port not in (25,465) and os.getenv('SMTP_STARTTLS','on').lower()!='off': sm.starttls()
        if os.getenv('SMTP_USER'): sm.login(os.getenv('SMTP_USER').strip(),os.getenv('SMTP_PASS','').replace(' ','').strip())
        sm.send_message(msg)

def smtp_diagnose():
    if os.getenv('BREVO_API_KEY','').strip(): return 'using Brevo API'
    """Walks through an SMTP login step by step and says where it stops. Never includes the password."""
    host=os.getenv('SMTP_HOST','').strip(); port=int(os.getenv('SMTP_PORT','587') or 587); user=(os.getenv('SMTP_USER') or '').strip()
    out=[f'host={host} port={port} user={user or "(none)"} starttls={os.getenv("SMTP_STARTTLS","on")}']
    try:
        import socket
        sk=socket.create_connection((host,port),10); sk.close(); out.append('1 network connect: OK')
    except Exception as ex:
        out.append('1 network connect: FAILED '+type(ex).__name__+' '+str(ex)[:90]); return ' | '.join(out)
    sm=None
    try:
        sm=smtplib.SMTP_SSL(host,port,timeout=15) if port==465 else smtplib.SMTP(host,port,timeout=15)
        out.append('2 server greeting: OK')
        sm.ehlo(); out.append('3 hello: OK')
        if port not in (25,465) and os.getenv('SMTP_STARTTLS','on').lower()!='off':
            sm.starttls(); sm.ehlo(); out.append('4 encryption: OK')
        if user:
            sm.login(user,os.getenv('SMTP_PASS','').replace(' ','').strip()); out.append('5 login: OK')
        out.append('ALL STEPS OK')
    except Exception as ex:
        out.append(f'FAILED at step {len(out)}: '+type(ex).__name__+' '+str(ex)[:140])
    finally:
        try:
            if sm: sm.close()
        except Exception: pass
    return ' | '.join(out)

def send_reset_email(to,link):
    send_mail(to,'Reset your Collectra password / รีเซ็ตรหัสผ่าน Collectra',
        f'Hi,\n\nSomeone asked to reset the password for your Collectra account.\nOpen this link within 1 hour to choose a new password:\n\n{link}\n\nIf this was not you, ignore this email. Your password stays the same.\n\n---\n\nมีผู้ขอรีเซ็ตรหัสผ่านบัญชี Collectra ของคุณ\nเปิดลิงก์ด้านบนภายใน 1 ชั่วโมงเพื่อตั้งรหัสผ่านใหม่ หากไม่ใช่คุณ โปรดเพิกเฉยต่ออีเมลนี้\n')


def issue_code(con,kind,account_id):
    code=f'{secrets.randbelow(10**6):06d}'
    con.execute('INSERT OR REPLACE INTO email_codes(kind,account_id,code_hash,expires_at,attempts) VALUES(?,?,?,?,0)',(kind,account_id,sha(f'{kind}:{account_id}:{code}'),int(time.time())+1800))
    return code

def check_code(con,kind,account_id,code):
    """Confirms the email if the 6-digit code is right. 5 wrong tries kills the code. Commits before raising."""
    row=con.execute('SELECT * FROM email_codes WHERE kind=? AND account_id=?',(kind,account_id)).fetchone()
    if not row or row['expires_at']<time.time(): raise HttpErr(400,'This code has expired or was never sent. Tap Resend to get a new one.')
    if row['attempts']>=5:
        con.execute('DELETE FROM email_codes WHERE kind=? AND account_id=?',(kind,account_id)); con.commit()
        raise HttpErr(429,'Too many wrong codes. Tap Resend to get a new one.')
    if hmac.compare_digest(sha(f'{kind}:{account_id}:{re.sub(chr(92)+"D","",code or "")}'),row['code_hash']):
        con.execute(f"UPDATE {'buyers' if kind=='buyer' else 'sellers'} SET email_verified=1 WHERE id=?",(account_id,))
        con.execute('DELETE FROM email_codes WHERE kind=? AND account_id=?',(kind,account_id)); con.commit(); return True
    con.execute('UPDATE email_codes SET attempts=attempts+1 WHERE kind=? AND account_id=?',(kind,account_id)); con.commit()
    left=4-row['attempts']
    raise HttpErr(400,'That code is not right.'+(f' {left} tries left.' if left>0 else ' Request a new code.'))

def notify(to,subject,body):
    """Send an email if SMTP is set up. Returns True when it was handed to the mail server."""
    if not (to and smtp_configured()): return False
    threading.Thread(target=send_mail,args=(to,subject,body),daemon=True).start(); return True

def send_verify_email(to,link,code):
    send_mail(to,f'{code} is your Collectra confirmation code / รหัสยืนยัน Collectra',
        f'Welcome to Collectra!\n\nYour confirmation code: {code}\n(valid for 30 minutes)\n\nType it into the site, or open this link instead:\n{link}\n\nThis makes sure we have the right email so you can always recover your account. If you did not sign up, ignore this email.\n\n---\n\nยินดีต้อนรับสู่ Collectra\nรหัสยืนยันของคุณ: {code} (ใช้ได้ 30 นาที)\nกรอกรหัสบนเว็บไซต์ หรือเปิดลิงก์ด้านบน เพื่อให้เรามีอีเมลที่ถูกต้องและกู้บัญชีของคุณได้เสมอ หากคุณไม่ได้สมัคร โปรดเพิกเฉยต่ออีเมลนี้\n')

def new_verify_token(con,kind,account_id):
    tok=secrets.token_urlsafe(32)
    con.execute('INSERT INTO email_verifications(token_hash,kind,account_id,expires_at,used,created_at) VALUES(?,?,?,?,0,?)',(sha(tok),kind,account_id,int(time.time())+48*3600,now_iso()))
    return tok

def deliver_verification(con,kind,account_id,email,base):
    """Create a link AND a 6-digit code and email both. With no SMTP configured they are printed to the terminal on a local machine only."""
    link=f"{base}/#verify-email/{new_verify_token(con,kind,account_id)}"; code=issue_code(con,kind,account_id)
    if smtp_configured(): threading.Thread(target=send_verify_email,args=(email,link,code),daemon=True).start()
    elif base.startswith(('http://localhost','http://127.0.0.1')): print(f'\n[Collectra] Email is not set up. Confirmation for {email}:\n  code: {code}\n  link: {link}\n')
    elif os.getenv('COLLECTRA_AUTO_VERIFY','on').lower()!='off':
        # Online with no mail server (small private test): nobody could ever receive the code, so confirm the email automatically.
        # Set up SMTP_HOST and this stops by itself; set COLLECTRA_AUTO_VERIFY=off to force real confirmation.
        con.execute(f"UPDATE {'buyers' if kind=='buyer' else 'sellers'} SET email_verified=1 WHERE id=?",(account_id,))
    return link

def run_id_check(seller_id,challenge,name,nid):
    """Background job: store advisory ID hints for the admin. Never blocks registration."""
    con=connect()
    try:
        sel=con.execute('SELECT id_front_path,id_selfie_path FROM sellers WHERE id=?',(seller_id,)).fetchone()
        res=id_check.run(AI,ID_DIR/sel['id_front_path'],ID_DIR/sel['id_selfie_path'],challenge,name,nid)
        con.execute('UPDATE sellers SET id_ai_json=? WHERE id=?',(json.dumps(res),seller_id)); con.commit()
    except Exception: traceback.print_exc()
    finally: con.close()


def new_buyer_session(con,buyer_id):
    tok=secrets.token_urlsafe(32)
    con.execute('INSERT INTO buyer_sessions(token_hash,buyer_id,expires_at,created_at) VALUES(?,?,?,?)',(sha(tok),buyer_id,int(time.time())+SESSION_DAYS*86400,now_iso()))
    return tok

def new_buyer_reset_token(con,buyer_id,ttl):
    tok=secrets.token_urlsafe(32)
    con.execute('INSERT INTO buyer_resets(token_hash,buyer_id,expires_at,used,created_at) VALUES(?,?,?,0,?)',(sha(tok),buyer_id,int(time.time())+ttl,now_iso()))
    return tok

def display_name(full):
    parts=(full or '').split()
    return (parts[0]+(' '+parts[-1][0]+'.' if len(parts)>1 else '')) if parts else 'Buyer'

def public_store(d):
    """Strip the private seller token before sending a store to a public (non-admin) endpoint."""
    d=dict(d); [d.pop(k,None) for k in ('token','promptpay_id','payout_bank','payout_account','payout_name')]; return d

def product_with_store(row, con):
    d=dict(row)
    st=con.execute('SELECT * FROM stores WHERE id=?',(row['store_id'],)).fetchone()
    if st:
        sd=store_with_rating(st,con)
        d['store_name']=sd['name']; d['store_verified']=bool(sd['verified']); d['store_rating']=sd['rating']
    d['verified']=bool(d['verified'])
    return d

class Handler(BaseHTTPRequestHandler):
    server_version='Collectra/1.0'
    def log_message(self, fmt,*args): print('[Collectra]',fmt%args)
    def sec_headers(self):
        self.send_header('X-Content-Type-Options','nosniff'); self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','same-origin'); self.send_header('Permissions-Policy','camera=(self), microphone=(self), geolocation=()')
        if self.headers.get('X-Forwarded-Proto')=='https': self.send_header('Strict-Transport-Security','max-age=31536000')
    def send_json(self,obj,status=200):
        b=json_bytes(obj); self.send_response(status); self.sec_headers(); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Content-Length',str(len(b))); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(b)
    def read_json(self):
        length=int(self.headers.get('Content-Length','0') or 0)
        raw=self.rfile.read(length) if length else b'{}'
        return json.loads(raw.decode('utf-8') or '{}')
    def client_ip(self):
        """Real visitor address. Behind Render's proxy client_address is the proxy itself, so read X-Forwarded-For."""
        xff=self.headers.get('X-Forwarded-For','').split(',')[0].strip()
        return xff or self.client_address[0]
    def public_base(self):
        base=os.getenv('COLLECTRA_PUBLIC_URL','').rstrip('/')
        if base: return base
        proto=self.headers.get('X-Forwarded-Proto','http'); return f"{proto}://{self.headers.get('Host','localhost')}"
    def buyer_auth(self,con):
        h=self.headers.get('Authorization','')
        if not h.startswith('Bearer '): return None
        return con.execute('''SELECT b.* FROM buyer_sessions bs JOIN buyers b ON b.id=bs.buyer_id
            WHERE bs.token_hash=? AND bs.expires_at>?''',(sha(h[7:].strip()),int(time.time()))).fetchone()
    def buyer_verified_owner(self,con):
        """Like buyer_owner, but the buyer must also have confirmed their email (needed to order, pay, review, verify cards)."""
        b=self.buyer_auth(con)
        if not b: return None
        if not b['email_verified']: raise HttpErr(403,'Please confirm your email first. Check your inbox for the link, or resend it from your Profile.','email_unverified')
        return f"buyer:{b['id']}"
    def buyer_owner(self,con):
        """The id every buyer-owned row (orders, addresses, favorites, reviews) is stored under: 'buyer:<id>'.
        It always comes from the login session, never from anything the browser sends."""
        b=self.buyer_auth(con); return f"buyer:{b['id']}" if b else None
    def admin_ok(self):
        given=self.headers.get('X-Admin-Key',''); ip=self.client_address[0]; rec=ADMIN_FAILS.get(ip,[0,0])
        if rec[1]>time.time(): raise HttpErr(429,'Too many wrong admin keys. Wait 15 minutes and try again.')
        if hmac.compare_digest(given,ADMIN_KEY): ADMIN_FAILS.pop(ip,None); return True
        if given:
            rec[0]+=1
            if rec[0]>=10: rec=[0,time.time()+900]
            ADMIN_FAILS[ip]=rec
        return False
    def seller_auth(self,con):
        """Return (seller_row, store_row) for a valid approved-seller session, else None."""
        h=self.headers.get('Authorization','')
        if not h.startswith('Bearer '): return None
        row=con.execute('''SELECT s.* FROM seller_sessions ss
            JOIN sellers s ON s.id=ss.seller_id
            WHERE ss.token_hash=? AND ss.expires_at>? AND s.status=?''',(sha(h[7:].strip()),int(time.time()),'approved')).fetchone()
        if not row: return None
        st=con.execute('SELECT * FROM stores WHERE id=?',(row['store_id'],)).fetchone()
        return (row,st) if st else None
    def do_GET(self):
        try:
            p=urlparse(self.path); path=unquote(p.path); q=parse_qs(p.query)
            if path.startswith('/api/'): return self.api_get(path,q)
            return self.serve_static(path)
        except HttpErr as e:
            self.send_json({'error':e.msg,'code':e.code},e.status)
        except Exception as e:
            traceback.print_exc(); self.send_json({'error':'Something went wrong on our side. Please try again.'},500)
    def do_POST(self):
        try:
            length=int(self.headers.get('Content-Length','0') or 0)
            if length > MAX_UPLOAD_BYTES:
                return self.send_json({'error':f'Upload is too large. Keep each file under {MAX_UPLOAD_BYTES//1024//1024} MB.'},413)
            p=urlparse(self.path); path=p.path
            if path.startswith('/api/'): return self.api_post(path)
            self.send_json({'error':'Not found'},404)
        except HttpErr as e:
            self.send_json({'error':e.msg,'code':e.code},e.status)
        except Exception as e:
            traceback.print_exc(); self.send_json({'error':'Something went wrong on our side. Please try again.'},500)
    def serve_static(self,path):
        if path.startswith('/uploads/'):
            base=UPLOADS; file=UPLOADS/path[len('/uploads/'):]
        elif path.startswith('/references/'):
            base=REFERENCES; file=REFERENCES/path[len('/references/'):]
        else:
            base=PUBLIC; rel='index.html' if path in ('','/') else path.lstrip('/')
            file=PUBLIC/rel
            if not file.exists() or file.is_dir(): file=PUBLIC/'index.html'
        try:
            # never serve anything outside the folder this URL is meant for (blocks ../ tricks to private files)
            file=file.resolve()
            if base.resolve() not in file.parents: return self.send_error(404)
            data=file.read_bytes()
        except (FileNotFoundError,IsADirectoryError,OSError):
            return self.send_error(404)
        mime=mimetypes.guess_type(str(file))[0] or 'application/octet-stream'
        self.send_response(200); self.sec_headers(); self.send_header('Content-Type',mime); self.send_header('Content-Length',str(len(data)))
        if file.name=='sw.js': self.send_header('Service-Worker-Allowed','/')
        self.end_headers(); self.wfile.write(data)
    def api_get(self,path,q):
        con=connect()
        try:
            if path=='/api/health': return self.send_json({'ok':True,'ai_provider':getattr(AI,'provider_name','custom')})
            if path=='/api/stores':
                rows=con.execute('SELECT * FROM stores ORDER BY verified DESC, id DESC').fetchall()
                out=[]
                for r in rows:
                    d=public_store(store_with_rating(r,con)); d['trust']=trust_for(r,con); out.append(d)
                return self.send_json(out)
            if path=='/api/store':
                sid=int(q.get('id',['0'])[0]); st=con.execute('SELECT * FROM stores WHERE id=?',(sid,)).fetchone()
                if not st: return self.send_json({'error':'Store not found'},404)
                data=public_store(store_with_rating(st,con)); data['trust']=trust_for(st,con); data['reviews']=[{'rating':r['rating'],'text':r['text'],'created_at':r['created_at'],'author':display_name(r['full_name'])} for r in con.execute("SELECT r.rating,r.text,r.created_at,b.full_name FROM reviews r LEFT JOIN buyers b ON ('buyer:'||b.id)=r.device_id WHERE r.store_id=? ORDER BY r.id DESC",(sid,)).fetchall()]
                data['products']=[] if st['suspended'] else [product_with_store(r,con) for r in con.execute('SELECT * FROM products WHERE store_id=? AND removed=0 ORDER BY id DESC',(sid,)).fetchall()]
                return self.send_json(data)
            if path=='/api/products':
                rows=con.execute('SELECT p.* FROM products p JOIN stores s ON s.id=p.store_id WHERE p.stock>0 AND p.removed=0 AND s.suspended=0 ORDER BY p.id ASC').fetchall(); return self.send_json([product_with_store(r,con) for r in rows])
            if path=='/api/favorites':
                device=self.buyer_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                
                rows=con.execute('''SELECT p.* FROM products p JOIN favorites f ON f.product_id=p.id WHERE f.device_id=? ORDER BY f.created_at DESC''',(device,)).fetchall()
                return self.send_json([product_with_store(r,con) for r in rows])
            if path=='/api/addresses':
                device=self.buyer_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                return self.send_json([dict(r) for r in con.execute('SELECT * FROM addresses WHERE device_id=? AND archived=0 ORDER BY is_default DESC,id DESC',(device,)).fetchall()])
            if path=='/api/orders':
                device=self.buyer_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                out=[]; run_auto_release(con)
                for r in con.execute('SELECT * FROM orders WHERE device_id=? ORDER BY id DESC',(device,)).fetchall():
                    d=dict(r); d['items']=[dict(x) for x in con.execute('SELECT * FROM order_items WHERE order_id=?',(r['id'],)).fetchall()]
                    d['escrow']=[{'store_id':g['store_id'],'store_name':g['store_name'],'amount':g['amount'],'status':g['status'],'escrow':g['escrow']} for g in order_groups(con,r['id'])]
                    d['release_at']=(datetime.fromisoformat(r['shipped_at'])+timedelta(days=RELEASE_DAYS)).isoformat(timespec='seconds') if r['shipped_at'] else ''
                    d['gateway']=gateway.enabled(); out.append(d)
                con.commit(); return self.send_json(out)
            if path=='/api/buyer/me':
                b=self.buyer_auth(con)
                if not b: return self.send_json({'error':NEED_LOGIN},401)
                return self.send_json({'ok':True,'buyer':{'email':b['email'],'full_name':b['full_name'],'phone':b['phone'],'email_verified':bool(b['email_verified'])}})
            if path=='/api/chat/channels':
                return self.send_json([dict(r) for r in con.execute('SELECT slug,name_en,name_th FROM chat_channels ORDER BY sort').fetchall()])
            if path=='/api/chat/messages':
                ch=q.get('channel',['general'])[0]
                if not con.execute('SELECT 1 FROM chat_channels WHERE slug=?',(ch,)).fetchone(): return self.send_json({'error':'Unknown channel'},404)
                try: after=int(q.get('after',['0'])[0] or 0)
                except ValueError: after=0
                cols='id,author,kind,name,avatar_url,text,created_at'
                if after>0: rows=con.execute(f'SELECT {cols} FROM chat_messages WHERE channel=? AND deleted=0 AND id>? ORDER BY id LIMIT 100',(ch,after)).fetchall()
                else: rows=list(reversed(con.execute(f'SELECT {cols} FROM chat_messages WHERE channel=? AND deleted=0 ORDER BY id DESC LIMIT 60',(ch,)).fetchall()))
                latest=con.execute('SELECT COALESCE(MAX(id),0) m FROM chat_messages WHERE channel=?',(ch,)).fetchone()['m']
                out=[]
                for r in rows:
                    d_=dict(r); kind_,_,aid_=d_['author'].partition(':'); d_['link_id']=0
                    if kind_=='buyer' and aid_.isdigit(): d_['link_id']=int(aid_)
                    elif kind_=='seller' and aid_.isdigit():
                        sl=con.execute('SELECT store_id FROM sellers WHERE id=?',(int(aid_),)).fetchone(); d_['link_id']=(sl['store_id'] or 0) if sl else 0
                    out.append(d_)
                return self.send_json({'messages':out,'latest':latest})
            if path=='/api/profile':
                try: bid=int(q.get('id',['0'])[0])
                except ValueError: bid=0
                b=con.execute('SELECT * FROM buyers WHERE id=? AND email_verified=1',(bid,)).fetchone()
                if not b: return self.send_json({'error':'Profile not found'},404)
                rv=con.execute('SELECT COUNT(*) c FROM reviews WHERE device_id=?',('buyer:%d'%bid,)).fetchone()['c']
                return self.send_json({'id':bid,'name':public_name(b),'avatar_url':b['avatar_url'],'bio':b['bio'],'fav_groups':b['fav_groups'],'joined':(b['created_at'] or '')[:7],'reviews':rv})
            if path=='/api/me/profile':
                b=self.buyer_auth(con)
                if not b: return self.send_json({'error':NEED_LOGIN},401)
                return self.send_json({'id':b['id'],'email':b['email'],'full_name':b['full_name'],'phone':b['phone'],'nickname':b['nickname'],'bio':b['bio'],'fav_groups':b['fav_groups'],'avatar_url':b['avatar_url'],'public_name':public_name(b),'email_verified':bool(b['email_verified']),'joined':(b['created_at'] or '')[:10]})
            if path=='/api/seller/store':
                auth=self.seller_auth(con)
                if not auth: return self.send_json({'error':'Please log in as a seller'},401)
                sel,st=auth
                return self.send_json({'id':st['id'],'name':st['name'],'description':st['description'],'logo_url':st['logo_url'],'promptpay_masked':mask_pid(st['promptpay_id']) if st['promptpay_id'] else '','promptpay_set':bool(st['promptpay_id'])})
            if path=='/api/seller/products':
                auth=self.seller_auth(con)
                if not auth: return self.send_json({'error':'Please log in as a seller'},401)
                sel,st=auth
                return self.send_json({'cap_price':CAP_PRICE if shipped_orders(con,st['id'])<CAP_ORDERS else 0,'products':[dict(r) for r in con.execute(
                    'SELECT id,title,category,price,stock,condition,image_url,created_at FROM products WHERE store_id=? AND removed=0 ORDER BY id DESC',(st['id'],)).fetchall()]})
            if path=='/api/order-pay':
                device=self.buyer_verified_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                try: oid=int(q.get('order_id',['0'])[0])
                except ValueError: oid=0
                o=con.execute('SELECT * FROM orders WHERE id=? AND device_id=?',(oid,device)).fetchone()
                if not o: return self.send_json({'error':'Order not found'},404)
                if o['status']=='Cancelled': return self.send_json({'order_id':oid,'total':round(o['total'],2),'cancelled':True,'mode':'gateway' if gateway.enabled() else 'slip','groups':[]})
                if gateway.enabled():
                    gs=order_groups(con,oid); out={'order_id':oid,'total':round(o['total'],2),'mode':'gateway','gateway_mode':gateway.mode(),
                        'groups':[{'store_id':g['store_id'],'store_name':g['store_name'],'amount':g['amount'],'status':g['status'],'escrow':g['escrow']} for g in gs]}
                    if all(g['paid'] for g in gs): out['paid']=True
                    else:
                        with GW_LOCK:
                            ch=con.execute("SELECT * FROM gateway_charges WHERE order_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1",(oid,)).fetchone()
                            if ch and ch['status']=='pending':
                                res=gateway.get_charge(ch['charge_id'])
                                if res.get('ok') and res['paid']:
                                    if gateway_mark_paid(con,oid,res): out['paid']=True
                                    else: con.execute("UPDATE gateway_charges SET status='mismatch' WHERE charge_id=?",(ch['charge_id'],))
                                    ch=None
                                elif res.get('ok') and (res['status'] in ('expired','failed','reversed') or gateway_expired(ch['expires_at'])):
                                    con.execute("UPDATE gateway_charges SET status=? WHERE charge_id=?",(res['status'] if res['status']!='pending' else 'expired',ch['charge_id'])); ch=None
                            if not out.get('paid') and con.execute("SELECT 1 FROM gateway_charges WHERE order_id=? AND status='mismatch'",(oid,)).fetchone():
                                out['qr_error']='payment_needs_review'; ch=None
                            elif not out.get('paid') and (not ch or ch['status']!='pending'):
                                fail=GW_FAIL.get(oid)
                                if fail and time.time()-fail[0]<GW_BACKOFF: res={'ok':False,'error':fail[1],'cached':True}     # do not hammer the provider while it is refusing
                                else: res=gateway.create_promptpay_charge(oid,round(o['total'],2))
                                if res.get('ok'):
                                    GW_FAIL.pop(oid,None); state_set(con,'gw_error','')
                                    qr=res.get('qr_data') or (gateway.fetch_qr_data_uri(res['qr_url']) if res.get('qr_url') else '')
                                    con.execute('INSERT INTO gateway_charges(charge_id,order_id,amount,status,qr_data,expires_at,created_at) VALUES(?,?,?,?,?,?,?)',(res['charge_id'],oid,round(o['total'],2),'pending',qr,res['expires_at'],now_iso()))
                                    ch=con.execute('SELECT * FROM gateway_charges WHERE charge_id=?',(res['charge_id'],)).fetchone()
                                else:
                                    out['qr_error']=res.get('error','')
                                    if not res.get('cached'):
                                        GW_FAIL[oid]=(time.time(),res.get('error','')); print('[gateway] could not create a QR for order',oid,':',res.get('error',''),flush=True)
                                        state_set(con,'gw_error',json.dumps({'at':now_iso(),'msg':str(res.get('error',''))[:160]}))
                            if ch and ch['status']=='pending': out['qr']=ch['qr_data']; out['expires_at']=ch['expires_at']
                        con.commit()
                        if out.get('paid'):
                            out['groups']=[{'store_id':g['store_id'],'store_name':g['store_name'],'amount':g['amount'],'status':g['status'],'escrow':g['escrow']} for g in order_groups(con,oid)]
                    out['payment_status']=con.execute('SELECT payment_status FROM orders WHERE id=?',(oid,)).fetchone()['payment_status']
                    return self.send_json(out)
                groups=[]
                for r in con.execute('''SELECT p.store_id, SUM(oi.unit_price*oi.qty) amt FROM order_items oi JOIN products p ON p.id=oi.product_id
                    WHERE oi.order_id=? GROUP BY p.store_id ORDER BY p.store_id''',(oid,)).fetchall():
                    st=con.execute('SELECT id,name,promptpay_id FROM stores WHERE id=?',(r['store_id'],)).fetchone()
                    amt=round(r['amt'],2); g={'store_id':r['store_id'],'store_name':st['name'] if st else '-','amount':amt,'configured':bool(st and st['promptpay_id'])}
                    og=[x for x in order_groups(con,oid) if x['store_id']==r['store_id']]; g['status']=og[0]['status'] if og else 'unpaid'
                    if g['configured'] and segno:
                        g['qr']=qr_data_uri(promptpay_payload(st['promptpay_id'],amt)); g['payee']=mask_pid(st['promptpay_id'])
                    groups.append(g)
                con.commit(); return self.send_json({'order_id':oid,'total':round(o['total'],2),'payment_status':o['payment_status'],'groups':groups,'qr_available':bool(segno),'auto_verify':slipverify.enabled(),'pay_check':o['pay_check'] if 'pay_check' in o.keys() else ''})
            if path=='/api/seller/balance':
                auth=self.seller_auth(con)
                if not auth: return self.send_json({'error':'Please log in as a seller'},401)
                sel,st=auth; run_auto_release(con); avail,pend=seller_balance(con,st['id'])
                return self.send_json({'available':avail,'pending':pend,'min_payout':MIN_PAYOUT,'release_days':RELEASE_DAYS,'fee_pct':FEE_PCT,
                    'account':{'bank':st['payout_bank'],'account':mask_acct(st['payout_account']),'name':st['payout_name'],'set':bool(st['payout_account'])},
                    'payouts':[dict(r) for r in con.execute('SELECT id,amount,status,ref,note,created_at,decided_at FROM payouts WHERE store_id=? ORDER BY id DESC LIMIT 20',(st['id'],)).fetchall()],
                    'ledger':[dict(r) for r in con.execute('SELECT order_id,kind,amount,created_at FROM seller_ledger WHERE store_id=? ORDER BY id DESC LIMIT 30',(st['id'],)).fetchall()]})
            if path=='/api/seller/challenge': return self.send_json(make_challenge())
            if path=='/api/seller/me':
                auth=self.seller_auth(con)
                if not auth: return self.send_json({'error':'Please log in as a seller'},401)
                sel,st=auth
                store=public_store(store_with_rating(st,con)); store['trust']=trust_for(st,con)
                return self.send_json({'ok':True,'seller':{'email':sel['email'],'full_name':sel['full_name']},'store':store,'links':link_stats(con,st['id'])})
            if path=='/api/seller-orders':
                auth=self.seller_auth(con)
                if not auth: return self.send_json({'error':'Please log in as a seller'},401)
                sel,st=auth
                rows=con.execute('''SELECT DISTINCT o.* FROM orders o
                    JOIN order_items oi ON oi.order_id=o.id
                    JOIN products p ON p.id=oi.product_id
                    WHERE p.store_id=? ORDER BY o.id DESC''',(st['id'],)).fetchall()
                out=[]
                for r in rows:
                    d=dict(r); d.pop('device_id',None)
                    d['ship_to']=None
                    order_groups(con,r['id']); op=con.execute('SELECT status,amount FROM order_payments WHERE order_id=? AND store_id=?',(r['id'],st['id'])).fetchone()
                    d['store_payment']=op['status'] if op else ''; d['store_amount']=op['amount'] if op else None
                    reveal=(op['status']=='paid') if op else False
                    if not reveal and r['payment_status']=='slip_uploaded' and not slipverify.enabled(): reveal=True
                    if reveal and r['address_id']:
                        ad=con.execute('SELECT name,phone,line1,district,city,province,postal FROM addresses WHERE id=?',(r['address_id'],)).fetchone()
                        d['ship_to']=dict(ad) if ad else None
                    d['items']=[dict(x) for x in con.execute('''SELECT oi.* FROM order_items oi
                        JOIN products p ON p.id=oi.product_id
                        WHERE oi.order_id=? AND p.store_id=?''',(r['id'],st['id'])).fetchall()]
                    out.append(d)
                return self.send_json({'store_name':st['name'],'orders':out})
            if path=='/api/admin/seller-id':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                sel=con.execute('SELECT * FROM sellers WHERE id=?',(int(q.get('seller_id',['0'])[0] or 0),)).fetchone()
                col='id_selfie_path' if q.get('which',['front'])[0]=='selfie' else 'id_front_path'
                if not sel or not sel[col]: return self.send_json({'error':'Not found'},404)
                f=ID_DIR/Path(sel[col]).name
                if not f.exists(): return self.send_json({'error':'File missing'},404)
                data=f.read_bytes(); self.send_response(200); self.sec_headers()
                self.send_header('Content-Type',mimetypes.guess_type(f.name)[0] or 'application/octet-stream')
                self.send_header('Content-Length',str(len(data))); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(data); return
            if path=='/api/admin/dashboard':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                apps=[{k:r[k] for k in ('id','email','full_name','shop_name','phone','id_last4','status','reject_reason','created_at','reviewed_at','id_challenge','id_source','selfie_source','reset_requested_at','email_verified')}
                      for r in con.execute("SELECT * FROM sellers ORDER BY (status='pending') DESC, id DESC").fetchall()]
                for a,r in zip(apps,con.execute("SELECT id_ai_json FROM sellers ORDER BY (status='pending') DESC, id DESC").fetchall()):
                    try: a['id_ai']=json.loads(r['id_ai_json']) if r['id_ai_json'] else None
                    except Exception: a['id_ai']=None
                buyers=[dict(r) for r in con.execute('SELECT id,email,full_name,phone,reset_requested_at,email_verified,created_at FROM buyers ORDER BY (reset_requested_at!=\'\') DESC, id DESC LIMIT 100').fetchall()]
                tickets=[dict(r) for r in con.execute('SELECT * FROM support_tickets ORDER BY id DESC LIMIT 50').fetchall()]
                verifs=[dict(r) for r in con.execute('SELECT * FROM verification_results ORDER BY id DESC LIMIT 50').fetchall()]
                stores=[public_store(store_with_rating(r,con)) for r in con.execute('SELECT * FROM stores ORDER BY id DESC').fetchall()]
                refs=[dict(r) for r in con.execute('SELECT * FROM reference_cards ORDER BY id DESC LIMIT 50').fetchall()]
                for stp,r in zip(stores,con.execute('SELECT * FROM stores ORDER BY id DESC').fetchall()): stp['trust']=trust_for(r,con)
                reports=[dict(r) for r in con.execute('''SELECT r.*,s.name store_name,p.title product_title FROM reports r LEFT JOIN stores s ON s.id=r.store_id
                    LEFT JOIN products p ON p.id=r.product_id ORDER BY (r.status='open') DESC, r.due_at ASC, r.id DESC LIMIT 100''').fetchall()]
                for r in reports: r.pop('reporter',None)
                strikes=[dict(r) for r in con.execute('SELECT k.*,s.name store_name FROM strikes k LEFT JOIN stores s ON s.id=k.store_id ORDER BY k.id DESC LIMIT 100').fetchall()]
                pay_review=[]
                for r in con.execute("SELECT id,total,slip_url,pay_check,created_at,payment_status FROM orders WHERE payment_status IN ('slip_uploaded','partially_paid') ORDER BY id DESC LIMIT 50").fetchall():
                    o=dict(r); o['groups']=[{k:g[k] for k in ('store_id','store_name','amount','status')} for g in order_groups(con,r['id'])]; pay_review.append(o)
                run_auto_release(con)
                disputes=[dict(r) for r in con.execute('''SELECT d.*,s.name store_name,o.total order_total,o.tracking_number,o.packing_video_url,o.unboxing_video_url,o.evidence_match_status,op.amount line_amount
                    FROM disputes d LEFT JOIN stores s ON s.id=d.store_id LEFT JOIN orders o ON o.id=d.order_id LEFT JOIN order_payments op ON op.order_id=d.order_id AND op.store_id=d.store_id
                    ORDER BY (d.status='open') DESC, d.id DESC LIMIT 60''').fetchall()]
                payouts=[dict(r) for r in con.execute('SELECT p.*,s.name store_name FROM payouts p LEFT JOIN stores s ON s.id=p.store_id ORDER BY (p.status=\'requested\') DESC,p.id DESC LIMIT 60').fetchall()]
                refunds=[dict(r) for r in con.execute("SELECT op.order_id,op.store_id,op.amount,s.name store_name FROM order_payments op LEFT JOIN stores s ON s.id=op.store_id WHERE op.escrow='refund_due' ORDER BY op.order_id").fetchall()]
                held=con.execute("SELECT COALESCE(SUM(amount),0) a FROM order_payments WHERE escrow IN ('held','disputed')").fetchone()['a']
                owed=con.execute("SELECT COALESCE(SUM(amount),0) a FROM seller_ledger").fetchone()['a']
                escrow={'on':gateway.enabled(),'mode':gateway.mode(),'held':round(held,2),'owed_to_sellers':round(owed,2),'release_days':RELEASE_DAYS,'fee_pct':FEE_PCT,'disputes':disputes,'payouts':payouts,'refunds':refunds,'can_simulate':gateway.can_simulate(),'pending_charges':[dict(r) for r in con.execute("SELECT charge_id,order_id,amount,created_at FROM gateway_charges WHERE status='pending' ORDER BY created_at DESC LIMIT 8").fetchall()] if gateway.can_simulate() else []}
                con.commit()
                return self.send_json({'attention':admin_attention(con),'automation':automation_status(con),'escrow':escrow,'payments_review':pay_review,'auto_verify':slipverify.enabled(),'buyers':buyers,'applications':apps,'tickets':tickets,'verifications':verifs,'stores':stores,'references':refs,'reports':reports,'strikes':strikes,'links':link_stats(con),'now':now_iso(),
                    'chat_flags':[dict(r) for r in con.execute('''SELECT f.id,f.message_id,f.reason,f.created_at,m.text,m.name,m.author,m.channel,m.deleted,
                        (SELECT COUNT(*) FROM chat_flags f2 WHERE f2.message_id=f.message_id) n FROM chat_flags f JOIN chat_messages m ON m.id=f.message_id
                        WHERE f.status='open' ORDER BY f.id DESC LIMIT 50''').fetchall()]})
            return self.send_json({'error':'Unknown endpoint'},404)
        finally: con.close()
    def api_post(self,path):
        con=connect()
        try:
            if path=='/api/favorites':
                d=self.read_json(); device=self.buyer_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                pid=int(d['product_id'])
                exists=con.execute('SELECT 1 FROM favorites WHERE device_id=? AND product_id=?',(device,pid)).fetchone()
                if exists: con.execute('DELETE FROM favorites WHERE device_id=? AND product_id=?',(device,pid)); active=False
                else: con.execute('INSERT INTO favorites VALUES(?,?,?)',(device,pid,now_iso())); active=True
                con.commit(); return self.send_json({'active':active})
            if path=='/api/reviews':
                d=self.read_json(); device=self.buyer_verified_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                sid=int(d['store_id']); rating=max(1,min(5,int(d['rating'])))
                bought=con.execute('''SELECT 1 FROM orders o JOIN order_items oi ON oi.order_id=o.id JOIN products p ON p.id=oi.product_id
                    WHERE o.device_id=? AND p.store_id=? AND o.payment_status NOT IN ('pending','cancelled','rejected') LIMIT 1''',(device,sid)).fetchone()
                if not bought: return self.send_json({'error':'Only buyers who have paid for an order from this shop can review it.'},403)
                text=(d.get('text') or '')[:800]
                old=con.execute('SELECT id FROM reviews WHERE store_id=? AND device_id=?',(sid,device)).fetchone()
                if old: con.execute('UPDATE reviews SET rating=?,text=?,created_at=? WHERE id=?',(rating,text,now_iso(),old['id']))
                else: con.execute('INSERT INTO reviews(store_id,device_id,rating,text,created_at) VALUES(?,?,?,?,?)',(sid,device,rating,text,now_iso()))
                con.commit(); return self.send_json({'ok':True,'updated':bool(old)})
            if path=='/api/verify-email':
                d=self.read_json(); tok=d.get('token') or ''
                row=con.execute('SELECT * FROM email_verifications WHERE token_hash=? AND expires_at>?',(sha(tok),int(time.time()))).fetchone()
                if not row: return self.send_json({'error':'This confirmation link is invalid or has expired. Log in and ask for a new one.'},400)
                tbl='buyers' if row['kind']=='buyer' else 'sellers'
                con.execute(f'UPDATE {tbl} SET email_verified=1 WHERE id=?',(row['account_id'],))
                con.execute('UPDATE email_verifications SET used=1 WHERE token_hash=?',(row['token_hash'],)); con.commit()
                return self.send_json({'ok':True,'kind':row['kind'],'message':'Email confirmed. Thank you!'})
            if path=='/api/buyer/verify-code':
                b=self.buyer_auth(con)
                if not b: return self.send_json({'error':NEED_LOGIN},401)
                if not b['email_verified']: check_code(con,'buyer',b['id'],(self.read_json().get('code') or ''))
                return self.send_json({'ok':True,'message':'Email confirmed. Thank you!'})
            if path=='/api/seller/verify-code':
                d=self.read_json(); email=(d.get('email') or '').strip().lower(); key='seller-code:'+email+'|'+self.client_address[0]; rec=LOGIN_FAILS.get(key,[0,0])
                if rec[1]>time.time(): return self.send_json({'error':'Too many failed attempts. Please wait a few minutes and try again.'},429)
                sel=con.execute('SELECT * FROM sellers WHERE email=?',(email,)).fetchone()
                if not (sel and check_password(d.get('password') or '',sel['password_hash'],sel['password_salt'])):
                    rec[0]+=1
                    if rec[0]>=MAX_FAILS: rec=[0,time.time()+LOCK_SECONDS]
                    LOGIN_FAILS[key]=rec; return self.send_json({'error':'Wrong email or password'},401)
                if not sel['email_verified']: check_code(con,'seller',sel['id'],(d.get('code') or ''))
                st=con.execute('SELECT status FROM sellers WHERE id=?',(sel['id'],)).fetchone()['status']
                return self.send_json({'ok':True,'message':('Email confirmed. You can log in now.' if st=='approved' or os.getenv('COLLECTRA_AUTO_APPROVE_SELLERS','off').lower()=='on' else 'Email confirmed. Your application will now be reviewed.')})
            if path=='/api/buyer/resend-verification':
                b=self.buyer_auth(con)
                if not b: return self.send_json({'error':NEED_LOGIN},401)
                if b['email_verified']: return self.send_json({'ok':True,'message':'Your email is already confirmed.'})
                recent=[t for t in RESET_FAILS.get('v:'+b['email'],[]) if t>time.time()-3600]
                if len(recent)>=3: return self.send_json({'error':'Too many requests. Try again in an hour.'},429)
                RESET_FAILS['v:'+b['email']]=recent+[time.time()]
                deliver_verification(con,'buyer',b['id'],b['email'],self.public_base()); con.commit()
                return self.send_json({'ok':True,'message':'We sent a new confirmation email. Check your inbox (and spam).'})
            if path=='/api/seller/resend-verification':
                d=self.read_json(); email=(d.get('email') or '').strip().lower(); pw=d.get('password') or ''
                sel=con.execute('SELECT * FROM sellers WHERE email=?',(email,)).fetchone()
                if not (sel and check_password(pw,sel['password_hash'],sel['password_salt'])): return self.send_json({'error':'Wrong email or password'},401)
                if sel['email_verified']: return self.send_json({'ok':True,'message':'Your email is already confirmed.'})
                recent=[t for t in RESET_FAILS.get('v:'+email,[]) if t>time.time()-3600]
                if len(recent)>=3: return self.send_json({'error':'Too many requests. Try again in an hour.'},429)
                RESET_FAILS['v:'+email]=recent+[time.time()]
                deliver_verification(con,'seller',sel['id'],email,self.public_base()); con.commit()
                return self.send_json({'ok':True,'message':'We sent a new confirmation email. Check your inbox (and spam).'})
            if path=='/api/admin/email-verify-link':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); kind='buyer' if d.get('kind')=='buyer' else 'seller'; tbl='buyers' if kind=='buyer' else 'sellers'
                row=con.execute(f'SELECT id FROM {tbl} WHERE id=?',(int(d['id']),)).fetchone()
                if not row: return self.send_json({'error':'Account not found'},404)
                link=f"{self.public_base()}/#verify-email/{new_verify_token(con,kind,row['id'])}"; con.commit()
                return self.send_json({'ok':True,'link':link})
            if path=='/api/buyer/register':
                d=self.read_json(); ip=self.client_ip()
                recent=[t for t in REG_LOG.get(ip,[]) if t>time.time()-3600]
                if len(recent)>=10: return self.send_json({'error':'Too many sign-ups from this network. Please try again later.'},429)
                email=(d.get('email') or '').strip().lower(); pw=d.get('password') or ''; name=(d.get('full_name') or '').strip()[:80]
                phone=re.sub(r'[^\d+]','',d.get('phone') or '')[:15]
                if not EMAIL_RE.match(email): return self.send_json({'error':'Enter a valid email address'},400)
                if len(pw)<8: return self.send_json({'error':'Password must be at least 8 characters'},400)
                if not name: return self.send_json({'error':'Please enter your name'},400)
                if con.execute('SELECT 1 FROM buyers WHERE email=?',(email,)).fetchone(): return self.send_json({'error':'An account with this email already exists. Try logging in.'},409)
                ph,salt=hash_password(pw)
                cur=con.execute('INSERT INTO buyers(email,password_hash,password_salt,full_name,phone,created_at) VALUES(?,?,?,?,?,?)',(email,ph,salt,name,phone,now_iso()))
                REG_LOG[ip]=recent+[time.time()]
                tok=new_buyer_session(con,cur.lastrowid); deliver_verification(con,'buyer',cur.lastrowid,email,self.public_base()); con.commit()
                return self.send_json({'ok':True,'session':tok,'buyer':{'email':email,'full_name':name,'phone':phone,'email_verified':bool(con.execute('SELECT email_verified FROM buyers WHERE id=?',(cur.lastrowid,)).fetchone()[0])}})
            if path=='/api/buyer/login':
                d=self.read_json(); email=(d.get('email') or '').strip().lower(); pw=d.get('password') or ''
                key='buyer:'+email+'|'+self.client_address[0]; rec=LOGIN_FAILS.get(key,[0,0])
                if rec[1]>time.time(): return self.send_json({'error':'Too many failed attempts. Please wait a few minutes and try again.'},429)
                b=con.execute('SELECT * FROM buyers WHERE email=?',(email,)).fetchone()
                if not (b and check_password(pw,b['password_hash'],b['password_salt'])):
                    rec[0]+=1
                    if rec[0]>=MAX_FAILS: rec=[0,time.time()+LOCK_SECONDS]
                    LOGIN_FAILS[key]=rec; return self.send_json({'error':'Wrong email or password'},401)
                LOGIN_FAILS.pop(key,None); tok=new_buyer_session(con,b['id']); con.commit()
                return self.send_json({'ok':True,'session':tok,'buyer':{'email':b['email'],'full_name':b['full_name'],'phone':b['phone'],'email_verified':bool(b['email_verified'])}})
            if path=='/api/buyer/logout':
                h=self.headers.get('Authorization','')
                if h.startswith('Bearer '): con.execute('DELETE FROM buyer_sessions WHERE token_hash=?',(sha(h[7:].strip()),)); con.commit()
                return self.send_json({'ok':True})
            if path=='/api/buyer/forgot':
                d=self.read_json(); email=(d.get('email') or '').strip().lower()
                generic={'ok':True,'message':'If that email has a Collectra account, we have sent a reset link. If you do not get it, contact Collectra support.'}
                b=con.execute('SELECT * FROM buyers WHERE email=?',(email,)).fetchone()
                if not b: return self.send_json(generic)
                recent=[t for t in RESET_FAILS.get('b:'+email,[]) if t>time.time()-3600]
                if len(recent)>=3: return self.send_json(generic)
                RESET_FAILS['b:'+email]=recent+[time.time()]
                con.execute('UPDATE buyers SET reset_requested_at=? WHERE id=?',(now_iso(),b['id']))
                if smtp_configured():
                    tok=new_buyer_reset_token(con,b['id'],3600); con.commit()
                    threading.Thread(target=send_reset_email,args=(email,f"{self.public_base()}/#buyer-reset/{tok}"),daemon=True).start()
                else: con.commit()
                return self.send_json(generic)
            if path=='/api/buyer/reset':
                d=self.read_json(); tok=d.get('token') or ''; pw=d.get('password') or ''
                if len(pw)<8: return self.send_json({'error':'Password must be at least 8 characters'},400)
                row=con.execute('SELECT * FROM buyer_resets WHERE token_hash=? AND used=0 AND expires_at>?',(sha(tok),int(time.time()))).fetchone()
                if not row: return self.send_json({'error':'This reset link is invalid or has expired. Request a new one.'},400)
                ph,salt=hash_password(pw)
                con.execute("UPDATE buyers SET password_hash=?,password_salt=?,reset_requested_at='' WHERE id=?",(ph,salt,row['buyer_id']))
                con.execute('UPDATE buyer_resets SET used=1 WHERE buyer_id=?',(row['buyer_id'],)); con.execute('DELETE FROM buyer_sessions WHERE buyer_id=?',(row['buyer_id'],))
                con.commit(); return self.send_json({'ok':True,'message':'Password changed. You can log in now.'})
            if path=='/api/admin/buyer-reset-link':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); b=con.execute('SELECT * FROM buyers WHERE id=?',(int(d['buyer_id']),)).fetchone()
                if not b: return self.send_json({'error':'Buyer not found'},404)
                tok=new_buyer_reset_token(con,b['id'],86400); con.commit()
                return self.send_json({'ok':True,'link':f"{self.public_base()}/#buyer-reset/{tok}",'expires_in_hours':24})
            if path=='/api/seller/order-tracking':
                auth=self.seller_auth(con)
                if not auth: return self.send_json({'error':'Please log in as a seller'},401)
                sel,st=auth; d=self.read_json(); oid=int(d['order_id']); tn=(d.get('tracking_number') or '').strip()[:60]
                if not tn: return self.send_json({'error':'Enter the tracking number'},400)
                if not con.execute('SELECT 1 FROM order_items oi JOIN products p ON p.id=oi.product_id WHERE oi.order_id=? AND p.store_id=?',(oid,st['id'])).fetchone():
                    return self.send_json({'error':'This store has no items in that order'},403)
                first=not con.execute('SELECT shipped_at FROM orders WHERE id=?',(oid,)).fetchone()['shipped_at']
                con.execute("UPDATE orders SET tracking_number=?,status='Shipped',shipped_at=CASE WHEN shipped_at='' THEN ? ELSE shipped_at END WHERE id=?",(tn,now_iso(),oid))
                if first: ev_shipped(con,oid,tn)
                con.commit()
                return self.send_json({'ok':True})
            if path=='/api/seller/register':
                fields,files=parse_multipart(self)
                email=fields.get('email','').strip().lower(); pw=fields.get('password','')
                name=fields.get('full_name','').strip(); shop=fields.get('shop_name','').strip()
                phone=re.sub(r'[^\d+]','',fields.get('phone',''))[:15]
                nid=re.sub(r'\D','',fields.get('id_number',''))
                chal=fields.get('challenge','')
                if not challenge_ok(chal,fields.get('challenge_ts',''),fields.get('challenge_sig','')):
                    return self.send_json({'error':'The selfie code expired. Reload the page, write the new code on paper and retake the selfie.'},400)
                if not EMAIL_RE.match(email): return self.send_json({'error':'Enter a valid email address'},400)
                if len(pw)<8: return self.send_json({'error':'Password must be at least 8 characters'},400)
                if not name or not shop: return self.send_json({'error':'Full name and shop name are required'},400)
                if not valid_thai_id(nid): return self.send_json({'error':'That national ID number is not valid. It must be 13 digits.'},400)
                for key,label in (('id_front','a photo of the front of your national ID card'),('id_selfie','a selfie holding your ID card')):
                    if key not in files: return self.send_json({'error':f'Please upload {label}'},400)
                    if not files[key][2].startswith('image/'): return self.send_json({'error':f'{key} must be an image'},400)
                if con.execute('SELECT 1 FROM sellers WHERE email=?',(email,)).fetchone():
                    return self.send_json({'error':'An account with this email already exists. Try logging in.'},409)
                idh=sha('collectra-id:'+nid)
                if con.execute("SELECT 1 FROM sellers WHERE id_hash=? AND status!='rejected'",(idh,)).fetchone():
                    return self.send_json({'error':'This national ID is already registered to another seller account'},409)
                ph,salt=hash_password(pw)
                src=lambda k: 'upload' if fields.get(k)=='upload' else 'camera'
                cur=con.execute('''INSERT INTO sellers(email,password_hash,password_salt,full_name,shop_name,phone,id_last4,id_hash,status,created_at,id_challenge,id_source,selfie_source)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',(email,ph,salt,name,shop,phone,nid[-4:],idh,'pending',now_iso(),chal,src('id_source'),src('selfie_source')))
                sid=cur.lastrowid
                front=save_private_id(sid,'front',files['id_front'][0],files['id_front'][1])
                selfie=save_private_id(sid,'selfie',files['id_selfie'][0],files['id_selfie'][1])
                con.execute('UPDATE sellers SET id_front_path=?,id_selfie_path=? WHERE id=?',(front,selfie,sid)); con.commit()
                deliver_verification(con,'seller',sid,email,self.public_base()); con.commit()
                threading.Thread(target=run_id_check,args=(sid,chal,name,nid),daemon=True).start()
                notify(os.getenv('ADMIN_NOTIFY_EMAIL',''),'New Collectra seller application',f'{name} ({email}) applied to sell as {shop}. Open the admin dashboard to review.')
                if os.getenv('COLLECTRA_AUTO_APPROVE_SELLERS','off').lower()=='on':
                    # Small private test: let sellers in right away. The ID photos are still saved for a later review, and the shop gets NO Verified badge.
                    con.execute('INSERT INTO stores(name,description,logo_url,verified,category,token,created_at) VALUES(?,?,?,?,?,?,?)',(shop,'New Collectra seller','',0,'Mixed',secrets.token_urlsafe(24),now_iso()))
                    store_id=con.execute('SELECT last_insert_rowid() id').fetchone()['id']
                    con.execute("UPDATE sellers SET status='approved',store_id=?,reviewed_at=? WHERE id=?",(store_id,now_iso(),sid)); con.commit()
                    return self.send_json({'ok':True,'auto_approved':True,'message':("Account created. We emailed you a 6-digit code. Confirm your email on the login page, then log in." if smtp_configured() else "Account created. You can log in now.")})
                if not smtp_configured(): return self.send_json({'ok':True,'message':"Account created. We will now review your ID. After approval you can log in."})
                return self.send_json({'ok':True,'message':"Account created. First, open the confirmation link we just emailed to you. We only review ID applications from confirmed emails. After approval you can log in."})
            if path=='/api/seller/login':
                d=self.read_json(); email=(d.get('email') or '').strip().lower(); pw=d.get('password') or ''
                key=email+'|'+self.client_address[0]; rec=LOGIN_FAILS.get(key,[0,0])
                if rec[1]>time.time(): return self.send_json({'error':'Too many failed attempts. Please wait a few minutes and try again.'},429)
                sel=con.execute('SELECT * FROM sellers WHERE email=?',(email,)).fetchone()
                ok=bool(sel) and check_password(pw,sel['password_hash'],sel['password_salt'])
                if not ok:
                    rec[0]+=1
                    if rec[0]>=MAX_FAILS: rec=[0,time.time()+LOCK_SECONDS]
                    LOGIN_FAILS[key]=rec
                    return self.send_json({'error':'Wrong email or password'},401)
                LOGIN_FAILS.pop(key,None)
                if smtp_configured() and not sel['email_verified']:
                    # Email is set up, so a seller must confirm it (6-digit code or link) before logging in.
                    return self.send_json({'error':'Please confirm your email first: enter the 6-digit code we emailed you in the box below, or open the link in that email. Did not get it? Tap Resend.','status':'email_unverified','email_verified':False},403)
                if sel['status']=='pending' and os.getenv('COLLECTRA_AUTO_APPROVE_SELLERS','off').lower()=='on':
                    # Small private test: a seller who registered before auto-approve was switched on is let in at first login (same rules as a new sign-up: no Verified badge).
                    shop=sel['shop_name'] or 'New seller'
                    con.execute('INSERT INTO stores(name,description,logo_url,verified,category,token,created_at) VALUES(?,?,?,?,?,?,?)',(shop,'New Collectra seller','',0,'Mixed',secrets.token_urlsafe(24),now_iso()))
                    store_id=con.execute('SELECT last_insert_rowid() id').fetchone()['id']
                    con.execute("UPDATE sellers SET status='approved',store_id=?,reviewed_at=? WHERE id=?",(store_id,now_iso(),sel['id'])); con.commit()
                    sel=con.execute('SELECT * FROM sellers WHERE id=?',(sel['id'],)).fetchone()
                if sel['status']=='pending': return self.send_json({'error':('Please confirm your email first: open the link we emailed you. ' if not sel['email_verified'] else '')+'Your account is still being reviewed. We will approve it once your ID is checked.','status':'pending','email_verified':bool(sel['email_verified'])},403)
                if sel['status']=='rejected': return self.send_json({'error':'Your seller application was not approved.'+((' Reason: '+sel['reject_reason']) if sel['reject_reason'] else ''),'status':'rejected'},403)
                st=con.execute('SELECT * FROM stores WHERE id=?',(sel['store_id'],)).fetchone()
                tok=new_session(con,sel['id']); con.commit()
                return self.send_json({'ok':True,'session':tok,'store':public_store(store_with_rating(st,con)),'seller':{'email':sel['email'],'full_name':sel['full_name']}})
            if path=='/api/seller/forgot':
                d=self.read_json(); email=(d.get('email') or '').strip().lower()
                generic={'ok':True,'message':'If that email belongs to an approved seller, we have sent a reset link. If email is not set up yet, ask Collectra support and we will send you a link after checking it is you.'}
                sel=con.execute("SELECT * FROM sellers WHERE email=? AND status='approved'",(email,)).fetchone()
                if not sel: return self.send_json(generic)
                recent=[t for t in RESET_FAILS.get(email,[]) if t>time.time()-3600]
                if len(recent)>=3: return self.send_json(generic)
                RESET_FAILS[email]=recent+[time.time()]
                con.execute('UPDATE sellers SET reset_requested_at=? WHERE id=?',(now_iso(),sel['id']))
                if smtp_configured():
                    tok=new_reset_token(con,sel['id'],3600); con.commit()
                    link=f"{self.public_base()}/#seller-reset/{tok}"
                    threading.Thread(target=send_reset_email,args=(email,link),daemon=True).start()
                else: con.commit()
                return self.send_json(generic)
            if path=='/api/seller/reset':
                d=self.read_json(); tok=d.get('token') or ''; pw=d.get('password') or ''
                if len(pw)<8: return self.send_json({'error':'Password must be at least 8 characters'},400)
                row=con.execute('SELECT * FROM seller_resets WHERE token_hash=? AND used=0 AND expires_at>?',(sha(tok),int(time.time()))).fetchone()
                if not row: return self.send_json({'error':'This reset link is invalid or has expired. Request a new one.'},400)
                ph,salt=hash_password(pw)
                con.execute('UPDATE sellers SET password_hash=?,password_salt=?,reset_requested_at=? WHERE id=?',(ph,salt,'',row['seller_id']))
                con.execute('UPDATE seller_resets SET used=1 WHERE seller_id=?',(row['seller_id'],))
                con.execute('DELETE FROM seller_sessions WHERE seller_id=?',(row['seller_id'],))   # log out every device
                con.commit(); return self.send_json({'ok':True,'message':'Password changed. You can log in now.'})
            if path=='/api/seller/logout':
                h=self.headers.get('Authorization','')
                if h.startswith('Bearer '):
                    con.execute('DELETE FROM seller_sessions WHERE token_hash=?',(sha(h[7:].strip()),)); con.commit()
                return self.send_json({'ok':True})
            if path=='/api/addresses':
                d=self.read_json(); device=self.buyer_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                a,err=addr_clean(d)
                if err: return self.send_json({'error':err},400)
                has=con.execute('SELECT 1 FROM addresses WHERE device_id=? AND archived=0',(device,)).fetchone()
                is_default=1 if (d.get('is_default',True) or not has) else 0
                if is_default: con.execute('UPDATE addresses SET is_default=0 WHERE device_id=?',(device,))
                con.execute('''INSERT INTO addresses(device_id,label,name,phone,line1,district,city,province,postal,is_default,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                    (device,a['label'],a['name'],a['phone'],a['line1'],a['district'],a['city'],a['province'],a['postal'],is_default,now_iso()))
                con.commit(); return self.send_json({'ok':True,'id':con.execute('SELECT last_insert_rowid() id').fetchone()['id']})
            if path=='/api/orders':
                d=self.read_json(); items=d.get('items',[]); device=self.buyer_verified_owner(con); address_id=d.get('address_id')
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                if not address_id or not con.execute('SELECT 1 FROM addresses WHERE id=? AND device_id=? AND archived=0',(address_id,device)).fetchone():
                    return self.send_json({'error':'Choose one of your own delivery addresses'},400)
                if not items: return self.send_json({'error':'Cart is empty'},400)
                total=0; resolved=[]
                con.execute('BEGIN IMMEDIATE')
                for item in items:
                    pid=int(item['product_id']); qty=max(1,int(item.get('qty',1))); p=con.execute('SELECT * FROM products WHERE id=?',(pid,)).fetchone()
                    if not p or p['stock']<qty: con.rollback(); return self.send_json({'error':f'Not enough stock for product {pid}'},409)
                    if p['removed'] or con.execute('SELECT suspended FROM stores WHERE id=?',(p['store_id'],)).fetchone()['suspended']: con.rollback(); return self.send_json({'error':'This item is no longer available'},409)
                    total+=p['price']*qty; resolved.append((p,qty)); con.execute('UPDATE products SET stock=stock-? WHERE id=?',(qty,pid))
                con.execute('INSERT INTO orders(device_id,total,address_id,status,payment_status,created_at) VALUES(?,?,?,?,?,?)',(device,total,address_id,'Awaiting Payment','pending',now_iso())); oid=con.execute('SELECT last_insert_rowid() id').fetchone()['id']
                for p,qty in resolved: con.execute('INSERT INTO order_items(order_id,product_id,title,qty,unit_price) VALUES(?,?,?,?,?)',(oid,p['id'],p['title'],qty,p['price']))
                srcmap=d.get('src') if isinstance(d.get('src'),dict) else {}
                for sid_ in {p['store_id'] for p,_ in resolved}:
                    sv=str(srcmap.get(str(sid_),''))
                    if SRC_RE.match(sv): con.execute('INSERT INTO link_events(store_id,src,kind,created_at) VALUES(?,?,?,?)',(sid_,sv,'order',now_iso()))
                order_groups(con,oid)
                con.commit(); return self.send_json({'ok':True,'order_id':oid,'total':round(total,2)})
            if path=='/api/evidence-step-check':
                if not (self.buyer_owner(con) or self.seller_auth(con)): return self.send_json({'error':NEED_LOGIN},401)
                fields,files=parse_multipart(self)
                if not files: return self.send_json({'error':'Frame image required'},400)
                key=next(iter(files)); fn,blob,mime=files[key]
                if not mime.startswith('image/'): return self.send_json({'error':'Frame must be an image'},400)
                step_text=fields.get('step_text','')[:300]; kind=fields.get('kind','packing')
                result=ai_call(AI.check_step_frame,AI_FALLBACKS['step'],blob,mime,step_text,kind)
                return self.send_json(result)
            if path in ('/api/payment-slip','/api/order-evidence'):
                fields,files=parse_multipart(self)
                if not files: return self.send_json({'error':'File required'},400)
                key=next(iter(files)); fn,blob,mime=files[key]
                oid=int(fields.get('order_id','0'))
                if not con.execute('SELECT 1 FROM orders WHERE id=?',(oid,)).fetchone():
                    return self.send_json({'error':'Order not found'},404)
                ai_result=None
                if path=='/api/payment-slip' and gateway.enabled():
                    return self.send_json({'error':'Payments through Collectra are detected automatically. No slip is needed. / ชำระผ่าน QR ของ Collectra ระบบตรวจพบอัตโนมัติ ไม่ต้องส่งสลิป'},400)
                if con.execute("SELECT 1 FROM orders WHERE id=? AND status='Cancelled'",(oid,)).fetchone() and path=='/api/payment-slip':
                    return self.send_json({'error':'This order was cancelled. Please place a new order. / ออเดอร์นี้ถูกยกเลิกแล้ว กรุณาสั่งซื้อใหม่'},409)
                if path=='/api/payment-slip':
                    me=self.buyer_verified_owner(con)
                    if not me: return self.send_json({'error':NEED_LOGIN},401)
                    if con.execute('SELECT device_id FROM orders WHERE id=?',(oid,)).fetchone()['device_id']!=me:
                        return self.send_json({'error':'This order does not belong to your account'},403)
                    if not mime.startswith('image/'):
                        return self.send_json({'error':'Payment slip must be an image'},400)
                    orow=con.execute('SELECT * FROM orders WHERE id=?',(oid,)).fetchone()
                    verify_on=slipverify.enabled(); vcode='disabled'
                    if verify_on and not rate_ok(SLIP_LOG,str(oid),6):
                        return self.send_json({'error':slipverify.message('rate_limited')['en'],'pay_check':'rate_limited','message':slipverify.message('rate_limited')},429)
                    saved_path,url=save_upload(fn,blob)
                    ai_result=ai_call(AI.verify_slip,AI_FALLBACKS['review'],saved_path)
                    groups=order_groups(con,oid); hit=None
                    if verify_on:
                        vres=slipverify.verify(blob,mime,fn)
                        ref=vres.get('trans_ref') or ''
                        owner=con.execute('SELECT 1 FROM slip_refs WHERE trans_ref=?',(ref,)).fetchone() if (vres.get('ok') and ref) else None
                        if vres.get('ok') and not ref: vres={'ok':False,'code':'unavailable'}
                        elif vres.get('code') in ('network_error','error','unauthorized','quota_exceeded','disabled') or str(vres.get('code','')).startswith(('http_','slipok_')): vres={'ok':False,'code':'unavailable'}
                        j=slipverify.judge(vres,groups,orow['created_at'],owner); vcode=j['code']; hit=j['group']
                        if hit:
                            try: con.execute('INSERT INTO slip_refs(trans_ref,order_id,store_id,amount,created_at) VALUES(?,?,?,?,?)',(ref,oid,hit['store_id'],hit['amount'],now_iso()))
                            except sqlite3.IntegrityError: hit=None; vcode='duplicate_slip'
                        if hit:
                            con.execute("UPDATE order_payments SET status='paid',trans_ref=?,method='slip_api',slip_url=?,paid_at=? WHERE order_id=? AND store_id=?",(ref,url,now_iso(),oid,hit['store_id']))
                    con.execute('''UPDATE orders SET slip_url=?,payment_status=CASE WHEN payment_status IN ('paid','partially_paid') THEN payment_status ELSE 'slip_uploaded' END,pay_check=?,
                        slip_ai_status=?,slip_ai_confidence=?,slip_ai_summary=?,slip_ai_json=? WHERE id=?''',
                        (url,vcode,ai_result.get('status',''),ai_result.get('confidence',0),
                         ai_result.get('summary',''),json.dumps(ai_result),oid))
                    refresh_order_payment(con,oid)
                    st_now=con.execute('SELECT payment_status FROM orders WHERE id=?',(oid,)).fetchone()['payment_status']
                    con.commit()
                    return self.send_json({'ok':True,'url':url,'ai':ai_result,'verified':bool(hit),'pay_check':vcode,'payment_status':st_now,'message':slipverify.message(vcode),'store':hit['store_name'] if hit else ''})
                else:
                    if not mime.startswith('video/'):
                        return self.send_json({'error':'Packing and unboxing evidence must be a video'},400)
                    kind=fields.get('kind','packing')
                    if kind not in ('packing','unboxing'):
                        return self.send_json({'error':'Evidence kind must be packing or unboxing'},400)
                    if kind=='packing':
                        auth=self.seller_auth(con)
                        if not auth: return self.send_json({'error':'Please log in as a seller to upload packing evidence'},401)
                        sel,st=auth
                        owns=con.execute('''SELECT 1 FROM order_items oi JOIN products p ON p.id=oi.product_id
                            WHERE oi.order_id=? AND p.store_id=?''',(oid,st['id'])).fetchone()
                        if not owns: return self.send_json({'error':'This store has no items in that order'},403)
                    else:
                        device=self.buyer_verified_owner(con)
                        if not device: return self.send_json({'error':NEED_LOGIN},401)
                        orow=con.execute('SELECT device_id FROM orders WHERE id=?',(oid,)).fetchone()
                        if not orow or orow['device_id']!=device:
                            return self.send_json({'error':'This order does not belong to your account'},403)
                    guide_steps=fields.get('guide_steps','[]')[:5000]
                    try:
                        parsed_steps=json.loads(guide_steps)
                        if not isinstance(parsed_steps,list) or len(parsed_steps)<5:
                            return self.send_json({'error':'Complete all guided video steps before upload'},400)
                    except Exception:
                        return self.send_json({'error':'Invalid guide-step data'},400)
                    saved_path,url=save_upload(fn,blob)
                    if kind=='packing':
                        ai_result=ai_call(AI.verify_packing_video,AI_FALLBACKS['review'],saved_path,parsed_steps)
                        con.execute('''UPDATE orders SET packing_video_url=?,packing_steps_json=?,packing_evidence_status=?,
                            packing_ai_status=?,packing_ai_confidence=?,packing_ai_summary=?,packing_ai_json=? WHERE id=?''',
                            (url,guide_steps,'uploaded',ai_result.get('status',''),ai_result.get('confidence',0),
                             ai_result.get('summary',''),json.dumps(ai_result),oid))
                    else:
                        prow=con.execute('SELECT packing_video_url FROM orders WHERE id=?',(oid,)).fetchone()
                        packing_path=None
                        if prow and prow['packing_video_url']:
                            candidate=UPLOADS/Path(prow['packing_video_url']).name
                            if candidate.exists(): packing_path=candidate
                        ai_result=ai_call(AI.verify_unboxing_video,AI_FALLBACKS['unboxing'],saved_path,parsed_steps,packing_path)
                        match_status='no_packing_video' if not packing_path else ai_result.get('status','Needs Review')
                        if packing_path and ai_result.get('matches_packing_card') is False:
                            match_status='Mismatch'
                        con.execute('''UPDATE orders SET unboxing_video_url=?,unboxing_steps_json=?,unboxing_evidence_status=?,
                            unboxing_ai_status=?,unboxing_ai_confidence=?,unboxing_ai_summary=?,unboxing_ai_json=?,evidence_match_status=? WHERE id=?''',
                            (url,guide_steps,'uploaded',ai_result.get('status',''),ai_result.get('confidence',0),
                             ai_result.get('summary',''),json.dumps(ai_result),match_status,oid))
                con.commit()
                resp={'ok':True,'url':url}
                if ai_result is not None: resp['ai']=ai_result
                return self.send_json(resp)
            if path=='/api/support-ticket':
                d=self.read_json(); con.execute('INSERT INTO support_tickets(device_id,email,message,status,created_at) VALUES(?,?,?,?,?)',(self.buyer_owner(con) or '',d.get('email',''),d.get('message','')[:1500],'open',now_iso())); con.commit(); return self.send_json({'ok':True,'message':'A human admin request has been created.'})
            if path=='/api/chat':
                d=self.read_json(); return self.send_json({'reply':ai_call(AI.chat,AI_FALLBACKS['chat'],d.get('message',''))})
            if path=='/api/products':
                fields,files=parse_multipart(self); auth=self.seller_auth(con)
                if not auth: return self.send_json({'error':'Please log in as a seller to list items'},401)
                sel,st=auth
                if st['suspended']: return self.send_json({'error':'This shop is suspended while Collectra reviews a report. Contact support.'},403)
                try: price_in=float(fields.get('price','0'))
                except ValueError: return self.send_json({'error':'Price must be a number'},400)
                if price_in<=0: return self.send_json({'error':'Price must be more than 0'},400)
                if price_in>CAP_PRICE and shipped_orders(con,st['id'])<CAP_ORDERS:
                    return self.send_json({'error':f'New sellers can list items up to {CAP_PRICE} THB until {CAP_ORDERS} orders have shipped. ผู้ขายใหม่ลงขายได้ไม่เกิน {CAP_PRICE} บาทต่อชิ้น จนกว่าจะจัดส่งครบ {CAP_ORDERS} ออเดอร์'},400)
                image_url=''
                if 'image' in files:
                    fn,blob,_=files['image']; _,image_url=save_upload(fn,blob)
                con.execute('''INSERT INTO products(store_id,title,category,price,stock,condition,image_url,verified,description,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)''',
                    (st['id'],fields.get('title','Untitled'),fields.get('category','Other'),float(fields.get('price','0')),int(fields.get('stock','1')),fields.get('condition','Like New'),image_url,int(st['verified']),fields.get('description','')[:1200],now_iso()))
                con.commit(); return self.send_json({'ok':True,'product_id':con.execute('SELECT last_insert_rowid() id').fetchone()['id']})
            if path=='/api/verify':
                anon_ip=None
                if not (self.buyer_verified_owner(con) or self.seller_auth(con)):
                    if os.getenv('COLLECTRA_ANON_VERIFY','off').lower()!='on': return self.send_json({'error':NEED_LOGIN},401)
                    anon_ip=self.client_ip(); why=anon_over_limit(anon_ip)
                    if why: return self.send_json({'error':why},429)
                    if int(self.headers.get('Content-Length','0') or 0)>ANON_MAX_BYTES: return self.send_json({'error':'The photos are too large. Keep the two photos under '+str(ANON_MAX_BYTES//1024//1024)+' MB in total, or log in.'},413)
                fields,files=parse_multipart(self)
                required=('front','back'); optional=('edges','surface')  # edges/surface are optional extra photos
                missing=[key for key in required if key not in files]
                if missing:
                    labels={'front':'front','back':'back','edges':'edges/corners detail','surface':'surface/logo/foil detail'}
                    return self.send_json({'error':'Required photo missing: '+', '.join(labels[x] for x in missing)},400)
                saved={}
                for key in required+optional:
                    if key not in files: continue
                    fn,blob,mime=files[key]
                    if not mime.startswith('image/'):
                        return self.send_json({'error':f'{key} must be an image'},400)
                    saved[key]=save_upload(fn,blob)
                category=fields.get('category',''); card_name=fields.get('card_name',''); device=self.buyer_owner(con) or ''
                refs=[]
                query='SELECT * FROM reference_cards WHERE 1=1'; params=[]
                if category: query+=' AND category=?'; params.append(category)
                if card_name: query+=' AND (card_name LIKE ? OR set_name LIKE ?)'; params += [f'%{card_name}%',f'%{card_name}%']
                query+=' ORDER BY id DESC LIMIT 3'
                for r in con.execute(query,params).fetchall():
                    p=REFERENCES/Path(r['image_url']).name
                    if p.exists(): refs.append(p)
                if anon_ip: anon_count(anon_ip)
                result=ai_call(AI.verify,AI_FALLBACKS['card'],saved['front'][0],saved['back'][0],saved['edges'][0] if 'edges' in saved else None,saved['surface'][0] if 'surface' in saved else None,category,card_name,refs)
                if anon_ip and shutil.disk_usage(DATA).free<int(os.getenv('COLLECTRA_ANON_KEEP_MIN_FREE_MB','300'))*1024*1024:
                    # disk nearly full: keep the verdict but not the photos, so the database never runs out of room
                    for v in saved.values():
                        try: v[0].unlink()
                        except Exception: pass
                    saved={k:(v[0],'') for k,v in saved.items()}
                con.execute('''INSERT INTO verification_results(device_id,category,card_name,verdict,confidence,summary,details_json,front_url,back_url,edges_url,surface_url,provider,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (device,category,card_name,result['verdict'],result['confidence'],result['summary'],json.dumps(result['details']),saved['front'][1],saved['back'][1],saved['edges'][1] if 'edges' in saved else '',saved['surface'][1] if 'surface' in saved else '',result['provider'],now_iso()))
                con.commit(); return self.send_json(result)
            if path=='/api/addresses/update':
                d=self.read_json(); device=self.buyer_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                aid=int(d.get('id',0) or 0)
                if not con.execute('SELECT 1 FROM addresses WHERE id=? AND device_id=? AND archived=0',(aid,device)).fetchone(): return self.send_json({'error':'Address not found'},404)
                a,err=addr_clean(d)
                if err: return self.send_json({'error':err},400)
                if d.get('is_default'): con.execute('UPDATE addresses SET is_default=0 WHERE device_id=?',(device,))
                con.execute('UPDATE addresses SET label=?,name=?,phone=?,line1=?,district=?,city=?,province=?,postal=?'+(',is_default=1' if d.get('is_default') else '')+' WHERE id=?',
                    (a['label'],a['name'],a['phone'],a['line1'],a['district'],a['city'],a['province'],a['postal'],aid))
                con.commit(); return self.send_json({'ok':True})
            if path in ('/api/addresses/delete','/api/addresses/default'):
                d=self.read_json(); device=self.buyer_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                aid=int(d.get('id',0) or 0)
                row=con.execute('SELECT * FROM addresses WHERE id=? AND device_id=? AND archived=0',(aid,device)).fetchone()
                if not row: return self.send_json({'error':'Address not found'},404)
                if path.endswith('default'):
                    con.execute('UPDATE addresses SET is_default=0 WHERE device_id=?',(device,)); con.execute('UPDATE addresses SET is_default=1 WHERE id=?',(aid,))
                else:
                    # archived, not erased: past orders still show where they were shipped
                    con.execute('UPDATE addresses SET archived=1,is_default=0 WHERE id=?',(aid,))
                    if row['is_default']:
                        nxt=con.execute('SELECT id FROM addresses WHERE device_id=? AND archived=0 ORDER BY id DESC LIMIT 1',(device,)).fetchone()
                        if nxt: con.execute('UPDATE addresses SET is_default=1 WHERE id=?',(nxt['id'],))
                con.commit(); return self.send_json({'ok':True})
            if path=='/api/me/profile':
                d=self.read_json(); b=self.buyer_auth(con)
                if not b: return self.send_json({'error':NEED_LOGIN},401)
                nick=clean_text(d.get('nickname'),24)
                if nick and (len(nick)<2 or re.search(r'admin|collectra|แอดมิน',nick,re.I)): return self.send_json({'error':'Pick a nickname of 2-24 characters that does not include "admin" or "Collectra".'},400)
                con.execute('UPDATE buyers SET nickname=?,bio=?,fav_groups=? WHERE id=?',(nick,clean_text(d.get('bio'),300,True),clean_text(d.get('fav_groups'),120),b['id']))
                con.commit(); return self.send_json({'ok':True})
            if path in ('/api/me/avatar','/api/seller/logo'):
                if int(self.headers.get('Content-Length','0') or 0)>6*1024*1024: return self.send_json({'error':'Image is too large (max 6 MB)'},413)
                if path=='/api/me/avatar':
                    b=self.buyer_auth(con)
                    if not b: return self.send_json({'error':NEED_LOGIN},401)
                else:
                    auth=self.seller_auth(con)
                    if not auth: return self.send_json({'error':'Please log in as a seller'},401)
                fields,files=parse_multipart(self)
                if 'image' not in files: return self.send_json({'error':'Choose an image'},400)
                try: url=save_square_image(files['image'][1],'av' if path=='/api/me/avatar' else 'logo',256 if path=='/api/me/avatar' else 512)
                except Exception: return self.send_json({'error':'That file is not a usable image. Try a JPG or PNG photo.'},400)
                if path=='/api/me/avatar': con.execute('UPDATE buyers SET avatar_url=? WHERE id=?',(url,b['id']))
                else: con.execute('UPDATE stores SET logo_url=? WHERE id=?',(url,auth[1]['id']))
                con.commit(); return self.send_json({'ok':True,'url':url})
            if path=='/api/seller/store':
                d=self.read_json(); auth=self.seller_auth(con)
                if not auth: return self.send_json({'error':'Please log in as a seller'},401)
                sel,st=auth
                desc=clean_text(d.get('description'),400,True)
                pid_in=str(d.get('promptpay_id') or '').strip()
                new_pid=st['promptpay_id']
                if 'promptpay_id' in d and pid_in!=(st['promptpay_id'] or '') and not (pid_in and valid_promptpay(pid_in)==st['promptpay_id']):
                    key='sp:'+sel['email']
                    rec=LOGIN_FAILS.get(key,[0,0])
                    if rec[1]>time.time(): return self.send_json({'error':'Too many wrong passwords. Please wait a few minutes.'},429)
                    if not check_password(d.get('password') or '',sel['password_hash'],sel['password_salt']):
                        rec[0]+=1
                        if rec[0]>=MAX_FAILS: rec=[0,time.time()+LOCK_SECONDS]
                        LOGIN_FAILS[key]=rec; return self.send_json({'error':'Enter your account password to change the PromptPay number'},403)
                    LOGIN_FAILS.pop(key,None)
                    if pid_in:
                        new_pid=valid_promptpay(pid_in)
                        if not new_pid: return self.send_json({'error':'PromptPay must be a 10-digit mobile number (06/08/09...) or a valid 13-digit ID number'},400)
                    else: new_pid=''
                    notify(sel['email'],'Your Collectra PromptPay number was changed / เปลี่ยนเลข PromptPay ของร้านคุณแล้ว',
                        'The PromptPay number for your Collectra shop was just changed. If this was not you, change your password now and contact Collectra support.\n\nเลข PromptPay ของร้านคุณบน Collectra เพิ่งถูกเปลี่ยน หากไม่ใช่คุณ กรุณาเปลี่ยนรหัสผ่านทันทีและติดต่อทีมงาน')
                con.execute('UPDATE stores SET description=?,promptpay_id=? WHERE id=?',(desc,new_pid,st['id']))
                con.commit(); return self.send_json({'ok':True,'promptpay_masked':mask_pid(new_pid) if new_pid else ''})
            if path=='/api/seller/product-update':
                auth=self.seller_auth(con)
                if not auth: return self.send_json({'error':'Please log in as a seller'},401)
                sel,st=auth; d=self.read_json()
                try: pid_=int(d.get('id',0))
                except (TypeError,ValueError): pid_=0
                p_=con.execute('SELECT * FROM products WHERE id=? AND store_id=? AND removed=0',(pid_,st['id'])).fetchone()
                if not p_: return self.send_json({'error':'Listing not found'},404)
                if d.get('remove'):
                    con.execute('UPDATE products SET removed=1 WHERE id=?',(pid_,)); con.commit(); return self.send_json({'ok':True,'removed':True})
                try: price=round(float(d.get('price',p_['price'])),2); stock=int(d.get('stock',p_['stock']))
                except (TypeError,ValueError): return self.send_json({'error':'Price and stock must be numbers'},400)
                if price<=0: return self.send_json({'error':'Price must be more than 0'},400)
                if stock<0 or stock>9999: return self.send_json({'error':'Stock must be between 0 and 9999'},400)
                if price>CAP_PRICE and price>p_['price'] and shipped_orders(con,st['id'])<CAP_ORDERS:
                    return self.send_json({'error':f'New sellers can list items up to {CAP_PRICE} THB until {CAP_ORDERS} orders have shipped. ผู้ขายใหม่ลงขายได้ไม่เกิน {CAP_PRICE} บาทต่อชิ้น จนกว่าจะจัดส่งครบ {CAP_ORDERS} ออเดอร์'},400)
                con.execute('UPDATE products SET price=?,stock=? WHERE id=?',(price,stock,pid_)); con.commit(); return self.send_json({'ok':True})
            if path in ('/api/buyer/change-email','/api/seller/change-email'):
                d=self.read_json(); kind='buyer' if path.startswith('/api/buyer') else 'seller'
                if kind=='buyer':
                    acct=self.buyer_auth(con)
                    if not acct: return self.send_json({'error':NEED_LOGIN},401)
                else:
                    a=self.seller_auth(con)
                    if not a: return self.send_json({'error':'Please log in as a seller'},401)
                    acct=a[0]
                new=(d.get('new_email') or '').strip().lower()
                if not EMAIL_RE.match(new) or len(new)>120: return self.send_json({'error':'Enter a valid email address'},400)
                key='ce:'+kind+str(acct['id']); rec=LOGIN_FAILS.get(key,[0,0])
                if rec[1]>time.time(): return self.send_json({'error':'Too many wrong passwords. Please wait a few minutes.'},429)
                if not check_password(d.get('password') or '',acct['password_hash'],acct['password_salt']):
                    rec[0]+=1
                    if rec[0]>=MAX_FAILS: rec=[0,time.time()+LOCK_SECONDS]
                    LOGIN_FAILS[key]=rec; return self.send_json({'error':'Your password is not correct'},403)
                LOGIN_FAILS.pop(key,None)
                if new==(acct['email'] or '').lower(): return self.send_json({'error':'That is already your email'},400)
                if con.execute(f'SELECT 1 FROM {kind}s WHERE email=? AND id!=?',(new,acct['id'])).fetchone(): return self.send_json({'error':'Another account already uses this email'},409)
                old=acct['email']
                con.execute(f'UPDATE {kind}s SET email=?,email_verified=0 WHERE id=?',(new,acct['id']))
                kill_sessions(con,kind,acct['id'],sha(self.headers.get('Authorization','')[7:].strip()))
                deliver_verification(con,kind,acct['id'],new,self.public_base())
                con.commit()
                notify(old,'Your Collectra email was changed',f'The email on your Collectra account was changed to {new}. If this was not you, reset your password right away and contact support.')
                ver=bool(con.execute(f'SELECT email_verified FROM {kind}s WHERE id=?',(acct['id'],)).fetchone()[0])
                return self.send_json({'ok':True,'email':new,'email_verified':ver})
            if path in ('/api/buyer/change-password','/api/seller/change-password'):
                d=self.read_json(); kind='buyer' if path.startswith('/api/buyer') else 'seller'
                if kind=='buyer':
                    acct=self.buyer_auth(con)
                    if not acct: return self.send_json({'error':NEED_LOGIN},401)
                else:
                    a=self.seller_auth(con)
                    if not a: return self.send_json({'error':'Please log in as a seller'},401)
                    acct=a[0]
                new=d.get('new_password') or ''
                if len(new)<8: return self.send_json({'error':'New password must be at least 8 characters'},400)
                key='cp:'+kind+str(acct['id']); rec=LOGIN_FAILS.get(key,[0,0])
                if rec[1]>time.time(): return self.send_json({'error':'Too many wrong passwords. Please wait a few minutes.'},429)
                if not check_password(d.get('old_password') or '',acct['password_hash'],acct['password_salt']):
                    rec[0]+=1
                    if rec[0]>=MAX_FAILS: rec=[0,time.time()+LOCK_SECONDS]
                    LOGIN_FAILS[key]=rec; return self.send_json({'error':'Your current password is not correct'},403)
                LOGIN_FAILS.pop(key,None)
                ph,salt=hash_password(new)
                con.execute(f"UPDATE {kind}s SET password_hash=?,password_salt=? WHERE id=?",(ph,salt,acct['id']))
                kill_sessions(con,kind,acct['id'],sha(self.headers.get('Authorization','')[7:].strip()))
                con.commit(); return self.send_json({'ok':True})
            if path in ('/api/buyer/logout-all','/api/seller/logout-all'):
                kind='buyer' if path.startswith('/api/buyer') else 'seller'
                if kind=='buyer':
                    acct=self.buyer_auth(con)
                    if not acct: return self.send_json({'error':NEED_LOGIN},401)
                else:
                    a=self.seller_auth(con)
                    if not a: return self.send_json({'error':'Please log in as a seller'},401)
                    acct=a[0]
                kill_sessions(con,kind,acct['id']); con.commit(); return self.send_json({'ok':True})
            if path=='/api/chat/send':
                d=self.read_json(); ch=str(d.get('channel',''))
                if not con.execute('SELECT 1 FROM chat_channels WHERE slug=?',(ch,)).fetchone(): return self.send_json({'error':'Unknown channel'},404)
                if self.buyer_verified_owner(con):
                    b=self.buyer_auth(con); author,kind,name,avatar='buyer:%d'%b['id'],'buyer',public_name(b),b['avatar_url']
                else:
                    a=self.seller_auth(con)
                    if not a: return self.send_json({'error':NEED_LOGIN},401)
                    author,kind,name,avatar='seller:%d'%a[0]['id'],'seller',a[1]['name'],a[1]['logo_url']
                text=clean_text(d.get('text'),CHAT_MAX,True)
                if not text: return self.send_json({'error':'Write a message first'},400)
                if chat_muted(con,author): return self.send_json({'error':'You are muted in the community for a while because of a report. Contact support if you think this is a mistake.'},403)
                now=time.time()
                if now-CHAT_LAST.get(author,(0,''))[0]<1.5: return self.send_json({'error':'Slow down a little'},429)
                if not rate_ok(CHAT_LOG,author,20,60): return self.send_json({'error':'You are sending messages too fast. Wait a minute.'},429)
                if CHAT_LAST.get(author,(0,''))[1]==text and now-CHAT_LAST[author][0]<30: return self.send_json({'error':'You just sent that message'},400)
                CHAT_LAST[author]=(now,text)
                con.execute('INSERT INTO chat_messages(channel,author,kind,name,avatar_url,text,created_at) VALUES(?,?,?,?,?,?,?)',(ch,author,kind,name,avatar or '',text,now_iso()))
                mid=con.execute('SELECT last_insert_rowid() id').fetchone()['id']; con.commit()
                return self.send_json({'ok':True,'id':mid})
            if path=='/api/chat/flag':
                d=self.read_json()
                if self.buyer_verified_owner(con): who='buyer:%d'%self.buyer_auth(con)['id']
                else:
                    a=self.seller_auth(con)
                    if not a: return self.send_json({'error':NEED_LOGIN},401)
                    who='seller:%d'%a[0]['id']
                if not rate_ok(CHAT_FLAG_LOG,who,10): return self.send_json({'error':'Too many reports in the last hour'},429)
                mid=int(d.get('message_id',0) or 0)
                m=con.execute('SELECT * FROM chat_messages WHERE id=? AND deleted=0',(mid,)).fetchone()
                if not m: return self.send_json({'error':'Message not found'},404)
                if m['author']==who: return self.send_json({'error':'You cannot report your own message'},400)
                con.execute('INSERT OR IGNORE INTO chat_flags(message_id,reporter,reason,created_at) VALUES(?,?,?,?)',(mid,who,clean_text(d.get('reason'),200),now_iso()))
                con.commit(); return self.send_json({'ok':True})
            if path=='/api/gateway/webhook':
                # A notice from the payment provider. Its content is never trusted: we fetch the charge from the provider ourselves.
                try: d=self.read_json()
                except Exception: d={}
                cid=gateway.charge_id_from_webhook(d)
                row=con.execute('SELECT * FROM gateway_charges WHERE charge_id=?',(cid,)).fetchone() if cid else None
                if row and gateway.enabled():
                    res=gateway.get_charge(cid)
                    if res.get('ok') and res['paid']:
                        if not gateway_mark_paid(con,row['order_id'],res) and row['status']=='pending': con.execute("UPDATE gateway_charges SET status='mismatch' WHERE charge_id=?",(cid,))
                    elif res.get('ok') and res['status'] in ('expired','failed','reversed'): con.execute('UPDATE gateway_charges SET status=? WHERE charge_id=?',(res['status'],cid))
                    con.commit()
                return self.send_json({'ok':True})
            if path=='/api/order-received':
                device=self.buyer_verified_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                d=self.read_json(); oid=int(d.get('order_id',0) or 0)
                o=con.execute('SELECT * FROM orders WHERE id=? AND device_id=?',(oid,device)).fetchone()
                if not o: return self.send_json({'error':'Order not found'},404)
                if not o['tracking_number']: return self.send_json({'error':'The seller has not shipped this order yet'},400)
                n=sum(1 for g in order_groups(con,oid) if release_line(con,oid,g['store_id']))
                if not n: return self.send_json({'error':'There is no held payment to release for this order'},400)
                con.execute("UPDATE orders SET received_at=?,status='Completed' WHERE id=?",(now_iso(),oid))
                con.commit(); return self.send_json({'ok':True,'released':n})
            if path=='/api/order-dispute':
                device=self.buyer_verified_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                d=self.read_json(); oid=int(d.get('order_id',0) or 0); reason=d.get('reason')
                if reason not in DISPUTE_REASONS: return self.send_json({'error':'Choose a reason'},400)
                o=con.execute('SELECT * FROM orders WHERE id=? AND device_id=?',(oid,device)).fetchone()
                if not o: return self.send_json({'error':'Order not found'},404)
                lines=[g for g in order_groups(con,oid) if g['escrow']=='held']
                sid=int(d.get('store_id',0) or 0)
                if sid: lines=[g for g in lines if g['store_id']==sid]
                if not lines: return self.send_json({'error':'No held payment to dispute. It may already be released or in a dispute.'},400)
                if len(lines)>1: return self.send_json({'error':'Choose which shop the problem is with','stores':[{'store_id':g['store_id'],'store_name':g['store_name']} for g in lines]},400)
                g=lines[0]
                con.execute('INSERT OR IGNORE INTO disputes(order_id,store_id,reason,note,created_at) VALUES(?,?,?,?,?)',(oid,g['store_id'],reason,clean_text(d.get('note'),600,True),now_iso()))
                con.execute("UPDATE order_payments SET escrow='disputed' WHERE order_id=? AND store_id=? AND escrow='held'",(oid,g['store_id']))
                ev_dispute_open(con,oid,g['store_id'],reason)
                con.commit(); return self.send_json({'ok':True})
            if path=='/api/seller/payout-account':
                auth=self.seller_auth(con)
                if not auth: return self.send_json({'error':'Please log in as a seller'},401)
                sel,st=auth; d=self.read_json()
                bank=str(d.get('bank') or '').upper(); acct=re.sub(r'\D','',str(d.get('account') or '')); name=clean_text(d.get('account_name'),80)
                if bank not in BANKS: return self.send_json({'error':'Choose a bank'},400)
                if not (10<=len(acct)<=15): return self.send_json({'error':'Account number must be 10 to 15 digits'},400)
                if len(name)<3: return self.send_json({'error':'Enter the account holder name exactly as it appears on the bank account'},400)
                key='pa:'+sel['email']; rec=LOGIN_FAILS.get(key,[0,0])
                if rec[1]>time.time(): return self.send_json({'error':'Too many wrong passwords. Please wait a few minutes.'},429)
                if not check_password(d.get('password') or '',sel['password_hash'],sel['password_salt']):
                    rec[0]+=1
                    if rec[0]>=MAX_FAILS: rec=[0,time.time()+LOCK_SECONDS]
                    LOGIN_FAILS[key]=rec; return self.send_json({'error':'Enter your account password to change the payout account'},403)
                LOGIN_FAILS.pop(key,None)
                con.execute('UPDATE stores SET payout_bank=?,payout_account=?,payout_name=? WHERE id=?',(bank,acct,name,st['id']))
                notify(sel['email'],'Your Collectra payout account was changed / เปลี่ยนบัญชีรับเงินของร้านคุณแล้ว',
                    'The bank account where Collectra pays out your sales was just changed. If this was not you, change your password now and contact Collectra support.\n\nบัญชีธนาคารที่ Collectra โอนเงินขายให้ร้านคุณเพิ่งถูกเปลี่ยน หากไม่ใช่คุณ กรุณาเปลี่ยนรหัสผ่านทันทีและติดต่อทีมงาน')
                con.commit(); return self.send_json({'ok':True})
            if path=='/api/seller/payout-request':
                auth=self.seller_auth(con)
                if not auth: return self.send_json({'error':'Please log in as a seller'},401)
                sel,st=auth; run_auto_release(con); avail,_=seller_balance(con,st['id'])
                if not st['payout_account']: return self.send_json({'error':'Add your bank account first'},400)
                if avail<MIN_PAYOUT: return self.send_json({'error':'The minimum payout is %.0f baht'%MIN_PAYOUT},400)
                if con.execute("SELECT 1 FROM payouts WHERE store_id=? AND status='requested'",(st['id'],)).fetchone(): return self.send_json({'error':'You already have a payout waiting for the team'},400)
                now=now_iso()
                pcur=con.execute('INSERT INTO payouts(store_id,amount,bank,account,account_name,created_at) VALUES(?,?,?,?,?,?)',(st['id'],avail,st['payout_bank'],st['payout_account'],st['payout_name'],now))
                mail_admin(con,f'Collectra: payout request {baht(avail)} from {st["name"]}',f'{st["name"]} asked for a payout of {baht(avail)}. Open Admin > Escrow > Seller payouts.','payout_req',pcur.lastrowid)
                con.execute('INSERT INTO seller_ledger(store_id,order_id,kind,amount,note,created_at) VALUES(?,?,?,?,?,?)',(st['id'],0,'payout',-avail,'payout request',now))
                con.commit(); return self.send_json({'ok':True,'amount':avail})
            if path=='/api/admin/simulate-payment':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); row=con.execute("SELECT * FROM gateway_charges WHERE charge_id=? AND status='pending'",(str(d.get('charge_id') or ''),)).fetchone()
                if not row: return self.send_json({'error':'No waiting charge with that id'},404)
                if not gateway.can_simulate(): return self.send_json({'error':'Simulating a payment is only possible in Xendit test mode. For other providers, mark the charge as paid in the provider dashboard.'},400)
                res=gateway.simulate_payment(row['charge_id'],row['amount'])
                if not res.get('ok'): return self.send_json({'error':'The provider refused: '+str(res.get('error',''))[:150]},502)
                return self.send_json({'ok':True})
            if path=='/api/order-cancel':
                d=self.read_json(); device=self.buyer_verified_owner(con)
                if not device: return self.send_json({'error':NEED_LOGIN},401)
                try: oid=int(d.get('order_id',0))
                except (TypeError,ValueError): oid=0
                if not con.execute('SELECT 1 FROM orders WHERE id=? AND device_id=?',(oid,device)).fetchone(): return self.send_json({'error':'Order not found'},404)
                with GW_LOCK: r=cancel_unpaid_order(con,oid,'buyer'); con.commit()
                if r=='cancelled': return self.send_json({'ok':True})
                if r=='paid': return self.send_json({'error':'This order has just been paid, so it cannot be cancelled. / ออเดอร์นี้เพิ่งชำระเงินแล้ว จึงยกเลิกไม่ได้'},409)
                return self.send_json({'error':'Only an unpaid order can be cancelled. If you already paid or sent a slip, please contact support. / ยกเลิกได้เฉพาะออเดอร์ที่ยังไม่ชำระเงิน'},409)
            if path=='/api/admin/cancel-unpaid':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json()
                try: hrs=float(d.get('hours',0))
                except (TypeError,ValueError): hrs=0
                return self.send_json({'ok':True,'cancelled':sched_cancel_unpaid(con,max(0,hrs))})
            if path=='/api/admin/test-email':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                to=os.getenv('ADMIN_NOTIFY_EMAIL','').strip()
                if not smtp_configured(): return self.send_json({'ok':False,'error':'SMTP_HOST is not set on the server'})
                if not to: return self.send_json({'ok':False,'error':'ADMIN_NOTIFY_EMAIL is not set on the server'})
                try: send_mail(to,'Collectra test email / อีเมลทดสอบ Collectra','If you can read this, Collectra can send email.\n\nถ้าอ่านข้อความนี้ได้ แสดงว่า Collectra ส่งอีเมลได้แล้ว')
                except Exception as ex: return self.send_json({'ok':False,'error':(type(ex).__name__+': '+str(ex))[:200]+' || '+smtp_diagnose()})
                return self.send_json({'ok':True,'to':to})
            if path=='/api/admin/backup-download':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                import gzip
                f=make_backup(); data=gzip.compress(f.read_bytes(),6)
                self.send_response(200); self.sec_headers(); self.send_header('Content-Type','application/gzip')
                self.send_header('Content-Disposition',f'attachment; filename="{f.name}.gz"'); self.send_header('Content-Length',str(len(data))); self.send_header('Cache-Control','no-store'); self.end_headers()
                self.wfile.write(data); return
            if path=='/api/admin/retry-mail':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                n=con.execute("UPDATE outbox SET status='pending',attempts=0 WHERE status='failed' AND created_at>?",((datetime.now(timezone.utc)-timedelta(hours=48)).isoformat(timespec='seconds'),)).rowcount; con.commit()
                return self.send_json({'ok':True,'retrying':n,'ran':flush_outbox(con)})
            if path=='/api/admin/run-automation':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                return self.send_json({'ok':True,'ran':scheduler_tick()})
            if path=='/api/admin/dispute-decision':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); dp=con.execute("SELECT * FROM disputes WHERE id=? AND status='open'",(int(d.get('id',0) or 0),)).fetchone()
                if not dp: return self.send_json({'error':'Open dispute not found'},404)
                out=d.get('outcome')
                if out=='release':
                    if not release_line(con,dp['order_id'],dp['store_id'],allow=('held','disputed')): return self.send_json({'error':'Payment is not held any more'},409)
                elif out=='refund':
                    if con.execute("UPDATE order_payments SET escrow='refund_due' WHERE order_id=? AND store_id=? AND escrow IN ('held','disputed')",(dp['order_id'],dp['store_id'])).rowcount==0: return self.send_json({'error':'Payment is not held any more'},409)
                else: return self.send_json({'error':'Unknown outcome'},400)
                con.execute("UPDATE disputes SET status='resolved',outcome=?,admin_note=?,resolved_at=? WHERE id=?",(out,clean_text(d.get('note'),300),now_iso(),dp['id']))
                ev_dispute_done(con,dp,out)
                con.commit(); return self.send_json({'ok':True})
            if path=='/api/admin/refund-done':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); oid=int(d.get('order_id',0) or 0); sid=int(d.get('store_id',0) or 0)
                if con.execute("UPDATE order_payments SET escrow='refunded',note=? WHERE order_id=? AND store_id=? AND escrow='refund_due'",(clean_text(d.get('ref'),120),oid,sid)).rowcount==0: return self.send_json({'error':'No refund waiting for this shop'},404)
                ev_refunded(con,oid,sid)
                con.commit(); return self.send_json({'ok':True})
            if path=='/api/admin/payout-decision':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); pr=con.execute("SELECT * FROM payouts WHERE id=? AND status='requested'",(int(d.get('id',0) or 0),)).fetchone()
                if not pr: return self.send_json({'error':'Payout request not found'},404)
                act=d.get('decision')
                if act not in ('paid','rejected'): return self.send_json({'error':'Unknown decision'},400)
                con.execute('UPDATE payouts SET status=?,ref=?,note=?,decided_at=? WHERE id=?',(act,clean_text(d.get('ref'),120),clean_text(d.get('note'),200),now_iso(),pr['id']))
                if act=='rejected': con.execute('INSERT INTO seller_ledger(store_id,order_id,kind,amount,note,created_at) VALUES(?,?,?,?,?,?)',(pr['store_id'],0,'payout_back',pr['amount'],'payout rejected',now_iso()))
                ev_payout(con,pr,act)
                con.commit(); return self.send_json({'ok':True})
            if path=='/api/admin/payment-decision':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); oid=int(d.get('order_id',0) or 0); sid=int(d.get('store_id',0) or 0); act=d.get('decision')
                if act not in ('paid','rejected'): return self.send_json({'error':'Unknown decision'},400)
                if not con.execute('SELECT 1 FROM orders WHERE id=?',(oid,)).fetchone(): return self.send_json({'error':'Order not found'},404)
                order_groups(con,oid)
                if not con.execute('SELECT 1 FROM order_payments WHERE order_id=? AND store_id=?',(oid,sid)).fetchone(): return self.send_json({'error':'No such shop in this order'},404)
                con.execute('UPDATE order_payments SET status=?,method=?,paid_at=?,note=? WHERE order_id=? AND store_id=?',(act,'admin',now_iso(),clean_text(d.get('note'),200),oid,sid))
                gs=refresh_order_payment(con,oid)
                if act=='rejected' and not any(g['paid'] for g in gs): con.execute("UPDATE orders SET payment_status='rejected' WHERE id=?",(oid,))
                con.commit(); return self.send_json({'ok':True})
            if path=='/api/admin/chat-decision':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); fl=con.execute('SELECT * FROM chat_flags WHERE id=?',(int(d.get('id',0) or 0),)).fetchone()
                if not fl: return self.send_json({'error':'Report not found'},404)
                act=d.get('action'); label={'delete':'Message deleted','mute':'Message deleted, user muted 24 h','dismiss':'Report dismissed'}.get(act)
                if not label: return self.send_json({'error':'Unknown action'},400)
                m=con.execute('SELECT * FROM chat_messages WHERE id=?',(fl['message_id'],)).fetchone()
                if act in ('delete','mute') and m: con.execute('UPDATE chat_messages SET deleted=1 WHERE id=?',(m['id'],))
                if act=='mute' and m: con.execute('INSERT OR REPLACE INTO chat_mutes(author,until,created_at) VALUES(?,?,?)',(m['author'],int(time.time())+86400,now_iso()))
                con.execute("UPDATE chat_flags SET status='done',outcome=? WHERE message_id=? AND status='open'",(label,fl['message_id']))
                con.commit(); return self.send_json({'ok':True,'outcome':label})
            if path=='/api/track':
                d=self.read_json(); src=str(d.get('src',''))
                if not SRC_RE.match(src) or not rate_ok(TRACK_LOG,self.client_ip(),120): return self.send_json({'ok':True})
                st=con.execute('SELECT 1 FROM stores WHERE id=?',(int(d.get('store_id',0) or 0),)).fetchone()
                if st: con.execute('INSERT INTO link_events(store_id,src,kind,created_at) VALUES(?,?,?,?)',(int(d['store_id']),src,'view',now_iso())); con.commit()
                return self.send_json({'ok':True})
            if path=='/api/report':
                d=self.read_json(); sid=int(d.get('store_id',0) or 0)
                st=con.execute('SELECT * FROM stores WHERE id=?',(sid,)).fetchone()
                if not st: return self.send_json({'error':'Shop not found'},404)
                who=self.buyer_owner(con) or ('ip:'+sha(self.client_ip())[:12])
                if not rate_ok(REPORT_LOG,who,5): return self.send_json({'error':'You have sent several reports in the last hour. Please wait a little.'},429)
                reason=str(d.get('reason','other')); reason=reason if reason in REPORT_REASONS else 'other'
                pid=d.get('product_id'); pid=int(pid) if pid else None
                if pid and not con.execute('SELECT 1 FROM products WHERE id=? AND store_id=?',(pid,sid)).fetchone(): pid=None
                note=(d.get('note') or '').strip()[:800]
                due=datetime.fromtimestamp(time.time()+REPORT_SLA_HOURS*3600,timezone.utc).isoformat(timespec='seconds')
                con.execute('INSERT INTO reports(store_id,product_id,reporter,reason,note,created_at,due_at) VALUES(?,?,?,?,?,?,?)',(sid,pid,who,reason,note,now_iso(),due))
                con.commit(); return self.send_json({'ok':True,'due_at':due})
            if path=='/api/admin/report-decision':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); rp=con.execute('SELECT * FROM reports WHERE id=?',(int(d.get('id',0) or 0),)).fetchone()
                if not rp: return self.send_json({'error':'Report not found'},404)
                if rp['status']!='open': return self.send_json({'error':'Already decided'},409)
                act=d.get('action'); label={'remove':'Listing removed','suspend':'Shop suspended','dismiss':'Report dismissed'}.get(act)
                if not label: return self.send_json({'error':'Unknown action'},400)
                if act=='remove':
                    if not rp['product_id']: return self.send_json({'error':'This report is about the whole shop. Suspend the shop or dismiss it.'},400)
                    con.execute('UPDATE products SET removed=1 WHERE id=?',(rp['product_id'],))
                    t=con.execute('SELECT title FROM products WHERE id=?',(rp['product_id'],)).fetchone()
                    con.execute('INSERT INTO strikes(store_id,what,created_at) VALUES(?,?,?)',(rp['store_id'],'Listing removed: '+(t['title'] if t else str(rp['product_id'])),now_iso()))
                if act=='suspend':
                    con.execute('UPDATE stores SET suspended=1 WHERE id=?',(rp['store_id'],))
                    con.execute('INSERT INTO strikes(store_id,what,created_at) VALUES(?,?,?)',(rp['store_id'],'Shop suspended after report',now_iso()))
                con.execute("UPDATE reports SET status='done',outcome=?,resolved_at=? WHERE id=?",(label,now_iso(),rp['id']))
                con.commit(); return self.send_json({'ok':True,'outcome':label})
            if path=='/api/admin/store-suspend':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); sid=int(d.get('store_id',0) or 0)
                if not con.execute('SELECT 1 FROM stores WHERE id=?',(sid,)).fetchone(): return self.send_json({'error':'Shop not found'},404)
                con.execute('UPDATE stores SET suspended=? WHERE id=?',(1 if d.get('suspended') else 0,sid)); con.commit()
                return self.send_json({'ok':True})
            if path=='/api/admin/seller-decision':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); sid=int(d['seller_id']); sel=con.execute('SELECT * FROM sellers WHERE id=?',(sid,)).fetchone()
                if not sel: return self.send_json({'error':'Seller not found'},404)
                if d.get('approve'):
                    if sel['status']=='approved': return self.send_json({'ok':True})
                    if not sel['email_verified']: return self.send_json({'error':'This seller has not confirmed their email yet. Ask them to open the link we emailed, or use Create verification link.'},400)
                    store_id=sel['store_id']
                    if not store_id:
                        # the legacy column `token` must be unique but is never shown or used for login
                        con.execute('INSERT INTO stores(name,description,logo_url,verified,category,token,created_at) VALUES(?,?,?,?,?,?,?)',
                            (sel['shop_name'],'Approved Collectra seller','',1,d.get('category','Mixed'),secrets.token_urlsafe(24),now_iso()))
                        store_id=con.execute('SELECT last_insert_rowid() id').fetchone()['id']
                    con.execute("UPDATE sellers SET status='approved',store_id=?,reject_reason='',reviewed_at=? WHERE id=?",(store_id,now_iso(),sid))
                else:
                    con.execute("UPDATE sellers SET status='rejected',reject_reason=?,reviewed_at=? WHERE id=?",((d.get('reason') or '')[:300],now_iso(),sid))
                    con.execute('DELETE FROM seller_sessions WHERE seller_id=?',(sid,))
                con.commit()
                base=self.public_base()
                if d.get('approve'):
                    emailed=notify(sel['email'],'Your Collectra seller account is approved / บัญชีผู้ขายของคุณได้รับอนุมัติแล้ว',
                        f"Good news, {sel['full_name']}!\n\nYour Collectra seller account for {sel['shop_name']} is approved. Log in here and start listing:\n{base}/#seller-login\n\n---\n\nบัญชีผู้ขายของคุณบน Collectra ได้รับอนุมัติแล้ว เข้าสู่ระบบเพื่อเริ่มลงขายได้ที่ลิงก์ด้านบน\n")
                else:
                    why=(d.get('reason') or '').strip()
                    emailed=notify(sel['email'],'About your Collectra seller application / เรื่องใบสมัครผู้ขายของคุณ',
                        f"Hi {sel['full_name']},\n\nWe could not approve your seller application this time."+(f"\nReason: {why}" if why else '')+f"\n\nIf you think this is a mistake, contact Collectra support: {base}\n\n---\n\nขออภัย เราไม่สามารถอนุมัติใบสมัครผู้ขายของคุณในครั้งนี้"+(f"\nเหตุผล: {why}" if why else '')+"\n")
                return self.send_json({'ok':True,'emailed':emailed})
            if path=='/api/admin/seller-reset-link':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                d=self.read_json(); sel=con.execute("SELECT * FROM sellers WHERE id=? AND status='approved'",(int(d['seller_id']),)).fetchone()
                if not sel: return self.send_json({'error':'Approved seller not found'},404)
                tok=new_reset_token(con,sel['id'],86400); con.commit()
                return self.send_json({'ok':True,'link':f"{self.public_base()}/#seller-reset/{tok}",'expires_in_hours':24})
            if path=='/api/admin/reference':
                if not self.admin_ok(): return self.send_json({'error':'Unauthorized'},401)
                fields,files=parse_multipart(self)
                if 'image' not in files: return self.send_json({'error':'Image required'},400)
                fn,blob,_=files['image']; _,url=save_upload(fn,blob,REFERENCES)
                con.execute('INSERT INTO reference_cards(category,card_name,set_name,image_url,notes,created_at) VALUES(?,?,?,?,?,?)',(fields.get('category','Other'),fields.get('card_name',''),fields.get('set_name',''),url,fields.get('notes',''),now_iso())); con.commit(); return self.send_json({'ok':True,'url':url})
            return self.send_json({'error':'Unknown endpoint'},404)
        finally: con.close()

# Usage counter (see services/counter.py): counts page opens, never affects the app if it fails.
try:
    from services import counter as _counter; _counter.install(Handler)
except Exception:
    traceback.print_exc()

def get_lan_ip():
    try:
        s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.connect(('8.8.8.8',80)); ip=s.getsockname()[0]; s.close(); return ip
    except Exception: return '127.0.0.1'

if __name__=='__main__':
    init_db(); port=int(os.getenv('PORT','8000')); host='0.0.0.0'
    print('\nCollectra is running.')
    print(f'Computer: http://localhost:{port}')
    print(f'Phone on same Wi-Fi: http://{get_lan_ip()}:{port}')
    if ADMIN_KEY_FROM_ENV: print('Admin key: taken from COLLECTRA_ADMIN_KEY.')
    else:
        print(f'Admin key for THIS run: {ADMIN_KEY}')
        print('  (COLLECTRA_ADMIN_KEY is not set, so a random key is made each start.')
        print('   Set COLLECTRA_ADMIN_KEY in .env or Render to keep one key permanently.)')
    print('Press Ctrl+C to stop.\n')
    if os.getenv('COLLECTRA_SCHEDULER','on').lower()!='off': threading.Thread(target=scheduler_loop,daemon=True,name='collectra-scheduler').start()
    ThreadingHTTPServer((host,port),Handler).serve_forever()
