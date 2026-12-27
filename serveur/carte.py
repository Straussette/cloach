"""Carte et profil altimétrique d'une sortie, pour l'app : points réguliers le long du parcours (distance,
altitude lissée, position GPS si elle est connue) et place des meilleurs efforts en montée, retrouvés avec le même
calcul que l'analyse par terrain (terrains.py) : ce sont les valeurs des records, avec en plus l'endroit.
Fonctions pures, testables sans réseau.
"""

from bisect import bisect_left
from typing import Any

import terrains
import trace_gps

POINTS_CARTE = 700       # points envoyés à l'app, au plus
MESURES_EFFORT = {"vam": "vam", "vitesse_vap": "vap", "vitesse": "vitesse", "puissance": "puissance"}  # nom dans terrains.py → nom dans l'app


# ---------- Position le long du parcours ----------

def positions(details: dict[str, Any]) -> list[list[float]]:
    """[distance (m), latitude, longitude] dans l'ordre, d'après les détails Garmin : mesures point par point si
    elles ont la position, sinon tracé (geoPolylineDTO), ramené à la distance de la montre. Vide sans GPS."""
    index = {d.get("key"): d.get("metricsIndex") for d in details.get("metricDescriptors") or []}
    i_dist, i_lat, i_lon = (index.get(k) for k in ("sumDistance", "directLatitude", "directLongitude"))
    lus: list[list[float]] = []
    total = 0.0
    for p in details.get("activityDetailMetrics") or []:
        m = p.get("metrics") or []
        d, lat, lon = (m[i] if i is not None and i < len(m) else None for i in (i_dist, i_lat, i_lon))
        if not isinstance(d, (int, float)):
            continue
        total = max(total, float(d))
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and (lat or lon) and (not lus or d > lus[-1][0]):
            lus.append([float(d), lat, lon])
    if len(lus) < 2:
        pts = trace_gps.points_de({"geoPolylineDTO": details.get("geoPolylineDTO")})
        if len(pts) < 2:
            return []
        cumul = [0.0]
        for a, b in zip(pts, pts[1:]):
            cumul.append(cumul[-1] + trace_gps.distance_m(a, b))
        echelle = total / cumul[-1] if total and cumul[-1] else 1.0
        lus = [[c * echelle, p[0], p[1]] for c, p in zip(cumul, pts)]
    return [[round(d, 1), round(lat, 6), round(lon, 6)] for d, lat, lon in lus]


def _position(trace: list[list[float]], dists: list[float], d: float) -> tuple[float, float]:
    i = bisect_left(dists, d)
    if i <= 0:
        return trace[0][1], trace[0][2]
    if i >= len(trace):
        return trace[-1][1], trace[-1][2]
    a, b = trace[i - 1], trace[i]
    t = (d - a[0]) / ((b[0] - a[0]) or 1)
    return round(a[1] + t * (b[1] - a[1]), 6), round(a[2] + t * (b[2] - a[2]), 6)


# ---------- Meilleurs efforts en montée ----------

def _portion(p: dict[str, Any], debut: int, fin: int, a_pied: bool) -> dict[str, Any] | None:
    """Ce qui s'est passé entre deux points : place, durée, pente, VAM, vitesse, VAP, puissance et FC."""
    s, lisse, mouvement = p["s"], p["lisse"], p["mouvement"]
    distance = s["dist"][fin] - s["dist"][debut]
    temps = sum(mouvement[debut + 1:fin + 1])
    if distance <= 0 or temps <= 0:
        return None
    gain = lisse[fin] - lisse[debut]
    r: dict[str, Any] = {
        "de_m": round(s["dist"][debut]), "a_m": round(s["dist"][fin]), "duree_s": round(temps), "denivele_m": round(gain),
        "pente": round(gain / distance * 100, 1), "vam": round(gain / temps * 3600), "vitesse": round(distance / temps, 3),
    }
    if a_pied:
        equivalente = sum((s["dist"][i] - s["dist"][i - 1]) * p["coef"][i] for i in range(debut + 1, fin + 1) if mouvement[i])
        if equivalente > 0:
            r["vap_min_km"] = round(temps / 60 / (equivalente / 1000), 2)
    mesures = terrains._mesures(s, debut, fin, mouvement)
    for nom in ("puissance", "fc"):
        somme, poids = mesures[nom]
        if poids >= temps * 0.5:
            r[nom] = round(somme / poids)
    fc = [f for f in s["fc"][debut:fin + 1] if f]
    if fc and "fc" in r:
        r["fc_max"] = round(max(fc))
    return r


def efforts_montee(p: dict[str, Any], a_pied: bool) -> dict[str, dict[str, Any]]:
    """{ vam | vap | vitesse | puissance: { "<secondes>": portion } } : où ont été tenus les meilleurs efforts en montée."""
    places: dict[str, dict[str, tuple[int, int]]] = {}
    terrains._meilleurs_efforts(p["s"], p["lisse"], p["mouvement"], terrains._reperer(p["lisse"], p["s"]["dist"]),
                                coef=p["coef"] if a_pied else None, places=places)
    resultat: dict[str, dict[str, Any]] = {}
    for duree, mesures in places.items():
        for mesure, (debut, fin) in mesures.items():
            portion = _portion(p, debut, fin, a_pied) if mesure in MESURES_EFFORT else None
            if portion:
                resultat.setdefault(MESURES_EFFORT[mesure], {})[duree] = portion
    return resultat


# ---------- Réponse pour l'app ----------

def construire(details: dict[str, Any], trace: list[list[float]], sport: str | None) -> dict[str, Any]:
    """{ distance_m, format, points: [[distance, altitude, latitude, longitude]], efforts }, ou { indisponible }."""
    p = terrains.preparer(details, sport == "velo")
    if not p or p["s"]["dist"][-1] <= p["s"]["dist"][0]:
        return {"indisponible": "Pas de profil détaillé pour cette sortie."}
    dist, lisse = p["s"]["dist"], p["lisse"]
    pas = (dist[-1] - dist[0]) / (POINTS_CARTE - 2)
    gardes = [0]
    for i in range(1, len(dist) - 1):
        if dist[i] > dist[gardes[-1]] and dist[i] - dist[gardes[-1]] >= pas:
            gardes.append(i)
    gardes.append(len(dist) - 1)
    dists = [t[0] for t in trace]
    points = []
    for i in gardes:
        lat, lon = _position(trace, dists, dist[i]) if len(trace) >= 2 else (None, None)
        points.append([round(dist[i]), round(lisse[i], 1), lat, lon])
    return {"distance_m": round(dist[-1]), "format": ["distance_m", "altitude_m", "lat", "lon"], "points": points,
            "gps": len(trace) >= 2, "efforts": efforts_montee(p, sport in ("course", "trail"))}
