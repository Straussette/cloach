"""Carte et profil altimétrique d'une sortie, pour l'app : points réguliers le long du parcours (distance,
altitude lissée, position GPS si elle est connue) et place des meilleurs efforts en montée, retrouvés avec le même
calcul que l'analyse par terrain (terrains.py) : ce sont les valeurs des records, avec en plus l'endroit. Et les
blocs de la séance un par un (côtes répétées, fractions), pour l'app et pour Claude (blocs_coach).
Fonctions pures, testables sans réseau.
"""

import math
import re
import statistics
from bisect import bisect_left
from typing import Any

import terrains
import trace_gps

POINTS_CARTE = 700       # points envoyés à l'app, au plus
MESURES_EFFORT = {"vam": "vam", "vitesse_vap": "vap", "vitesse": "vitesse", "puissance": "puissance"}  # nom dans terrains.py → nom dans l'app


COTE_COURTE_M = 8.0      # dénivelé minimal d'une côte, pour une séance de côtes courtes
MARGE_COTE_M = 1.0       # en deçà, on est encore au pied de la côte, ou déjà en haut
PENTE_COURTE = 4.0       # et sa pente moyenne minimale (%)
BLOCS_COACH_MAX = 40     # blocs détaillés pour Claude, au plus
TIERS_MIN_S = 60         # en dessous, un bloc n'est pas découpé en tiers
POINTS_BLOC = 80         # points du profil d'un bloc, au plus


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


# ---------- Puissance estimée à vélo ----------
# Sans capteur, en montée : ce qu'il faut pour élever le poids, plus le roulement et l'air. Sur le plat et en descente, le
# vent et l'abri d'un groupe pèsent trop : pas d'estimation.

VELO_KG = 10.0           # vélo, bidons, tenue
PENTE_ESTIMABLE = 3.0    # pente moyenne minimale (%)
ROULEMENT, SCX, AIR, RENDEMENT = 0.006, 0.36, 1.2, 0.97  # route, mains aux cocottes, sans vent


def estimable(sport: str | None, type_: str | None) -> bool:
    """Sortie à vélo dehors, sans moteur (sur un vélo électrique, le calcul compterait le moteur)."""
    return sport == "velo" and not re.search(r"virtual|indoor|trainer|e_?bik|e_?mountain", str(type_ or "").lower())


def puissance_estimee(portion: dict[str, Any], poids: float) -> int | None:
    if portion["pente"] < PENTE_ESTIMABLE or "puissance" in portion:
        return None
    v, pente = portion["vitesse"], portion["pente"] / 100
    force = (poids + VELO_KG) * 9.81 * (pente + ROULEMENT) / math.sqrt(1 + pente ** 2) + 0.5 * AIR * SCX * v ** 2
    return round(force * v / RENDEMENT)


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


# ---------- Blocs de la séance ----------

def tours_effort(splits: dict[str, Any]) -> list[list[float]]:
    """[début, fin] (m) des blocs d'effort d'un entraînement structuré, d'après les tours de la montre. Vide si les
    tours ne séparent pas efforts et récupérations (tours automatiques, sortie libre). Un bloc coupé par un tour
    automatique (même étape de l'entraînement) est recollé ; les accélérations d'échauffement, bien plus courtes que
    les autres blocs, sont écartées."""
    blocs: list[list[float]] = []
    durees: list[float] = []
    recup, cumul, precedente = False, 0.0, None
    for t in splits.get("lapDTOs") or []:
        fin = cumul + float(t.get("distance") or 0)
        etape = t.get("wktStepIndex")
        effort = t.get("intensityType") in ("ACTIVE", "INTERVAL") and etape is not None
        recup = recup or t.get("intensityType") in ("RECOVERY", "REST")
        if effort and fin > cumul:
            if blocs and precedente == etape:
                blocs[-1][1] = round(fin, 1)
                durees[-1] += float(t.get("duration") or 0)
            else:
                blocs.append([round(cumul, 1), round(fin, 1)])
                durees.append(float(t.get("duration") or 0))
        precedente = etape if effort else None
        cumul = fin
    if not recup or len(blocs) < 2:
        return []
    mini = statistics.median(durees) / 4
    return [b for b, duree in zip(blocs, durees) if duree >= mini]


