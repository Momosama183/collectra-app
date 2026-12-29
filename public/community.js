/* Collectra phase 2: address manager, profiles, account security, seller shop settings, PromptPay payment page, community chat.
   Loaded before app.js; uses esc, L, api, toast, shell, state, setPage from app.js at call time. */

const ME_HDR=()=>state.buyerSession?{Authorization:'Bearer '+state.buyerSession}:(state.sellerSession?{Authorization:'Bearer '+state.sellerSession}:{});
const JSON_HDR={'Content-Type':'application/json'};
const post=(url,body,hdr)=>api(url,{method:'POST',headers:{...JSON_HDR,...(hdr||{})},body:JSON.stringify(body||{}),quiet:true});
function msgBox(id,txt,ok){const el=document.getElementById(id);if(el)el.innerHTML=txt?`<div class="notice ${ok?'good':'bad'}" style="margin-top:10px">${esc(txt)}</div>`:''}
function avatarHtml(url,name,size){const s=size||40;return url?`<img class="cm-av" style="width:${s}px;height:${s}px" src="${esc(url)}" alt="">`:`<span class="cm-av cm-av-i" style="width:${s}px;height:${s}px;font-size:${Math.round(s*.45)}px">${esc((name||'?').trim().charAt(0).toUpperCase())}</span>`}

/* ================= addresses ================= */
const ADDR_FIELDS=[['label','Label (Home, Work)','ชื่อที่อยู่ (บ้าน ที่ทำงาน)'],['name','Recipient name','ชื่อผู้รับ'],['phone','Phone','เบอร์โทร'],['line1','Address line','ที่อยู่'],['district','District (optional)','เขต/อำเภอ (ไม่บังคับ)'],['city','City','เมือง/เขต'],['province','Province','จังหวัด'],['postal','Postal code (5 digits)','รหัสไปรษณีย์ (5 หลัก)']];
function addrForm(a,onsubmit,btn){
  a=a||{};
  return `<form class="form-grid" onsubmit="${onsubmit}">${ADDR_FIELDS.map(([k,en,th])=>`<div class="field"><label>${L(en,th)}</label><input name="${k}" value="${esc(a[k]||'')}" ${k==='district'?'':'required'} ${k==='phone'?'type="tel" inputmode="tel"':''} ${k==='postal'?'inputmode="numeric" maxlength="5" pattern="\\d{5}"':''}></div>`).join('')}<label class="cm-check"><input type="checkbox" name="is_default" ${a.is_default?'checked':''}> ${L('Make this my main address','ตั้งเป็นที่อยู่หลัก')}</label><button class="btn btn-blue">${btn}</button></form>`;
}
function addressesReady(){
  const list=state._addresses||[],ed=state._editAddr?list.find(a=>a.id===state._editAddr):null;
  return shell(`<button class="ghost" onclick="setPage('profile')">← ${L('Profile','โปรไฟล์')}</button><div class="section-head"><div><h1 class="screen-title">${L('Saved addresses','ที่อยู่จัดส่ง')}</h1><p>${L('Edit, delete or choose your main address. Past orders keep the address they were shipped to.','แก้ไข ลบ หรือเลือกที่อยู่หลัก ออเดอร์เก่ายังเก็บที่อยู่ที่ใช้จัดส่งไว้เหมือนเดิม')}</p></div></div>
  <div class="grid-2"><section class="panel"><h2>${L('Your addresses','ที่อยู่ของคุณ')}</h2>${list.map(a=>`<div class="address-row" style="align-items:flex-start"><div class="grow"><strong>${esc(a.label)}</strong>${a.is_default?` <span class="tr-chip ok">${L('Main','หลัก')}</span>`:''}<div>${esc(a.name)} · ${esc(a.phone)}</div><div class="sub">${esc(a.line1)}${a.district?', '+esc(a.district):''}, ${esc(a.city)}, ${esc(a.province)} ${esc(a.postal)}</div>
    <div class="toolbar" style="margin-top:8px"><button class="btn btn-outline" onclick="editAddr(${a.id})">${L('Edit','แก้ไข')}</button>${a.is_default?'':`<button class="btn btn-outline" onclick="defaultAddr(${a.id})">${L('Set as main','ตั้งเป็นหลัก')}</button>`}<button class="btn btn-outline" onclick="deleteAddr(${a.id})">${L('Delete','ลบ')}</button></div></div></div>`).join('')||`<div class="empty">${L('No saved address yet.','ยังไม่มีที่อยู่')}</div>`}</section>
  <section class="panel yellow"><h2>${ed?L('Edit address','แก้ไขที่อยู่'):L('Add address','เพิ่มที่อยู่')}</h2>${ed?addrForm(ed,'saveAddr(event,'+ed.id+')',L('Save changes','บันทึก'))+`<button class="ghost" style="margin-top:8px" onclick="editAddr(0)">${L('Cancel edit','ยกเลิกการแก้ไข')}</button>`:addrForm(null,'saveAddr(event,0)',L('Save address','บันทึกที่อยู่'))}</section></div>`);
}
function editAddr(id){state._editAddr=id;render();window.scrollTo(0,0)}
async function saveAddr(e,id){
  e.preventDefault();const f=e.target,d=Object.fromEntries(new FormData(f));d.is_default=f.is_default.checked;
  try{if(id){d.id=id;await post('/api/addresses/update',d)}else await post('/api/addresses',d);state._editAddr=0;toast(L('Address saved','บันทึกที่อยู่แล้ว'));addresses()}catch(err){toast(err.message)}
}
async function deleteAddr(id){if(!confirm(L('Delete this address?','ลบที่อยู่นี้ใช่ไหม?')))return;try{await post('/api/addresses/delete',{id});toast(L('Address deleted','ลบที่อยู่แล้ว'));addresses()}catch(err){toast(err.message)}}
async function defaultAddr(id){try{await post('/api/addresses/default',{id});addresses()}catch(err){toast(err.message)}}

/* ================= profiles ================= */
async function loadMe(){try{state._me=await api('/api/me/profile');if(['my-profile','security'].includes(state.page))render()}catch(e){state._me={failed:true}}}
function myProfilePage(){
  if(needBuyer('my-profile'))return '';
  const m=state._me;if(!m){loadMe();return shell(`<p class="sub">${L('Loading…','กำลังโหลด…')}</p>`)}
  if(m.failed)return shell(`<div class="notice bad">${L('Could not load your profile.','โหลดโปรไฟล์ไม่สำเร็จ')}</div>`);
  return shell(`<button class="ghost" onclick="setPage('profile')">← ${L('Profile','โปรไฟล์')}</button><div class="section-head"><div><h1 class="screen-title">${L('My profile','โปรไฟล์ของฉัน')}</h1><p>${L('This is what other collectors see in the community and on your public page. Your email, phone and real name stay private.','นี่คือสิ่งที่นักสะสมคนอื่นเห็นในคอมมูนิตี้และหน้าสาธารณะ อีเมล เบอร์โทร และชื่อจริงจะไม่แสดง')}</p></div></div>
  <div class="grid-2"><section class="panel"><div class="cm-prof-head">${avatarHtml(m.avatar_url,m.public_name,84)}<div><h2 style="margin:0">${esc(m.public_name)}</h2><div class="sub">${L('Member since','เป็นสมาชิกตั้งแต่')} ${esc(m.joined)}</div></div></div>
    <label class="btn btn-outline" style="margin-top:14px;display:inline-flex">${L('Change photo','เปลี่ยนรูปโปรไฟล์')}<input hidden type="file" accept="image/*" onchange="uploadAvatar(this.files[0],'/api/me/avatar')"></label>
    <div class="toolbar" style="margin-top:12px"><button class="btn btn-outline" onclick="setPage('user/${m.id}')">${L('View public page','ดูหน้าสาธารณะ')}</button><button class="btn btn-outline" onclick="setPage('security')">${L('Password & security','รหัสผ่านและความปลอดภัย')}</button></div></section>
  <section class="panel yellow"><form class="form-grid" onsubmit="saveProfile(event)"><div class="field"><label>${L('Display name (nickname)','ชื่อที่แสดง (ชื่อเล่น)')}</label><input name="nickname" maxlength="24" value="${esc(m.nickname)}" placeholder="${esc(m.public_name)}"></div><div class="field"><label>${L('About me','เกี่ยวกับฉัน')}</label><textarea name="bio" maxlength="300" placeholder="${L('What do you collect?','คุณสะสมอะไร')}">${esc(m.bio)}</textarea></div><div class="field"><label>${L('Favourite groups / artists','วงหรือศิลปินที่ชอบ')}</label><input name="fav_groups" maxlength="120" value="${esc(m.fav_groups)}" placeholder="NOVA7, LUMEN"></div><button class="btn btn-blue">${L('Save profile','บันทึกโปรไฟล์')}</button><div id="profMsg"></div></form></section></div>`);
}
async function saveProfile(e){e.preventDefault();const f=e.target;try{await post('/api/me/profile',{nickname:f.nickname.value,bio:f.bio.value,fav_groups:f.fav_groups.value});state._me=null;toast(L('Profile saved','บันทึกโปรไฟล์แล้ว'));render()}catch(err){msgBox('profMsg',err.message)}}
async function uploadAvatar(file,url){
  if(!file)return;const fd=new FormData();fd.append('image',file);
  try{const r=await api(url,{method:'POST',body:fd,headers:url==='/api/seller/logo'?{Authorization:'Bearer '+state.sellerSession}:undefined,quiet:true});toast(L('Photo updated','อัปเดตรูปแล้ว'));state._me=null;state._shopCfg=null;state._sellerMe=null;render()}catch(err){toast(err.message)}
}
async function loadUser(id){try{state._user=await api('/api/profile?id='+encodeURIComponent(id),{quiet:true});state._userId=id}catch(e){state._user={failed:true};state._userId=id}render()}
function userProfilePage(id){
  if(!state._user||state._userId!==id){loadUser(id);return shell(`<p class="sub">${L('Loading…','กำลังโหลด…')}</p>`)}
  const u=state._user;if(u.failed)return shell(`<button class="ghost" onclick="setPage('community')">← ${L('Community','คอมมูนิตี้')}</button><div class="empty">${L('This profile is not available.','ไม่พบโปรไฟล์นี้')}</div>`);
  return shell(`<button class="ghost" onclick="history.length>1?history.back():setPage('community')">← ${L('Back','ย้อนกลับ')}</button><section class="panel" style="margin-top:12px"><div class="cm-prof-head">${avatarHtml(u.avatar_url,u.name,96)}<div><h1 style="margin:0">${esc(u.name)}</h1><div class="sub">${L('Member since','เป็นสมาชิกตั้งแต่')} ${esc(u.joined)} · ${u.reviews} ${L('shop reviews written','รีวิวร้านที่เขียน')}</div></div></div>${u.bio?`<p style="white-space:pre-wrap;margin-top:14px">${esc(u.bio)}</p>`:`<p class="sub" style="margin-top:14px">${L('No bio yet.','ยังไม่มีคำอธิบาย')}</p>`}${u.fav_groups?`<h3>${L('Favourite groups','วงที่ชอบ')}</h3><div class="chips" style="flex-wrap:wrap">${u.fav_groups.split(',').map(x=>x.trim()).filter(Boolean).map(x=>`<span class="tr-chip">${esc(x)}</span>`).join(' ')}</div>`:''}</section>`);
}

