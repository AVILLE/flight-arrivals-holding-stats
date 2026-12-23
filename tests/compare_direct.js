// Appelé par test_direct.py : analyse en JavaScript des traces lues sur l'entrée standard.
const D=require('../prepavol/direct.js'),x=JSON.parse(require('fs').readFileSync(0)),w=D.world(x.world);
console.log(JSON.stringify(x.docs.map(d=>D.analyze(d,w).flights.map(f=>[f.cs,f.dep,f.arr,f.rwy,f.t0,f.t1,f.tma||0,f.sure,!!f.inferred,f.holds.map(h=>[h.start,h.end,h.turns,h.right,h.hi,h.lo,h.nm]),f.ga.map(g=>[g.t,g.agl,g.rwy])]))));
