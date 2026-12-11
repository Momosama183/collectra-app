/* Collectra trust layer (phase 1, no money handled): trust score, share links with tracking, reports, admin queue.
   Loaded before app.js; uses esc, L, api, toast and state from app.js at call time. */
const TRUST_PARTS={identity:['Identity verified','ยืนยันตัวตนแล้ว'],sales:['Shipped orders','ออเดอร์ที่จัดส่งแล้ว'],reviews:['Buyer reviews','รีวิวจากผู้ซื้อ'],clean:['No strikes','ไม่มีบทลงโทษ'],age:['Shop age','อายุร้าน']};
const TRUST_TIER={high:['Highly trusted','น่าเชื่อถือสูง','ok'],ok:['Trusted','น่าเชื่อถือ','ok'],new:['New seller','ผู้ขายใหม่','warn'],unverified:['Not verified','ยังไม่ยืนยันตัวตน','bad'],suspended:['Suspended','ถูกระงับชั่วคราว','bad']};
const REPORT_LABEL={fake:['Suspected fake','สงสัยว่าเป็นของปลอม'],not_as_described:['Not as described','ไม่ตรงปก'],no_shipment:['Not shipped','ไม่ส่งของ'],other:['Other','อื่นๆ']};

function trustTier(t){const x=TRUST_TIER[t.tier]||TRUST_TIER.new;return {txt:L(x[0],x[1]),cls:x[2]}}
function trustChip(t){if(!t)return'';const x=trustTier(t);return `<span class="tr-chip ${x.cls}">${t.total}/100 · ${x.txt}</span>`}
function trustRing(t){
  const r=44,c=2*Math.PI*r,off=c*(1-t.total/100),cls=trustTier(t).cls,col=cls==='ok'?'#1F9D62':cls==='warn'?'#D99A1A':'#D93A3A';
  return `<div class="tr-ring" role="img" aria-label="${L('Trust score','คะแนนไว้ใจ')} ${t.total}/100"><svg viewBox="0 0 104 104" aria-hidden="true"><circle cx="52" cy="52" r="${r}" fill="none" stroke="#e3ebf8" stroke-width="9"/><circle cx="52" cy="52" r="${r}" fill="none" stroke="${col}" stroke-width="9" stroke-linecap="round" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}" transform="rotate(-90 52 52)"/></svg><div class="tr-v"><b>${t.total}</b><small>/100</small></div></div>`;
}
function trustParts(t){return `<div class="tr-parts">${t.parts.map(p=>{const n=TRUST_PARTS[p.key]||[p.key,p.key];return `<div class="tr-part"><span>${L(n[0],n[1])}</span><div class="tr-bar"><i style="width:${p.max?Math.round(p.score/p.max*100):0}%"></i></div><span class="tr-num">${Math.round(p.score)}/${p.max}</span></div>`}).join('')}</div>`}

function trustSection(s){
  const t=s.trust;if(!t)return'';const x=trustTier(t);
  const note=t.tier==='suspended'?`<div class="notice bad">${L('This shop is suspended while Collectra reviews a report. Ordering is turned off.','ร้านนี้ถูกระงับชั่วคราวระหว่างตรวจสอบรายงาน ปิดการสั่งซื้อไว้')}</div>`
    :t.tier==='unverified'?`<div class="notice bad">${L('This seller is not verified.','ผู้ขายรายนี้ยังไม่ยืนยันตัวตน')}</div>`
    :t.new_seller?`<div class="notice warn">${L(`New seller: items are limited to ${t.cap_price} THB each until ${t.cap_orders} orders have shipped (${t.orders} so far).`,`ผู้ขายใหม่: ลงขายได้ไม่เกิน ${t.cap_price} บาทต่อชิ้น จนกว่าจะจัดส่งครบ ${t.cap_orders} ออเดอร์ (ตอนนี้ ${t.orders})`)}</div>`:'';
  return `<section class="panel" style="margin-top:16px"><div class="tr-head"><div><h2 style="margin:0">${L('Trust score','คะแนนไว้ใจ')} <span class="tr-chip ${x.cls}">${x.txt}</span></h2><p class="sub" style="margin:6px 0 0">${L('Built only from facts Collectra holds: ID check, shipped orders, buyer reviews, strikes and shop age. It is not a guarantee that any item is genuine.','คำนวณจากข้อมูลที่ Collectra มีเท่านั้น: การยืนยันตัวตน ออเดอร์ที่จัดส่ง รีวิว บทลงโทษ และอายุร้าน ไม่ใช่การรับรองว่าสินค้าแท้')}</p></div>${trustRing(t)}</div>${trustParts(t)}${note}
    <div class="toolbar" style="margin-top:12px"><button class="btn btn-outline" onclick="copyStoreLink(${s.id})">${L('Copy shop link','คัดลอกลิงก์ร้าน')}</button><button class="btn btn-outline" onclick="reportStore(${s.id})">${L('Report this shop','รายงานร้านนี้')}</button></div></section>`;
}

