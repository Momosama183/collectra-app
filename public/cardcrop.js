/* Collectra card finder (v2).
   Finds the photocard in a photo, locates its four corners, straightens it (perspective-correct) and crops to just the card.
   Runs on the phone (nothing is uploaded until the user taps Check). Exposes window.autoCropCard(file).
   Returns {file, found, reason}. When no card can be found with confidence it returns the original photo (resized)
   with found:false so the user is never blocked.
   How it works:
   1. Brighten dark photos for analysis (the original pixels are never changed).
   2. Build several "where is the card" guesses: from colour difference to the background (3 strictness levels)
      and from strong outlines (2 levels).
   3. For every guess, fit a 4-corner shape, snap each side onto the strongest real edge nearby, and score how
      card-like it is (rectangular, card proportions, edges all the way round, near the middle).
   4. Take the best one, warp it flat and cut it out. If nothing scores well enough, keep the whole photo. */
(function(){
const ANALYZE=480, OUT_MAX=1600, SRC_MAX=2600, CARD_AR=1.55, MIN_SCORE=.5;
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
function morph(m,w,h,r,grow){ // box dilate (grow) or erode (!grow), radius r, separable
  const t=new Uint8Array(m.length),o=new Uint8Array(m.length);
  for(let y=0;y<h;y++)for(let x=0;x<w;x++){let a=grow?0:1;for(let k=-r;k<=r;k++){const xx=x+k;const v=xx<0||xx>=w?0:m[y*w+xx];if(grow){if(v){a=1;break}}else if(!v){a=0;break}}t[y*w+x]=a}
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
function components(m,w,h,minN,K){ // the K most card-like blobs (big and near the middle)
  const lab=new Uint8Array(m.length),list=[];
  for(let s=0;s<m.length;s++){
    if(!m[s]||lab[s])continue;const st=[s],px=[];lab[s]=1;let sx=0,sy=0;
    while(st.length){const i=st.pop(),x=i%w,y=(i/w)|0;px.push(i);sx+=x;sy+=y;
      if(x>0&&m[i-1]&&!lab[i-1]){lab[i-1]=1;st.push(i-1)}if(x<w-1&&m[i+1]&&!lab[i+1]){lab[i+1]=1;st.push(i+1)}
      if(y>0&&m[i-w]&&!lab[i-w]){lab[i-w]=1;st.push(i-w)}if(y<h-1&&m[i+w]&&!lab[i+w]){lab[i+w]=1;st.push(i+w)}}
    const n=px.length;if(n<minN)continue;
    const cx=sx/n/w-.5,cy=sy/n/h-.5;list.push({n,px,score:n*(1-.8*Math.hypot(cx,cy))})
  }
  list.sort((a,b)=>b.score-a.score);return list.slice(0,K)
}
function contour(c,w,h){
  const inC=new Uint8Array(w*h);for(const i of c.px)inC[i]=1;
  const pts=[];let onEdge=0;
  for(const i of c.px){const x=i%w,y=(i/w)|0;
    if(!x||!y||x===w-1||y===h-1){pts.push([x,y]);onEdge++}
    else if(!inC[i-1]||!inC[i+1]||!inC[i-w]||!inC[i+w])pts.push([x,y])}
  const step=Math.max(1,Math.floor(pts.length/3000));
  return{pts:pts.filter((_,i)=>i%step===0),edgeFrac:onEdge/Math.max(1,pts.length)}
}
function quant(a,q){const b=a.slice().sort((x,y)=>x-y);return b[Math.min(b.length-1,Math.max(0,Math.floor(q*(b.length-1))))]}
function bestRect(pts){ // min-area rotated rectangle, trimmed so stray pixels do not stretch it
  let best=null;
  const test=deg=>{const a=deg*Math.PI/180,c=Math.cos(a),s=Math.sin(a),U=[],V=[];
    for(const p of pts){U.push(p[0]*c+p[1]*s);V.push(-p[0]*s+p[1]*c)}
    const u0=quant(U,.006),u1=quant(U,.994),v0=quant(V,.006),v1=quant(V,.994),area=(u1-u0)*(v1-v0);
    if(!best||area<best.area)best={area,deg}};
  for(let d=-45;d<=45;d+=1.5)test(d);
  const c0=best.deg;for(let d=c0-1.5;d<=c0+1.5;d+=.5)test(d);
  return best
}
// the four corners as the extreme points along the two diagonals of the rotated frame: TL, TR, BR, BL (clockwise on screen)
function cornersOf(P,a){
  const c=Math.cos(a),s=Math.sin(a),U=P.map(p=>p[0]*c+p[1]*s),V=P.map(p=>-p[0]*s+p[1]*c);
  const pick=f=>{let best=-1e18;const val=P.map((_,i)=>{const v=f(U[i],V[i]);if(v>best)best=v;return v});
    let sx=0,sy=0,k=0;for(let i=0;i<P.length;i++)if(val[i]>best-1.5){sx+=P[i][0];sy+=P[i][1];k++}return[sx/k,sy/k]};
  return[pick((u,v)=>-(u+v)),pick((u,v)=>u-v),pick((u,v)=>u+v),pick((u,v)=>v-u)]
}
// dark photos: stretch brightness for the analysis only
function autoLevels(d,n){
  const hist=new Uint32Array(256);for(let i=0;i<n;i++)hist[(d[i*4]*.3+d[i*4+1]*.59+d[i*4+2]*.11)|0]++;
  const q=p=>{let a=0;const t=n*p;for(let v=0;v<256;v++){a+=hist[v];if(a>=t)return v}return 255};
  const lo=q(.01),hi=q(.99),span=hi-lo;
  if(span>=170||span<8)return d;
  const g=Math.min(4,215/span),o=new Uint8ClampedArray(d.length);
  for(let i=0;i<n;i++){o[i*4]=(d[i*4]-lo)*g;o[i*4+1]=(d[i*4+1]-lo)*g;o[i*4+2]=(d[i*4+2]-lo)*g;o[i*4+3]=255}
  return o
}
// outline strength 0..1.5 for every pixel (Sobel on a lightly blurred image, strongest of R/G/B)
function gradient(d,w,h){
  const n=w*h,ch=[new Float32Array(n),new Float32Array(n),new Float32Array(n)];
  for(let c=0;c<3;c++){const a=ch[c];
    for(let y=0;y<h;y++)for(let x=0;x<w;x++){let s=0,k=0;
      for(let yy=Math.max(0,y-1);yy<=Math.min(h-1,y+1);yy++)for(let xx=Math.max(0,x-1);xx<=Math.min(w-1,x+1);xx++){s+=d[(yy*w+xx)*4+c];k++}
      a[y*w+x]=s/k}}
  const G=new Float32Array(n),GX=new Float32Array(n),GY=new Float32Array(n);
  for(let y=1;y<h-1;y++)for(let x=1;x<w-1;x++){const i=y*w+x;let best=0,bx=0,by=0;
    for(let c=0;c<3;c++){const a=ch[c];
      const gx=(a[i-w+1]+2*a[i+1]+a[i+w+1])-(a[i-w-1]+2*a[i-1]+a[i+w-1]),gy=(a[i+w-1]+2*a[i+w]+a[i+w+1])-(a[i-w-1]+2*a[i-w]+a[i-w+1]);
      const m=Math.hypot(gx,gy);if(m>best){best=m;bx=gx;by=gy}}
    G[i]=best;GX[i]=bx;GY[i]=by}
  const s=[];for(let i=0;i<n;i+=5)if(G[i]>0)s.push(G[i]);s.sort((a,b)=>a-b);
  const q=Math.max(60,s[Math.floor(s.length*.97)]||1);
  for(let i=0;i<n;i++)G[i]=Math.min(1.5,G[i]/q);
  return{G,GX,GY}
}
function samp(G,w,h,x,y){ // bilinear
  if(x<0||y<0||x>w-1||y>h-1)return 0;
  const x0=x|0,y0=y|0,x1=Math.min(w-1,x0+1),y1=Math.min(h-1,y0+1),fx=x-x0,fy=y-y0;
  return(G[y0*w+x0]*(1-fx)+G[y0*w+x1]*fx)*(1-fy)+(G[y1*w+x0]*(1-fx)+G[y1*w+x1]*fx)*fy
}
// straight line through noisy points, ignoring the ones that are off the line
function fitLine(pts,ex,ey){
  if(pts.length<10)return null;let use=pts,last=null;
  for(let it=0;it<4;it++){
    let mx=0,my=0;for(const p of use){mx+=p[0];my+=p[1]}mx/=use.length;my/=use.length;
    let sxx=0,sxy=0,syy=0;for(const p of use){const a=p[0]-mx,b=p[1]-my;sxx+=a*a;sxy+=a*b;syy+=b*b}
    const th=.5*Math.atan2(2*sxy,sxx-syy),dx=Math.cos(th),dy=Math.sin(th);
    const res=pts.map(p=>Math.abs((p[0]-mx)*-dy+(p[1]-my)*dx)),srt=res.slice().sort((a,b)=>a-b),med=srt[srt.length>>1],lim=Math.max(.9,2.6*1.4826*med);
    last={mx,my,dx,dy,n:use.length,res:srt[Math.floor(srt.length*.8)]};
    const nu=pts.filter((_,i)=>res[i]<=lim);if(nu.length<10||nu.length===use.length)break;use=nu
  }
  if(!last)return null;
  if(Math.abs(last.dx*ex+last.dy*ey)<.93)return null;   // must run roughly along the side we expected
  return last
}
function meet(l1,l2){const cr=l1.dx*l2.dy-l1.dy*l2.dx;if(Math.abs(cr)<.2)return null;
  const t=((l2.mx-l1.mx)*l2.dy-(l2.my-l1.my)*l2.dx)/cr;return[l1.mx+t*l1.dx,l1.my+t*l1.dy]}
// move each side of the quad onto the strongest edge close to it, then recompute the corners from the sides
function snapQuad(Q,G,w,h){
  let q=Q.map(p=>p.slice());
  for(const frac of [.06,.03]){
    const lines=[];let ok=0;
    for(let k=0;k<4;k++){
      const A=q[k],B=q[(k+1)%4],dx=B[0]-A[0],dy=B[1]-A[1],len=Math.hypot(dx,dy)||1,tx=dx/len,ty=dy/len,nx=ty,ny=-tx;
      const minSide=Math.min(...[0,1,2,3].map(i=>Math.hypot(q[(i+1)%4][0]-q[i][0],q[(i+1)%4][1]-q[i][1]))),win=Math.max(3,frac*minSide);
      const N=Math.max(24,Math.round(len/3)),pts=[];
      for(let i=0;i<N;i++){const s=.1+.8*i/(N-1),px=A[0]+dx*s,py=A[1]+dy*s;let bg=0;const prof=[];
        for(let d=-win;d<=win;d+=.5){const g=samp(G,w,h,px+nx*d,py+ny*d);prof.push(g);if(g>bg)bg=g}
        if(bg<.3)continue;
        // outermost clear peak (>= 60% of the strongest) so an inner picture edge does not win over the card's own border
        let pick=-1;for(let j=prof.length-1;j>=0;j--){const g=prof[j];if(g>=bg*.6&&g>=.3&&g>=(prof[j+1]||0)&&g>=(prof[j-1]||0)){pick=j;break}}
        if(pick>=0)pts.push([px+nx*(-win+pick*.5),py+ny*(-win+pick*.5)])}
      const L=fitLine(pts,tx,ty);lines.push(L&&pts.length>=N*.35?L:null);if(L)ok++
    }
    if(ok<2)break;
    const nq=q.map(p=>p.slice()),diag=Math.hypot(q[2][0]-q[0][0],q[2][1]-q[0][1]);
    for(let k=0;k<4;k++){ // corner k sits between side k-1 and side k
      const l1=lines[(k+3)%4],l2=lines[k];
      if(l1&&l2){const c=meet(l1,l2);if(c&&Math.hypot(c[0]-q[k][0],c[1]-q[k][1])<diag*.12)nq[k]=c}}
    q=nq
  }
  return q
}

// Long straight outlines: find the two dominant edge directions, then the strongest parallel pairs in each, and build rectangles from them.
function lineQuads(G,GX,GY,w,h){
  const n=w*h,B=180,hist=new Float32Array(B);
  for(let i=0;i<n;i++){if(G[i]<.25)continue;let a=Math.atan2(GY[i],GX[i])*180/Math.PI;if(a<0)a+=180;if(a>=180)a-=180;hist[Math.min(B-1,Math.floor(a))]+=Math.min(1,G[i])}
  const sm=a=>{const o=new Float32Array(B);for(let i=0;i<B;i++){let s=0;for(let k=-2;k<=2;k++)s+=a[(i+k+B)%B];o[i]=s}return o},H=sm(hist);
  let tA=0;for(let i=1;i<B;i++)if(H[i]>H[tA])tA=i;
  const pairs=[];
  const fam=t=>{ // strongest lines whose normal points along angle t
    const th=t*Math.PI/180,c=Math.cos(th),s=Math.sin(th),R=Math.ceil(Math.hypot(w,h)),acc=new Float32Array(2*R+2);
    for(let i=0;i<n;i++){if(G[i]<.25)continue;let a=Math.atan2(GY[i],GX[i])*180/Math.PI;if(a<0)a+=180;if(a>=180)a-=180;
      let df=Math.abs(a-t);df=Math.min(df,180-df);if(df>7)continue;
      const x=i%w,y=(i/w)|0,r=Math.round(x*c+y*s)+R;acc[r]+=Math.min(1,G[i])}
    const sa=new Float32Array(acc.length);for(let i=1;i<acc.length-1;i++)sa[i]=acc[i-1]+acc[i]+acc[i+1];
    const peaks=[];for(let i=2;i<sa.length-2;i++)if(sa[i]>=sa[i-1]&&sa[i]>sa[i+1]&&sa[i]>=Math.min(w,h)*.22)peaks.push({r:i-R,v:sa[i]});
    peaks.sort((a,b)=>b.v-a.v);const keep=[];
    for(const p of peaks){if(keep.length>=8)break;if(keep.every(k=>Math.abs(k.r-p.r)>=6))keep.push(p)}
    return{t,c,s,keep}};
  const A=fam(tA);
  // second direction: strongest peak of the histogram within +-18 degrees of perpendicular
  let tB=-1,bv=-1;for(let d=-18;d<=18;d++){const t=(tA+90+d+360)%180;if(H[t]>bv){bv=H[t];tB=t}}
  const Bf=fam(tB),out=[],minGap=Math.min(w,h)*.08;
  for(let i=0;i<A.keep.length;i++)for(let j=i+1;j<A.keep.length;j++){
    if(Math.abs(A.keep[i].r-A.keep[j].r)<minGap)continue;
    for(let k=0;k<Bf.keep.length;k++)for(let l=k+1;l<Bf.keep.length;l++){
      if(Math.abs(Bf.keep[k].r-Bf.keep[l].r)<minGap)continue;
      out.push({a:[A.keep[i],A.keep[j]],b:[Bf.keep[k],Bf.keep[l]],v:A.keep[i].v+A.keep[j].v+Bf.keep[k].v+Bf.keep[l].v})}}
  out.sort((p,q)=>q.v-p.v);
  const meetL=(la,ra,lb,rb)=>{ // normals (c,s) offsets r: x*c+y*s=r
    const det=la.c*lb.s-la.s*lb.c;if(Math.abs(det)<.15)return null;return[(ra*lb.s-rb*la.s)/det,(la.c*rb-lb.c*ra)/det]};
  const res=[];
  for(const o of out.slice(0,40)){
    // rectangle corners = crossings of the two A lines with the two B lines; order them clockwise from top-left
    const P=[[0,0],[0,1],[1,1],[1,0]].map(([i,j])=>meetL(A,o.a[i].r,Bf,o.b[j].r));
    if(P.some(p=>!p))continue;
    const cx=(P[0][0]+P[1][0]+P[2][0]+P[3][0])/4,cy=(P[0][1]+P[1][1]+P[2][1]+P[3][1])/4;
    P.sort((p,q)=>Math.atan2(p[1]-cy,p[0]-cx)-Math.atan2(q[1]-cy,q[0]-cx)); // clockwise on screen starting from the left of the top
    // rotate so index 0 is the corner nearest the top-left of the rotated frame (smallest x+y)
    let m=0;for(let i=1;i<4;i++)if(P[i][0]+P[i][1]<P[m][0]+P[m][1])m=i;
    res.push({q:[P[m],P[(m+1)%4],P[(m+2)%4],P[(m+3)%4]],v:o.v})}
  return res
}
// how much of the outline of the quad has a real edge on it (0..1)
function support(q,G,w,h){
  let hit=0,tot=0;
  for(let k=0;k<4;k++){const A=q[k],B=q[(k+1)%4],dx=B[0]-A[0],dy=B[1]-A[1],len=Math.hypot(dx,dy)||1,nx=dy/len,ny=-dx/len,N=Math.max(20,Math.round(len/3));
    for(let i=0;i<N;i++){const s=.06+.88*i/(N-1),px=A[0]+dx*s,py=A[1]+dy*s;let bg=0;
      for(let d=-2;d<=2;d+=.5){const g=samp(G,w,h,px+nx*d,py+ny*d);if(g>bg)bg=g}
      tot++;if(bg>=.3)hit++}}
  return tot?hit/tot:0
}
function area(q){let a=0;for(let i=0;i<4;i++){const p=q[i],r=q[(i+1)%4];a+=p[0]*r[1]-r[0]*p[1]}return Math.abs(a)/2}
function convex(q){let sg=0;for(let i=0;i<4;i++){const a=q[i],b=q[(i+1)%4],c=q[(i+2)%4],z=(b[0]-a[0])*(c[1]-b[1])-(b[1]-a[1])*(c[0]-b[0]);const s=z>0?1:-1;if(sg&&s!==sg)return false;sg=s}return true}
function sides(q){const L=i=>Math.hypot(q[(i+1)%4][0]-q[i][0],q[(i+1)%4][1]-q[i][1]);return{top:L(0),right:L(1),bottom:L(2),left:L(3)}}
function describe(q){const s=sides(q),wd=(s.top+s.bottom)/2,ht=(s.left+s.right)/2;
  return{wd,ht,ar:Math.max(wd,ht)/Math.max(1e-6,Math.min(wd,ht)),opp:Math.min(Math.min(s.top,s.bottom)/Math.max(s.top,s.bottom),Math.min(s.left,s.right)/Math.max(s.left,s.right))}}
function cardness(q,blobN,edgeFrac,G,w,h,method){
  if(!convex(q))return null;
  const a=area(q),ds=describe(q);
  if(a<w*h*.025||ds.ar<1.12||ds.ar>2.3||ds.opp<.55)return null;
  const fill=Math.min(1,blobN/a),sup=support(q,G,w,h),cx=q.reduce((s,p)=>s+p[0],0)/4/w-.5,cy=q.reduce((s,p)=>s+p[1],0)/4/h-.5;
  const arS=Math.exp(-sq(Math.log(ds.ar/CARD_AR))/(2*sq(.2))),areaS=Math.pow(Math.min(1,a/(w*h*.1)),.4);
  const score=sq(fill)*arS*areaS*(.2+.8*sup)*(1-.5*Math.min(1,Math.hypot(cx,cy)/.7))*(edgeFrac>.07?.4:1);
  return{q,score,sup,fill,ar:ds.ar,method,edgeFrac,areaFrac:a/(w*h)}
}
function candidatesFromMask(m,w,h,G,method){
  const out=[];
  for(const comp of components(m,w,h,w*h*.02,3)){
    const ct=contour(comp,w,h);if(ct.pts.length<30)continue;
    const r=bestRect(ct.pts),q0=cornersOf(ct.pts,r.deg*Math.PI/180);
    const c0=cardness(q0,comp.n,ct.edgeFrac,G,w,h,method);if(!c0)continue;
    const q1=snapQuad(q0,G,w,h),c1=cardness(q1,comp.n*(area(q1)/Math.max(1,area(q0))>1?1:1),ct.edgeFrac,G,w,h,method+'+snap');
    out.push(c1&&c1.score>=c0.score*.8?c1:c0)
  }
  return out
}
async function load(file){try{return await createImageBitmap(file)}catch(e){return await new Promise((ok,no)=>{const i=new Image();i.onload=()=>ok(i);i.onerror=no;i.src=URL.createObjectURL(file)})}}
const W=i=>i.width||i.naturalWidth,H=i=>i.height||i.naturalHeight;
async function plain(img,file){const sc=Math.min(1,OUT_MAX/Math.max(W(img),H(img))),c=document.createElement('canvas');c.width=Math.round(W(img)*sc);c.height=Math.round(H(img)*sc);c.getContext('2d').drawImage(img,0,0,c.width,c.height);
  const b=await new Promise(r=>c.toBlob(r,'image/jpeg',.9));return new File([b],(file.name||'card').replace(/\.[^.]+$/,'')+'.jpg',{type:'image/jpeg'})}
// unit square -> quad (Heckbert), corners TL,TR,BR,BL
function homography(q){
  const[x0,y0]=q[0],[x1,y1]=q[1],[x2,y2]=q[2],[x3,y3]=q[3];
  const dx1=x1-x2,dx2=x3-x2,dx3=x0-x1+x2-x3,dy1=y1-y2,dy2=y3-y2,dy3=y0-y1+y2-y3;let g=0,h=0;
  if(Math.abs(dx3)>1e-9||Math.abs(dy3)>1e-9){const den=dx1*dy2-dx2*dy1;g=(dx3*dy2-dx2*dy3)/den;h=(dx1*dy3-dx3*dy1)/den}
  return{a:x1-x0+g*x1,b:x3-x0+h*x3,c:x0,d:y1-y0+g*y1,e:y3-y0+h*y3,f:y0,g,h}
}
function warp(img,qs,ow,oh,sw,sh){ // qs = quad in source pixels
  const sc=document.createElement('canvas');sc.width=sw;sc.height=sh;const sx=sc.getContext('2d',{willReadFrequently:true});sx.drawImage(img,0,0,sw,sh);
  const S=sx.getImageData(0,0,sw,sh).data,out=document.createElement('canvas');out.width=ow;out.height=oh;
  const o=out.getContext('2d'),O=o.createImageData(ow,oh),D=O.data,m=homography(qs);
  for(let y=0;y<oh;y++){const v=(y+.5)/oh;for(let x=0;x<ow;x++){const u=(x+.5)/ow,den=m.g*u+m.h*v+1,fx=(m.a*u+m.b*v+m.c)/den-.5,fy=(m.d*u+m.e*v+m.f)/den-.5;
    let x0=Math.floor(fx),y0=Math.floor(fy);const tx=fx-x0,ty=fy-y0;
    const xa=Math.min(sw-1,Math.max(0,x0)),xb=Math.min(sw-1,Math.max(0,x0+1)),ya=Math.min(sh-1,Math.max(0,y0)),yb=Math.min(sh-1,Math.max(0,y0+1));
    const i00=(ya*sw+xa)*4,i10=(ya*sw+xb)*4,i01=(yb*sw+xa)*4,i11=(yb*sw+xb)*4,j=(y*ow+x)*4,w00=(1-tx)*(1-ty),w10=tx*(1-ty),w01=(1-tx)*ty,w11=tx*ty;
    D[j]=S[i00]*w00+S[i10]*w10+S[i01]*w01+S[i11]*w11;D[j+1]=S[i00+1]*w00+S[i10+1]*w10+S[i01+1]*w01+S[i11+1]*w11;D[j+2]=S[i00+2]*w00+S[i10+2]*w10+S[i01+2]*w01+S[i11+2]*w11;D[j+3]=255}}
  o.putImageData(O,0,0);return out
}
window.autoCropCard=async function(file){
  const img=await load(file),W0=W(img),H0=H(img),sc=Math.min(1,ANALYZE/Math.max(W0,H0)),w=Math.round(W0*sc),h=Math.round(H0*sc),n=w*h;
  const cv=document.createElement('canvas');cv.width=w;cv.height=h;const cx=cv.getContext('2d',{willReadFrequently:true});cx.drawImage(img,0,0,w,h);
  const d=autoLevels(cx.getImageData(0,0,w,h).data,n);
  const GR=gradient(d,w,h),G=GR.G,cands=[];
  // B. strong outlines
  for(const[name,th]of[['edge',.42],['edge-lo',.24]]){
    const m=new Uint8Array(n);for(let i=0;i<n;i++)if(G[i]>th)m[i]=1;
    let e=morph(morph(m,w,h,3,true),w,h,3,false);e=fillHoles(e,w,h);e=morph(morph(e,w,h,2,false),w,h,2,true);
    cands.push(...candidatesFromMask(e,w,h,G,name))
  }
  // C. long straight outlines
  for(const lq of lineQuads(G,GR.GX,GR.GY,w,h).slice(0,40)){
    const c0=cardness(lq.q,area(lq.q),0,G,w,h,'lines');if(!c0)continue;
    const q1=snapQuad(lq.q,G,w,h),c1=cardness(q1,area(q1),0,G,w,h,'lines+snap');cands.push(c1&&c1.score>=c0.score*.8?c1:c0)
  }
  // A. (only when B and C are not already confident) colour difference from the background, looked at from the photo's outer ring
  const colour=()=>{
  const band=Math.max(3,Math.round(Math.min(w,h)*.035)),ring=[];
  for(let y=0;y<h;y+=2)for(let x=0;x<w;x+=2){if(x<band||y<band||x>=w-band||y>=h-band){const i=(y*w+x)*4;ring.push([d[i],d[i+1],d[i+2]])}}
  const C=kmeans(ring,3),dist=new Float32Array(n);
  for(let i=0;i<n;i++){let m=1e9;for(const c of C)m=Math.min(m,sq(d[i*4]-c[0])+sq(d[i*4+1]-c[1])+sq(d[i*4+2]-c[2]));dist[i]=Math.sqrt(m)}
  const rd=ring.map(p=>{let m=1e9;for(const c of C)m=Math.min(m,sq(p[0]-c[0])+sq(p[1]-c[1])+sq(p[2]-c[2]));return Math.sqrt(m)}).sort((a,b)=>a-b);
  const T0=Math.max(22,Math.min(70,rd[Math.floor(rd.length*.97)]*1.2+8));
  const clean=m=>{m=morph(morph(m,w,h,1,false),w,h,1,true);m=morph(morph(m,w,h,3,true),w,h,3,false);return fillHoles(m,w,h)};
  for(const[name,T]of[['col-lo',Math.max(14,T0*.6)],['col',T0],['col-hi',Math.min(110,T0*1.5)]]){
    const m=new Uint8Array(n);let fg=0;for(let i=0;i<n;i++)if(dist[i]>T){m[i]=1;fg++}
    if(fg/n>.92||fg/n<.012)continue;
    cands.push(...candidatesFromMask(clean(m),w,h,G,name))
  }
  };
  if(!cands.length||Math.max(...cands.map(c=>c.score))<.9)colour();
  cands.sort((a,b)=>b.score-a.score);
  let best=cands[0];
  // prefer the outer rim when a slightly larger, equally well-supported rectangle surrounds the best one (card border vs picture inside it)
  if(best){const ba=area(best.q),cc=best.q.reduce((s,p)=>[s[0]+p[0]/4,s[1]+p[1]/4],[0,0]);let pick=best;
    const inside=(q,p)=>{let sg=0;for(let i=0;i<4;i++){const a=q[i],b=q[(i+1)%4],z=(b[0]-a[0])*(p[1]-a[1])-(b[1]-a[1])*(p[0]-a[0]);const g=z>0?1:-1;if(sg&&g!==sg)return false;sg=g}return true};
    for(const c of cands){if(c===best||c.score<best.score*.9||c.sup<.95)continue;const a=area(c.q);if(a<ba*1.04||a>ba*1.7||!inside(c.q,cc))continue;if(a>area(pick.q))pick=c}
    best=pick}
  if(!best||best.score<MIN_SCORE)return{file:await plain(img,file),found:false,reason:'noedges',dbg:{best:best&&{score:best.score,method:best.method,sup:best.sup,ar:best.ar,fill:best.fill}}};
  // card runs off the edge of the photo: nothing sensible to cut out, keep the whole photo
  const q=best.q,mx=w*.02,my=h*.02;
  if(q.some(p=>p[0]<-mx||p[0]>w+mx||p[1]<-my||p[1]>h+my)||best.areaFrac>.9)return{file:await plain(img,file),found:false,reason:'full',dbg:{score:best.score,method:best.method}};
  // cut it out: warp the quad flat, with a hair of margin so the rounded corners are not clipped
  const sw=Math.round(W0*Math.min(1,SRC_MAX/Math.max(W0,H0))),sh=Math.round(H0*Math.min(1,SRC_MAX/Math.max(W0,H0))),fx=sw/w,fy=sh/h;
  const c=[0,1,2,3].reduce((s,i)=>[s[0]+q[i][0]/4,s[1]+q[i][1]/4],[0,0]),grow=1.012;
  const qs=q.map(p=>[(c[0]+(p[0]-c[0])*grow)*fx,(c[1]+(p[1]-c[1])*grow)*fy]);
  const ds=describe(qs),k=Math.min(1,OUT_MAX/Math.max(ds.wd,ds.ht)),ow=Math.max(2,Math.round(ds.wd*k)),oh=Math.max(2,Math.round(ds.ht*k));
  const out=warp(img,qs,ow,oh,sw,sh);
  const b=await new Promise(res=>out.toBlob(res,'image/jpeg',.9));
  const ang=Math.atan2(q[1][1]-q[0][1],q[1][0]-q[0][0])*180/Math.PI;
  return{file:new File([b],(file.name||'card').replace(/\.[^.]+$/,'')+'-card.jpg',{type:'image/jpeg'}),found:true,reason:'',angle:Math.round(ang*10)/10,w:ow,h:oh,dbg:{score:+best.score.toFixed(3),method:best.method,sup:+best.sup.toFixed(2),fill:+best.fill.toFixed(2),ar:+best.ar.toFixed(2),n:cands.length}}
};
})();
