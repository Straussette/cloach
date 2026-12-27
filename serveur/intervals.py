"""Comptes intervals.icu : le relais pour les montres que Cloach ne lit pas directement (Suunto, Coros, Wahoo…).

L'athlète relie sa montre à intervals.icu (gratuit), puis colle dans Cloach sa clé d'API et son numéro d'athlète
(intervals.icu → Paramètres → Developer Settings). La clé est gardée chiffrée (table intervals_comptes) ; l'API
s'appelle en authentification HTTP Basic (utilisateur « API_KEY », mot de passe = la clé).

Import (`/intervals/importer`, comme les autres sources) : GET /athlete/{id}/activities?oldest=&newest= → table
activites (id `intervals-<id>`, `source` = `intervals`), puis, pour les nouvelles sorties, les mesures point par
point (GET /activity/{id}/streams) gardées au format réduit des détails Garmin : courbe pour Claude et analyse par
terrain comme pour une sortie Garmin.

Écartées : les sorties venues de Strava (l'API d'intervals.icu n'en renvoie qu'une coquille vide, contrat de Strava)
et celles venues de Garmin Connect (les conditions de Garmin interdisent de les faire passer par un tiers non
approuvé ; un utilisateur Garmin branche Garmin directement). Une sortie déjà présente (même famille, début à 3 min
près) est ignorée.

Fonctions de conversion pures, testables sans réseau.
"""

import asyncio
import gzip
import json
import re
from datetime import date, timedelta
from typing import Any

import requests
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from donnees import Supabase
from fichiers import doublon, positions as positions_points
from polar import sport_cloach

API = "https://intervals.icu/api/v1"
SOURCES_ECARTEES = ("STRAVA", "GARMIN")  # coquille vide (Strava) ; données Garmin interdites via un tiers
STREAMS_PAR_IMPORT = 40  # mesures point par point récupérées au plus par import (les plus récentes d'abord)

# Types d'intervals.icu (repris de Strava : Run, TrailRun, Ride, VirtualRide…) → sports de Cloach
TYPES = {
    "trail": ("TrailRun",),
    "course": ("Run", "VirtualRun", "TreadmillRun"),
    "velo": ("Ride", "VirtualRide", "GravelRide", "MountainBikeRide", "EBikeRide", "EMountainBikeRide", "TrackRide"),
    "natation": ("Swim", "OpenWaterSwim"),
    "renfo": ("WeightTraining", "Workout", "Crossfit", "HighIntensityIntervalTraining", "Yoga", "Pilates", "Elliptical",
              "StairStepper", "Rowing", "VirtualRow"),
    "ski_rando": ("BackcountrySki",),
    "tennis": ("Tennis",),
    "padel": ("Padel", "Pickleball", "Squash", "Badminton"),
    "foot": ("Soccer",),
}


def sport_de(type_: str | None) -> str:
    t = str(type_ or "")
    for sport, types in TYPES.items():
        if t in types:
            return sport
    return sport_cloach(t, re.sub(r"(?<!^)(?=[A-Z])", "_", t).upper()) if t else "autre"


def ecartee(a: dict[str, Any]) -> bool:
    source = str(a.get("source") or "").upper()
    return any(s in source for s in SOURCES_ECARTEES) or bool(a.get("_note"))


def _nombre(*valeurs: Any) -> float | None:
    for v in valeurs:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
    return None


def vers_activite(a: dict[str, Any]) -> dict[str, Any] | None:
    """Sortie intervals.icu → ligne de la table activites (None si écartée ou sans date)."""
    debut = str(a.get("start_date_local") or "")
    if not a.get("id") or len(debut) < 10 or ecartee(a):
        return None
    arrondi = lambda x, n=1: round(x, n) if x is not None else None
    distance = _nombre(a.get("distance"), a.get("icu_distance"))
    duree = _nombre(a.get("moving_time"), a.get("elapsed_time"))
    return {
        "id": f"intervals-{a['id']}", "source": "intervals", "jour": debut[:10],
        "debut": debut[:19].replace("T", " "), "sport": sport_de(a.get("type")),
        "type": str(a.get("type") or "")[:60], "nom": str(a.get("name") or a.get("type") or "")[:200],
        "distance_km": arrondi(distance / 1000, 2) if distance else None,
        "duree_min": arrondi(duree / 60) if duree else None,
        "denivele_m": arrondi(_nombre(a.get("total_elevation_gain"), a.get("icu_elevation_gain")), 0),
        "fc_moy": arrondi(_nombre(a.get("average_heartrate"), a.get("icu_average_hr")), 0),
        "fc_max": arrondi(_nombre(a.get("max_heartrate"), a.get("icu_max_hr")), 0),
        # Charge d'intervals.icu (même ordre de grandeur que celle de Garmin, calcul différent)
        "charge": arrondi(_nombre(a.get("icu_training_load"), a.get("training_load"))),
        "te_aerobie": None, "te_anaerobie": None,
        "puissance_moy": arrondi(_nombre(a.get("icu_average_watts"), a.get("average_watts")), 0),
        "puissance_norm": arrondi(_nombre(a.get("icu_weighted_avg_watts"), a.get("weighted_average_watts")), 0),
        "calories": arrondi(_nombre(a.get("calories")), 0),
    }