/* ================= account security ================= */
function securityPage(){
  const buyer=!!state.buyerSession;if(!buyer&&!state.sellerSession){return needBuyer('security')?'':''}
  const who=buyer?'buyer':'seller';
  return shell(`<button class="ghost" onclick="setPage('${buyer?'profile':'seller-dashboard'}')">← ${L('Back','ย้อนกลับ')}</button><div class="section-head"><div><h1 class="screen-title">${L('Password & security','รหัสผ่านและความปลอดภัย')}</h1></div></div>
  <div class="grid-2"><section class="panel"><h2>${L('Change password','เปลี่ยนรหัสผ่าน')}</h2><form class="form-grid" onsubmit="changePw(event,'${who}')"><div class="field"><label>${L('Current password','รหัสผ่านปัจจุบัน')}</label><input name="old" type="password" autocomplete="current-password" required></div><div class="field"><label>${L('New password (8+ characters)','รหัสผ่านใหม่ (อย่างน้อย 8 ตัว)')}</label><input name="new1" type="password" minlength="8" autocomplete="new-password" required></div><div class="field"><label>${L('Confirm new password','ยืนยันรหัสผ่านใหม่')}</label><input name="new2" type="password" minlength="8" autocomplete="new-password" required></div><button class="btn btn-blue">${L('Change password','เปลี่ยนรหัสผ่าน')}</button><div id="pwMsg"></div></form><p class="sub" style="margin-top:10px">${L('Other devices are logged out when you change it.','อุปกรณ์อื่นจะถูกออกจากระบบเมื่อเปลี่ยนรหัสผ่าน')}</p></section>
  <section class="panel"><h2>${L('Change email','เปลี่ยนอีเมล')}</h2><form class="form-grid" onsubmit="changeEmail(event,'${who}')"><div class="field"><label>${L('New email','อีเมลใหม่')}</label><input name="new_email" type="email" autocomplete="email" required></div><div class="field"><label>${L('Your password','รหัสผ่านของคุณ')}</label><input name="password" type="password" autocomplete="current-password" required></div><button class="btn btn-blue">${L('Change email','เปลี่ยนอีเมล')}</button><div id="emMsg"></div></form><p class="sub" style="margin-top:10px">${L('We send a new confirmation to the new address. Until you confirm it, some actions stay locked. Other devices are logged out.','ระบบจะส่งการยืนยันไปที่อีเมลใหม่ ก่อนยืนยันบางฟังก์ชันจะถูกล็อก และอุปกรณ์อื่นจะถูกออกจากระบบ')}</p></section>
  <section class="panel yellow"><h2>${L('Log out everywhere','ออกจากระบบทุกอุปกรณ์')}</h2><p>${L('Use this if you lost a phone or signed in on a shared computer.','ใช้เมื่อทำมือถือหาย หรือเข้าสู่ระบบบนเครื่องสาธารณะ')}</p><button class="btn btn-outline" onclick="logoutAll('${who}')">${L('Log out of all devices','ออกจากระบบทุกอุปกรณ์')}</button></section></div>`);
}
async function changePw(e,who){
  e.preventDefault();const f=e.target;if(f.new1.value!==f.new2.value)return msgBox('pwMsg',L('New passwords do not match','รหัสผ่านใหม่ไม่ตรงกัน'));
  try{await post('/api/'+who+'/change-password',{old_password:f.old.value,new_password:f.new1.value},ME_HDR());f.reset();msgBox('pwMsg',L('Password changed. Other devices were logged out.','เปลี่ยนรหัสผ่านแล้ว อุปกรณ์อื่นถูกออกจากระบบ'),true)}catch(err){msgBox('pwMsg',err.message)}
}
async function changeEmail(e,who){
  e.preventDefault();const f=e.target;
  try{const r=await post('/api/'+who+'/change-email',{new_email:f.new_email.value,password:f.password.value},ME_HDR());f.reset();
    if(who==='buyer'){try{await refreshBuyer()}catch(_){}}
    msgBox('emMsg',r.email_verified?L('Email changed to ','เปลี่ยนอีเมลเป็น ')+r.email:L('Email changed to ','เปลี่ยนอีเมลเป็น ')+r.email+L('. Check that inbox and confirm it.','. ไปที่กล่องจดหมายนั้นแล้วกดยืนยัน'),true)
  }catch(err){msgBox('emMsg',err.message)}
}
async function logoutAll(who){
  if(!confirm(L('Log out of every device, including this one?','ออกจากระบบทุกอุปกรณ์ รวมถึงเครื่องนี้ใช่ไหม?')))return;
  try{await post('/api/'+who+'/logout-all',{},ME_HDR());if(who==='buyer'){state.buyerSession='';state._buyer=null;state._me=null;localStorage.removeItem('collectra_buyer_session');setPage('home')}else{sellerSessionExpired(L('Logged out everywhere','ออกจากระบบทุกอุปกรณ์แล้ว'))}}catch(err){toast(err.message)}
}

/* ================= seller shop settings ================= */
async function loadShopCfg(){try{state._shopCfg=await api('/api/seller/store',{headers:{Authorization:'Bearer '+state.sellerSession},quiet:true});if(state.page==='seller-settings')render()}catch(e){state._shopCfg={failed:true}}}
function sellerSettingsPage(){
  if(!state.sellerSession){setPage('seller-login');return ''}
  const c=state._shopCfg;if(!c){loadShopCfg();return shell(`<p class="sub">${L('Loading…','กำลังโหลด…')}</p>`)}
  if(c.failed)return shell(`<div class="notice bad">${L('Could not load shop settings. Log in again.','โหลดการตั้งค่าร้านไม่สำเร็จ ลองเข้าสู่ระบบใหม่')}</div>`);
  return shell(`<button class="ghost" onclick="setPage('seller-dashboard')">← ${L('Seller dashboard','แดชบอร์ดผู้ขาย')}</button><div class="section-head"><div><h1 class="screen-title">${L('Shop settings','ตั้งค่าร้าน')}</h1><p>${L('This is what buyers see on your shop page.','ข้อมูลที่ผู้ซื้อเห็นที่หน้าร้านของคุณ')}</p></div></div>
  <div class="grid-2"><section class="panel"><div class="cm-prof-head">${avatarHtml(c.logo_url,c.name,84)}<div><h2 style="margin:0">${esc(c.name)}</h2></div></div><label class="btn btn-outline" style="margin-top:14px;display:inline-flex">${L('Change shop logo','เปลี่ยนโลโก้ร้าน')}<input hidden type="file" accept="image/*" onchange="uploadAvatar(this.files[0],'/api/seller/logo')"></label><div class="toolbar" style="margin-top:12px"><button class="btn btn-outline" onclick="viewStore(${c.id})">${L('See shop page','ดูหน้าร้าน')}</button><button class="btn btn-outline" onclick="setPage('security')">${L('Password & security','รหัสผ่านและความปลอดภัย')}</button></div></section>
  <section class="panel yellow"><form class="form-grid" onsubmit="saveShopCfg(event)"><div class="field"><label>${L('Shop description','คำอธิบายร้าน')}</label><textarea name="description" maxlength="400">${esc(c.description)}</textarea></div>
    <div class="field"><label>PromptPay ${L('(mobile number or ID number)','(เบอร์มือถือหรือเลขบัตร)')}</label><input name="promptpay_id" inputmode="numeric" placeholder="${c.promptpay_set?esc(c.promptpay_masked):'08x-xxx-xxxx'}" autocomplete="off"><span class="sub">${c.promptpay_set?L('Saved. Leave blank to keep it, or type a new one.','บันทึกไว้แล้ว เว้นว่างเพื่อใช้ของเดิม หรือพิมพ์เลขใหม่'):L('Buyers scan a QR code with the exact amount and pay you directly.','ผู้ซื้อสแกน QR ที่ใส่ยอดเงินให้แล้ว แล้วโอนให้คุณโดยตรง')}</span></div>
    <div class="field"><label>${L('Account password (only needed to change PromptPay)','รหัสผ่านบัญชี (ใช้เมื่อเปลี่ยน PromptPay เท่านั้น)')}</label><input name="password" type="password" autocomplete="current-password"></div>
    <button class="btn btn-blue">${L('Save settings','บันทึกการตั้งค่า')}</button><div id="shopMsg"></div></form></section></div>`);
}
async function saveShopCfg(e){
  e.preventDefault();const f=e.target,body={description:f.description.value};
  if(f.promptpay_id.value.trim()){body.promptpay_id=f.promptpay_id.value;body.password=f.password.value}
  try{await post('/api/seller/store',body,{Authorization:'Bearer '+state.sellerSession});state._shopCfg=null;state._sellerMe=null;toast(L('Saved','บันทึกแล้ว'));render()}catch(err){msgBox('shopMsg',err.message)}
}