/* ---- share links + tracking ---- */
function storeLink(id,src){return location.origin+'/#store/'+id+(src?'/'+src:'')}
async function copyStoreLink(id,src){const l=storeLink(id,src);try{await navigator.clipboard.writeText(l);toast(L('Link copied','คัดลอกลิงก์แล้ว'))}catch{prompt(L('Copy this link','คัดลอกลิงก์นี้'),l)}}
function srcMap(){try{return JSON.parse(localStorage.getItem('collectra_src')||'{}')}catch{return{}}}
function trackSrc(id,src){
  if(!/^[a-z0-9_-]{1,20}$/.test(src||''))return;
  const m=srcMap();m[id]=src;try{localStorage.setItem('collectra_src',JSON.stringify(m))}catch{}
  fetch('/api/track',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({store_id:id,src,kind:'view'})}).catch(()=>{});
}

/* ---- report modal ---- */
function reportStore(storeId,productId){
  closeReport();
  const s=state.selectedStore&&state.selectedStore.id===storeId?state.selectedStore:null;
  const prods=s?s.products:[];
  const d=document.createElement('div');d.id='reportModal';d.className='tr-scrim';
  d.innerHTML=`<div class="tr-modal" role="dialog" aria-modal="true" aria-label="${L('Report','รายงาน')}"><h2 style="margin-top:0">${L('Report this shop','รายงานร้านนี้')}</h2>
    <p class="sub">${L('A Collectra admin reviews every report within 24 hours.','ผู้ดูแล Collectra จะตรวจทุกรายงานภายใน 24 ชั่วโมง')}</p>
    <div class="form-grid"><div class="field"><label>${L('About','เกี่ยวกับ')}</label><select id="rpProd"><option value="">${L('The whole shop','ทั้งร้าน')}</option>${prods.map(p=>`<option value="${p.id}" ${p.id===productId?'selected':''}>${esc(p.title)}</option>`).join('')}</select></div>
    <div class="field"><label>${L('Reason','เหตุผล')}</label><select id="rpWhy">${Object.entries(REPORT_LABEL).map(([k,v])=>`<option value="${k}">${L(v[0],v[1])}</option>`).join('')}</select></div>
    <div class="field"><label>${L('Details','รายละเอียด')}</label><textarea id="rpNote" maxlength="800" placeholder="${L('What happened?','เกิดอะไรขึ้น')}"></textarea></div>
    <div class="toolbar"><button class="btn btn-blue" id="rpSend" onclick="sendReport(${storeId})">${L('Send report','ส่งรายงาน')}</button><button class="btn btn-outline" onclick="closeReport()">${L('Cancel','ยกเลิก')}</button></div></div></div>`;
  d.addEventListener('click',e=>{if(e.target===d)closeReport()});
  document.body.appendChild(d);
}
function closeReport(){const m=document.getElementById('reportModal');if(m)m.remove()}
async function sendReport(storeId){
  const b=document.getElementById('rpSend');b.disabled=true;
  try{await api('/api/report',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({store_id:storeId,product_id:+document.getElementById('rpProd').value||null,reason:document.getElementById('rpWhy').value,note:document.getElementById('rpNote').value})});closeReport();toast(L('Report sent. We review within 24 hours.','ส่งรายงานแล้ว เราจะตรวจภายใน 24 ชั่วโมง'))}
  catch(e){b.disabled=false}
}
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeReport()});

