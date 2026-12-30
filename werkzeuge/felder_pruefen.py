"""Prüft, welche bodennahen Felder ICON-CH1/CH2-EPS für Kontrolllauf und Mitglieder liefert (einmalige Prüfung)."""
import datetime as dt, sys, traceback
import numpy as np
import icon_foehn_profile as ip

for mod in ('ch1', 'ch2'):
    ip.modell_setzen(mod)
    ogd = ip._ogd()
    ref = ip.latest_ref_time(6)
    print(f'== {mod} Lauf {ref:%Y-%m-%d %H}Z', flush=True)
    for var in ('T_2M', 'TD_2M', 'RELHUM_2M', 'PS', 'QV_2M'):
        for pert in (False, True):
            try:
                da = ogd.get_from_ogd(ogd.Request(collection=ip.COLLECTION, variable=var, reference_datetime=ref,
                                                  perturbed=pert, horizon=dt.timedelta(hours=3)))
                v = np.asarray(da.values, dtype=float)
                print(f'  {var:10s} {"Mitglieder" if pert else "Kontrolle ":10s} OK dims={dict(da.sizes)} '
                      f'min={np.nanmin(v):.2f} max={np.nanmax(v):.2f}', flush=True)
            except Exception as e:
                print(f'  {var:10s} {"Mitglieder" if pert else "Kontrolle ":10s} FEHLT: {str(e)[:150]}', flush=True)
    try:
        from functools import partial
        from meteodatalab import data_source, grib_decoder
        url = ogd.get_collection_asset_url(ip.COLLECTION_ID, f"horizontal_constants_{ip.COLLECTION.split('-', 2)[2]}-eps.grib2")
        geo = partial(ogd._geo_coords, collection=ogd.Collection(ip.COLLECTION))
        ds = grib_decoder.load(data_source.URLDataSource(urls=[url]), {"param": ["HSURF"]}, geo_coords=geo)
        h = ds['HSURF']; print(f'  HSURF OK dims={dict(h.sizes)} max={float(h.max()):.0f}', flush=True)
    except Exception as e:
        print('  HSURF FEHLT:', str(e)[:200]); traceback.print_exc()