def _resserrer(lisse: list[float], debut: int, fin: int) -> tuple[int, int]:
    """La côte sans le plat à son pied ni à son sommet, qui fausserait son temps et sa VAM : du dernier point encore
    au niveau du pied au premier point au niveau du sommet, à MARGE_COTE_M près."""
    pied, sommet = lisse[debut] + MARGE_COTE_M, lisse[fin] - MARGE_COTE_M
    arrivee = next(i for i in range(debut, fin + 1) if lisse[i] >= sommet)
    depart = next(i for i in range(arrivee, debut - 1, -1) if lisse[i] <= pied)
    return depart, arrivee


def _cotes(lisse: list[float], dist: list[float]) -> list[tuple[int, int]]:
    """Les montées de la sortie ; à défaut, les côtes courtes si elles se répètent (au moins 3)."""
    montees = [_resserrer(lisse, a, b) for a, b in terrains._reperer(lisse, dist)]
    if len(montees) < 2:
        courtes = [_resserrer(lisse, a, b) for a, b in terrains._reperer(lisse, dist, COTE_COURTE_M, 0.0)]
        courtes = [(a, b) for a, b in courtes if dist[b] > dist[a] and (lisse[b] - lisse[a]) / (dist[b] - dist[a]) * 100 >= PENTE_COURTE]
        if len(courtes) >= 3:
            return courtes
    return montees


def _places(p: dict[str, Any], tours: list[list[float]] | None) -> list[tuple[int, int]]:
    dist, lisse = p["s"]["dist"], p["lisse"]
    if tours:
        places = [(bisect_left(dist, a), min(bisect_left(dist, b), len(dist) - 1)) for a, b in tours]
    else:
        places = _cotes(lisse, dist)
    return [(a, b) for a, b in places if a < b]


