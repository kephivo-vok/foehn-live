# Einmalige Auswertung der Böigkeit (Böenfaktor = Böe / Mittelwind, Böenspanne = Böe - Mittelwind) je Föhnfall und Station.
# Nur 10-Minuten-Werte mit Föhn (Index 2) und Mittelwind ab 20 km/h.
import json, statistics as st, datetime as dt, glob, os
def lade(p):
    j=json.load(open(p)); T0=j['t0']; out={}
    for sid,a in j['s'].items():
        for k,e in enumerate(a):
            if e: out.setdefault(sid,{})[T0+k*600]=e
    return out
D={}
for p in sorted(glob.glob('faelle/verlauf/2026-12-1[89].json'))+sorted(glob.glob('site/wetterring-data/verlauf/2026-12-3*.json')):
    for sid,m in lade(p).items(): D.setdefault(sid,{}).update(m)
faelle=json.load(open('faelle/foehnfaelle.json'))
ts=lambda s: int(dt.datetime.strptime(s,'%Y-%m-%dT%H:%MZ').replace(tzinfo=dt.timezone.utc).timestamp())
q=lambda a,p: sorted(a)[min(len(a)-1,int(p*len(a)))]
alle={}
for c in sorted(faelle,key=lambda c:c['beginn']):
    a,b=ts(c['beginn']),ts(c['ende'])
    print('\n== Fall',c['beginn'],'bis',c['ende'],f"{c['dauer_h']} h")
    for sid,m in D.items():
        rows=[(t,e) for t,e in sorted(m.items()) if a<=t<=b and e[3] is not None and e[3]>=2 and e[1] and e[2] is not None]
        if not rows: continue
        ok=[(t,e) for t,e in rows if e[1]>=20]
        if len(ok)<3: continue
        G=[e[2]/e[1] for t,e in ok]; S=[e[2]-e[1] for t,e in ok]
        t1=rows[0][0]; on=[e[2]/e[1] for t,e in ok if t<t1+3600]; la=[e[2]/e[1] for t,e in ok if t>=t1+3600]
        alle.setdefault(sid,[]).extend(ok)
        print(f"{sid:20s} n={len(ok):3d} ff_med={st.median([e[1] for t,e in ok]):4.0f} G_med={st.median(G):.2f} G_p90={q(G,.9):.2f} G_max={max(G):.2f} Spanne_med={st.median(S):3.0f} Spanne_max={max(S):3.0f} | 1.Std G={st.median(on) if on else float('nan'):.2f} danach={st.median(la) if la else float('nan'):.2f}")
print('\n== alle Fälle zusammen, nach Mittelwind')
for sid,ok in alle.items():
    for lo,hi in ((20,30),(30,40),(40,60),(60,200)):
        G=[e[2]/e[1] for t,e in ok if lo<=e[1]<hi]
        if len(G)>=3: print(f"{sid:20s} ff {lo}-{hi}: n={len(G):3d} G_med={st.median(G):.2f} p90={q(G,.9):.2f}")
allG=[e[2]/e[1] for ok in alle.values() for t,e in ok]
print('\nGESAMT n=%d  p25=%.2f med=%.2f p75=%.2f p90=%.2f'%(len(allG),q(allG,.25),st.median(allG),q(allG,.75),q(allG,.9)))
print('\n== je Station, alle Fälle')
for sid,ok in sorted(alle.items(), key=lambda x:-len(x[1])):
    G=[e[2]/e[1] for t,e in ok]; S=[e[2]-e[1] for t,e in ok]
    if len(G)<10: continue
    print(f"{sid:20s} n={len(G):3d} G p25={q(G,.25):.2f} med={st.median(G):.2f} p75={q(G,.75):.2f} p90={q(G,.9):.2f} | Spanne med={st.median(S):.0f} p90={q(S,.9):.0f} max={max(S)}")
