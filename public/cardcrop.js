/* Collectra card finder.
   Finds the photocard in a photo, straightens it and crops to just the card.
   Runs on the phone (nothing is uploaded until the user taps Check). Exposes window.autoCropCard(file).
   Returns {file, found, reason}. When no card edges can be found it returns the original photo (resized)
   with found:false so the user is never blocked. */
(function(){
const ANALYZE=420, OUT_MAX=1600;
const sq=x=>x*x;
function kmeans(pts,k){
  const lum=pts.map(p=>p[0]*.3+p[1]*.59+p[2]*.11), idx=[...lum.keys()].sort((a,b)=>lum[a]-lum[b]);
  let C=[...Array(k)].map((_,i)=>pts[idx[Math.floor((i+.5)*idx.length/k)]].slice());
  let cnt=new Array(k).fill(0);
  for(let it=0;it<8;it++){
    const sum=C.map(()=>[0,0,0]);cnt=new Array(k).fill(0);
    for(const p of pts){let b=0,bd=1e12;for(let j=0;j<k;j++){const d=sq(p[0]-C[j][0])+sq(p[1]-C[j][1])+sq(p[2]-C[j][2]);if(d<bd){bd=d;b=j}}cnt[b]++;sum[b][0]+=p[0];sum[b][1]+=p[1];sum[b][2]+=p[2]}
    for(let j=0;j<k;j++)if(cnt[j])C[j]=[sum[j][0]/cnt[j],sum[j][1]/cnt[j],sum[j][2]/cnt[j]]
  }
  return C.filter((_,j)=>cnt[j]>=pts.length*.07)
}
function otsu(vals,max){
  const B=128,h=new Array(B).fill(0);for(const v of vals)h[Math.min(B-1,Math.floor(v/max*B))]++;
  const tot=vals.length;let sumAll=0;for(let i=0;i<B;i++)sumAll+=i*h[i];
  let wB=0,sB=0,best=0,bt=0;
  for(let i=0;i<B;i++){wB+=h[i];if(!wB)continue;const wF=tot-wB;if(!wF)break;sB+=i*h[i];const mB=sB/wB,mF=(sumAll-sB)/wF,v=wB*wF*sq(mB-mF);if(v>best){best=v;bt=i}}
  return (bt+1)/B*max
}
function morph(m,w,h,r,grow){ // box dilate (grow) or erode (!grow), radius r, separable
  const t=new Uint8Array(m.length),o=new Uint8Array(m.length);
  for(let y=0;y<h;y++)for(let x=0;x<w;x++){let a=grow?0:1;for(let k=-r;k<=r;k++){const xx=x+k;const v=xx<0||xx>=w?(grow?0:0):m[y*w+xx];if(grow){if(v){a=1;break}}else if(!v){a=0;break}}t[y*w+x]=a}
  for(let y=0;y<h;y++)for(let x=0;x<w;x++){let a=grow?0:1;for(let k=-r;k<=r;k++){const yy=y+k;const v=yy<0||yy>=h?0:t[yy*w+x];if(grow){if(v){a=1;break}}else if(!v){a=0;break}}o[y*w+x]=a}
  return o
}
function fillHoles(m,w,h){ // anything not reachable from the border through empty pixels becomes solid
  const seen=new Uint8Array(m.length),st=[];
  const push=i=>{if(!m[i]&&!seen[i]){seen[i]=1;st.push(i)}};
  for(let x=0;x<w;x++){push(x);push((h-1)*w+x)}for(let y=0;y<h;y++){push(y*w);push(y*w+w-1)}
  while(st.length){const i=st.pop(),x=i%w,y=(i/w)|0;if(x>0)push(i-1);if(x<w-1)push(i+1);if(y>0)push(i-w);if(y<h-1)push(i+w)}
  const o=new Uint8Array(m.length);for(let i=0;i<m.length;i++)o[i]=seen[i]?0:1;return o
}
function biggest(m,w,h){
  const lab=new Int32Array(m.length);let best=null,id=0;
  for(let s=0;s<m.length;s++){
    if(!m[s]||lab[s])continue;id++;const st=[s];lab[s]=id;let n=0,sx=0,sy=0;const px=[];
    while(st.length){const i=st.pop(),x=i%w,y=(i/w)|0;n++;sx+=x;sy+=y;px.push(i);
      if(x>0&&m[i-1]&&!lab[i-1]){lab[i-1]=id;st.push(i-1)}if(x<w-1&&m[i+1]&&!lab[i+1]){lab[i+1]=id;st.push(i+1)}
      if(y>0&&m[i-w]&&!lab[i-w]){lab[i-w]=id;st.push(i-w)}if(y<h-1&&m[i+w]&&!lab[i+w]){lab[i+w]=id;st.push(i+w)}}
    const cx=sx/n/w-.5,cy=sy/n/h-.5,score=n*(1-.8*Math.hypot(cx,cy));
    if(!best||score>best.score)best={score,n,px}
  }
  return best
}
function quant(a,q){const b=a.slice().sort((x,y)=>x-y);return b[Math.min(b.length-1,Math.max(0,Math.floor(q*(b.length-1))))]}
function bestRect(pts){ // min-area rotated rectangle, trimmed so stray pixels do not stretch it
  let best=null;
  const test=deg=>{const a=deg*Math.PI/180,c=Math.cos(a),s=Math.sin(a),U=[],V=[];
    for(const p of pts){U.push(p[0]*c+p[1]*s);V.push(-p[0]*s+p[1]*c)}
    const u0=quant(U,.006),u1=quant(U,.994),v0=quant(V,.006),v1=quant(V,.994),area=(u1-u0)*(v1-v0);
    if(!best||area<best.area)best={area,deg,u0,u1,v0,v1}};
  for(let d=-45;d<=45;d+=1)test(d);
  const c0=best.deg;for(let d=c0-1;d<=c0+1;d+=.25)test(d);
  return best
}
async function load(file){try{return await createImageBitmap(file)}catch(e){return await new Promise((ok,no)=>{const i=new Image();i.onload=()=>ok(i);i.onerror=no;i.src=URL.createObjectURL(file)})}}
const W=i=>i.width||i.naturalWidth,H=i=>i.height||i.naturalHeight;
async function plain(img,file){const sc=Math.min(1,OUT_MAX/Math.max(W(img),H(img))),c=document.createElement('canvas');c.width=Math.round(W(img)*sc);c.height=Math.round(H(img)*sc);c.getContext('2d').drawImage(img,0,0,c.width,c.height);
  const b=await new Promise(r=>c.toBlob(r,'image/jpeg',.9));return new File([b],(file.name||'card').replace(/\.[^.]+$/,'')+'.jpg',{type:'image/jpeg'})}
function drawRect(img,sc,a,u0,u1,v0,v1,maxSide){
  const ow=(u1-u0)/sc,oh=(v1-v0)/sc,k=Math.min(1,maxSide/Math.max(ow,oh)),out=document.createElement('canvas');
  out.width=Math.max(1,Math.round(ow*k));out.height=Math.max(1,Math.round(oh*k));
  const o=out.getContext('2d',{willReadFrequently:true});o.imageSmoothingQuality='high';
  const cu=(u0+u1)/2,cv=(v0+v1)/2,ccx=(cu*Math.cos(a)-cv*Math.sin(a))/sc,ccy=(cu*Math.sin(a)+cv*Math.cos(a))/sc;
  o.translate(out.width/2,out.height/2);o.rotate(-a);o.scale(k,k);o.translate(-ccx,-ccy);o.drawImage(img,0,0);return out}
// The first cut can include a little shadow or table. Look for the strongest-looking outer edge on each side and trim to it.
function refine(img,sc,a,r){
  const pw=r.u1-r.u0,ph=r.v1-r.v0,m=.05,e={u0:r.u0-pw*m,u1:r.u1+pw*m,v0:r.v0-ph*m,v1:r.v1+ph*m};
  const cv=drawRect(img,sc,a,e.u0,e.u1,e.v0,e.v1,360),W=cv.width,H=cv.height,d=cv.getContext('2d').getImageData(0,0,W,H).data;
  const L=(x,y)=>{const i=(y*W+x)*4;return d[i]*.3+d[i+1]*.59+d[i+2]*.11};
  const col=new Float32Array(W),row=new Float32Array(H);
  const y0=Math.floor(H*.12),y1=Math.floor(H*.88),x0=Math.floor(W*.12),x1=Math.floor(W*.88);
  for(let x=0;x<W;x++){let s=0;for(let y=y0;y<y1;y++)s+=L(x,y);col[x]=s/(y1-y0)}
  for(let y=0;y<H;y++){let s=0;for(let x=x0;x<x1;x++)s+=L(x,y);row[y]=s/(x1-x0)}
  const E=(arr,i)=>Math.abs(arr[Math.min(arr.length-1,i+2)]-arr[Math.max(0,i-2)]);
  const find=(arr,n,fromStart)=>{ // outermost clear edge inside the outer 16%
    const lim=Math.floor(n*.16);let mx=0;for(let k=0;k<lim;k++){const i=fromStart?k:n-1-k;mx=Math.max(mx,E(arr,i))}
    if(mx<10)return null;const th=Math.max(8,mx*.5);
    for(let k=0;k<lim;k++){let i=fromStart?k:n-1-k;if(E(arr,i)>=th){let best=i;for(let j=1;j<=3;j++){const t=fromStart?i+j:i-j;if(t>=0&&t<n&&E(arr,t)>E(arr,best))best=t}return best}}return null};
  const L0=find(col,W,true),R0=find(col,W,false),T0=find(row,H,true),B0=find(row,H,false);
  const out={u0:r.u0,u1:r.u1,v0:r.v0,v1:r.v1},fw=e.u1-e.u0,fh=e.v1-e.v0;
  if(L0!==null)out.u0=e.u0+(L0+2)/W*fw;if(R0!==null)out.u1=e.u0+(R0-1)/W*fw;
  if(T0!==null)out.v0=e.v0+(T0+2)/H*fh;if(B0!==null)out.v1=e.v0+(B0-1)/H*fh;
  // never trim more than 9% of the card on any side
  out.u0=Math.min(out.u0,r.u0+pw*.09);out.u1=Math.max(out.u1,r.u1-pw*.09);out.v0=Math.min(out.v0,r.v0+ph*.09);out.v1=Math.max(out.v1,r.v1-ph*.09);
  return out}
window.autoCropCard=async function(file){
  const img=await load(file),W0=W(img),H0=H(img),sc=Math.min(1,ANALYZE/Math.max(W0,H0)),w=Math.round(W0*sc),h=Math.round(H0*sc);
  const cv=document.createElement('canvas');cv.width=w;cv.height=h;const cx=cv.getContext('2d',{willReadFrequently:true});cx.drawImage(img,0,0,w,h);
  const d=cx.getImageData(0,0,w,h).data;
  // 1. what does the background look like? sample a thin ring around the photo edge
  const band=Math.max(3,Math.round(Math.min(w,h)*.035)),ring=[];
  for(let y=0;y<h;y+=2)for(let x=0;x<w;x+=2){if(x<band||y<band||x>=w-band||y>=h-band){const i=(y*w+x)*4;ring.push([d[i],d[i+1],d[i+2]])}}
  const C=kmeans(ring,3);
  // 2. how far is every pixel from the background?
  const dist=new Float32Array(w*h);let all=[];
  for(let i=0;i<w*h;i++){let m=1e9;for(const c of C)m=Math.min(m,sq(d[i*4]-c[0])+sq(d[i*4+1]-c[1])+sq(d[i*4+2]-c[2]));dist[i]=Math.sqrt(m);if(i%3===0)all.push(dist[i])}
  // threshold = a little above how much the background itself varies (wood grain, cloth, shadows)
  const rd=ring.map(p=>{let m=1e9;for(const c of C)m=Math.min(m,sq(p[0]-c[0])+sq(p[1]-c[1])+sq(p[2]-c[2]));return Math.sqrt(m)}).sort((a,b)=>a-b);
  const T=Math.max(22,Math.min(70,rd[Math.floor(rd.length*.97)]*1.2+8));
  let m=new Uint8Array(w*h);let fg=0;for(let i=0;i<w*h;i++){if(dist[i]>T){m[i]=1;fg++}}
  const frac=fg/(w*h);
  if(frac>.9)return{file:await plain(img,file),found:false,reason:'full'};
  if(frac<.015)return{file:await plain(img,file),found:false,reason:'noedges'};
  m=morph(morph(m,w,h,1,false),w,h,1,true);         // drop specks
  m=morph(morph(m,w,h,3,true),w,h,3,false);         // close small gaps
  m=fillHoles(m,w,h);
  const comp=biggest(m,w,h);
  if(!comp||comp.n<w*h*.02)return{file:await plain(img,file),found:false,reason:'noedges'};
  const inC=new Uint8Array(w*h);for(const i of comp.px)inC[i]=1;
  const pts=[];for(const i of comp.px){const x=i%w,y=(i/w)|0;if(!x||!y||x===w-1||y===h-1||!inC[i-1]||!inC[i+1]||!inC[i-w]||!inC[i+w])pts.push([x,y])}
  const step=Math.max(1,Math.floor(pts.length/3000)),P=pts.filter((_,i)=>i%step===0);
  const r=bestRect(P),a=r.deg*Math.PI/180,rw=r.u1-r.u0,rh=r.v1-r.v0,long=Math.max(rw,rh),short=Math.min(rw,rh),ar=long/short;
  const fill=comp.n/Math.max(1,rw*rh);
  if(rw*rh<w*h*.025||ar<1.08||ar>2.4||fill<.7)return{file:await plain(img,file),found:false,reason:'noedges'};
  // 3. cut it out, straightened, then trim any leftover shadow/table
  const rf=refine(img,sc,a,r),iw=rf.u1-rf.u0,ih=rf.v1-rf.v0,ins=.004;
  const out=drawRect(img,sc,a,rf.u0+iw*ins,rf.u1-iw*ins,rf.v0+ih*ins,rf.v1-ih*ins,OUT_MAX);
  const b=await new Promise(res=>out.toBlob(res,'image/jpeg',.9));
  return{file:new File([b],(file.name||'card').replace(/\.[^.]+$/,'')+'-card.jpg',{type:'image/jpeg'}),found:true,reason:'',angle:r.deg,w:out.width,h:out.height}
};
})();