/* ================= PromptPay payment page ================= */
async function loadPay(id){try{state._pay=await api('/api/order-pay?order_id='+encodeURIComponent(id),{quiet:true});state._payId=id}catch(e){state._pay={failed:true,error:e.message};state._payId=id}render()}
const PAY_CSS=`<style>.qr-card{max-width:380px;margin:0 auto 16px;background:#fff;border:1px solid #dce8ff;border-radius:28px;padding:26px 22px 22px;text-align:center;box-shadow:var(--shadow)}.qr-mark{width:56px;height:56px;border-radius:50%;margin:0 auto 14px;display:grid;place-items:center;background:var(--blue);color:var(--yellow);font-weight:900;font-size:28px}.qr-card h2{margin:0 0 4px;font-size:22px}.qr-card .qr-sub{color:var(--muted);font-size:14px;line-height:1.5;margin:0 0 14px}.qr-img{display:block;width:min(300px,100%);height:auto;aspect-ratio:1/1;object-fit:contain;margin:0 auto;border-radius:12px;background:#fff}.qr-amount{font-size:34px;font-weight:900;margin:14px 0 2px}.qr-label{color:var(--muted);font-size:13px;margin-top:10px}.qr-id{font-size:20px;font-weight:800;letter-spacing:.5px;margin:2px 0}.qr-shop{font-weight:800;margin-top:6px}.qr-hint{font-size:12.5px;color:var(--muted);margin-top:12px;line-height:1.5}.qr-save{margin-top:12px}.qr-paid{background:#e9fff4;color:#15734f;border-radius:14px;padding:12px;font-weight:800;margin-top:10px}</style>`;
const payMoney=n=>Number(n).toLocaleString(undefined,{minimumFractionDigits:2});
function payCard(g){
  const head=`<div class="qr-mark" aria-hidden="true">C</div>`;
  if(g.status==='paid')return `<section class="qr-card">${head}<h2>${esc(g.store_name)}</h2><div class="qr-paid">✓ ${L('Paid','ชำระแล้ว')} ฿${payMoney(g.amount)}</div></section>`;
  if(!g.qr)return `<section class="qr-card">${head}<h2>${esc(g.store_name)}</h2><div class="notice warn" style="text-align:left">${g.configured?L('QR is not available right now.','ยังสร้าง QR ไม่ได้ในขณะนี้'):L('This seller has not set up PromptPay yet. Ask the seller in the community chat or contact support before you pay.','ผู้ขายยังไม่ได้ตั้งค่า PromptPay กรุณาติดต่อผู้ขายหรือฝ่ายช่วยเหลือก่อนโอนเงิน')}</div><div class="qr-amount">฿${payMoney(g.amount)}</div></section>`;
  return `<section class="qr-card">${head}<h2>${L('Scan QR to pay','สแกน QR เพื่อชำระเงิน')}</h2><p class="qr-sub">${L('This QR transfers money to the shop\'s PromptPay account. The amount is filled in for you.','QR นี้ใช้โอนเงินไปยังบัญชีพร้อมเพย์ของร้านค้า ยอดเงินใส่ให้แล้ว')}</p>
  <img class="qr-img" src="${g.qr}" alt="PromptPay QR ${esc(g.store_name)}">
  <div class="qr-amount">฿${payMoney(g.amount)}</div>
  <div class="qr-label">${L('Transfer to PromptPay no.','โอนไปที่พร้อมเพย์เลขที่')}</div><div class="qr-id">${esc(g.payee)}</div><div class="qr-shop">${esc(g.store_name)}</div>
  <button class="btn btn-outline qr-save" onclick="saveQrImage(this)" data-src="${g.qr}" data-name="collectra-qr-${esc(String(g.store_name).replace(/[^\w-]+/g,'-'))}">${L('Save QR as image','บันทึก QR เป็นรูป')}</button>
  <div class="qr-hint">${L('Paying from your phone? Save the image, then choose it from the gallery in your banking app. Check that the account name in your banking app matches the shop before you confirm.','โอนจากมือถือเครื่องนี้? บันทึกรูปแล้วเลือกจากอัลบั้มในแอปธนาคาร และตรวจชื่อบัญชีในแอปธนาคารให้ตรงกับร้านก่อนกดยืนยัน')}</div></section>`;
}
function saveQrImage(btn){
  const img=new Image();img.onload=()=>{
    const pad=40,sz=720,c=document.createElement('canvas');c.width=c.height=sz+pad*2;const x=c.getContext('2d');x.fillStyle='#fff';x.fillRect(0,0,c.width,c.height);x.imageSmoothingEnabled=false;x.drawImage(img,pad,pad,sz,sz);
    c.toBlob(b=>{if(!b){toast(L('Could not save the image','บันทึกรูปไม่สำเร็จ'));return}const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download=btn.dataset.name+'.png';document.body.appendChild(a);a.click();setTimeout(()=>{URL.revokeObjectURL(a.href);a.remove()},1000)},'image/png')};
  img.onerror=()=>toast(L('Could not save the image','บันทึกรูปไม่สำเร็จ'));img.src=btn.dataset.src;
}
/* ================= escrow: pay Collectra, Collectra releases to the shop ================= */
document.head.insertAdjacentHTML('beforeend',`<style>.btn[disabled]{opacity:.45;cursor:not-allowed}.esc-box{margin-top:10px;padding:12px 14px;border-radius:14px;background:#fff;border:1px solid #dce8ff;color:var(--ink);font-size:14px;line-height:1.55}.esc-box .toolbar{margin-top:10px}.esc-line+.esc-line{margin-top:6px}.esc-ov{position:fixed;inset:0;z-index:90;background:rgba(40,30,28,.5);display:grid;place-items:center;padding:16px}.esc-modal{background:#fff;border-radius:22px;padding:22px;max-width:420px;width:100%;box-shadow:var(--shadow)}.esc-modal h2{margin:0 0 10px}.esc-sh{display:flex;justify-content:space-between;gap:10px;padding:6px 0;border-bottom:1px solid #eef3fc;font-size:14px;text-align:left}.esc-test{background:#fff5c9;color:#765b00;border-radius:12px;padding:8px 12px;font-size:13px;margin-bottom:12px}.esc-bal{font-size:26px;font-weight:900}.esc-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:10px 0}.esc-tile{background:#f3f8ff;border-radius:14px;padding:12px}</style>`);
const PAYPOLL={t:0};
function gwBreakdown(groups){return `<div style="margin-top:10px">${groups.map(g=>`<div class="esc-sh"><span>${esc(g.store_name)}</span><strong>฿${payMoney(g.amount)}</strong></div>`).join('')}</div>`}
function cancelBtn(id){return `<div style="margin-top:14px"><button class="ghost" onclick="cancelOrder(${id})">${L('Cancel this order','ยกเลิกออเดอร์นี้')}</button></div>`}
async function cancelOrder(id){
  if(!confirm(L('Cancel this order? Do this only if you have not paid. The items go back on sale.','ยกเลิกออเดอร์นี้ใช่ไหม ทำเฉพาะเมื่อยังไม่ได้จ่ายเงิน สินค้าจะกลับไปวางขายตามเดิม')))return;
  try{await api('/api/order-cancel',{method:'POST',headers:JSON_HDR,body:JSON.stringify({order_id:id})});toast(L('Order cancelled','ยกเลิกออเดอร์แล้ว'));state._pay=null;state._payId=null;state._orders=null;setPage('orders')}catch(e){toast(e.message)}
}
function cancelledPage(p){
  return shell(`<button class="ghost" onclick="setPage('orders')">← ${L('Orders','คำสั่งซื้อ')}</button><div class="section-head"><div><h1 class="screen-title">${L('Order','ออเดอร์')} #${p.order_id}</h1></div></div>${PAY_CSS}<section class="qr-card"><div class="qr-mark" aria-hidden="true">✕</div><h2>${L('This order was cancelled','ออเดอร์นี้ถูกยกเลิกแล้ว')}</h2><p class="qr-sub">${L('It was not paid, so nothing was charged. You can order again any time.','ยังไม่ได้ชำระเงิน จึงไม่มีการตัดเงิน สั่งซื้อใหม่ได้เสมอ')}</p></section>`);
}
function gwPayPage(p){
  const back=`<button class="ghost" onclick="setPage('orders')">← ${L('Orders','คำสั่งซื้อ')}</button>`;
  const head=`<div class="section-head"><div><h1 class="screen-title">${L('Pay for order','ชำระเงินออเดอร์')} #${p.order_id}</h1></div></div>`;
  const test=p.gateway_mode==='test'?`<div class="esc-test">${L('Test mode: no real money moves.','โหมดทดสอบ: ไม่มีการตัดเงินจริง')}</div>`:'';
  const mark='<div class="qr-mark" aria-hidden="true">C</div>';
  if(p.paid)return shell(`${back}${head}${PAY_CSS}${test}<section class="qr-card"><div class="qr-mark" aria-hidden="true">✓</div><h2>${L('Payment received','ได้รับชำระเงินแล้ว')}</h2><div class="qr-amount">฿${payMoney(p.total)}</div><p class="qr-sub">${L('Collectra holds your money safely. We pass it to the shop only after you confirm that you received your cards.','Collectra พักเงินของคุณไว้อย่างปลอดภัย และจะโอนให้ร้านหลังจากคุณกดยืนยันว่าได้รับการ์ดแล้วเท่านั้น')}</p>${gwBreakdown(p.groups)}<button class="btn btn-blue" style="margin-top:14px" onclick="setPage('orders')">${L('View my orders','ดูคำสั่งซื้อของฉัน')}</button></section>`);
  if(!p.qr)return shell(`${back}${head}${PAY_CSS}${test}<section class="qr-card">${mark}<div class="notice warn" style="text-align:left">${L('We could not create the QR code right now. Please try again in a moment.','ยังสร้าง QR ไม่ได้ในขณะนี้ กรุณาลองใหม่อีกครั้ง')}${p.qr_error?`<div class="sub" style="margin-top:6px">${esc(p.qr_error)}</div>`:''}</div><button class="btn btn-blue" style="margin-top:12px" onclick="state._pay=null;render()">${L('Try again','ลองอีกครั้ง')}</button>${cancelBtn(p.order_id)}</section>`);
  return shell(`${back}${head}${PAY_CSS}${test}<section class="qr-card">${mark}<h2>${L('Scan QR to pay Collectra','สแกน QR เพื่อชำระเงินให้ Collectra')}</h2><p class="qr-sub">${L('Use any Thai banking app. The amount is filled in. Collectra holds the money until you receive your cards.','ใช้แอปธนาคารใดก็ได้ ยอดเงินใส่ให้แล้ว Collectra จะพักเงินไว้จนกว่าคุณจะได้รับการ์ด')}</p><img class="qr-img" src="${p.qr}" alt="PromptPay QR"><div class="qr-amount">฿${payMoney(p.total)}</div>${gwBreakdown(p.groups)}<div class="qr-hint" style="margin-top:14px">⏳ ${L('Keep this page open. We detect your payment automatically, no slip needed.','เปิดหน้านี้ค้างไว้ ระบบจะตรวจพบการชำระเงินอัตโนมัติ ไม่ต้องส่งสลิป')}</div><button class="btn btn-outline qr-save" onclick="saveQrImage(this)" data-src="${p.qr}" data-name="collectra-order-${p.order_id}">${L('Save QR as image','บันทึก QR เป็นรูป')}</button>${cancelBtn(p.order_id)}</section>`);
}
async function payPoll(){
  const id=state._payId;
  if(!/^pay\//.test(state.page)||!id||!state._pay||state._pay.paid){clearInterval(PAYPOLL.t);PAYPOLL.t=0;return}
  try{const r=await api('/api/order-pay?order_id='+encodeURIComponent(id),{quiet:true});if(r.paid||r.qr!==state._pay.qr){state._pay=r;if(/^pay\//.test(state.page))render()}}catch(e){}
}
function escrowHtml(o){
  const es=o.escrow||[];if(!es.some(g=>g.escrow))return '';
  const by=k=>es.filter(g=>g.escrow===k),names=a=>a.map(g=>esc(g.store_name)).join(', ');
  const held=by('held'),dis=by('disputed'),rel=by('released'),due=by('refund_due'),ref=by('refunded'),L2=[];
  const d=o.release_at?new Date(o.release_at).toLocaleDateString(state.lang==='th'?'th-TH':'en-GB',{day:'numeric',month:'short'}):'';
  if(held.length){
    L2.push(L('Your payment is held safely by Collectra. We pass it to the shop only after you confirm that you received your cards','เงินของคุณพักไว้ที่ Collectra อย่างปลอดภัย จะโอนให้ร้านหลังคุณกดยืนยันว่าได้รับการ์ดแล้วเท่านั้น')+(d?L(' (or automatically on '+d+' if you report no problem).',' (หรือโอนให้อัตโนมัติวันที่ '+d+' หากไม่มีการแจ้งปัญหา)'):'.'));
    if(!o.tracking_number)L2.push(L('The seller has not shipped yet.','ร้านยังไม่ได้จัดส่ง'));
  }
  if(dis.length)L2.push(L('We are reviewing the problem you reported ('+names(dis)+'). The money stays held until the team decides.','ทีมงานกำลังตรวจสอบปัญหาที่คุณแจ้ง ('+names(dis)+') เงินยังพักไว้จนกว่าจะตัดสิน'));
  if(due.length)L2.push(L('The team decided in your favour ('+names(due)+'). We will contact you to refund the money.','ทีมงานตัดสินให้คืนเงินคุณ ('+names(due)+') ทีมงานจะติดต่อกลับเพื่อคืนเงิน'));
  if(ref.length)L2.push(L('Refunded ('+names(ref)+').','คืนเงินแล้ว ('+names(ref)+')'));
  if(rel.length&&!held.length&&!dis.length)L2.push(L('Payment passed to the shop. Thank you!','โอนเงินให้ร้านแล้ว ขอบคุณที่ใช้บริการ'));
  const btns=held.length?`<div class="toolbar">${o.tracking_number?`<button class="btn btn-blue" onclick="confirmReceived(${o.id})">${L('I received my cards','ได้รับการ์ดแล้ว')}</button>`:''}<button class="btn btn-outline" onclick="openDispute(${o.id})">${L('Report a problem','แจ้งปัญหา')}</button></div>`:'';
  return `<div class="esc-box">${L2.map(x=>`<div class="esc-line">${x}</div>`).join('')}${btns}</div>`;
}
async function confirmReceived(id){
  if(!confirm(L('Confirm that you received your cards and they match your order? The money goes to the shop right away and cannot be taken back.','ยืนยันว่าได้รับการ์ดครบและตรงตามที่สั่ง? เมื่อยืนยันแล้วเงินจะโอนให้ร้านทันทีและขอคืนไม่ได้')))return;
  try{await post('/api/order-received',{order_id:id},ME_HDR());toast(L('Thank you! Payment passed to the shop.','ขอบคุณครับ โอนเงินให้ร้านแล้ว'));orders()}catch(e){toast(e.message)}
}
function openDispute(id){
  const o=(state._orders||[]).find(x=>x.id===id);if(!o)return;
  const held=(o.escrow||[]).filter(g=>g.escrow==='held');
  const ov=document.createElement('div');ov.className='esc-ov';ov.id='escOv';
  ov.innerHTML=`<form class="esc-modal form-grid" onsubmit="submitDispute(event,${id})"><h2>${L('Report a problem','แจ้งปัญหา')}</h2><p class="sub" style="margin:0">${L('We will hold the money and the team will review. Please be honest: false reports can limit your account.','เราจะพักเงินไว้และทีมงานจะตรวจสอบ กรุณาแจ้งตามจริง การแจ้งเท็จอาจถูกจำกัดสิทธิ์บัญชี')}</p>
  ${held.length>1?`<div class="field"><label>${L('Which shop?','ปัญหาเกี่ยวกับร้านไหน?')}</label><select name="store_id">${held.map(g=>`<option value="${g.store_id}">${esc(g.store_name)}</option>`).join('')}</select></div>`:`<input type="hidden" name="store_id" value="${held[0]?held[0].store_id:0}">`}
  <div class="field"><label>${L('What happened?','เกิดอะไรขึ้น?')}</label><select name="reason"><option value="fake">${L('The card looks fake','การ์ดดูเหมือนของปลอม')}</option><option value="not_as_described">${L('Not as described','ไม่ตรงตามที่ลงขาย')}</option><option value="not_received">${L('I have not received it','ยังไม่ได้รับของ')}</option><option value="other">${L('Something else','อื่นๆ')}</option></select></div>
  <div class="field"><label>${L('Details','รายละเอียด')}</label><textarea name="note" maxlength="600" placeholder="${L('Tell us what you see','บอกสิ่งที่คุณพบ')}"></textarea></div><div id="escErr"></div>
  <div class="toolbar"><button class="btn btn-blue">${L('Send report','ส่งรายงาน')}</button><button type="button" class="btn btn-outline" onclick="document.getElementById('escOv').remove()">${L('Cancel','ยกเลิก')}</button></div></form>`;
  document.body.appendChild(ov);
}
async function submitDispute(e,id){
  e.preventDefault();const f=e.target,body={order_id:id,store_id:+f.store_id.value,reason:f.reason.value,note:f.note.value};
  try{await post('/api/order-dispute',body,ME_HDR());document.getElementById('escOv').remove();toast(L('Report sent. The money is on hold.','ส่งรายงานแล้ว เงินถูกพักไว้'));orders()}catch(err){msgBox('escErr',err.message)}
}
/* seller: balance and payouts */
async function loadBalance(){
  if(state._balBusy)return;state._balBusy=true;
  try{state._bal=await api('/api/seller/balance',{headers:sellerHeaders(),quiet:true});state._balAt=Date.now()}catch(e){state._bal={failed:true,error:e.message};state._balAt=Date.now()}
  finally{state._balBusy=false}
  if(state.page==='seller-dashboard')render()
}
const BANK_NAMES={KBANK:'KBank (กสิกรไทย)',SCB:'SCB (ไทยพาณิชย์)',KTB:'Krungthai (กรุงไทย)',BBL:'Bangkok Bank (กรุงเทพ)',BAY:'Krungsri (กรุงศรี)',TTB:'ttb (ทหารไทยธนชาต)',GSB:'GSB (ออมสิน)',CIMB:'CIMB Thai',UOB:'UOB',KKP:'KKP',LH:'LH Bank',BAAC:'BAAC (ธ.ก.ส.)',GHB:'GHB (อาคารสงเคราะห์)',ICBC:'ICBC Thai',TISCO:'TISCO',OTHER:'Other / อื่นๆ'};
function sellerBalancePanel(){
  const b=state._bal;
  if(!b||Date.now()-(state._balAt||0)>30000){if(!state._balBusy)loadBalance()}
  const title=`<h2>${L('Earnings and payouts','รายได้และการรับเงิน')}</h2>`;
  if(!b)return `<section class="panel" style="margin-top:14px">${title}<p class="sub">${L('Loading…','กำลังโหลด…')}</p></section>`;
  if(b.failed)return `<section class="panel" style="margin-top:14px">${title}<div class="notice bad">${esc(b.error||'')}</div></section>`;
  const a=b.account,m=n=>'฿'+Number(n).toLocaleString(undefined,{minimumFractionDigits:2});
  const pst={requested:L('Waiting for the team','รอทีมงานโอน'),paid:L('Paid','โอนแล้ว'),rejected:L('Rejected','ถูกปฏิเสธ')};
  return `<section class="panel" style="margin-top:14px">${title}<p class="sub">${L('Buyers pay Collectra. Money moves to "Available" when the buyer confirms receipt, or '+b.release_days+' days after you add tracking if there is no problem.','ผู้ซื้อจ่ายเงินให้ Collectra เงินจะเข้า "พร้อมถอน" เมื่อผู้ซื้อกดรับของ หรือ '+b.release_days+' วันหลังคุณใส่เลขพัสดุหากไม่มีปัญหา')}${b.fee_pct?` ${L('Collectra fee: '+b.fee_pct+'%.','ค่าธรรมเนียม Collectra '+b.fee_pct+'%')}`:''}</p>
  <div class="esc-grid"><div class="esc-tile"><div class="sub">${L('Available','พร้อมถอน')}</div><div class="esc-bal">${m(b.available)}</div></div><div class="esc-tile"><div class="sub">${L('Held for open orders','พักไว้รอผู้ซื้อยืนยัน')}</div><div class="esc-bal">${m(b.pending)}</div></div></div>
  <div class="toolbar"><button class="btn btn-blue" ${b.available>=b.min_payout&&a.set?'':'disabled'} onclick="requestPayout()">${L('Request payout','ขอถอนเงิน')}</button></div>
  ${a.set?'':`<div class="notice warn" style="margin-top:10px">${L('Add your bank account below before requesting a payout.','เพิ่มบัญชีธนาคารด้านล่างก่อนขอถอนเงิน')}</div>`}
  ${a.set&&b.available<b.min_payout?`<div class="sub" style="margin-top:8px">${L('Minimum payout is ฿'+b.min_payout+'.','ถอนขั้นต่ำ ฿'+b.min_payout)}</div>`:''}
  <h3 style="margin-top:18px">${L('Bank account for payouts','บัญชีธนาคารสำหรับรับเงิน')}</h3>
  ${a.set?`<div class="sub">${esc(BANK_NAMES[a.bank]||a.bank)} · ${esc(a.account)} · ${esc(a.name)}</div>`:''}
  <form class="form-grid" style="margin-top:8px" onsubmit="savePayoutAccount(event)">
    <div class="field"><label>${L('Bank','ธนาคาร')}</label><select name="bank">${Object.keys(BANK_NAMES).map(k=>`<option value="${k}" ${a.bank===k?'selected':''}>${esc(BANK_NAMES[k])}</option>`).join('')}</select></div>
    <div class="field"><label>${L('Account number','เลขบัญชี')}</label><input name="account" inputmode="numeric" autocomplete="off" placeholder="${a.set?esc(a.account):''}"></div>
    <div class="field"><label>${L('Account holder name','ชื่อบัญชี')}</label><input name="account_name" autocomplete="off" value="${esc(a.name||'')}"><span class="sub">${L('Must match the shop owner name. Payouts to other names are rejected.','ต้องตรงกับชื่อเจ้าของร้าน โอนให้บัญชีชื่ออื่นจะถูกปฏิเสธ')}</span></div>
    <div class="field"><label>${L('Your Collectra password','รหัสผ่าน Collectra ของคุณ')}</label><input type="password" name="password" autocomplete="current-password"></div><div id="payAcctErr"></div>
    <button class="btn btn-outline">${L('Save bank account','บันทึกบัญชี')}</button></form>
  ${b.payouts.length?`<h3 style="margin-top:18px">${L('Payout history','ประวัติการถอน')}</h3>${b.payouts.map(p=>`<div class="order-row"><div class="grow">${new Date(p.created_at).toLocaleDateString()} · ${pst[p.status]||esc(p.status)}${p.ref?` · ${esc(p.ref)}`:''}</div><strong>${m(p.amount)}</strong></div>`).join('')}`:''}</section>`;
}
async function savePayoutAccount(e){
  e.preventDefault();const f=e.target,body={bank:f.bank.value,account:f.account.value,account_name:f.account_name.value,password:f.password.value};
  try{await post('/api/seller/payout-account',body,sellerHeaders());toast(L('Bank account saved','บันทึกบัญชีแล้ว'));state._bal=null;loadBalance()}catch(err){msgBox('payAcctErr',err.message)}
}
async function requestPayout(){
  if(!confirm(L('Request a payout of your whole available balance?','ขอถอนเงินทั้งหมดที่พร้อมถอนใช่ไหม?')))return;
  try{const r=await post('/api/seller/payout-request',{},sellerHeaders());toast(L('Payout requested. The team will transfer it soon.','ส่งคำขอถอนแล้ว ทีมงานจะโอนให้เร็วๆ นี้'));state._bal=null;loadBalance()}catch(err){toast(err.message)}
}
/* admin: escrow overview, disputes, refunds, payouts */
function adminAttentionHtml(d){
  const a=d.attention||[],au=d.automation||{},mail=au.mail||{};
  const lv={danger:'bad',warn:'warn',info:'good'};
  const rows=a.length?a.map(x=>`<div class="admin-row"><div class="grow"><span class="tr-chip ${lv[x.level]||'warn'}">${x.count}</span> ${esc(L(x.en,x.th))}</div></div>`).join(''):`<p class="sub">${L('Nothing needs a human right now. The system is handling everything else by itself.','ตอนนี้ไม่มีอะไรต้องให้คนดู ระบบจัดการส่วนที่เหลือให้เองทั้งหมด')}</p>`;
  const when=au.last_tick?new Date(au.last_tick).toLocaleString():L('not yet','ยังไม่เคย');
  const mailTxt=au.smtp?`${L('sent','ส่งแล้ว')} ${mail.sent||0} · ${L('failed','ล้มเหลว')} ${mail.failed||0}`:L('email is not set up, so notifications are skipped','ยังไม่ได้ตั้งค่าอีเมล จึงยังไม่ส่งแจ้งเตือน');
  return `<section id="adminAttn" class="panel" style="grid-column:1/-1"><h2>${L('Needs attention','ต้องดู')} (${a.reduce((n,x)=>n+x.count,0)})</h2>${rows}
  <p class="sub" style="margin-top:10px">${L('Automation','ระบบอัตโนมัติ')}: ${au.scheduler===false?L('OFF','ปิดอยู่'):L('ON','เปิดอยู่')} · ${L('last ran','รันล่าสุด')} ${esc(when)} · ${L('last backup','สำรองล่าสุด')} ${esc(au.backup?new Date(au.backup.at).toLocaleString():L('none yet','ยังไม่มี'))} · ${L('Emails','อีเมล')}: ${mailTxt}${au.last_error?` · <span style="color:#b3261e">${esc(au.last_error)}</span>`:''}${au.smtp&&!au.admin_email?` · ${L('Set ADMIN_NOTIFY_EMAIL to get the daily summary.','ตั้ง ADMIN_NOTIFY_EMAIL เพื่อรับสรุปประจำวัน')}`:''}</p>
  <button class="btn btn-ghost" onclick="runAutomation()">${L('Run automation now','สั่งรันระบบอัตโนมัติตอนนี้')}</button> <button class="btn btn-ghost" onclick="testEmail()">${L('Send test email','ส่งอีเมลทดสอบ')}</button> <button class="btn btn-ghost" onclick="downloadBackup()">${L('Download backup','ดาวน์โหลดไฟล์สำรองข้อมูล')}</button> <button class="btn btn-ghost" onclick="retryMail()">${L('Retry failed emails','ส่งอีเมลที่ล้มเหลวอีกครั้ง')}</button> <button class="btn btn-ghost" onclick="cancelAllUnpaid()">${L('Cancel all unpaid orders now','ยกเลิกออเดอร์ที่ยังไม่จ่ายทั้งหมดตอนนี้')}</button></section>`;
}
async function simulatePay(charge_id){try{await adminPost('/api/admin/simulate-payment',{charge_id});toast(L('Sent. The payment shows up within a minute.','ส่งแล้ว รายการจ่ายจะขึ้นภายใน 1 นาที'))}catch(e){toast(e.message)}}
async function testEmail(){
  try{const r=await api('/api/admin/test-email',{method:'POST',headers:{...JSON_HDR,'X-Admin-Key':state.adminKey},body:'{}'});
    alert(r.ok?L('Sent to ','ส่งแล้วไปที่ ')+r.to+L('. Check the inbox and the spam folder.',' ตรวจกล่องจดหมายและโฟลเดอร์ Spam'):L('Could not send: ','ส่งไม่ได้: ')+r.error)}catch(e){toast(e.message)}
}
async function downloadBackup(){try{toast(L('Preparing backup...','กำลังเตรียมไฟล์สำรอง...'));const r=await fetch('/api/admin/backup-download',{method:'POST',headers:{...JSON_HDR,'X-Admin-Key':state.adminKey},body:'{}'});if(!r.ok)throw new Error((await r.json().catch(()=>({}))).error||('HTTP '+r.status));const b=await r.blob();const cd=r.headers.get('Content-Disposition')||'';const m=/filename="([^"]+)"/.exec(cd);const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download=m?m[1]:'collectra-backup.db.gz';document.body.appendChild(a);a.click();setTimeout(()=>{URL.revokeObjectURL(a.href);a.remove()},1500);toast(L('Backup downloaded','ดาวน์โหลดไฟล์สำรองแล้ว'));loadAdmin()}catch(e){toast(e.message)}}
async function retryMail(){try{const r=await api('/api/admin/retry-mail',{method:'POST',headers:{...JSON_HDR,'X-Admin-Key':state.adminKey},body:'{}'});toast((r.retrying||0)+' '+L('emails queued again','อีเมลถูกส่งใหม่'));loadAdmin()}catch(e){toast(e.message)}}
async function cancelAllUnpaid(){
  if(!confirm(L('Cancel every order that has not been paid and put the items back on sale? Paid orders and slips waiting for review are never touched.','ยกเลิกทุกออเดอร์ที่ยังไม่จ่ายเงินและคืนสินค้าเข้าร้านใช่ไหม ออเดอร์ที่จ่ายแล้วและสลิปที่รอตรวจจะไม่ถูกแตะต้อง')))return;
  try{const r=await api('/api/admin/cancel-unpaid',{method:'POST',headers:{...JSON_HDR,'X-Admin-Key':state.adminKey},body:JSON.stringify({hours:0})});toast((r.cancelled||0)+' '+L('orders cancelled','ออเดอร์ถูกยกเลิก'));loadAdmin()}catch(e){toast(e.message)}
}
async function runAutomation(){try{await adminPost('/api/admin/run-automation',{})}catch(e){toast(e.message)}}
function adminEscrowHtml(d){
  const e=d.escrow;if(!e)return adminAttentionHtml(d);const m=n=>'฿'+Number(n).toLocaleString(undefined,{minimumFractionDigits:2});
  const rs={fake:'Looks fake',not_as_described:'Not as described',not_received:'Not received',other:'Other'};
  const ds=(e.disputes||[]);
  return adminAttentionHtml(d)+`<section><h2>Escrow</h2><p class="sub">Gateway: ${e.on?'ON ('+esc(e.mode)+')':'OFF (sellers are paid directly)'} · Held for buyers' open orders: <strong>${m(e.held)}</strong> · Owed to sellers (available): <strong>${m(e.owed_to_sellers)}</strong> · Auto-release after ${e.release_days} days · Fee ${e.fee_pct}%</p>
  <h3>Disputes (${ds.filter(x=>x.status==='open').length} open)</h3>${ds.map(x=>`<div class="admin-row" style="display:block"><div><strong>Order #${x.order_id}</strong> · ${esc(x.store_name||'')} · ${m(x.line_amount||0)} · <span class="tr-chip warn">${esc(rs[x.reason]||x.reason)}</span> ${x.status==='open'?'':'<span class="sub">('+esc(x.status)+': '+esc(x.outcome)+')</span>'}</div>
    ${x.note?`<div class="sub">Buyer: ${esc(x.note)}</div>`:''}<div class="sub">Tracking ${esc(x.tracking_number||'-')} · cross-check ${esc(x.evidence_match_status||'-')} ${x.packing_video_url?`· <a href="${esc(x.packing_video_url)}" target="_blank" rel="noopener">packing video</a>`:''} ${x.unboxing_video_url?`· <a href="${esc(x.unboxing_video_url)}" target="_blank" rel="noopener">unboxing video</a>`:''}</div>
    ${x.status==='open'?`<div class="toolbar" style="margin-top:6px"><button class="btn btn-blue" onclick="decideDispute(${x.id},'release')">Release to seller</button><button class="btn btn-danger" onclick="decideDispute(${x.id},'refund')">Refund buyer</button></div>`:''}</div>`).join('')||'<p class="sub">None.</p>'}
  ${e.can_simulate?`<h3>${L('Test mode: pretend a buyer paid','โหมดทดสอบ: จำลองว่าผู้ซื้อจ่ายเงินแล้ว')}</h3><p class="sub">${L('Only visible in test mode. No real money moves.','เห็นเฉพาะในโหมดทดสอบ ไม่มีเงินจริงเคลื่อนไหว')}</p>${(e.pending_charges||[]).map(c=>`<div class="admin-row"><div class="grow">${L('Order','ออเดอร์')} #${c.order_id} · ${m(c.amount)}</div><button class="btn btn-blue" onclick="simulatePay('${esc(c.charge_id)}')">${L('Simulate paid','จำลองจ่ายแล้ว')}</button></div>`).join('')||`<p class="sub">${L('No order is waiting for payment. Place a test order first.','ยังไม่มีออเดอร์ที่รอจ่าย ลองสั่งของทดสอบก่อน')}</p>`}`:''}
  <h3>Refunds to send (${(e.refunds||[]).length})</h3><p class="sub">Transfer the money back to the buyer yourself (contact them), then mark it done.</p>${(e.refunds||[]).map(r=>`<div class="admin-row"><div>Order #${r.order_id} · ${esc(r.store_name||'')} · <strong>${m(r.amount)}</strong></div><button class="btn btn-outline" onclick="refundDone(${r.order_id},${r.store_id})">Mark refunded</button></div>`).join('')||'<p class="sub">None.</p>'}
  <h3>Seller payouts (${(e.payouts||[]).filter(x=>x.status==='requested').length} waiting)</h3>${(e.payouts||[]).map(x=>`<div class="admin-row" style="display:block"><div><strong>${esc(x.store_name||'')}</strong> · ${m(x.amount)} · ${esc(x.status)} · ${new Date(x.created_at).toLocaleDateString()}</div><div class="sub">${esc(x.bank)} ${esc(x.account)} · ${esc(x.account_name)} ${x.ref?'· ref '+esc(x.ref):''}</div>
    ${x.status==='requested'?`<div class="toolbar" style="margin-top:6px"><button class="btn btn-blue" onclick="decidePayout(${x.id},'paid')">I transferred it</button><button class="btn btn-danger" onclick="decidePayout(${x.id},'rejected')">Reject</button></div>`:''}</div>`).join('')||'<p class="sub">None.</p>'}</section>`;
}
async function adminPost(url,body){await api(url,{method:'POST',headers:{...JSON_HDR,'X-Admin-Key':state.adminKey},body:JSON.stringify(body)});toast('OK');loadAdmin()}
async function decideDispute(id,outcome){
  const note=prompt(outcome==='release'?'Note (why the seller is right):':'Note (why the buyer is right):','');if(note===null)return;
  if(!confirm(outcome==='release'?'Release the money to the seller?':'Refund the buyer? The money will be marked as owed back to the buyer.'))return;
  try{await adminPost('/api/admin/dispute-decision',{id,outcome,note})}catch(e){toast(e.message)}
}
async function refundDone(order_id,store_id){const ref=prompt('Refund reference (optional):','');if(ref===null)return;try{await adminPost('/api/admin/refund-done',{order_id,store_id,ref})}catch(e){toast(e.message)}}
async function decidePayout(id,decision){
  const ref=decision==='paid'?prompt('Transfer reference (optional):',''):prompt('Reason for rejecting:','');if(ref===null)return;
  try{await adminPost('/api/admin/payout-decision',decision==='paid'?{id,decision,ref}:{id,decision,note:ref})}catch(e){toast(e.message)}
}
function payPage(id){
  if(needBuyer('pay/'+id))return '';
  if(!state._pay||state._payId!==id){loadPay(id);return shell(`<p class="sub">${L('Loading…','กำลังโหลด…')}</p>`)}
  const p=state._pay;
  if(p.cancelled)return cancelledPage(p);
  if(p.mode==='gateway'&&!p.failed)return gwPayPage(p);
  if(p.failed)return shell(`<button class="ghost" onclick="setPage('orders')">← ${L('Orders','คำสั่งซื้อ')}</button><div class="notice bad" style="margin-top:12px">${esc(p.error||'')}</div>`);
  return shell(`<button class="ghost" onclick="setPage('orders')">← ${L('Orders','คำสั่งซื้อ')}</button><div class="section-head"><div><h1 class="screen-title">${L('Pay for order','ชำระเงินออเดอร์')} #${p.order_id}</h1><p>${L('Scan with any Thai banking app. The amount is filled in for you.','สแกนด้วยแอปธนาคารใดก็ได้ ยอดเงินใส่ให้แล้ว')}</p></div></div>
  ${state._slipMsg?`<div class="notice ${state._slipMsg.ok?'good':'warn'}" style="margin-bottom:12px">${esc(L(state._slipMsg.en,state._slipMsg.th))}</div>`:''}
  ${PAY_CSS}${p.groups.map(payCard).join('')}
  ${p.groups.length>1?`<div class="notice warn">${L('This order has items from several shops. Pay each shop separately with its own QR, then upload your slips.','ออเดอร์นี้มีสินค้าจากหลายร้าน ให้โอนแยกร้านตาม QR ของแต่ละร้าน แล้วอัปโหลดสลิป')}</div>`:''}
  <div class="notice">${p.auto_verify?L('After you pay, upload the original slip. We check it with the bank automatically and your order is confirmed in seconds.','โอนเสร็จแล้วอัปโหลดสลิป ระบบจะตรวจกับธนาคารให้อัตโนมัติ ยืนยันออเดอร์ภายในไม่กี่วินาที'):L('Collectra does not hold your money. You pay the seller directly, then upload your slip so we can match it. Never pay outside the amounts shown here.','Collectra ไม่ได้ถือเงินของคุณ คุณโอนให้ผู้ขายโดยตรง แล้วอัปโหลดสลิปเพื่อให้ระบบจับคู่ อย่าโอนนอกเหนือยอดที่แสดงไว้')}</div>
  <div class="toolbar" style="margin-top:12px"><label class="btn btn-blue">${L('Upload payment slip','อัปโหลดสลิป')}<input hidden type="file" accept="image/*" onchange="paySlip(${p.order_id},this.files[0])"></label><button class="btn btn-outline" onclick="state._slipMsg=null;setPage('orders')">${p.payment_status==='paid'?L('Back to orders','กลับไปคำสั่งซื้อ'):L('I will upload later','อัปโหลดทีหลัง')}</button></div>`);
}
async function paySlip(id,file){
  if(!file)return;toast(L('Checking your slip with the bank…','กำลังตรวจสลิปกับธนาคาร…'));
  try{const r=await uploadOrderFile(id,'slip',file,true);state._slipMsg=r&&r.message?{ok:!!r.verified,en:r.message.en,th:r.message.th}:null}catch(e){state._slipMsg={ok:false,en:e.message,th:e.message}}
  state._pay=null;state._payId=null;setPage('pay/'+id);render()
}
const PAY_CHECK_TXT={amount_mismatch:['amount does not match','ยอดไม่ตรง'],receiver_mismatch:['receiver does not match','ผู้รับไม่ตรง'],duplicate_slip:['slip already used','สลิปซ้ำ'],slip_pending:['bank not updated yet, try again in a few minutes','ธนาคารยังไม่อัปเดต ลองใหม่ใน 2-5 นาที'],qrcode_not_found:['QR on slip unreadable','อ่าน QR ในสลิปไม่ได้'],too_old:['transfer older than order','โอนก่อนสั่งซื้อ'],unavailable:['sent to manual review','ส่งตรวจสอบโดยทีมงาน']};
function payLabel(o){
  const m={pending:['Waiting for payment','รอชำระเงิน'],slip_uploaded:['Slip received, waiting for confirmation','ได้รับสลิปแล้ว รอยืนยัน'],partially_paid:['Partly paid (some shops still unpaid)','ชำระบางร้านแล้ว'],paid:['Paid ✓','ชำระแล้ว ✓'],rejected:['Payment rejected','การชำระเงินถูกปฏิเสธ'],cancelled:['Order cancelled (not paid)','ยกเลิกแล้ว (ไม่ได้ชำระเงิน)']}[o.payment_status]||[o.payment_status,o.payment_status];
  const c=o.payment_status!=='paid'&&PAY_CHECK_TXT[o.pay_check];
  return L('Payment: ','การชำระเงิน: ')+L(m[0],m[1])+(c?' · '+L(c[0],c[1]):'')+escrowHtml(o)
}

/* ================= community chat ================= */
const CHAT={channel:'general',channels:null,last:0,timer:null,busy:false,meId:null,gen:0};
function chatStop(){CHAT.gen++;CHAT.busy=false;if(CHAT.timer){clearInterval(CHAT.timer);CHAT.timer=null}}
function communityPage(){
  const logged=state.buyerSession||state.sellerSession;
  return shell(`<div class="section-head"><div><h1 class="screen-title">${L('Community','คอมมูนิตี้')}</h1><p>${L('Chat with other collectors. Reading is open to everyone; log in to join in.','คุยกับนักสะสมคนอื่น ทุกคนอ่านได้ ล็อกอินเพื่อร่วมคุย')}</p></div></div>
  <div class="notice warn cm-note"><strong>${L('Stay safe:','เพื่อความปลอดภัย:')}</strong> ${L('Collectra staff never ask for your password or a transfer in chat. Pay only through the order page. Use ⚑ to report anything suspicious.','ทีมงาน Collectra ไม่เคยขอรหัสผ่านหรือให้โอนเงินในแชท ชำระเงินผ่านหน้าออเดอร์เท่านั้น เจอสิ่งน่าสงสัยกด ⚑ เพื่อรายงาน')}</div>
  <section class="panel cm-chat"><div class="cm-channels" id="cmChannels"></div><div class="cm-msgs" id="cmMsgs" aria-live="polite"><p class="sub" style="padding:12px">${L('Loading…','กำลังโหลด…')}</p></div>
  ${logged?`<form class="cm-form" onsubmit="chatSend(event)"><textarea id="cmText" rows="1" maxlength="500" placeholder="${L('Write a message (Enter to send)','พิมพ์ข้อความ (กด Enter เพื่อส่ง)')}" onkeydown="if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();this.form.requestSubmit()}"></textarea><button class="btn btn-blue" id="cmSend">${L('Send','ส่ง')}</button></form><div id="cmErr"></div>`:`<div class="cm-login"><button class="btn btn-blue" onclick="state._afterLogin='community';setPage('buyer-login')">${L('Log in to chat','ล็อกอินเพื่อคุย')}</button></div>`}</section>`);
}
async function chatInit(){
  chatStop();
  if(state.buyerSession&&CHAT.meId===null){try{const m=await api('/api/me/profile',{quiet:true});CHAT.meId='buyer:'+m.id}catch{CHAT.meId=''}}
  if(!CHAT.channels){try{CHAT.channels=await api('/api/chat/channels')}catch{CHAT.channels=[]}}
  const el=document.getElementById('cmChannels');if(!el||state.page!=='community')return;
  el.innerHTML=CHAT.channels.map(c=>`<button class="${c.slug===CHAT.channel?'on':''}" onclick="chatPick('${c.slug}')"># ${esc(state.lang==='th'?c.name_th:c.name_en)}</button>`).join('');
  CHAT.last=0;const box=document.getElementById('cmMsgs');if(box)box.innerHTML='';
  await chatPoll(true);
  if(state.page==='community')CHAT.timer=setInterval(()=>{if(!document.hidden)chatPoll(false)},3000);
}
function chatPick(slug){CHAT.channel=slug;chatInit()}
function chatMsgHtml(m){
  const mine=CHAT.meId&&m.author===CHAT.meId,t=new Date(m.created_at);
  const nameHtml=m.link_id?`<a href="#" class="cm-name" onclick="${m.kind==='seller'?`viewStore(${m.link_id})`:`setPage('user/${m.link_id}')`};return false">${esc(m.name)}</a>`:`<span class="cm-name">${esc(m.name)}</span>`;
  return `<div class="cm-msg" data-id="${m.id}">${avatarHtml(m.avatar_url,m.name,36)}<div class="cm-body"><div class="cm-meta">${nameHtml}${m.kind==='seller'?` <span class="tr-chip warn">${L('Seller','ผู้ขาย')}</span>`:''}<span class="cm-time">${t.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'})}</span>${(!mine&&(state.buyerSession||state.sellerSession))?`<button class="cm-flag" title="${L('Report','รายงาน')}" aria-label="${L('Report message','รายงานข้อความ')}" onclick="chatFlag(${m.id})">⚑</button>`:''}</div><div class="cm-text">${esc(m.text)}</div></div></div>`;
}
async function chatPoll(first){
  if(CHAT.busy||state.page!=='community')return;CHAT.busy=true;const ch=CHAT.channel,gen=CHAT.gen;
  try{
    const r=await fetch('/api/chat/messages?channel='+encodeURIComponent(ch)+(CHAT.last?'&after='+CHAT.last:''),{cache:'no-store'});const d=await r.json();
    const box=document.getElementById('cmMsgs');if(!box||ch!==CHAT.channel||gen!==CHAT.gen)return;
    const fresh=(d.messages||[]).filter(m=>m.id>CHAT.last);
    if(fresh.length){
      if(!box.querySelector('.cm-msg'))box.innerHTML='';
      const near=box.scrollHeight-box.scrollTop-box.clientHeight<80;
      box.insertAdjacentHTML('beforeend',fresh.map(chatMsgHtml).join(''));CHAT.last=fresh[fresh.length-1].id;
      if(first||near)box.scrollTop=box.scrollHeight;
    }else if(first&&!box.querySelector('.cm-msg'))box.innerHTML=`<p class="sub" style="padding:12px">${L('No messages yet. Say hello!','ยังไม่มีข้อความ ทักทายได้เลย!')}</p>`;
  }catch(e){}finally{if(gen===CHAT.gen)CHAT.busy=false}
}
async function chatSend(e){
  e.preventDefault();const ta=document.getElementById('cmText'),btn=document.getElementById('cmSend'),text=ta.value.trim();if(!text)return;
  btn.disabled=true;msgBox('cmErr','');
  try{await post('/api/chat/send',{channel:CHAT.channel,text},ME_HDR());ta.value='';await chatPoll(false);const box=document.getElementById('cmMsgs');if(box)box.scrollTop=box.scrollHeight}
  catch(err){msgBox('cmErr',err.message)}finally{btn.disabled=false;ta.focus()}
}
async function chatFlag(id){
  if(!confirm(L('Report this message to the Collectra team?','รายงานข้อความนี้ให้ทีม Collectra ใช่ไหม?')))return;
  try{await post('/api/chat/flag',{message_id:id,reason:''},ME_HDR());toast(L('Reported. Thank you.','รายงานแล้ว ขอบคุณ'))}catch(err){toast(err.message)}
}

/* ================= admin: reported chat messages ================= */
function adminChatHtml(d){
  const fl=d.chat_flags||[];
  return `<section><h2>Reported chat messages (${fl.length})</h2>${fl.map(f=>`<div class="admin-row" style="display:block"><div><strong>${esc(f.name)}</strong> <span class="sub">#${esc(f.channel)} · ${new Date(f.created_at).toLocaleString()} · ${f.n} report(s)</span></div><div style="margin:6px 0;white-space:pre-wrap">${esc(f.text)}</div><div class="toolbar"><button class="btn btn-outline" onclick="decideChat(${f.id},'delete')">Delete message</button><button class="btn btn-outline" onclick="decideChat(${f.id},'mute')">Delete + mute 24 h</button><button class="btn btn-outline" onclick="decideChat(${f.id},'dismiss')">Dismiss</button></div></div>`).join('')||'<div class="sub">No reported messages.</div>'}</section>`;
}
async function decideChat(id,action){
  if(action!=='dismiss'&&!confirm(action==='mute'?'Delete this message and mute the author for 24 hours?':'Delete this message?'))return;
  try{const r=await api('/api/admin/chat-decision',{method:'POST',headers:{...JSON_HDR,'X-Admin-Key':state.adminKey},body:JSON.stringify({id,action})});toast(r.outcome);loadAdmin()}catch(e){toast(e.message)}
}

/* ================= seller: my listings ================= */
async function loadMyProducts(){
  if(state._myProductsBusy)return;state._myProductsBusy=true;
  try{const r=await api('/api/seller/products',{headers:sellerHeaders(),quiet:true});state._myProducts=r;state._myProductsAt=Date.now()}catch(e){state._myProducts={failed:true,error:e.message};state._myProductsAt=Date.now()}
  finally{state._myProductsBusy=false}
  if(state.page==='seller-dashboard')render()
}
function sellerListingsPanel(){return sellerListings0()+sellerBalancePanel()}
function sellerListings0(){
  const m=state._myProducts;
  if(!m||Date.now()-(state._myProductsAt||0)>30000){if(!state._myProductsBusy)loadMyProducts()}
  if(!m)return `<section class="panel" style="margin-top:14px"><h2>${L('My listings','สินค้าที่ลงขายของฉัน')}</h2><p class="sub">${L('Loading…','กำลังโหลด…')}</p></section>`;
  if(m.failed)return `<section class="panel" style="margin-top:14px"><h2>${L('My listings','สินค้าที่ลงขายของฉัน')}</h2><div class="notice bad">${esc(m.error||'')}</div></section>`;
  const rows=m.products.map(p=>`<div class="order-row" style="align-items:center;gap:10px;flex-wrap:wrap">${p.image_url?`<img src="${esc(p.image_url)}" alt="" style="width:56px;height:56px;object-fit:cover;border-radius:10px">`:'<div style="width:56px;height:56px;border-radius:10px;background:#eee"></div>'}<div class="grow"><strong>${esc(p.title)}</strong><div class="sub">${esc(p.category)} · ${esc(p.condition)}${p.stock<=0?` · <b>${L('Sold out (hidden from shop)','หมดแล้ว (ไม่แสดงในร้าน)')}</b>`:''}</div></div>
    <label class="sub">฿ <input id="lp${p.id}" type="number" min="1" step="0.01" value="${p.price}" style="width:90px"></label>
    <label class="sub">${L('Stock','จำนวน')} <input id="ls${p.id}" type="number" min="0" max="9999" step="1" value="${p.stock}" style="width:70px"></label>
    <button class="btn btn-outline" onclick="saveListing(${p.id})">${L('Save','บันทึก')}</button><button class="btn btn-outline" onclick="removeListing(${p.id})">${L('Remove','ลบ')}</button></div>`).join('');
  return `<section class="panel" style="margin-top:14px"><div class="store-title"><h2 style="margin:0">${L('My listings','สินค้าที่ลงขายของฉัน')} (${m.products.length})</h2><button class="btn btn-blue" onclick="setPage('seller-tools')">${L('Upload Listing','ลงขายสินค้าใหม่')}</button></div>${m.cap_price?`<p class="sub">${L('New seller limit: up to ฿'+m.cap_price+' per item until 5 orders have shipped.','ผู้ขายใหม่ลงขายได้ไม่เกิน ฿'+m.cap_price+' ต่อชิ้น จนกว่าจะจัดส่งครบ 5 ออเดอร์')}</p>`:''}<div id="listMsg"></div>${rows||`<div class="empty"><p>${L('You have not listed anything yet.','ยังไม่มีสินค้าที่ลงขาย')}</p></div>`}</section>`;
}
async function saveListing(id){
  try{await post('/api/seller/product-update',{id,price:document.getElementById('lp'+id).value,stock:document.getElementById('ls'+id).value},sellerHeaders());toast(L('Saved','บันทึกแล้ว'));state._myProducts=null;try{state.products=await api('/api/products')}catch(_){}render()}catch(e){msgBox('listMsg',e.message)}
}
async function removeListing(id){
  if(!confirm(L('Remove this listing from your shop?','ลบสินค้านี้ออกจากร้านใช่ไหม?')))return;
  try{await post('/api/seller/product-update',{id,remove:true},sellerHeaders());toast(L('Removed','ลบแล้ว'));state._myProducts=null;try{state.products=await api('/api/products')}catch(_){}render()}catch(e){msgBox('listMsg',e.message)}
}

/* ================= admin: payments waiting for a human ================= */
function adminPaymentsHtml(d){
  const pr=d.payments_review||[];
  return adminEscrowHtml(d)+`<section><h2>Payments to confirm (${pr.length})</h2><p class="sub">${d.auto_verify?'Automatic slip checking is ON. These are slips it could not confirm.':'Automatic slip checking is OFF. Check each slip against your bank, then confirm.'}</p>${pr.map(o=>`<div class="admin-row" style="display:block"><div><strong>Order #${o.id}</strong> <span class="sub">฿${Number(o.total).toLocaleString()} · ${new Date(o.created_at).toLocaleString()} · ${esc(o.pay_check||'')}</span></div>${o.slip_url?`<div style="margin:6px 0"><a href="${esc(o.slip_url)}" target="_blank" rel="noopener">View latest slip</a></div>`:''}${o.groups.map(g=>`<div class="order-row"><div class="grow">${esc(g.store_name)} · ฿${Number(g.amount).toLocaleString()} · ${esc(g.status)}</div>${g.status==='paid'?'':`<button class="btn btn-outline" onclick="decidePayment(${o.id},${g.store_id},'paid')">Mark paid</button><button class="btn btn-outline" onclick="decidePayment(${o.id},${g.store_id},'rejected')">Reject</button>`}</div>`).join('')}</div>`).join('')||'<div class="sub">Nothing waiting.</div>'}</section>`;
}
async function decidePayment(oid,sid,decision){
  if(!confirm(decision==='paid'?'Mark this shop as paid? Only do this after you saw the money in the seller account.':'Reject this payment?'))return;
  try{await api('/api/admin/payment-decision',{method:'POST',headers:{...JSON_HDR,'X-Admin-Key':state.adminKey},body:JSON.stringify({order_id:oid,store_id:sid,decision})});toast('OK');loadAdmin()}catch(e){toast(e.message)}
}

/* ================= called after every render ================= */
// Cart items whose product has sold out / been removed are invisible on the cart page (the list only holds in-stock
// products) but still counted in the header badge and rejected at checkout. Drop them and trim quantities to stock.
const CARTFIX={busy:false};
function cleanCart(){
  if(!Array.isArray(state.cart)||!state.cart.length||!Array.isArray(state.products)||!state.products.length)return false;
  let dropped=0,trimmed=0;const out=[];
  for(const ci of state.cart){
    const p=state.products.find(x=>x.id===ci.product_id);
    if(!p||!(p.stock>0)){dropped++;continue}
    if(ci.qty>p.stock){ci.qty=p.stock;trimmed++}
    out.push(ci);
  }
  if(!dropped&&!trimmed)return false;
  state.cart=out;saveCart();
  toast(L('Some items in your cart were sold out or reduced to the stock left.','สินค้าบางรายการในตะกร้าหมดแล้วหรือเหลือน้อยกว่าที่เลือก ระบบปรับตะกร้าให้แล้ว'));
  return true;
}
function communityAfterRender(){
  moveAdminAttn();
  if(!CARTFIX.busy&&cleanCart()){CARTFIX.busy=true;render();CARTFIX.busy=false;return}
  // keep the Shops page fresh: new shops appear without a manual reload
  if(state.page==='shops'&&Date.now()-(state._storesAt||0)>8000){state._storesAt=Date.now();api('/api/stores',{quiet:true}).then(x=>{state.stores=x;if(state.page==='shops')render()}).catch(()=>{})}
  if(state.page==='community'){chatInit()}else chatStop();
  if(/^pay\//.test(state.page)&&state._pay&&state._pay.mode==='gateway'&&!state._pay.paid&&state._pay.qr){if(!PAYPOLL.t)PAYPOLL.t=setInterval(payPoll,4000)}else if(PAYPOLL.t){clearInterval(PAYPOLL.t);PAYPOLL.t=0}
  const gw=(state._orders||[]).some(o=>o.gateway),gs=document.getElementById('gwHide');
  if(gw&&!gs)document.head.insertAdjacentHTML('beforeend','<style id="gwHide">label.btn:has(input[onchange*="\'slip\'"]){display:none}</style>');else if(!gw&&gs)gs.remove();
  // show/hide password on every password field
  document.querySelectorAll('input[type=password]').forEach(inp=>{
    if(inp.dataset.pw)return;inp.dataset.pw='1';
    const f=inp.closest('.field')||inp.parentElement,lab=document.createElement('label');lab.className='cm-showpw';
    lab.innerHTML=`<input type="checkbox"> ${L('Show password','แสดงรหัสผ่าน')}`;
    lab.querySelector('input').addEventListener('change',e=>{inp.type=e.target.checked?'text':'password'});
    f.appendChild(lab);
  });
}
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&state.page==='community')chatPoll(false)});

function sellerSettingsTile(){return `<section class="panel" style="margin-top:16px"><h2 style="margin-top:0">${L('Shop settings','ตั้งค่าร้าน')}</h2><p>${L('Shop description, logo and your PromptPay number for payments.','คำอธิบายร้าน โลโก้ และเลข PromptPay สำหรับรับเงิน')}</p><div class="toolbar"><button class="btn btn-blue" onclick="setPage('seller-settings')">${L('Open shop settings','เปิดตั้งค่าร้าน')}</button><button class="btn btn-outline" onclick="setPage('security')">${L('Password & security','รหัสผ่านและความปลอดภัย')}</button></div></section>`}

// the "Needs attention" card is the first thing an admin sees
function moveAdminAttn(){const aa=document.getElementById('adminAttn'),ab=document.getElementById('adminBody');if(aa&&ab&&ab.firstElementChild!==aa){aa.style.marginTop='20px';ab.insertBefore(aa,ab.firstChild)}}
(function wrapAdminBody(){
  const wrap=()=>{if(typeof window.renderAdminBody==='function'&&!window.renderAdminBody._w){const o=window.renderAdminBody;window.renderAdminBody=function(){const r=o.apply(this,arguments);moveAdminAttn();return r};window.renderAdminBody._w=1;return true}return !!(window.renderAdminBody&&window.renderAdminBody._w)};
  if(!wrap()){window.addEventListener('DOMContentLoaded',wrap);setTimeout(wrap,0)}
})();
