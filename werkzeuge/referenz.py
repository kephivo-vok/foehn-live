"""Einmalige Auswertung: Messwerte einer Wetterring-Station in einem Zeitfenster (UTC) als Referenz für Grenzwerte."""
import sys, os, statistics as S
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import foehn_faelle as F

daten, sid, h, t0s, t1s = sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4], sys.argv[5]
import calendar, time
t0 = calendar.timegm(time.strptime(t0s, '%Y-%m-%d %H:%M')); t1 = calendar.timegm(time.strptime(t1s, '%Y-%m-%d %H:%M'))
rows = F.parse_csv(os.path.join(daten, 'wetterring-data', sid + '.csv'))
gr = F.parse_csv(F.smn_path(daten, 'GUE'))
gue = F.gue_hourly([gr[t] for t in sorted(gr)])
corr = (460 - h) / 1000 * 2
ts = sorted(t for t in rows if t0 <= t <= t1)
print('Station', sid, 'Höhe', h, 'Werte', len(ts), 'von', len(rows), 'insgesamt; Gütsch-Werte', len(gr))
out = []
for t in ts:
    r = rows[t]
    fg = max([rows[t - k * 600]['FX'] for k in range(6) if t - k * 600 in rows and rows[t - k * 600]['FX'] is not None] or [None]) if r['FX'] is not None else None
    g = F.gue_at(gue, t)
    p = F.qfe_from_qff(r['Q'], r['T'], h) if r['Q'] is not None else r['P']
    tv = F.theta(r['T'], p)
    dth = F.js_round(tv * 10) / 10 + corr - g['th'] if tv is not None and g['th'] is not None else None
    out.append(dict(t=t, dd=r['DD'], ff=r['FF'], fx=r['FX'], fg=fg, uu=r['U'], T=r['T'], dth=dth, gdd=g['dd']))
    print(time.strftime('%H:%M', time.gmtime(t)), 'UTC', ' '.join(f'{k}={v:.1f}' if isinstance(v, float) else f'{k}={v}' for k, v in out[-1].items() if k != 't'))
def st(k):
    v = sorted(x[k] for x in out if x[k] is not None)
    if not v: return f'{k}: keine Werte'
    q = lambda p: v[min(len(v) - 1, int(p * (len(v) - 1) + 0.5))]
    return f'{k}: min {v[0]:.2f}  p10 {q(.1):.2f}  median {q(.5):.2f}  p90 {q(.9):.2f}  max {v[-1]:.2f}  mittel {S.mean(v):.2f}'
for k in ['dd', 'ff', 'fx', 'fg', 'uu', 'dth', 'gdd', 'T']:
    print('STAT', st(k))
