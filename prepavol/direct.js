// Direct dans le navigateur : même analyse que prepavol/analyze.py et live.py, avec les mêmes seuils.
// Toute modification de l'un doit être reportée dans l'autre ; tests/test_direct.py compare les deux.
// Point : [t, lat, lon, alt ft | 'ground' | null, gs, route, drapeaux, indicatif, alt géométrique]
(function(root){
'use strict';
const LIGHT=/^(C[12]\d\d|C[TP]\w\w|P\d+|PA|DA|DR|SR2|BE[2-9]|B350|AC|TB|M20|LJ|H25|GA|R\d\d|EC|AS|H\d|S\d\d$|A1[0-7]9$|B4\d\d|PIVI|PC\d|BN2|C5\d\d|GLID)/;
const NM=1852,R=6371000,rad=Math.PI/180,AIRLINE=/^[A-Z]{3}[0-9]/;
const dist=(a,b,c,d)=>{const p=a*rad,q=c*rad,h=Math.sin((q-p)/2)**2+Math.cos(p)*Math.cos(q)*Math.sin((d-b)*rad/2)**2;return 2*R*Math.asin(Math.sqrt(h))};
const bearing=(a,b,c,d)=>{const p=a*rad,q=c*rad,l=(d-b)*rad;return(Math.atan2(Math.sin(l)*Math.cos(q),Math.cos(p)*Math.sin(q)-Math.sin(p)*Math.cos(q)*Math.cos(l))/rad+360)%360};
const angle=(a,b)=>(((a-b+180)%360)+360)%360-180;
const ground=p=>p[3]==='ground',height=p=>ground(p)?0:p[8]??p[3];

// --- Terrains : {all: [[OACI, lat, lon, altitude]], rw: {OACI: [[piste, lat, lon, cap, longueur]]}}
function world(w){const grid=new Map,by={};
 for(const[icao,lat,lon,elev]of w.all){const a={icao,lat,lon,elev,runways:(w.rw[icao]||[]).map(([ident,la,lo,hdg,length])=>({ident,lat:la,lon:lo,hdg,length,k:Math.cos(la*rad),s:Math.sin(hdg*rad),c:Math.cos(hdg*rad)}))};by[icao]=a;const k=Math.floor(lat)+','+Math.floor(lon);grid.has(k)||grid.set(k,[]);grid.get(k).push(a)}
 return{by,near(lat,lon,radius){const span=Math.min(180,Math.ceil(radius/(111000*Math.max(.05,Math.cos(lat*rad))))),out=[];for(let i=Math.floor(lat)-1;i<=Math.floor(lat)+1;i++)for(let j=Math.floor(lon)-span;j<=Math.floor(lon)+span;j++)for(const a of grid.get(i+','+(((j+180)%360+360)%360-180))||[]){const d=dist(lat,lon,a.lat,a.lon);if(d<=radius)out.push([d,a])}return out.sort((x,y)=>x[0]-y[0])}}}
const project=(r,lat,lon)=>{const y=(lat-r.lat)*rad*R,x=angle(lon,r.lon)*rad*R*r.k;return[x*r.s+y*r.c,x*r.c-y*r.s]};

function compact(d){const t0=d.timestamp;return{icao:d.icao,type:d.t,trace:(d.trace||[]).map(p=>[Math.round((t0+p[0])*10)/10,p[1],p[2],p[3],p[4],p[5],p[6],((p[8]||{}).flight||'').trim()||null,p.length>10?p[10]:null])}}

function splitLegs(pts){const air=[];pts.forEach((p,i)=>{if(!ground(p)&&height(p)!=null)air.push(i)});if(!air.length)return[];
 let last=null;const cs=pts.map(p=>last=p[7]||last),after=i=>{for(let j=i;j<Math.min(i+40,pts.length);j++)if(pts[j][7])return pts[j][7];return cs[i]};
 const legs=[];let start=air[0];for(let n=0;n+1<air.length;n++){const a=air[n],b=air[n+1],gap=pts[b][0]-pts[a][0];let cut=b>a+1&&gap>180;
  if(!cut&&gap>600){const x=pts.slice(b,b+8).filter(q=>!ground(q)&&height(q)!=null).map(height);cut=after(b)!==cs[a]||(height(pts[a])<6000&&gap>1200)||(height(pts[b])<6000&&x.at(-1)>x[0]+300)}
  if(cut){legs.push([start,a]);start=b}}legs.push([start,air.at(-1)]);return legs}

function matchRunway(points,apts,max=4500){let best=null;for(const[,ap]of apts)for(const rw of ap.runways){const al=[];
  for(const p of points){const[along,cross]=project(rw,p[1],p[2]);if(!(along>-22000&&along<rw.length+200)||p[5]==null)continue;const h=ground(p)?0:height(p)-ap.elev;if(h>max||Math.abs(angle(p[5],rw.hdg))>12)continue;if(Math.abs(cross)<70+Math.max(0,-along)*.03)al.push([Math.max(0,-along),Math.abs(cross),h])}
  if(al.length<2)continue;al.sort((x,y)=>x[0]-y[0]||x[1]-y[1]||x[2]-y[2]);const near=al.slice(0,6),score=near.reduce((s,x)=>s+x[1],0)/near.length+near[0][0]*.02;if(!best||score<best[0])best=[score,ap,rw,Math.min(...near.map(x=>x[2]))<600?'sure':'probable']}
 return best&&best.slice(1)}

function climbingOut(pts,i0,i1){const hs=[];for(let i=i0;i<=i1;i++){const q=pts[i];if(!ground(q)&&height(q)!=null&&pts[i1][0]-q[0]<=90)hs.push(height(q))}return hs.length>1&&hs.at(-1)>hs[0]+200}

function findEnd(pts,i0,i1,idx,arrival){const p=pts[arrival?i1:i0],none=[null,null,null],apts=idx.near(p[1],p[2],25000);if(!apts.length||(arrival&&climbingOut(pts,i0,i1)))return none;
 if(arrival){const fin=[];for(let j=i1;j>=i0&&p[0]-pts[j][0]<420;j--)if(height(pts[j])!=null)fin.push(pts[j]);for(let j=i1+1;j<pts.length&&pts[j][0]-p[0]<60&&ground(pts[j])&&(pts[j][4]||0)>40;j++)fin.push(pts[j]);const m=matchRunway(fin,apts);if(m)return m}
 for(const[d,ap]of apts)if(height(p)-ap.elev<Math.max(1500,d/NM*450))return[ap,null,null];return none}

function findHolds(pts,i0,i1,dest){const P=[];for(let i=i0;i<=i1;i++){const p=pts[i];if(!ground(p)&&height(p)!=null&&p[5]!=null)P.push(p)}const n=P.length;if(n<8)return[];
 const cum=[0];for(let i=1;i<n;i++)cum.push(cum[i-1]+(P[i][0]-P[i-1][0]<150?angle(P[i][5],P[i-1][5]):1e6));const spans=[];
 for(let i=0;i<n-1;i++){const s=cum[i+1]-cum[i];if(Math.abs(s)<2||s>1e5)continue;for(let j=i+1;j<n&&P[j][0]-P[i][0]<=780;j++){const turn=Math.abs(cum[j]-cum[i]);if(turn>1e5)break;if(turn>=340){if(dist(P[i][1],P[i][2],P[j][1],P[j][2])<14000){const l=spans.at(-1);if(l&&i<=l[1])l[1]=Math.max(l[1],j);else spans.push([i,j])}break}}}
 const merged=[];for(const s of spans){const l=merged.at(-1);if(l){const a=P[l[1]],b=P[s[0]];if(b[0]-a[0]<240&&dist(a[1],a[2],b[1],b[2])<30000){l[1]=s[1];continue}}merged.push([...s])}
 const out=[];for(const[i,j]of merged){const seg=P.slice(i,j+1),alts=seg.map(height),dur=seg.at(-1)[0]-seg[0][0];if(Math.min(...alts)-(dest?dest.elev:0)<2500)continue;
  let turned=0,net=0;for(let k=i;k<j;k++){const s=cum[k+1]-cum[k],m=Math.abs(s);if(m>=2&&m<1e5){turned+=m;net+=s}}if(dur/(turned/360)<90)continue;
  const lat=seg.reduce((s,p)=>s+p[1],0)/seg.length,lon=seg.reduce((s,p)=>s+p[2],0)/seg.length;
  out.push({start:Math.round(seg[0][0]),end:Math.round(seg.at(-1)[0]),min:dur/60,turns:Math.max(1,Math.round(turned/360)),right:net>0,hi:Math.round(Math.max(...alts)/100)*100,lo:Math.round(Math.min(...alts)/100)*100,lat:+lat.toFixed(3),lon:+lon.toFixed(3),nm:dest?Math.round(dist(dest.lat,dest.lon,lat,lon)/NM):0})}
 return out}

function findGoArounds(pts,i0,i1,ap){const P=[];for(let i=i0;i<=i1;i++){const p=pts[i];if(height(p)!=null&&dist(p[1],p[2],ap.lat,ap.lon)<40000&&p[0]-pts[i0][0]>900)P.push(p)}const out=[];let low=null;
 for(const p of P){const h=ground(p)?0:height(p)-ap.elev;if(!low||h<low[0])low=[h,p];else if(h>low[0]+1000){const t=low[1][0];if(low[0]<1500&&pts[i1][0]-t>240){const m=matchRunway(P.filter(q=>q[0]-t>-180&&q[0]<=t),[[0,ap]]);if(m&&!(out.length&&t-out.at(-1).t<300))out.push({t:Math.round(t),agl:Math.round(Math.max(0,low[0])/10)*10,rwy:m[1].ident})}low=[h,p]}}return out}

function takeoffRunway(pts,i0,i1,ap){const near=[];for(let j=i0-1;j>=0&&ground(pts[j])&&pts[i0][0]-pts[j][0]<60;j--)if((pts[j][4]||0)>40)near.push(pts[j]);for(let j=i0;j<=i1&&pts[j][0]-pts[i0][0]<60;j++)if(height(pts[j])!=null&&height(pts[j])-ap.elev<3000)near.push(pts[j]);
 let best=null;for(const rw of ap.runways){const al=[];for(const p of near){const[along,cross]=project(rw,p[1],p[2]),out=Math.max(0,along-rw.length);if(p[5]==null||along<=-200||out>9000||Math.abs(angle(p[5],rw.hdg))>12)continue;if(Math.abs(cross)<70+out*.06)al.push([out,Math.abs(cross),ground(p)?0:height(p)-ap.elev])}
  if(al.length<2)continue;al.sort((x,y)=>x[0]-y[0]||x[1]-y[1]||x[2]-y[2]);const six=al.slice(0,6),score=six.reduce((s,x)=>s+x[1],0)/six.length+six[0][0]*.02;if(!best||score<best[0])best=[score,rw,Math.min(...six.map(x=>x[2]))<600]}return best&&best.slice(1)}

// Roulage avant l'envol : départ du parking et arrêts, ou null si ce départ n'a pas été vu
function taxiOut(pts,i0,ap,since=0){let a=i0;while(a>0&&ground(pts[a-1])&&pts[a][0]-pts[a-1][0]<900)a--;const g=pts.slice(a,i0);if(g.length<8||pts[i0][0]-g.at(-1)[0]>120)return null;
 const far=(p,q)=>dist(p[1],p[2],q[1],q[2]),stops=[];for(let i=0;i<g.length;){let j=i;while(j+1<g.length&&far(g[i],g[j+1])<40)j++;if(j>i)stops.push([g[j][0]-g[i][0],i,j]);i=j+1}
 let k;if(a>0&&!ground(pts[a-1])&&g[0][0]-pts[a-1][0]<900){let long=[0,0,0];for(const s of stops)if(s[0]>=long[0])long=s;if(long[0]<900)return null;k=long[2]}
 else{const first=stops.length&&!stops[0][1]?stops[0]:[0,0,0];if(first[0]<(g[0][0]-since<600?900:20))return null;k=first[2]}
 const k0=k;for(const[d,i,j]of stops)if(i>k0&&(d>5400||d>900&&far(g[k0],g[i])<60||d>1800&&far(g[k0],g[i])<300))k=Math.max(k,j);
 for(let i=0;i<ap.runways.length;i+=2){const rw=ap.runways[i],[along,cross]=project(rw,g[k][1],g[k][2]);if(along>-300&&along<rw.length+300&&Math.abs(cross)<200)return null}
 const stand=g[k],off=stand[0],run=[...g.slice(k),pts[i0]],halts=[];for(let i=0;i+1<run.length;i++){const d=run[i+1][0]-run[i][0];if(d>300&&far(run[i],run[i+1])>1000||d>1800)return null}
 for(let i=0;i+2<run.length;i++){const p=run[i],q=run[i+1],d=q[0]-p[0];if(far(stand,p)>300&&d>0&&far(p,q)/d<1.5){if(halts.length&&p[0]-halts.at(-1)[1]<15)halts.at(-1)[1]=Math.round(q[0]);else halts.push([Math.round(p[0]),Math.round(q[0])])}}
 const fast=g.slice(k).find(p=>(p[4]||0)>80),total=pts[i0][0]-off;return total>120&&total<21600?{off:Math.round(off),stops:halts.filter(h=>h[1]-h[0]>=30),rto:+!!(fast&&pts[i0][0]-fast[0]>180)}:null}

function findDeparture(pts,i0,i1,ap){const hs=[];for(let i=i0;i<=i1&&pts[i][0]-pts[i0][0]<=90;i++)if(!ground(pts[i])&&height(pts[i])!=null)hs.push(height(pts[i]));if(hs.length>1&&hs.at(-1)<hs[0]-200)return null;
 const rw=takeoffRunway(pts,i0,i1,ap);return{rwy:rw&&rw[0].ident,sure:!!(rw&&rw[1]),taxi:taxiOut(pts,i0,ap)}}

// Vols d'un avion ; attentes et remises de gaz calculées pour le seul terrain `wanted` (tous s'il manque)
function analyze(doc,idx,wanted){const pts=doc.trace.filter(p=>p[1]!=null).sort((a,b)=>a[0]-b[0]),fl=[];
 for(const[i0,i1]of splitLegs(pts)){if(i1-i0<5)continue;const names=new Map;for(let i=i0;i<=i1;i++)if(pts[i][7])names.set(pts[i][7],(names.get(pts[i][7])||0)+1);let cs=null,m=0;for(const[k,v]of names)if(v>m){m=v;cs=k}
  const dep=findEnd(pts,i0,i1,idx,false)[0],[arr,rwy,q]=findEnd(pts,i0,i1,idx,true),f={cs,type:doc.type,hex:doc.icao,dep:dep&&dep.icao,arr:arr&&arr.icao,t0:Math.round(pts[i0][0]),t1:Math.round(pts[i1][0]),rwy:rwy&&rwy.ident,sure:q==='sure',holds:[],ga:[],tma:0};
  if(arr&&(!wanted||arr.icao===wanted)){f.ga=findGoArounds(pts,i0,i1,arr);for(let k=i1;k>=i0;k--)if(dist(pts[k][1],pts[k][2],arr.lat,arr.lon)>40*NM){if(k<i1&&pts[k+1][0]-pts[k][0]<120)f.tma=Math.round((pts[i1][0]-pts[k+1][0])/6)/10;break}
   let j=i1;while(j>i0&&pts[i1][0]-pts[j][0]<10800)j--;f.holds=findHolds(pts,j,i1,arr)}if(dep&&(!wanted||dep.icao===wanted))f.out=findDeparture(pts,i0,i1,dep);fl.push(f)}
 for(let i=0;i+1<fl.length;i++){const a=fl[i],b=fl[i+1];if(b.t0-a.t1>172800)continue;if(!a.arr&&b.dep&&b.dep!==a.dep){a.arr=b.dep;a.inferred=true}else if(!b.dep&&a.arr&&!a.inferred)b.dep=a.arr}
 return{pts,flights:fl.filter(f=>f.cs&&AIRLINE.test(f.cs))}}

// --- Trajectoires au format de la page
function arrivalPath(pts,ap,start,end,since,radius=60){const P=pts.filter(p=>p[0]>=since&&p[0]<=end&&height(p)!=null);let f=P.length;while(f&&(dist(P[f-1][1],P[f-1][2],ap.lat,ap.lon)<radius*NM||(start&&P[f-1][0]>start-120)))f--;
 const k=Math.cos(ap.lat*rad)*60,out=[];P.slice(f).forEach((p,i,l)=>{if(!out.length||p[0]-out.at(-1)[0]>=6||i===l.length-1)out.push([p[0],angle(p[2],ap.lon)*k,(p[1]-ap.lat)*60,ground(p)?0:Math.max(50,height(p)-ap.elev)])});return out}
function simplify(p,tol=.12,alt=250){if(p.length<3)return p;const keep=new Set([0,p.length-1]),st=[[0,p.length-1]];while(st.length){const[a,b]=st.pop(),A=p[a],B=p[b];let w=1,at=0;for(let i=a+1;i<b;i++){const[t,x,y,h]=p[i],k=B[0]>A[0]?(t-A[0])/(B[0]-A[0]):0,e=Math.max((Math.abs(x-A[1]-k*(B[1]-A[1]))+Math.abs(y-A[2]-k*(B[2]-A[2])))/tol,Math.abs(h-A[3]-k*(B[3]-A[3]))/alt,(h===0)!==(A[3]===0)&&p[i-1][3]?1.01:0);if(e>w){w=e;at=i}}if(at){keep.add(at);st.push([a,at],[at,b])}}return[...keep].sort((x,y)=>x-y).map(i=>p[i])}
function encode(path,base){let s='',prev=[0,0,0,0];for(const[t,x,y,h]of path){const cur=[Math.round((t-base)/2),Math.round(x*50),Math.round(y*50),Math.round(h/50)];cur.forEach((v,i)=>{let n=(v-prev[i])<<1;if(n<0)n=~n;while(n>=32){s+=String.fromCharCode((32|n&31)+63);n>>=5}s+=String.fromCharCode(n+63)});prev=cur}return s.replaceAll('\\',' ')}
const holdRow=(h,b)=>[Math.round(h.start-b),Math.round(h.end-h.start),h.turns,+h.right,h.hi,h.lo,h.lat,h.lon];
function row(o,base){const b=base||o.t1;return[Math.round(o.t1),o.cs,o.type||'',o.dep||'',o.rwy||'',+o.sure,o.t0?Math.round((b-o.t0)/60):0,o.tma||0,o.holds.map(h=>holdRow(h,b)),o.ga.map(g=>[Math.round(g.t-b),g.agl,g.rwy]),encode(simplify(o.path),b)]}
function flightRow(f,pts,ap,since){const holds=f.holds.filter(h=>h.nm<150&&h.end>since);return row({...f,holds,path:arrivalPath(pts,ap,holds.length&&holds[0].start,f.t1+40,Math.max(since,f.t0))})}

function departurePath(pts,ap,start,radius=60){const k=Math.cos(ap.lat*rad)*60,out=[];for(const p of pts){if(p[0]<start||height(p)==null)continue;if(dist(p[1],p[2],ap.lat,ap.lon)>radius*NM||p[0]>start+21600)break;if(!out.length||p[0]-out.at(-1)[0]>=6||!ground(p)&&!out.at(-1)[3])out.push([p[0],angle(p[2],ap.lon)*k,(p[1]-ap.lat)*60,ground(p)?0:Math.max(50,height(p)-ap.elev)])}
 const n=out.filter(p=>!p[3]).length;return[...simplify(out.slice(0,n),.04),...simplify(out.slice(n))]}
function departureRow(f,pts,ap){const t=f.t0,x=f.out,taxi=x.taxi,back=f.arr===ap.icao&&f.t1-t>360&&f.t1-t<7200&&!LIGHT.test(f.type||'C172')&&pts.every(p=>p[0]<t||p[0]>f.t1||dist(p[1],p[2],ap.lat,ap.lon)<100*NM);return[t,f.cs,f.type||'',f.arr||'',x.rwy||'',+x.sure,f.arr?Math.round((f.t1-t)/60):0,taxi?Math.round((t-taxi.off)/6)/10:0,taxi?taxi.stops.map(([a,b])=>[a-t,b-a]):[],(taxi?taxi.rto:0)+2*back,encode(departurePath(pts,ap,taxi?taxi.off:t-90),t)]}
// Avion encore au sol : au roulage vers le départ ? `now` tient lieu d'envol. null s'il roule vers son poste ou n'a pas bougé
function taxiing(a,doc,ap,now){const pts=doc.trace.filter(p=>p[1]!=null).sort((x,y)=>x[0]-y[0]);if(!pts.length||!ground(pts.at(-1))||now-pts.at(-1)[0]>600)return null;const end=pts.at(-1),x=taxiOut([...pts,[Math.max(now,end[0]+1),a.lat,a.lon,'ground',a.gs,end[5],0,null,null]],pts.length,ap);
 if(!x||pts.findLastIndex(p=>!ground(p))>=0&&x.off<pts[pts.findLastIndex(p=>!ground(p))][0])return null;const s=pts.find(p=>p[0]>=x.off);if(dist(s[1],s[2],a.lat,a.lon)<300)return null;const base=now;
 return[0,a.cs,a.t||'','','',0,0,Math.round((now-x.off)/6)/10,x.stops.map(([p,q])=>[p-base,q-p]),x.rto,encode(departurePath([...pts,[now,a.lat,a.lon,'ground',a.gs,0,0,null,null]],ap,x.off),base)]}

// --- Positions du moment
function around(list,ap){return list.map(a=>({...a,cs:(a.flight||'').trim()})).filter(a=>a.lat!=null&&AIRLINE.test(a.cs)&&!a.hex.startsWith('~')&&a.category!=='A1'&&a.category!=='A7'&&(a.seen_pos||0)<=60).map(a=>({...a,d:dist(ap.lat,ap.lon,a.lat,a.lon)/NM,rate:a.baro_rate||a.geom_rate||0}))}
function onFinal(a,ap){const alt=a.alt_geom??a.alt_baro;if(a.alt_baro==='ground'||alt==null||a.track==null||a.rate>200)return null;let best=null;for(const rw of ap.runways){const[along,cross]=project(rw,a.lat,a.lon),nm=-along/NM,c=Math.abs(cross);if(nm>0&&nm<12&&Math.abs(angle(a.track,rw.hdg))<8&&c<80+nm*40&&alt-ap.elev<900+nm*420&&(!best||c<best[0]))best=[c,rw.ident,Math.round(nm*10)/10]}return best&&best.slice(1)}
// Trie les avions : finales, en vol, au sol, au départ
function sort(acs,ap){const o={finals:[],inbound:[],parked:[],climbing:[]};for(const a of[...acs].sort((x,y)=>x.d-y.d)){const f=onFinal(a,ap),h=(+a.alt_baro||0)-ap.elev;if(f){a.rwy=f[0];a.nm=f[1];o.finals.push(a)}else if(a.alt_baro==='ground'){if(a.d<5)o.parked.push(a)}else if(a.rate>500)o.climbing.push(a);else if(a.d>5&&h>3000&&h<22000)o.inbound.push(a)}
 o.inbound.sort((x,y)=>(Math.abs(x.rate)>1200)-(Math.abs(y.rate)>1200));return o}
const leaving=(acs,ap,near)=>acs.filter(a=>!near.has(a.hex)&&a.d>60&&a.track!=null&&a.alt_baro!=='ground'&&Math.abs(angle(a.track,bearing(ap.lat,ap.lon,a.lat,a.lon)))<25).sort((x,y)=>x.d-y.d);
// Avion en vol : ligne « pas encore posé », avec ses attentes ; `now` = instant du relevé
function airborne(a,doc,ap,now){const pts=doc?doc.trace.filter(p=>p[1]!=null&&now-p[0]<5400):[],holds=pts.length?findHolds(pts,0,pts.length-1,ap).filter(h=>h.nm<150):[];
 const path=doc?arrivalPath(doc.trace.filter(p=>p[1]!=null),ap,holds.length&&holds[0].start,now,now-10800):[],k=Math.cos(ap.lat*rad)*60,here=[now,angle(a.lon,ap.lon)*k,(a.lat-ap.lat)*60,Math.max(50,(a.alt_geom??a.alt_baro)-ap.elev)];
 if(!path.length||now-path.at(-1)[0]>600){path.length=0;const v=(a.gs||0)/3600,h=(a.track||0)*rad;path.push([now-60,here[1]-Math.sin(h)*v*60,here[2]-Math.cos(h)*v*60,here[3]-a.rate])}if(now-path.at(-1)[0]>5)path.push(here);
 const last=holds.at(-1);return{holding:!!last&&now-last.end<300,holds,row:row({t1:0,cs:a.cs,type:a.t,rwy:a.rwy,sure:true,holds,ga:[],path},now)}}

const api={world,compact,analyze,flightRow,departureRow,taxiing,around,sort,leaving,airborne,arrivalPath,simplify,encode,dist,NM};
if(typeof module!=='undefined')module.exports=api;else root.Direct=api;
})(this);