def blocs(p: dict[str, Any], a_pied: bool, tours: list[list[float]] | None = None, poids: float | None = None) -> dict[str, Any]:
    """{ source: montre | relief, liste: [portion + profil [[distance, altitude]]] }, dans l'ordre de la sortie."""
    dist, lisse = p["s"]["dist"], p["lisse"]
    liste = []
    for debut, fin in _places(p, tours):
        portion = _portion(p, debut, fin, a_pied)
        if not portion:
            continue
        estimee = puissance_estimee(portion, poids) if poids else None
        if estimee:
            portion["puissance_estimee"] = estimee
        pas = max(1, -(-(fin - debut) // (POINTS_BLOC - 1)))
        portion["profil"] = [[round(dist[i], 1), round(lisse[i], 1)] for i in [*range(debut, fin, pas), fin]]
        liste.append(portion)
    return {"source": "montre" if tours else "relief", "liste": liste}


def blocs_coach(details: dict[str, Any], velo: bool, a_pied: bool, tours: list[list[float]] | None = None,
                poids: float | None = None) -> dict[str, Any] | None:
    """Les mêmes blocs, pour Claude (courbe_activite) : valeurs lisibles, FC au pied, récupération avant le bloc
    suivant, gestion de l'effort (VAM ou vitesse, puissance et FC par tiers de distance), et évolution du premier
    au dernier quand ils se ressemblent. None sans bosse ni bloc."""
    p = terrains.preparer(details, velo)
    if not p or p["s"]["dist"][-1] <= p["s"]["dist"][0]:
        return None
    s = p["s"]
    dist, temps = s["dist"], s["temps"]
    allure = lambda v: f"{int(round(1000 / v)) // 60}:{int(round(1000 / v)) % 60:02d}"
    gardes = [(a, b, x) for a, b in _places(p, tours) if (x := _portion(p, a, b, a_pied))]
    if not gardes:
        return None
    liste = []
    for n, (debut, fin, x) in enumerate(gardes[:BLOCS_COACH_MAX], 1):
        ligne: dict[str, Any] = {"n": n, "debut_min": round((temps[debut] - temps[0]) / 60, 1),
                                 "de_km": round((x["de_m"] - dist[0]) / 1000, 2), "distance_m": x["a_m"] - x["de_m"],
                                 "duree_s": x["duree_s"], "d_plus": x["denivele_m"], "pente_pct": x["pente"]}
        monte = x["pente"] > terrains.PLAT_PCT
        if monte:
            ligne["vam"] = x["vam"]
        if a_pied:
            ligne["allure"] = allure(x["vitesse"])
            if "vap_min_km" in x:
                ligne["vap"] = allure(1000 / 60 / x["vap_min_km"])
        else:
            ligne["vitesse_kmh"] = round(x["vitesse"] * 3.6, 1)
        ligne.update({k: x[k] for k in ("puissance", "fc", "fc_max") if k in x})
        estimee = puissance_estimee(x, poids) if poids else None
        if estimee:
            ligne["puissance_estimee"] = estimee
        if s["fc"][debut]:
            ligne["fc_depart"] = round(s["fc"][debut])
        bornes = [debut, *(bisect_left(dist, dist[debut] + (dist[fin] - dist[debut]) * k / 3) for k in (1, 2)), fin]
        tiers = [_portion(p, a, b, a_pied) if a < b else None for a, b in zip(bornes, bornes[1:])]
        if x["duree_s"] >= TIERS_MIN_S and all(tiers):
            ligne["par_tiers"] = {nom: [t[cle] for t in tiers] for nom, cle in
                                  ((("vam", "vam"),) if monte else ()) + (("puissance", "puissance"), ("fc", "fc"))
                                  if all(cle in t for t in tiers)}
            if not monte:
                ligne["par_tiers"]["allure" if a_pied else "vitesse_kmh"] = [
                    allure(t["vitesse"]) if a_pied else round(t["vitesse"] * 3.6, 1) for t in tiers]
        if n < len(gardes):
            ligne["recuperation_s"] = round(temps[gardes[n][0]] - temps[fin])
        liste.append(ligne)
    portions = [x for _, _, x in gardes]
    resultat: dict[str, Any] = {
        "source": "blocs d'effort marqués par la montre" if tours else "montées repérées sur le relief",
        "nombre": len(gardes), "duree_totale_s": sum(x["duree_s"] for x in portions),
        "d_plus_total": sum(max(0, x["denivele_m"]) for x in portions), "liste": liste}
    # Du premier au dernier : seulement entre blocs comparables (durée et pente proches), sinon l'écart ne dit rien ;
    # une montée à part (l'approche avant les répétitions) est laissée de côté
    d_med, p_med = statistics.median(x["duree_s"] for x in portions), statistics.median(x["pente"] for x in portions)
    numeros = [n for n, x in enumerate(portions, 1) if 0.65 * d_med <= x["duree_s"] <= 1.5 * d_med and abs(x["pente"] - p_med) <= 3]
    if len(numeros) * 2 <= len(portions):
        numeros = []
    portions = [portions[n - 1] for n in numeros]
    durees, pentes = [x["duree_s"] for x in portions], [x["pente"] for x in portions]
    if len(portions) >= 3 and max(durees) <= 1.5 * min(durees) and max(pentes) - min(pentes) <= 3:
        premier, dernier = portions[0], portions[-1]
        cles = (("vam",) if min(pentes) > terrains.PLAT_PCT else ()) + ("vitesse", "puissance")
        resultat["premier_au_dernier"] = {
            "blocs_compares": numeros,
            **{f"{k}_pct": round((dernier[k] / premier[k] - 1) * 100, 1) for k in cles if premier.get(k) and dernier.get(k)},
            **({"fc_bpm": dernier["fc"] - premier["fc"]} if "fc" in premier and "fc" in dernier else {})}
    return resultat


# ---------- Réponse pour l'app ----------

def construire(details: dict[str, Any], trace: list[list[float]], sport: str | None,
               tours: list[list[float]] | None = None, poids: float | None = None) -> dict[str, Any]:
    """{ distance_m, format, points: [[distance, altitude, latitude, longitude]], efforts, blocs }, ou { indisponible }."""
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
            "gps": len(trace) >= 2, "efforts": efforts_montee(p, sport in ("course", "trail")),
            "blocs": blocs(p, sport in ("course", "trail"), tours, poids)}