/* ---- seller dashboard ---- */
async function loadSellerMe(){if(state._sellerMeBusy)return;state._sellerMeBusy=true;try{state._sellerMe=await api('/api/seller/me',{headers:sellerHeaders(),quiet:true});if(state.page==='seller-dashboard')render()}catch(e){state._sellerMe={failed:true}}finally{state._sellerMeBusy=false}}
const SRC_LABEL_MAP={x:'X (Twitter)',fb:'Facebook',line:'LINE',ig:'Instagram'};
function srcLabel(k){return k==='direct'?L('Direct link','ลิงก์ตรง'):(SRC_LABEL_MAP[k]||k)}
function sellerTrustPanel(){
  const m=state._sellerMe;if(!m||m.failed||!m.store)return '';
  const s=m.store,t=s.trust,chans=[['x','X (Twitter)'],['fb','Facebook'],['line','LINE']];
  const links=m.links||[];
  return `<section class="panel" style="margin-top:16px"><div class="tr-head"><div><h2 style="margin:0">${L('Your trust score','คะแนนไว้ใจของร้านคุณ')} <span class="tr-chip ${trustTier(t).cls}">${trustTier(t).txt}</span></h2><p class="sub" style="margin:6px 0 0">${L('Buyers see this on your shop page. It rises as orders ship and buyers review you.','ผู้ซื้อเห็นคะแนนนี้ที่หน้าร้าน คะแนนเพิ่มเมื่อจัดส่งและได้รับรีวิว')}</p></div>${trustRing(t)}</div>${trustParts(t)}
    ${t.new_seller?`<div class="notice warn">${L(`New seller: items up to ${t.cap_price} THB each until ${t.cap_orders} orders have shipped (${t.orders} so far).`,`ผู้ขายใหม่: ลงขายได้ไม่เกิน ${t.cap_price} บาทต่อชิ้น จนกว่าจะจัดส่งครบ ${t.cap_orders} ออเดอร์ (ตอนนี้ ${t.orders})`)}</div>`:''}</section>
  <section class="panel yellow" style="margin-top:16px"><h2 style="margin-top:0">${L('Share your shop','แชร์ร้านของคุณ')}</h2><p class="sub">${L('Use a different link on each channel to see where your buyers come from.','ใช้ลิงก์ต่างกันในแต่ละช่องทาง เพื่อดูว่าผู้ซื้อมาจากไหน')}</p>
    <div class="form-grid">${[['',L('Shop link','ลิงก์ร้าน')]].concat(chans).map(([k,n])=>`<div class="tr-link"><b>${n}</b><code>${esc(storeLink(s.id,k))}</code><button class="btn btn-outline" onclick="copyStoreLink(${s.id},'${k}')">${L('Copy','คัดลอก')}</button></div>`).join('')}</div>
    <div class="toolbar" style="margin-top:10px"><button class="btn btn-blue" onclick="viewStore(${s.id})">${L('See what buyers see','ดูหน้าร้านที่ผู้ซื้อเห็น')}</button></div>
    ${links.length?`<h3>${L('Visits and orders by channel','ผู้เข้าชมและออเดอร์ตามช่องทาง')}</h3><div class="tr-table">${links.map(l=>`<div class="tr-row"><span>${esc(srcLabel(l.src))}</span><span>${l.views} ${L('visits','เข้าชม')}</span><span>${l.orders} ${L('orders','ออเดอร์')}</span></div>`).join('')}</div>`:`<p class="sub">${L('No visits from tracked links yet.','ยังไม่มีผู้เข้าชมจากลิงก์ติดตาม')}</p>`}</section>`;
}