def vers_details(streams: Any, velo: bool) -> dict[str, Any] | None:
    """Mesures point par point (GET /activity/{id}/streams : [{type, data}], ou {type: data}) → format réduit des
    détails Garmin, lu par terrains.lire_series et courbe.py."""
    if isinstance(streams, list):
        par_type = {s.get("type"): s.get("data") for s in streams if isinstance(s, dict)}
    elif isinstance(streams, dict):
        par_type = streams
    else:
        return None
    temps, dist, alt = par_type.get("time"), par_type.get("distance"), par_type.get("altitude") or par_type.get("fixed_altitude")
    if not (isinstance(temps, list) and isinstance(dist, list) and isinstance(alt, list)):
        return None
    fc, w, cad = par_type.get("heartrate") or [], par_type.get("watts") or [], par_type.get("cadence") or []
    valeur = lambda l, i: l[i] if i < len(l) else None
    points = []
    for i in range(min(len(temps), len(dist), len(alt))):
        if temps[i] is None or dist[i] is None or alt[i] is None:
            continue
        c = valeur(cad, i)
        if c and not velo and c < 120:  # intervals.icu donne la cadence d'une jambe : en pas par minute
            c = c * 2
        points.append([dist[i], alt[i], temps[i], valeur(fc, i), valeur(w, i), c])
    if len(points) <= 10:
        return None
    cles = ["sumDistance", "directElevation", "sumElapsedDuration", "directHeartRate", "directPower",
            "directBikeCadence" if velo else "directRunCadence"]
    return {"metricDescriptors": [{"key": k, "metricsIndex": i} for i, k in enumerate(cles)],
            "activityDetailMetrics": [{"metrics": p} for p in points]}


def vers_positions(streams: Any) -> list[list[float]]:
    """Mesures distance et latlng → [distance, latitude, longitude]. latlng : couples [lat, lon], ou latitudes dans
    `data` et longitudes dans `data2`."""
    par_type = {s.get("type"): s for s in streams if isinstance(s, dict)} if isinstance(streams, list) else {}
    dist, lieu = (par_type.get(k) or {} for k in ("distance", "latlng"))
    lats, lons = lieu.get("data") or [], lieu.get("data2")
    couples = list(zip(lats, lons)) if lons else [c if isinstance(c, (list, tuple)) and len(c) == 2 else (None, None) for c in lats]
    return positions_points([{"dist": d, "lat": la, "lon": lo} for d, (la, lo) in zip(dist.get("data") or [], couples)])


