"""Import de fichiers de sorties (pour ceux qui n'ont pas Garmin, ou pour l'historique d'une montre Polar) :
FIT, GPX et TCX, seuls ou dans une archive zip (l'export de Strava y range des .fit.gz, .gpx.gz, .tcx.gz ; Polar Flow
exporte une séance à la fois en FIT, GPX ou TCX), et les séances JSON de l'export complet du compte Polar
(« Télécharger mes données » : training-session-….json, deux versions du format, voir lire_polar_json).

Chaque sortie devient une ligne de la table activites (id `fichier-<empreinte>`, `source` = `fichier` : réimporter
le même fichier ne crée pas de doublon), et son profil point par point est gardé au format réduit des détails
Garmin (comme la copie de garmin.py) : la courbe pour Claude (courbe_activite) et l'analyse par terrain marchent
alors comme pour une sortie Garmin. Une sortie déjà présente (même début à 3 min près, même famille de sport,
par exemple arrivée par l'API Polar) est ignorée.

Fonctions de lecture pures, testables sans réseau ; route /fichiers/importer appelée par l'app.
"""

import asyncio
import base64
import gzip
import hashlib
import io
import json
import math
import os
import re
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Iterator
from xml.etree import ElementTree

import requests

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

import carte
from donnees import Supabase
from polar import SPORTS_PAR_ID, secondes, sport_cloach

TAILLE_MAX = 40 * 1024 * 1024   # par envoi (une archive Strava d'une année tient en général dessous)
SORTIES_MAX = 2000              # par envoi
PAUSE_S = 10.0
FAMILLES = {"course": "pied", "trail": "pied", "velo": "velo"}


# ---------- Lecture des fichiers ----------

def _point(t: float, dist: float | None = None, alt: float | None = None, fc: float | None = None,
           puissance: float | None = None, cadence: float | None = None, lat: float | None = None,
           lon: float | None = None) -> dict[str, Any]:
    return {"t": t, "dist": dist, "alt": alt, "fc": fc, "w": puissance, "cad": cadence, "lat": lat, "lon": lon}


def _distance_gps(points: list[dict[str, Any]]) -> None:
    """Distance cumulée d'après les coordonnées quand le fichier n'en donne pas (GPX)."""
    total, precedent = 0.0, None
    for p in points:
        if p["dist"] is None and p["lat"] is not None and p["lon"] is not None:
            if precedent:
                la1, lo1, la2, lo2 = map(math.radians, (precedent[0], precedent[1], p["lat"], p["lon"]))
                a = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
                total += 2 * 6371000 * math.asin(math.sqrt(min(1.0, a)))
            precedent = (p["lat"], p["lon"])
            p["dist"] = total


def _degres(v: Any) -> float | None:
    """Coordonnée FIT (demi-cercles : 2^31 pour 180°) en degrés."""
    return v * 180 / 2 ** 31 if isinstance(v, (int, float)) else None


def lire_fit(contenu: bytes) -> dict[str, Any] | None:
    import fitdecode

    session: dict[str, Any] = {}
    points: list[dict[str, Any]] = []
    tours: list[dict[str, Any]] = []
    decalage = None
    debut = None
    with fitdecode.FitReader(io.BytesIO(contenu), check_crc=fitdecode.CrcCheck.DISABLED) as lecteur:
        for trame in lecteur:
            if not isinstance(trame, fitdecode.FitDataMessage):
                continue
            v = {c.name: c.value for c in trame.fields if c.value is not None}
            if trame.name == "session" and not session:
                session = v
            elif trame.name == "lap":  # même forme que les tours Garmin, pour carte.tours_effort()
                intensite = {4: "RECOVERY", 5: "INTERVAL"}.get(v.get("intensity"), str(v.get("intensity") or "").upper())
                tours.append({"intensityType": intensite, "distance": v.get("total_distance"),
                              "duration": v.get("total_timer_time"), "wktStepIndex": v.get("wkt_step_index")})
            elif trame.name == "activity" and v.get("local_timestamp") and isinstance(v.get("timestamp"), datetime):
                local = v["local_timestamp"]
                if isinstance(local, (int, float)):  # secondes depuis l'époque FIT (31/12/1989)
                    local = datetime(1989, 12, 31, tzinfo=timezone.utc) + timedelta(seconds=local)
                if isinstance(local, datetime):
                    decalage = local.replace(tzinfo=None) - v["timestamp"].replace(tzinfo=None)
            elif trame.name == "record" and isinstance(v.get("timestamp"), datetime):
                ts = v["timestamp"].replace(tzinfo=None)
                debut = debut or ts
                alt = v.get("enhanced_altitude", v.get("altitude"))
                points.append(_point((ts - debut).total_seconds(), v.get("distance"), alt, v.get("heart_rate"),
                                     v.get("power"), v.get("cadence"), _degres(v.get("position_lat")),
                                     _degres(v.get("position_long"))))
    depart = session.get("start_time") or debut
    if not isinstance(depart, datetime):
        return None
    depart = depart.replace(tzinfo=None) + (decalage or timedelta())
    sport = str(session.get("sport") or "")
    sous = str(session.get("sub_sport") or "")
    return {"debut": depart, "sport_brut": f"{sport} {sous}".strip(), "points": points,
            "tours": carte.tours_effort({"lapDTOs": tours}),
            "duree_s": session.get("total_timer_time") or session.get("total_elapsed_time"),
            "distance_m": session.get("total_distance"), "denivele_m": session.get("total_ascent"),
            "fc_moy": session.get("avg_heart_rate"), "fc_max": session.get("max_heart_rate"),
            "puissance_moy": session.get("avg_power"), "puissance_norm": session.get("normalized_power"),
            "calories": session.get("total_calories")}