/* ---- admin ---- */
function slaText(r,nowIso){
  if(r.status!=='open')return {txt:r.outcome||'-',cls:'plain'};
  const left=new Date(r.due_at)-new Date();if(left<=0)return {txt:L('Overdue','เกินกำหนด'),cls:'bad'};
  const h=Math.floor(left/3600000),m=Math.floor(left%3600000/60000);return {txt:L(`${h}h ${m}m left`,`เหลือ ${h} ชม. ${m} นาที`),cls:h<6?'warn':'plain'};
}
function adminTrustHtml(d){
  const open=(d.reports||[]).filter(r=>r.status==='open'),done=(d.reports||[]).filter(r=>r.status!=='open').slice(0,10);
  const rep=r=>{const sl=slaText(r);return `<div class="admin-row" style="display:block"><div style="display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap"><div><strong>${esc(r.store_name||'-')}</strong>${r.product_title?` · ${esc(r.product_title)}`:` · ${L('whole shop','ทั้งร้าน')}`}<div class="sub">${esc((REPORT_LABEL[r.reason]||[r.reason,r.reason])[state.lang==='th'?1:0])} · ${new Date(r.created_at).toLocaleString()}</div></div><span class="tr-chip ${sl.cls==='plain'?'':sl.cls}">${esc(sl.txt)}</span></div>${r.note?`<div style="margin-top:6px">${esc(r.note)}</div>`:''}
    ${r.status==='open'?`<div class="toolbar" style="margin-top:8px">${r.product_id?`<button class="btn btn-outline" onclick="decideReport(${r.id},'remove')">Remove listing</button>`:''}<button class="btn btn-outline" onclick="decideReport(${r.id},'suspend')">Suspend shop</button><button class="btn btn-outline" onclick="decideReport(${r.id},'dismiss')">Dismiss</button></div>`:''}</div>`};
  const stores=(d.stores||[]).map(s=>`<div class="admin-row"><div class="grow"><strong>${esc(s.name)}</strong>${s.verified?' <span class="badge">Verified</span>':''} ${s.trust?trustChip(s.trust):''}</div><button class="btn btn-outline" onclick="suspendStore(${s.id},${s.suspended?'false':'true'})">${s.suspended?'Restore shop':'Suspend'}</button></div>`).join('')||'No stores yet.';
  const strikes=(d.strikes||[]).map(k=>`<div class="admin-row"><div class="grow"><strong>${esc(k.store_name||'-')}</strong><div class="sub">${esc(k.what)}</div></div><small>${new Date(k.created_at).toLocaleDateString()}</small></div>`).join('')||'<div class="sub">None yet.</div>';
  const links=(d.links||[]).map(l=>`<div class="tr-row"><span>${esc(srcLabel(l.src))}</span><span>${l.views} visits</span><span>${l.orders} orders</span></div>`).join('')||'<div class="sub">No tracked visits yet.</div>';
  return `<section><h2>Reports (${open.length} open, 24 h target)</h2>${open.map(rep).join('')||'<div class="sub">No open reports.</div>'}${done.length?`<h3>Recently decided</h3>${done.map(rep).join('')}`:''}</section>
  <section><h2>Stores</h2>${stores}</section><section><h2>Strike log</h2>${strikes}</section><section><h2>Traffic by tracked link</h2><div class="tr-table">${links}</div></section>`;
}
async function decideReport(id,action){
  const msg={remove:'Remove this listing and add a strike to the shop?',suspend:'Suspend this shop (hides all its listings and blocks orders) and add a strike?',dismiss:'Dismiss this report with no action?'}[action];
  if(!confirm(msg))return;
  try{const r=await api('/api/admin/report-decision',{method:'POST',headers:{'Content-Type':'application/json','X-Admin-Key':state.adminKey},body:JSON.stringify({id,action})});toast(r.outcome);loadAdmin()}catch(e){toast(e.message)}
}
async function suspendStore(id,flag){
  if(flag&&!confirm('Suspend this shop? Its listings are hidden and orders are blocked until you restore it.'))return;
  try{await api('/api/admin/store-suspend',{method:'POST',headers:{'Content-Type':'application/json','X-Admin-Key':state.adminKey},body:JSON.stringify({store_id:id,suspended:flag})});loadAdmin()}catch(e){toast(e.message)}
}