class Intervals:
    def __init__(self, base: Supabase, origines: set[str]) -> None:
        self.base = base
        self.origines = origines

    # ---------- Appels à intervals.icu ----------

    def _compte(self, uid: str) -> dict[str, Any]:
        brut = self.base.lire_jetons_intervals(uid)
        if not brut:
            raise RuntimeError("Aucun compte intervals.icu branché.")
        return json.loads(brut)

    @staticmethod
    def _get(compte: dict[str, Any], chemin: str, **params: Any) -> Any:
        r = requests.get(f"{API}{chemin}", auth=("API_KEY", compte["cle"]), params=params or None, timeout=30)
        if r.status_code in (401, 403):
            raise RuntimeError("intervals.icu refuse la clé : vérifie-la dans intervals.icu (Developer Settings), puis rebranche.")
        if r.status_code == 429:
            raise RuntimeError("intervals.icu limite le nombre de requêtes : réessaie dans quelques minutes.")
        r.raise_for_status()
        return r.json()

    def brancher(self, uid: str, cle: str, athlete: str) -> str:
        athlete = athlete.strip()
        if re.fullmatch(r"\d+", athlete):
            athlete = f"i{athlete}"
        if not re.fullmatch(r"i\d+", athlete) or not re.fullmatch(r"[A-Za-z0-9]{10,100}", cle.strip()):
            raise RuntimeError("Vérifie ta clé d'API et ton numéro d'athlète (de la forme i123456).")
        compte = {"cle": cle.strip(), "athlete": athlete}
        infos = self._get(compte, f"/athlete/{athlete}")
        compte["nom"] = str((infos or {}).get("name") or (infos or {}).get("firstname") or "")[:80]
        self.base.ecrire_jetons_intervals(uid, json.dumps(compte))
        return compte["nom"]

    def positions(self, uid: str, ident: str) -> list[list[float]]:
        """Tracé GPS d'une sortie, demandé à l'ouverture de la carte."""
        return vers_positions(self._get(self._compte(uid), f"/activity/{ident.removeprefix('intervals-')}/streams",
                                        types="distance,latlng"))

    def importer(self, uid: str, debut: date, fin: date) -> int:
        compte = self._compte(uid)
        brutes = self._get(compte, f"/athlete/{compte['athlete']}/activities", oldest=debut.isoformat(), newest=fin.isoformat()) or []
        activites = [a for a in map(vers_activite, brutes) if a and debut.isoformat() <= a["jour"] <= fin.isoformat()]
        if not activites:
            return 0
        existantes = self.base.lire_activites(uid, (debut - timedelta(days=1)).isoformat(), (fin + timedelta(days=1)).isoformat())
        deja = {a.get("id") for a in existantes}
        nouvelles = [a for a in activites if a["id"] in deja or not doublon(a, existantes)]
        if nouvelles:
            self.base.ecrire_activites(uid, nouvelles)
        # Mesures point par point des sorties pas encore copiées (les plus récentes d'abord)
        for a in sorted((a for a in nouvelles if a["id"] not in deja), key=lambda a: a["debut"], reverse=True)[:STREAMS_PAR_IMPORT]:
            try:
                streams = self._get(compte, f"/activity/{a['id'].removeprefix('intervals-')}/streams",
                                    types="time,distance,altitude,heartrate,watts,cadence")
                details = vers_details(streams, a["sport"] == "velo")
                if details:
                    self.base.ecrire_serie(uid, a["id"], gzip.compress(json.dumps(details, separators=(",", ":")).encode()))
            except Exception as e:  # la sortie reste, sans sa courbe
                print(f"intervals.icu (mesures de {a['id']}) : {type(e).__name__} : {e}", flush=True)
        return len(nouvelles)

    # ---------- Route ----------

    async def route(self, request: Request) -> Response:
        origine = request.headers.get("origin", "")
        cors = {"Access-Control-Allow-Origin": origine if origine in self.origines else next(iter(self.origines)),
                "Access-Control-Allow-Headers": "authorization, content-type",
                "Access-Control-Allow-Methods": "POST, OPTIONS", "Vary": "Origin"}
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors)

        def repondre(corps: dict[str, Any], statut: int = 200) -> Response:
            return JSONResponse(corps, statut, headers=cors)

        if origine not in self.origines:
            return repondre({"erreur": "Origine non autorisée"}, 403)
        jeton = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        uid = await asyncio.to_thread(self.base.utilisateur, jeton)
        if not uid:
            return repondre({"erreur": "Connecte-toi à Cloach"}, 401)
        try:
            corps = await request.json()
        except (ValueError, json.JSONDecodeError):
            corps = {}
        action = request.path_params.get("action", "")
        try:
            if action == "brancher":
                nom = await asyncio.to_thread(self.brancher, uid, str(corps.get("cle") or ""), str(corps.get("athlete") or ""))
                return repondre({"connecte": True, "nom": nom})
            if action == "etat":
                brut = await asyncio.to_thread(self.base.lire_jetons_intervals, uid)
                return repondre({"connecte": bool(brut), "nom": json.loads(brut).get("nom", "") if brut else ""})
            if action == "deconnexion":
                await asyncio.to_thread(self.base.supprimer_jetons_intervals, uid)
                return repondre({"connecte": False})
            if action == "importer":
                try:
                    debut = date.fromisoformat(str(corps.get("debut", "")))
                    fin = date.fromisoformat(str(corps.get("fin") or date.today().isoformat()))
                except ValueError:
                    return repondre({"erreur": "Dates attendues au format AAAA-MM-JJ"}, 400)
                if fin < debut or (fin - debut).days > 400:
                    return repondre({"erreur": "Période d'un an au plus"}, 400)
                return repondre({"nombre": await asyncio.to_thread(self.importer, uid, debut, fin)})
        except RuntimeError as e:
            return repondre({"erreur": str(e)}, 400)
        except Exception as e:
            print(f"intervals.icu ({action}) : {type(e).__name__} : {e}", flush=True)
            return repondre({"erreur": "intervals.icu ne répond pas pour le moment, réessaie plus tard."}, 400)
        return repondre({"erreur": "Action inconnue"}, 404)
