"""Tracé GPS d'une sortie : points (latitude, longitude, altitude) lus dans les détails Garmin (geoPolylineDTO,
sinon les mesures directLatitude / directLongitude), allégés à un point tous les pas_m mètres environ, et mis
au format GPX. Fonctions pures, testables sans réseau.
"""

import math
from typing import Any
from xml.sax.saxutils import escape

PAS_DEFAUT_M = 10.0
POINTS_MAX = 5000  # au plus dans une réponse (le pas est élargi au besoin)


# ---------- Lecture ----------

def points_de(details: dict[str, Any]) -> list[tuple[float, float, float | None]]:
    """Points (lat, lon, alt) d'une sortie, dans l'ordre ; vide si elle n'a pas de GPS."""
    poly = ((details.get("geoPolylineDTO") or {}).get("polyline")) or []
    points = [(p["lat"], p["lon"], p.get("altitude")) for p in poly
              if isinstance(p, dict) and isinstance(p.get("lat"), (int, float)) and isinstance(p.get("lon"), (int, float))]
    if len(points) >= 2:
        return points
    index = {d.get("key"): d.get("metricsIndex") for d in details.get("metricDescriptors") or []}
    ilat, ilon, ialt = index.get("directLatitude"), index.get("directLongitude"), index.get("directElevation")
    if ilat is None or ilon is None:
        return []
    points = []
    for p in details.get("activityDetailMetrics") or []:
        m = p.get("metrics") or []
        lat = m[ilat] if ilat < len(m) else None
        lon = m[ilon] if ilon < len(m) else None
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and (lat or lon):
            alt = m[ialt] if ialt is not None and ialt < len(m) else None
            points.append((lat, lon, alt if isinstance(alt, (int, float)) else None))
    return points


def distance_m(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Distance au sol entre deux points (formule de haversine)."""
    r = 6371000.0
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


# ---------- Allègement ----------

def alleger(points: list[tuple[float, float, float | None]], pas_m: float = PAS_DEFAUT_M) -> list[tuple[float, float, float | None]]:
    """Garde un point dès qu'on s'est éloigné d'au moins pas_m du dernier gardé, plus le dernier point ;
    élargit le pas tant qu'il reste plus de POINTS_MAX points."""
    if len(points) <= 2:
        return list(points)
    pas = max(1.0, pas_m)
    while True:
        gardes = [points[0]]
        for p in points[1:-1]:
            if distance_m(gardes[-1], p) >= pas:
                gardes.append(p)
        gardes.append(points[-1])
        if len(gardes) <= POINTS_MAX:
            return gardes
        pas *= 1.5


def resumer(points: list[tuple[float, float, float | None]], pas_m: float = PAS_DEFAUT_M) -> dict[str, Any]:
    """Tracé allégé pour Claude : points [lat, lon, alt] arrondis, distance, départ et arrivée."""
    if len(points) < 2:
        return {"indisponible": "Pas de tracé GPS pour cette activité (sortie en salle, sur tapis ou sans GPS ?)."}
    distance = sum(distance_m(a, b) for a, b in zip(points, points[1:]))
    legers = alleger(points, pas_m)
    return {
        "distance_km": round(distance / 1000, 2),
        "points_recus": len(points),
        "nombre": len(legers),
        "pas_m": pas_m,
        "format": ["lat", "lon", "alt"],
        "points": [[round(la, 6), round(lo, 6), round(al, 1) if al is not None else None] for la, lo, al in legers],
    }


# ---------- GPX ----------

def gpx(points: list[tuple[float, float, float | None]], nom: str = "Sortie") -> str:
    """Tracé au format GPX 1.1 (une trace, un segment)."""
    pts = "".join(
        f'<trkpt lat="{la:.6f}" lon="{lo:.6f}">' + (f"<ele>{al:.1f}</ele>" if al is not None else "") + "</trkpt>"
        for la, lo, al in points)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<gpx version="1.1" creator="Cloach" xmlns="http://www.topografix.com/GPX/1/1">'
            f"<trk><name>{escape(nom)}</name><trkseg>{pts}</trkseg></trk></gpx>\n")