def _sans_espace(balise: str) -> str:
    return balise.rsplit("}", 1)[-1]


def _heure(texte: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(str(texte).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _local(ts: datetime) -> datetime:
    """Les GPX et TCX sont en UTC : ramenés à l'heure de Paris (le fuseau de l'app) pour le jour et l'heure."""
    if ts.tzinfo is None:
        return ts
    try:
        from zoneinfo import ZoneInfo
        return ts.astimezone(ZoneInfo("Europe/Paris")).replace(tzinfo=None)
    except Exception:
        return ts.replace(tzinfo=None)


def lire_xml(contenu: bytes) -> dict[str, Any] | None:
    """GPX ou TCX : points (temps, distance, altitude, FC, cadence, puissance) et sport annoncé."""
    try:
        racine = ElementTree.fromstring(contenu)
    except ElementTree.ParseError:
        return None
    tcx = _sans_espace(racine.tag) == "TrainingCenterDatabase"
    sport, points, depart = "", [], None
    for el in racine.iter():
        nom = _sans_espace(el.tag)
        if tcx and nom == "Activity" and not sport:
            sport = el.get("Sport") or ""
        elif not tcx and nom == "type" and not sport and el.text:
            sport = el.text
        elif nom in ("Trackpoint", "trkpt"):
            valeurs: dict[str, Any] = {"lat": el.get("lat"), "lon": el.get("lon")}
            for f in el.iter():
                n = _sans_espace(f.tag)
                texte = (f.text or "").strip()
                if not texte:
                    continue
                if n == "Time" or n == "time":
                    valeurs["temps"] = _heure(texte)
                elif n == "DistanceMeters":
                    valeurs["dist"] = texte
                elif n in ("AltitudeMeters", "ele"):
                    valeurs["alt"] = texte
                elif n in ("hr",) or (n == "Value" and "HeartRate" in str(valeurs.get("_parent", ""))):
                    valeurs["fc"] = texte
                elif n in ("Cadence", "cad", "RunCadence"):
                    valeurs["cad"] = texte
                elif n in ("Watts", "power", "PowerInWatts"):
                    valeurs["w"] = texte
                elif n == "LatitudeDegrees":
                    valeurs["lat"] = texte
                elif n == "LongitudeDegrees":
                    valeurs["lon"] = texte
            fc = el.find(".//{*}HeartRateBpm/{*}Value")
            if fc is not None and fc.text:
                valeurs["fc"] = fc.text
            if not valeurs.get("temps"):
                continue
            depart = depart or valeurs["temps"]
            nombre = lambda k: float(valeurs[k]) if valeurs.get(k) not in (None, "") else None
            points.append(_point((valeurs["temps"] - depart).total_seconds(), nombre("dist"), nombre("alt"),
                                 nombre("fc"), nombre("w"), nombre("cad"), nombre("lat"), nombre("lon")))
    if not depart or len(points) < 2:
        return None
    _distance_gps(points)
    return {"debut": _local(depart), "sport_brut": sport, "points": points}


# ---------- Export complet du compte Polar (training-session-….json) ----------
# Deux formes rencontrées :
#  - récente : startTime local, durationMillis, distanceMeters, sport = { id }, hrAvg / hrMax, calories ; par exercice,
#    samples.samples = [{ type: HEART_RATE | DISTANCE | ALTITUDE | SPEED (km/h) | CADENCE | POWER, intervalMillis,
#    values (« NaN » pour un trou) }] et routes.route.wayPoints = [{ latitude, longitude, altitude, elapsedMillis }] ;
#  - exportVersion 2.x : startTime, duration (PT…S), kiloCalories, averageHeartRate / maximumHeartRate ; par
#    exercice, sport en toutes lettres, distance, ascent et samples = { heartRate: [{ dateTime, value }], distance, … },
#    plus une liste de points GPS (latitude, longitude, altitude, dateTime).

def _nombre_polar(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _date_polar(texte: Any) -> datetime | None:
    """Heure locale de Polar (sans fuseau) ; une heure avec fuseau est ramenée à l'heure de Paris."""
    t = _heure(texte)
    return _local(t) if t else None


def _sport_polar(sport: Any) -> str:
    if isinstance(sport, dict):
        sport = sport.get("id") or sport.get("name") or ""
    sport = str(sport or "")
    return SPORTS_PAR_ID.get(sport, sport)


def _listes_gps(objet: Any) -> list[list[dict[str, Any]]]:
    """Toutes les listes de points ayant latitude et longitude, où qu'elles soient rangées."""
    trouvees = []
    if isinstance(objet, dict):
        for v in objet.values():
            trouvees += _listes_gps(v)
    elif isinstance(objet, list):
        if objet and all(isinstance(x, dict) for x in objet[:3]) and any("latitude" in x for x in objet[:3]):
            trouvees.append(objet)
        else:
            for v in objet:
                trouvees += _listes_gps(v)
    return trouvees


def _points_exercice(ex: dict[str, Any], decalage: float) -> list[dict[str, Any]]:
    """Points d'un exercice (secondes depuis le début de la séance) : mesures, puis altitude et GPS du tracé."""
    debut = _date_polar(ex.get("startTime"))
    par_t: dict[float, dict[str, Any]] = {}
    def point(t: float) -> dict[str, Any]:
        t = round(decalage + t, 1)
        return par_t.setdefault(t, _point(t))
    champs = {"HEART_RATE": "fc", "HEARTRATE": "fc", "DISTANCE": "dist", "ALTITUDE": "alt", "CADENCE": "cad",
              "POWER": "w"}
    echantillons = ex.get("samples") or {}
    if isinstance(echantillons, dict) and isinstance(echantillons.get("samples"), list):  # forme récente
        for serie in echantillons["samples"]:
            cle = champs.get(str(serie.get("type", "")).upper())
            pas = (_nombre_polar(serie.get("intervalMillis")) or 1000) / 1000
            if not cle:
                continue
            for i, v in enumerate(serie.get("values") or []):
                x = _nombre_polar(v)
                if x is not None:
                    point(i * pas)[cle] = x
    elif isinstance(echantillons, dict):  # exportVersion 2.x : { heartRate: [{ dateTime, value }] }
        noms = {"heartrate": "fc", "distance": "dist", "altitude": "alt", "cadence": "cad", "power": "w"}
        for nom, serie in echantillons.items():
            cle = noms.get(nom.lower())
            if not cle or not isinstance(serie, list) or not debut:
                continue
            for e in serie:
                quand, x = _date_polar(e.get("dateTime")) if isinstance(e, dict) else None, _nombre_polar(e.get("value")) if isinstance(e, dict) else None
                if quand and x is not None:
                    point((quand - debut).total_seconds())[cle] = x
    baro = any(p["alt"] is not None for p in par_t.values())
    for liste in _listes_gps({k: v for k, v in ex.items() if k != "samples"}) or _listes_gps(echantillons)[:1]:
        for i, wp in enumerate(liste):
            if "elapsedMillis" in wp or i == 0 and "dateTime" not in wp:
                t = (_nombre_polar(wp.get("elapsedMillis")) or 0) / 1000
            else:
                quand = _date_polar(wp.get("dateTime"))
                if not (quand and debut):
                    continue
                t = (quand - debut).total_seconds()
            # Le tracé arrive à 1,09 s, 2,09 s… : ramené à la seconde des mesures ; son altitude GPS ne sert que sans
            # altitude barométrique (les mélanger fait des dents de scie, donc un D+ énorme)
            p = point(round(t))
            p["lat"], p["lon"] = _nombre_polar(wp.get("latitude")), _nombre_polar(wp.get("longitude"))
            if not baro:
                p["alt"] = _nombre_polar(wp.get("altitude"))
        break
    return [par_t[t] for t in sorted(par_t)]


def _altitudes_polar(points: list[dict[str, Any]]) -> None:
    """Trous de l'altimètre Polar : 0 exact (avant calage, ou décroché) et pics d'une seconde de plus de 200 m,
    qui gonfleraient le D+. Un écart qui dure (30 points) est un vrai changement de niveau : il est repris."""
    ref, t_ref, rejetes = None, 0.0, 0
    for p in points:
        alt = p["alt"]
        if alt is None:
            continue
        if alt == 0:
            p["alt"] = None
            continue
        if ref is not None and abs(alt - ref) > 20 + 3 * (p["t"] - t_ref) and rejetes < 30:
            p["alt"] = None
            rejetes += 1
            continue
        ref, t_ref, rejetes = alt, p["t"], 0


def lire_polar_json(contenu: bytes) -> dict[str, Any] | None:
    """Séance de l'export complet du compte Polar → même forme que lire_fit (heure locale, points, résumé)."""
    s = json.loads(contenu)
    if not isinstance(s, dict) or not isinstance(s.get("exercises"), list):
        return None
    depart = _date_polar(s.get("startTime"))
    if not depart:
        return None
    exercices = [e for e in s["exercises"] if isinstance(e, dict)]
    points: list[dict[str, Any]] = []
    for ex in exercices:
        debut_ex = _date_polar(ex.get("startTime")) or depart
        points += _points_exercice(ex, (debut_ex - depart).total_seconds())
    points.sort(key=lambda p: p["t"])
    _altitudes_polar(points)
    _distance_gps(points)
    sports = [_sport_polar(e.get("sport")) for e in exercices]
    sport = _sport_polar(s.get("sport")) or (sports[0] if sports else "")
    if any(m in sport for m in ("SWIM", "WATERSPORTS", "SURF", "ROWING", "PADDLING", "KAYAK")):
        for p in points:  # sur l'eau, l'altitude GPS n'est que du bruit (des centaines de mètres de « D+ »)
            p["alt"] = None
    if len(set(sports)) > 1 and "MULTISPORT" not in sport and "TRIATHLON" not in sport and "DUATHLON" not in sport:
        sport = f"MULTISPORT {sport}"
    def somme(cle: str) -> float | None:
        valeurs = [_nombre_polar(e.get(cle)) for e in exercices]
        valeurs = [v for v in valeurs if v is not None]
        return sum(valeurs) if valeurs else None
    stats = {st.get("type"): st for e in exercices for st in ((e.get("statistics") or {}).get("statistics") or [])
             if isinstance(st, dict)}
    fc = stats.get("STATISTICS_TYPE_HEART_RATE") or {}
    duree = (_nombre_polar(s.get("durationMillis")) or 0) / 1000 or secondes(s.get("duration"))
    return {"debut": depart, "sport_brut": sport, "points": points, "duree_s": duree or None,
            "distance_m": _nombre_polar(s.get("distanceMeters")) or _nombre_polar(s.get("distance")) or somme("distanceMeters") or somme("distance"),
            "denivele_m": _nombre_polar(s.get("ascent")) or _nombre_polar(s.get("ascentMeters")) or somme("ascent") or somme("ascentMeters"),
            "fc_moy": _nombre_polar(s.get("hrAvg")) or _nombre_polar(s.get("averageHeartRate")) or _nombre_polar(fc.get("avg")),
            "fc_max": _nombre_polar(s.get("hrMax")) or _nombre_polar(s.get("maximumHeartRate")) or _nombre_polar(fc.get("max")),
            "puissance_moy": None, "puissance_norm": None,
            "calories": _nombre_polar(s.get("calories")) or _nombre_polar(s.get("kiloCalories")),
            "titre": str(s.get("name") or s.get("title") or "Séance Polar")[:120],
            "charge": _nombre_polar(s.get("trainingLoad")) or _nombre_polar((s.get("loadInformation") or {}).get("cardioLoad"))}


def lire_fichier(nom: str, contenu: bytes) -> dict[str, Any] | None:
    nom = nom.lower()
    if nom.endswith(".gz"):
        try:
            contenu = gzip.decompress(contenu)
        except OSError:
            return None
        nom = nom[:-3]
    try:
        if nom.endswith(".fit"):
            return lire_fit(contenu)
        if nom.endswith((".gpx", ".tcx")):
            return lire_xml(contenu)
        if nom.endswith(".json"):
            return lire_polar_json(contenu)
    except Exception as e:  # un fichier abîmé ne bloque pas les autres
        print(f"Fichier {nom} illisible : {type(e).__name__} : {e}", flush=True)
    return None


def est_sortie(membre: str) -> bool:
    """Fichier de sortie dans une archive : FIT, GPX, TCX (éventuellement .gz) ou séance JSON de l'export Polar."""
    bas = membre.lower()
    polar = "training-session" in bas.rsplit("/", 1)[-1] and bas.endswith(".json")
    return (polar or bas.endswith((".fit", ".gpx", ".tcx", ".fit.gz", ".gpx.gz", ".tcx.gz"))) and not membre.startswith("__MACOSX")


def fichiers_du_paquet(nom: str, contenu: bytes) -> Iterator[tuple[str, bytes]]:
    """Fichiers de sorties d'un envoi : le fichier lui-même, ou ceux d'une archive zip (export Strava ou Polar compris),
    lus un à un."""
    if contenu[:2] != b"PK":
        yield nom, contenu
        return
    with zipfile.ZipFile(io.BytesIO(contenu)) as archive:
        pris = 0
        for membre in archive.namelist():
            if est_sortie(membre):
                yield membre, archive.read(membre)
                pris += 1
                if pris >= SORTIES_MAX:
                    return


def lien_telechargement(lien: str) -> str:
    """Adresse de téléchargement direct : un lien de partage Google Drive devient celui de drive.usercontent
    (confirm=t passe l'avertissement des gros fichiers), toute autre adresse https reste telle quelle."""
    lien = lien.strip()
    m = re.search(r"drive\.google\.com/(?:file/d/|open\?id=|uc\?(?:.*&)?id=)([\w-]{20,})", lien)
    if m:
        return f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t"
    if not lien.startswith("https://"):
        raise ValueError("Adresse https attendue")
    return lien


# ---------- Sortie lue → ligne d'activité et profil détaillé ----------

def resumer(lu: dict[str, Any]) -> dict[str, Any]:
    """Complète le résumé à partir des points (durée en mouvement, distance, D+, FC, puissance) quand le
    fichier ne le donne pas (GPX, TCX)."""
    pts = lu["points"]
    deplacement = 0.0
    d_plus, alt_ref = 0.0, None
    fcs, ws = [], []
    for a, b in zip(pts, pts[1:]):
        dt = b["t"] - a["t"]
        if 0 < dt <= PAUSE_S:
            deplacement += dt
            if b["fc"]:
                fcs.append((b["fc"], dt))
            if b["w"] is not None:
                ws.append((b["w"], dt))
    for p in pts:  # D+ avec un seuil de 2 m contre le bruit de l'altitude
        if p["alt"] is None:
            continue
        if alt_ref is None or p["alt"] < alt_ref:
            alt_ref = p["alt"]
        elif p["alt"] - alt_ref >= 2:
            d_plus += p["alt"] - alt_ref
            alt_ref = p["alt"]
    moyenne = lambda l: sum(v * t for v, t in l) / sum(t for _, t in l) if l else None
    distances = [p["dist"] for p in pts if p["dist"] is not None]
    return {
        "duree_s": lu.get("duree_s") or deplacement or (pts[-1]["t"] if pts else None),
        "distance_m": lu.get("distance_m") or (max(distances) if distances else None),
        "denivele_m": lu.get("denivele_m") if lu.get("denivele_m") is not None else (round(d_plus) if d_plus else None),
        "fc_moy": lu.get("fc_moy") or moyenne(fcs),
        "fc_max": lu.get("fc_max") or (max((p["fc"] for p in pts if p["fc"]), default=None)),
        "puissance_moy": lu.get("puissance_moy") or moyenne(ws),
        "puissance_norm": lu.get("puissance_norm"),
        "calories": lu.get("calories"),
    }


VITESSE_MAX_KMH = {"course": 30, "trail": 30, "natation": 10, "velo": 80, "ski_rando": 60}


def vers_activite(lu: dict[str, Any], nom_fichier: str) -> dict[str, Any]:
    r = resumer(lu)
    sport = sport_cloach(lu.get("sport_brut"), lu.get("sport_brut"))
    if sport == "autre":  # « Run », « Ride », « Biking » des exports Strava et TCX
        brut = str(lu.get("sport_brut") or "").lower()
        sport = "course" if "run" in brut else "velo" if any(m in brut for m in ("ride", "bik", "cycl")) else "autre"
    debut = lu["debut"]
    if r["distance_m"] and r["duree_s"] and r["distance_m"] / r["duree_s"] * 3.6 > VITESSE_MAX_KMH.get(sport, 150):
        r["distance_m"] = None  # distance impossible pour le sport (GPS fou : 630 km en 26 min)
    empreinte = hashlib.sha1(f"{debut.isoformat()}|{sport}|{round(r['duree_s'] or 0)}".encode()).hexdigest()[:16]
    arrondi = lambda x, n=1: round(float(x), n) if isinstance(x, (int, float)) else None
    titre = lu.get("titre") or nom_fichier.rsplit("/", 1)[-1].split(".")[0].replace("_", " ")[:120]
    return {
        "id": f"fichier-{empreinte}", "source": "fichier", "jour": debut.date().isoformat(),
        "debut": debut.strftime("%Y-%m-%d %H:%M:%S"), "sport": sport, "type": str(lu.get("sport_brut") or "").lower()[:60],
        "nom": titre, "distance_km": arrondi(r["distance_m"] / 1000, 2) if r["distance_m"] else None,
        "duree_min": arrondi(r["duree_s"] / 60) if r["duree_s"] else None, "denivele_m": arrondi(r["denivele_m"], 0),
        "fc_moy": arrondi(r["fc_moy"], 0), "fc_max": arrondi(r["fc_max"], 0), "charge": arrondi(lu.get("charge")),
        "te_aerobie": None, "te_anaerobie": None, "puissance_moy": arrondi(r["puissance_moy"], 0),
        "puissance_norm": arrondi(r["puissance_norm"], 0), "calories": arrondi(r["calories"], 0),
    }


def vers_details(lu: dict[str, Any], velo: bool) -> dict[str, Any] | None:
    """Profil point par point au format réduit des détails Garmin (lu par terrains.lire_series et courbe.py)."""
    pts = [p for p in lu["points"] if p["dist"] is not None and p["alt"] is not None]
    if len(pts) <= 10:
        return None
    cles = ["sumDistance", "directElevation", "sumElapsedDuration", "directHeartRate", "directPower",
            "directBikeCadence" if velo else "directRunCadence"]
    return {"metricDescriptors": [{"key": k, "metricsIndex": i} for i, k in enumerate(cles)],
            "activityDetailMetrics": [{"metrics": [p["dist"], p["alt"], p["t"], p["fc"], p["w"], p["cad"]]} for p in pts]}


def positions(points: list[dict[str, Any]]) -> list[list[float]]:
    """[distance (m), latitude, longitude] le long de la sortie, comme carte.positions pour Garmin."""
    lus: list[list[float]] = []
    for p in points:
        if None not in (p["dist"], p["lat"], p["lon"]) and (p["lat"] or p["lon"]) and (not lus or p["dist"] > lus[-1][0]):
            lus.append([round(p["dist"], 1), round(p["lat"], 6), round(p["lon"], 6)])
    return lus if len(lus) >= 2 else []


def doublon(nouvelle: dict[str, Any], existantes: list[dict[str, Any]]) -> bool:
    """Même sortie déjà là (API Polar, Garmin, import précédent) : même famille de sport, début à 3 min près."""
    try:
        d = datetime.fromisoformat(nouvelle["debut"])
    except (KeyError, ValueError):
        return False
    famille = FAMILLES.get(nouvelle["sport"], nouvelle["sport"])
    for a in existantes:
        if a.get("id") == nouvelle["id"]:
            continue
        try:
            e = datetime.fromisoformat(str(a.get("debut", "")).replace("T", " ")[:19])
        except ValueError:
            continue
        if abs((e - d).total_seconds()) <= 180 and FAMILLES.get(a.get("sport"), a.get("sport")) == famille:
            return True
    return False


# ---------- Route ----------

class Fichiers:
    def __init__(self, base: Supabase, origines: set[str]) -> None:
        self.base = base
        self.origines = origines
        self._verrou = threading.Lock()
        self._archives: dict[str, dict[str, Any]] = {}
        self._dernier_reveil = 0.0

    def importer(self, uid: str, nom: str, contenu: bytes) -> dict[str, Any]:
        return self.importer_sorties(uid, fichiers_du_paquet(nom, contenu))

    def importer_sorties(self, uid: str, sorties: Iterable[tuple[str, bytes]]) -> dict[str, Any]:
        # Une sortie à la fois : seuls la ligne d'activité et le profil compressé restent en mémoire (Render en a peu)
        activites = []
        tours: dict[str, list[list[float]]] = {}  # blocs d'effort marqués par la montre (fichiers FIT)
        illisibles = 0
        for nom_f, brut in sorties:
            lu = lire_fichier(nom_f, brut)
            del brut
            if not lu:
                illisibles += 1
                continue
            a = vers_activite(lu, nom_f)
            details = vers_details(lu, a["sport"] == "velo")
            if lu.get("tours"):
                tours[a["id"]] = lu["tours"]
            del lu
            activites.append((a, gzip.compress(json.dumps(details, separators=(",", ":")).encode()) if details else None))
        if not activites:
            return {"importees": 0, "doublons": 0, "illisibles": illisibles, "profils": []}
        jours = sorted(a["jour"] for a, _ in activites)
        avant = (datetime.fromisoformat(jours[0]) - timedelta(days=1)).date().isoformat()
        apres = (datetime.fromisoformat(jours[-1]) + timedelta(days=1)).date().isoformat()
        existantes = self.base.lire_activites(uid, avant, apres)
        nouvelles = [(a, serie) for a, serie in activites if not doublon(a, existantes)]
        # Une sortie déjà importée sous le même id (fichier réimporté) reçoit quand même son profil, s'il manquait
        memes = {e.get("id") for e in existantes}
        profils = nouvelles + [(a, serie) for a, serie in activites if a["id"] in memes]
        if nouvelles:
            self.base.ecrire_activites(uid, [a for a, _ in nouvelles])
        ecrits = []
        for a, serie in profils:
            if serie:
                try:
                    self.base.ecrire_serie(uid, a["id"], serie)
                    ecrits.append((a["id"], a["sport"]))
                    if a["id"] in tours:
                        self.base.ecrire_serie(uid, f"{a['id']}.tours", gzip.compress(json.dumps(tours[a["id"]]).encode()))
                except Exception as e:
                    print(f"Profil de {a['id']} : {type(e).__name__} : {e}", flush=True)
        return {"importees": len(nouvelles), "doublons": len(activites) - len(nouvelles), "illisibles": illisibles,
                "profils": ecrits}

    # ---------- Archive en ligne importée pour un compte (administrateurs, tâche de fond) ----------

    PAR_LOT = 40                      # sorties lues avant chaque écriture
    ARCHIVE_MAX = 2 * 1024 ** 3       # 2 Go

    def archive(self, uid: str) -> dict[str, Any]:
        with self._verrou:
            return dict(self._archives.get(uid) or {"en_cours": False})

    def lancer_archive(self, uid: str, lien: str, analyser: Callable[[str, str, str | None], Any] | None = None,
                       zones: Callable[[str], Any] | None = None) -> dict[str, Any]:
        """Télécharge une archive (lien Drive ou https) sur le disque du serveur et l'importe dans le compte, par
        lots, puis analyse au passage chaque sortie de course, de trail et de vélo (analyser) et recalcule les zones."""
        url = lien_telechargement(lien)
        with self._verrou:
            if any(e.get("en_cours") for e in self._archives.values()):
                return {"en_cours": False, "erreur": "Un import d'archive tourne déjà sur le serveur : réessaie plus tard."}
            self._archives[uid] = {"en_cours": True, "message": "Téléchargement…", "debut": time.time(), "lues": 0,
                                   "total": None, "importees": 0, "doublons": 0, "illisibles": 0, "profils": 0,
                                   "analysees": 0}
        threading.Thread(target=self._travailler_archive, args=(uid, url, analyser, zones), daemon=True).start()
        return self.archive(uid)

    def _maj_archive(self, uid: str, **champs: Any) -> None:
        with self._verrou:
            etat = self._archives.setdefault(uid, {})
            for cle, valeur in champs.items():
                etat[cle] = etat.get(cle, 0) + valeur if cle in ("lues", "importees", "doublons", "illisibles", "profils", "analysees") else valeur

    def _reveil(self) -> None:
        """Render endort le service sans requête entrante pendant 15 min : on se réveille soi-même."""
        adresse = (os.environ.get("URL_PUBLIQUE") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
        if adresse and time.time() - self._dernier_reveil > 300:
            self._dernier_reveil = time.time()
            try:
                requests.get(f"{adresse}/sante", timeout=10)
            except requests.RequestException:
                pass

    def _travailler_archive(self, uid: str, url: str, analyser: Callable[[str, str, str | None], Any] | None,
                            zones: Callable[[str], Any] | None) -> None:
        chemin = None
        self._dernier_reveil = time.time()
        try:
            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as f:
                chemin = f.name
                with requests.get(url, stream=True, timeout=60) as r:
                    r.raise_for_status()
                    taille = 0
                    for morceau in r.iter_content(1024 * 1024):
                        taille += len(morceau)
                        if taille > self.ARCHIVE_MAX:
                            raise ValueError("archive de plus de 2 Go")
                        f.write(morceau)
            if not zipfile.is_zipfile(chemin):
                raise ValueError("le lien ne donne pas une archive zip (partage restreint ?)")
            a_analyser: list[tuple[str, str]] = []
            with zipfile.ZipFile(chemin) as archive:
                membres = [m for m in archive.namelist() if est_sortie(m)]
                self._maj_archive(uid, total=len(membres), message="Import des sorties…")
                for i in range(0, len(membres), self.PAR_LOT):
                    self._reveil()
                    lot = membres[i:i + self.PAR_LOT]
                    r = self.importer_sorties(uid, ((m, archive.read(m)) for m in lot))
                    a_analyser += [p for p in r["profils"] if p[1] in ("course", "trail", "velo")]
                    self._maj_archive(uid, lues=len(lot), importees=r["importees"], doublons=r["doublons"],
                                      illisibles=r["illisibles"], profils=len(r["profils"]))
            os.unlink(chemin)
            chemin = None
            if analyser:
                self._maj_archive(uid, message="Analyse par terrain…", a_analyser=len(a_analyser))
                for id_activite, sport in a_analyser:
                    self._reveil()
                    try:
                        analyser(uid, id_activite, "velo" if sport == "velo" else None)
                        self._maj_archive(uid, analysees=1)
                    except Exception as e:
                        print(f"Analyse de {id_activite} : {type(e).__name__} : {e}", flush=True)
            if zones:
                self._maj_archive(uid, message="Calcul des zones…")
                zones(uid)
            self._maj_archive(uid, message="Terminé")
        except Exception as e:
            print(f"Import d'archive : {type(e).__name__} : {e}", flush=True)
            self._maj_archive(uid, message=f"Arrêté sur une erreur : {e}")
        finally:
            if chemin:
                try:
                    os.unlink(chemin)
                except OSError:
                    pass
            self._maj_archive(uid, en_cours=False, fin=time.time())

    async def route(self, request: Request) -> Response:
        origine = request.headers.get("origin", "")
        cors = {"Access-Control-Allow-Origin": origine if origine in self.origines else next(iter(self.origines)),
                "Access-Control-Allow-Headers": "authorization, content-type",
                "Access-Control-Allow-Methods": "POST, OPTIONS", "Vary": "Origin"}
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors)
        if origine not in self.origines:
            return JSONResponse({"erreur": "Origine non autorisée"}, 403, headers=cors)
        jeton = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        uid = await asyncio.to_thread(self.base.utilisateur, jeton)
        if not uid:
            return JSONResponse({"erreur": "Connecte-toi à Cloach"}, 401, headers=cors)
        try:
            corps = await request.json()
            contenu = base64.b64decode(str(corps.get("contenu", "")))
        except (ValueError, json.JSONDecodeError):
            return JSONResponse({"erreur": "Fichier illisible"}, 400, headers=cors)
        if not contenu or len(contenu) > TAILLE_MAX:
            return JSONResponse({"erreur": "Fichier vide ou trop gros (40 Mo au plus)"}, 400, headers=cors)
        try:
            resultat = await asyncio.to_thread(self.importer, uid, str(corps.get("nom") or "sortie.fit"), contenu)
            resultat.pop("profils", None)
        except zipfile.BadZipFile:
            return JSONResponse({"erreur": "Archive zip illisible"}, 400, headers=cors)
        except Exception as e:
            print(f"Import de fichiers : {type(e).__name__} : {e}", flush=True)
            return JSONResponse({"erreur": "Import impossible pour le moment, réessaie plus tard."}, 400, headers=cors)
        return JSONResponse(resultat, headers=cors)
