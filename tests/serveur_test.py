"""Vérifications du serveur sans réseau : chargement de tous les modules, liste des outils MCP,
modèles des outils, et fonctions pures (garde-fous, cycle, séances types, conversion Garmin, zones).
Lancement : tests/verifier.sh (ou python tests/serveur_test.py avec les dépendances de serveur/)."""

import asyncio
import json
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "serveur"))
# Variables factices : aucun appel réseau n'est fait ici
os.environ.setdefault("CLE_SIGNATURE", "x" * 40)
os.environ.setdefault("SUPABASE_URL", "https://exemple.supabase.co")
os.environ.setdefault("SUPABASE_CLE", "publique")
os.environ.setdefault("SUPABASE_CLE_SECRETE", "secrete")

import cycle  # noqa: E402
import entrainements  # noqa: E402
import garde_fous  # noqa: E402
import methode  # noqa: E402
import polar  # noqa: E402
import serveur  # noqa: E402
import zones  # noqa: E402

ECHECS: list[str] = []


def verifier(nom: str, condition: bool) -> None:
    if not condition:
        ECHECS.append(nom)


AJD = date(2026, 11, 23)  # un lundi


def seance(jour: date, duree: int, intensite: str, sport: str = "course") -> dict:
    return {"jour": jour.isoformat(), "duree": duree, "intensite": intensite, "sport": sport}


# ---------- Outils MCP ----------
outils = {t.name: t for t in asyncio.run(serveur.mcp.list_tools())}
for nom in ("contexte_du_jour", "enregistrer_plan", "avis_seance", "avis_du_jour", "calendrier", "ajouter_evenement",
            "supprimer_evenement", "enregistrer_cycle", "noter_memoire", "methode", "seances_types", "courbe_activite",
            "structurer_seance", "envoyer_seance_garmin", "mes_zones", "importer_archive", "importer_polar"):
    verifier(f"outil {nom} présent", nom in outils)
verifier("toutes les descriptions d'outils sont remplies", all(t.description for t in outils.values()))
verifier("consignes du coach non vides", len(serveur.CONSIGNES) > 1000)
# Chaque outil utile au coaching est cité dans les consignes : sinon Claude ne pense pas à l'appeler (un bilan
# disait ne pas avoir le détail d'une séance faute d'avoir appelé courbe_activite). Exceptions : lectures Garmin
# brutes que contexte_du_jour, historique et forme_du_jour résument déjà, et outils d'administration.
SANS_CONSIGNE = {"activites_recentes", "activites_par_dates", "detail_activite", "resume_journee", "stress",
                 "frequence_cardiaque", "analyser_historique", "importer_polar", "importer_archive", "trace_activite"}
oublies = sorted(n for n in outils if n not in SANS_CONSIGNE and n not in serveur.CONSIGNES)
verifier(f"chaque outil utile est cité dans les consignes (oubliés : {', '.join(oublies) or 'aucun'})", not oublies)

# ---------- Garde-fous ----------
plan = [{"debut": (AJD + timedelta(days=7 * k)).isoformat(),
         "seances": [seance(AJD + timedelta(days=7 * k + 1), 60, "soutenu"), seance(AJD + timedelta(days=7 * k + 3), 60, "facile"),
                     seance(AJD + timedelta(days=7 * k + 6), 90, "facile")]} for k in range(3)]
reelles = [{"jour": (AJD - timedelta(days=d)).isoformat(), "duree_min": 50} for d in range(1, 29) if d % 2]
verifier("plan raisonnable : aucun avertissement", garde_fous.verifier(plan, reelles, {}, AJD, []) == [])
dur = [{"debut": AJD.isoformat(), "seances": [seance(AJD, 60, "soutenu"), seance(AJD + timedelta(days=1), 60, "tres-soutenu")]}]
verifier("deux séances dures collées signalées", any("deux jours de suite" in a for a in garde_fous.verifier(dur, reelles, {}, AJD, [])))
gros = [{"debut": AJD.isoformat(), "seances": [seance(AJD + timedelta(days=i), 120, "facile") for i in range(7)]}]
verifier("hausse brusque du volume signalée", any("hausse" in a for a in garde_fous.verifier(gros, reelles, {}, AJD, [])))
evts = [{"nom": "Cross", "date": (AJD + timedelta(days=6)).isoformat(), "type": "C"},
        {"nom": "Semi", "date": (AJD + timedelta(days=13)).isoformat(), "type": "B"},
        {"nom": "Vacances", "date": (AJD + timedelta(days=17)).isoformat(), "fin": (AJD + timedelta(days=20)).isoformat(), "type": "indispo"}]
plan_evts = [{"debut": AJD.isoformat(), "seances": [seance(AJD + timedelta(days=5), 60, "soutenu")]},
             {"debut": (AJD + timedelta(days=7)).isoformat(), "seances": [seance(AJD + timedelta(days=11), 60, "soutenu")]},
             {"debut": (AJD + timedelta(days=14)).isoformat(), "seances": [seance(AJD + timedelta(days=18), 60, "facile")]}]
alertes = garde_fous.verifier(plan_evts, reelles, {}, AJD, evts)
verifier("course C : séance dure la veille signalée", any("Cross" in a for a in alertes))
verifier("course B : séance dure dans les 3 jours avant signalée", any("Semi" in a for a in alertes))
verifier("indisponibilité : séance prévue signalée", any("Vacances" in a for a in alertes))
verifier("objectif du profil sans calendrier : traité comme course A",
         isinstance(garde_fous.verifier(plan, reelles, {"dateObjectif": (AJD + timedelta(days=10)).isoformat()}, AJD), list))

# ---------- Calendrier (serveur) ----------
etat = {"profil": {"objectif": "Trail", "dateObjectif": "2027-05-08"}, "evenements": evts}
liste = serveur._evenements(etat)
verifier("objectif du profil ajouté comme course A", liste[-1]["type"] == "A" and liste[-1]["id"] == "profil")
liste_c = serveur._evenements({**etat, "cycle": {"objectif": {"nom": "40 Bosses", "date": "2026-12-12"}}})
verifier("objectif du cycle compté comme course A", any(e.get("id") == "cycle" and e.get("type") == "A" and e.get("date") == "2026-12-12" for e in liste_c))
verifier("calendrier trié par date", [e["date"] for e in liste] == sorted(e["date"] for e in liste))

# ---------- Cycle ----------
for semaines in (2, 6, 12, 30):
    phases = cycle.proposer(AJD + timedelta(weeks=semaines), AJD)
    verifier(f"cycle de {semaines} semaines : phases contiguës",
             all(date.fromisoformat(b["debut"]) == date.fromisoformat(a["fin"]) + timedelta(days=1) for a, b in zip(phases, phases[1:])))
    verifier(f"cycle de {semaines} semaines : finit par affûtage puis récupération", [p["nom"] for p in phases[-2:]] == ["affutage", "recuperation"])
c = {"objectif": {"date": (AJD + timedelta(weeks=12)).isoformat()}, "phases": cycle.proposer(AJD + timedelta(weeks=12), AJD)}
verifier("phase du jour trouvée", (cycle.phase_du(c, AJD) or {}).get("nom") == "foncier")

# ---------- Méthode et séances types : toutes convertibles pour Garmin ----------
verifier("méthode générale disponible", bool(methode.methode("general")))
types = methode.seances_types()
verifier("bibliothèque de séances non vide", len(types) >= 10)
for s in types:
    if s.get("etapes") and s.get("sport") in ("course", "trail", "velo"):
        try:
            entrainements.vers_garmin({**s, "titre": s.get("nom", "Séance"), "duree": s.get("duree", 60)}, ftp=250)
        except Exception as exc:  # noqa: BLE001
            ECHECS.append(f"séance type « {s.get('nom')} » non convertible pour Garmin : {exc}")
    if s.get("etapes"):
        try:
            serveur.Etape.model_validate(s["etapes"][0])
            [serveur.Etape.model_validate(e) for e in s["etapes"]]
        except Exception as exc:  # noqa: BLE001
            ECHECS.append(f"séance type « {s.get('nom')} » refusée par le modèle Etape : {exc}")

# ---------- Conversion Garmin : enchaînement et musculation ----------
tri = {"titre": "Enchaînement", "sport": "triathlon", "etapes": [
    {"type": "effort", "duree_s": 3600, "sport": "velo", "cible": {"type": "ftp", "min": 70, "max": 80}},
    {"type": "effort", "duree_s": 1200, "sport": "course", "cible": {"type": "zone_fc", "zone": 3}}]}
garmins, _ = entrainements.vers_garmin_tous(tri, ftp=250)
verifier("enchaînement vélo + course : deux entraînements Garmin", len(garmins) == 2)
muscu = entrainements.etapes_musculation([{"nom": "Squat", "series": 3, "repetitions": "8-10", "repos_s": 60}])
verifier("séance de renfo convertie", bool(muscu))

# ---------- Bibliothèque garminconnect : les méthodes appelées par le serveur existent toujours ----------
# (vérifie d'office les PR de Dependabot qui changent sa version)
import glob  # noqa: E402
import json
import re  # noqa: E402

import garminconnect  # noqa: E402

DOSSIER = os.path.join(os.path.dirname(__file__), "..", "serveur")
methodes = {"login", "resume_login", "get_full_name"}
for fichier in glob.glob(os.path.join(DOSSIER, "*.py")):
    methodes |= set(re.findall(r'"((?:get|upload|update|delete|schedule|download)_[a-z_0-9]+)"', open(fichier).read()))
for m in sorted(methodes):
    verifier(f"garminconnect.Garmin.{m} existe", hasattr(garminconnect.Garmin, m))
client = getattr(garminconnect.Garmin("a@b.c", "x"), "client", None)
verifier("garminconnect : client.dumps() existe (sauvegarde de la session)", hasattr(client, "dumps"))

# ---------- Polar : conversion des sorties ----------
verifier("Polar : durée ISO 8601", polar.secondes("PT1H2M3.5S") == 3723.5 and polar.secondes("PT45M") == 2700)
verifier("Polar : durée vide", polar.secondes("") is None)
for sport, detail, attendu in (("RUNNING", "TRAIL_RUNNING", "trail"), ("RUNNING", "RUNNING", "course"),
                               ("RUNNING", "TREADMILL_RUNNING", "course"), ("CYCLING", "ROAD_BIKING", "velo"),
                               ("CYCLING", "INDOOR_CYCLING", "velo"), ("OTHER", "POOL_SWIMMING", "natation"),
                               ("OTHER", "TRIATHLON", "triathlon"), ("OTHER", "STRENGTH_TRAINING", "renfo"),
                               ("OTHER", "TENNIS", "tennis"), ("OTHER", "SOCCER", "foot"),
                               ("OTHER", "AMERICAN_FOOTBALL", "autre"), ("OTHER", "BACKCOUNTRY_SKIING", "ski_rando"),
                               ("OTHER", None, "autre")):
    verifier(f"Polar : {detail} → {attendu}", polar.sport_cloach(sport, detail) == attendu)
sortie = polar.vers_activite({"id": "abc", "start-time": "2026-11-20T07:15:00", "duration": "PT1H5M", "distance": 12345.0,
                              "heart-rate": {"average": 142, "maximum": 171}, "training-load": 96.4, "calories": 812,
                              "sport": "RUNNING", "detailed-sport-info": "TRAIL_RUNNING"})
verifier("Polar : sortie convertie", sortie and sortie["id"] == "polar-abc" and sortie["source"] == "polar"
         and sortie["jour"] == "2026-11-20" and sortie["sport"] == "trail" and sortie["distance_km"] == 12.35
         and sortie["duree_min"] == 65.0 and sortie["fc_moy"] == 142 and sortie["charge"] == 96.4)
_souligne = polar.vers_activite({"id": 7, "start_time": "2026-12-01T18:00:00", "duration": "PT1H", "distance": 11270,
                                 "sport": "RUNNING", "detailed_sport_info": "TRAIL_RUNNING",
                                 "heart_rate": {"average": 150, "maximum": 175}, "training_load_pro": {"cardio_load": 88.2}})
verifier("Polar : champs à soulignés lus (sport détaillé, FC, charge cardio)", _souligne and _souligne["sport"] == "trail"
         and _souligne["fc_moy"] == 150 and _souligne["charge"] == 88.2 and _souligne["jour"] == "2026-12-01")
verifier("Polar : sortie sans date ignorée", polar.vers_activite({"id": "x"}) is None)
verifier("Polar : colonnes de Strava, sauf le dénivelé (jamais écrasé par un réimport)", sortie and set(sortie) | {"denivele_m"}
         == set(__import__("strava").vers_activite({"id": 1, "start_date_local": "2026-11-20T07:15:00Z", "sport_type": "Run"})))
# Import Polar : liste vide → flux par transactions (réponses simulées dans la forme d'AccessLink), bilan gardé
class _ReponsePolar:
    def __init__(self, statut, corps=None):
        self.status_code, self._corps = statut, corps
        self.ok = statut < 400
        self.content = b"" if corps is None else b"x"
    def json(self):
        return self._corps
    def raise_for_status(self):
        if not self.ok:
            raise polar.requests.HTTPError(str(self.status_code))
class _BasePolar:
    ecrites, bilan = [], None
    def lire_jetons_polar(self, uid):
        return json.dumps({"access_token": "t", "polar_id": "42", "nom": "S"})
    def ecrire_activites(self, uid, lignes):
        self.ecrites = lignes
    def lire_activites(self, uid, debut=None, fin=None):
        return self.ecrites
    def noter_import_polar(self, uid, bilan):
        self.bilan = bilan
    series, completees = {}, {}
    def lire_serie(self, uid, ident):
        return self.series.get(ident)
    def ecrire_serie(self, uid, ident, contenu):
        self.series[ident] = contenu
    def completer_activite(self, uid, ident, champs):
        self.completees[ident] = champs
_T = polar.API + "/users/42/exercise-transactions/7"
_appels = []
import gzip  # noqa: E402
from pathlib import Path  # noqa: E402
_FIT = (Path(__file__).parent / "fichiers" / "course.fit").read_bytes()
def _faux_request(methode, url, **_):
    _appels.append((methode, url))
    if url.endswith("/fit"):
        r = _ReponsePolar(200 if url.endswith("/1/fit") else 404)
        r.content = _FIT if url.endswith("/1/fit") else b""
        return r
    if url == polar.API + "/exercises":
        return _ReponsePolar(200, [])
    if methode == "POST":
        return _ReponsePolar(201, {"transaction-id": 7, "resource-uri": _T})
    if methode == "GET" and url == _T:
        return _ReponsePolar(200, {"exercises": [_T + "/exercises/1", _T + "/exercises/2"]})
    if methode == "GET":
        n = url[-1]
        return _ReponsePolar(200, {"id": n, "start-time": "2026-11-30T18:00:00" if n == "1" else "2026-09-01T08:00:00",
                                   "duration": "PT45M", "sport": "OTHER", "detailed-sport-info": "POOL_SWIMMING"})
    return _ReponsePolar(200, None)
_vrai_request, polar.requests.request = polar.requests.request, _faux_request
try:
    _base = _BasePolar()
    _p = polar.Polars.__new__(polar.Polars)
    _p.base = _base
    from datetime import date as _date
    _bilan = _p.importer("u", _date(2026, 11, 5), _date(2026, 12, 5))
finally:
    polar.requests.request = _vrai_request
verifier("Polar : liste vide → transactions lues et validées", ("PUT", _T) in _appels and _bilan["transaction"] == 201)
verifier("Polar : bilan (reçues, gardées, hors période)", _bilan["recues"] == 2 and _bilan["gardees"] == 1
         and _bilan["hors_periode"] == 1 and _base.bilan is _bilan)
verifier("Polar : natation importée", [a["sport"] for a in _base.ecrites] == ["natation"])
verifier("Polar : profil détaillé tiré du fichier FIT de la sortie", _bilan.get("profils") == 1 and "polar-1" in _base.series
         and json.loads(gzip.decompress(_base.series["polar-1"]))["activityDetailMetrics"])
_base.completees.clear()
polar.requests.request = _faux_request
try:
    _bilan2 = _p.importer("u", _date(2026, 11, 5), _date(2026, 12, 5))
    _bilan3 = _p.importer("u", _date(2026, 11, 5), _date(2026, 12, 5))
finally:
    polar.requests.request = _vrai_request
verifier("Polar : un réimport n'efface pas le dénivelé, et le reprend du fichier s'il manque",
         "denivele_m" not in _base.ecrites[0] and (_base.completees.get("polar-1") or {}).get("denivele_m", 0) > 0
         and _bilan2.get("profils") == 1 and _bilan3.get("profils") == 0)
verifier("Polar : routes /polar/* déclarées", any("/polar/" in getattr(r, "path", "") for r in serveur.mcp._custom_starlette_routes)
         if hasattr(serveur.mcp, "_custom_starlette_routes") else True)

# ---------- Résultats d'outils : des constats, jamais d'ordre adressé à Claude ----------
# Claude prend un ordre glissé dans un résultat d'outil pour une tentative de manipulation (cas de l'avis de séance
# de Jérôme, 27/11 : « appelle mes_zones, puis reprends cette courbe »). Les ordres vont dans CONSIGNES.
import ast  # noqa: E402

ORDRES = re.compile(r"\b(appelle|rappelle|reprends|réenregistre|structure-les|détaille-les|construis-le|demande-le|"
                    r"enregistre-le|enregistre-la|note avec|utilise l'outil|corrige le plan)\b", re.IGNORECASE)


def chaines_renvoyees(fichier: str) -> list[tuple[int, str]]:
    """Chaînes du code, hors docstrings, consignes, prompts et descriptions de champs (lus comme instructions)."""
    arbre = ast.parse(open(fichier).read())
    exclues: set[int] = set()
    for n in ast.walk(arbre):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)) and n.body \
                and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant):
            exclues.add(id(n.body[0].value))
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("CONSIGNES", "METHODE") for t in n.targets):
            exclues |= {id(x) for x in ast.walk(n)}
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and any("prompt" in ast.unparse(d) for d in n.decorator_list):
            exclues |= {id(x) for x in ast.walk(n)}
        if isinstance(n, ast.keyword) and n.arg in ("description", "message"):
            exclues |= {id(x) for x in ast.walk(n.value)}
    return [(n.lineno, n.value) for n in ast.walk(arbre)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in exclues and ORDRES.search(n.value)]


for nom in ("serveur.py", "garmin.py", "courbe.py", "zones.py", "puissance.py", "polar.py", "strava.py"):
    for ligne, texte in chaines_renvoyees(os.path.join(DOSSIER, nom)):
        ECHECS.append(f"ordre adressé à Claude dans un résultat d'outil ({nom}:{ligne}) : « {texte[:80]} »")

# ---------- Situation d'une sortie (avis du coach en contexte, pas isolément) ----------
acts = [{"id": str(100 + d), "jour": (AJD - timedelta(days=d)).isoformat(), "sport": "course", "duree_min": 60,
         "distance_km": 10, "denivele_m": 100} for d in range(0, 40, 2)]
etat_s = {"profil": {"objectif": "Trail 72", "dateObjectif": (AJD + timedelta(weeks=20)).isoformat()},
          "cycle": {"objectif": {"date": (AJD + timedelta(weeks=20)).isoformat()}, "phases": cycle.proposer(AJD + timedelta(weeks=20), AJD - timedelta(days=7))},
          "evenements": [{"id": "b", "nom": "Semi", "date": (AJD + timedelta(days=10)).isoformat(), "type": "B"}],
          "memoire": [{"texte": "Gêne au mollet"}], "commentaires": {"100": {"ressenti": 3, "notes": "Jambes lourdes"}},
          "plan": {"semaines": [{"debut": AJD.isoformat(), "seances": [
              {"id": "s1", "jour": AJD.isoformat(), "sport": "course", "titre": "Footing", "intensite": "facile", "activite": "100"},
              {"id": "s2", "jour": (AJD + timedelta(days=2)).isoformat(), "sport": "course", "titre": "Seuil", "intensite": "soutenu"}]}]}}
sit = serveur.situation_seance(etat_s, acts, "100")
verifier("situation : objectif et semaines restantes", (sit.get("objectif") or {}).get("nom") == "Trail 72" and sit["objectif"]["semaines_restantes"] == 20)
verifier("situation : phase du cycle", bool(sit.get("phase_du_cycle")))
verifier("situation : séance prévue retrouvée", (sit.get("seance_prevue") or {}).get("titre") == "Footing")
verifier("situation : ressenti de l'athlète", (sit.get("ressenti_athlete") or {}).get("notes") == "Jambes lourdes")
verifier("situation : 5 semaines de volume, la dernière celle de la sortie",
         len(sit.get("volume_par_semaine", [])) == 5 and sit["volume_par_semaine"][-1]["celle_de_la_sortie"]
         and sit["volume_par_semaine"][0]["heures"] > 0)
verifier("situation : séances suivantes", [s["titre"] for s in sit.get("seances_suivantes", [])] == ["Seuil"])
verifier("situation : calendrier proche (course B)", any(e.get("nom") == "Semi" for e in sit.get("calendrier_proche", [])))
verifier("situation : mémoire du coach", sit.get("memoire_coach") == ["Gêne au mollet"])
verifier("situation : sortie inconnue → vide", serveur.situation_seance(etat_s, acts, "999") == {})

# ---------- Courbe : les efforts courts gardent leur vraie FC (pas écrasés par la moyenne par minute) ----------
import courbe  # noqa: E402

T = [i * 1.3 for i in range(int(1800 / 1.3))]


def fc_cotes(t: float) -> float:
    for k in range(6):  # 6 côtes de 45 s, de 140 à 160 bpm, toutes les 3 min
        d = 600 + k * 180
        if d <= t < d + 45:
            return 140 + 20 * (t - d) / 45
        if d + 45 <= t < d + 90:
            return 160 - 20 * (t - d - 45) / 45
    return 140


serie = {"temps": T, "fc": [fc_cotes(t) + (1 if int(t) % 2 else -1) for t in T], "dist": [t * 3 for t in T],
         "alt": [200.0] * len(T), "puissance": [None] * len(T)}
res = courbe.resumer(serie, False)
verifier("courbe : FC max par tranche (≥ 159)", max(p["fc_max"] for p in res["courbe"]) >= 159)
verifier("courbe : 6 efforts repérés", len(res["efforts"]) == 6)
verifier("courbe : pics à leur vraie valeur (≥ 159)", all(e["fc_pic"] >= 159 for e in res["efforts"]))
verifier("courbe : durée de montée de FC proche de 45 s", all(30 <= e["montee_fc_s"] <= 60 for e in res["efforts"]))
plat = courbe.resumer({**serie, "fc": [140 + (1 if int(t) % 2 else -1) for t in T]}, False)
verifier("courbe : aucun effort sur une FC stable", plat["efforts"] == [])

# Lignes droites : 10 min de footing puis 6 × 22 s (mise en vitesse de 4 s, 15 s à 5,5 m/s, relâchement de 3 s),
# 90 s de marche entre chaque : repérées à la vitesse (la FC bouge à peine), phase stable sans la mise en vitesse.
def ld_vitesse(t: float) -> tuple[float, float, float]:
    if t < 600:
        return 3.0, 170, 250
    k, r = divmod(t - 600, 112)
    if k >= 6 or r >= 22:
        return 1.4, 110, 320
    if r < 4:
        return 1.4 + (5.5 - 1.4) * r / 4, 150 + 40 * r / 4, 230
    if r < 19:
        return 5.5, 190, 190
    return 5.5 - (5.5 - 1.4) * (r - 19) / 3, 160, 230

TL = [float(i) for i in range(600 + 6 * 112 + 60)]
dist, d = [], 0.0
for t in TL:
    d += ld_vitesse(t)[0]
    dist.append(d)
serie_ld = {"temps": TL, "dist": dist, "alt": [50.0] * len(TL), "fc": [135.0 + (3 if 600 <= t else 0) for t in TL],
            "puissance": [None] * len(TL), "cadence": [ld_vitesse(t)[1] for t in TL], "contact": [ld_vitesse(t)[2] for t in TL],
            "ratio_vertical": [7.5] * len(TL)}
res_ld = courbe.resumer(serie_ld, False)
blocs = res_ld["blocs_rapides"]
verifier("courbe : 6 lignes droites repérées à la vitesse", len(blocs) == 6)
verifier("courbe : phase stable des lignes droites à 3:02/km, 190 pas/min, 190 ms",
         all(b["stable"]["allure"] in ("3:01", "3:02", "3:03") and b["stable"]["cadence"] == 190 and b["stable"]["contact_ms"] == 190
             for b in blocs))
verifier("courbe : foulée de la phase stable (5,5 m/s à 190 pas/min ≈ 1,74 m)",
         all(1.70 <= b["stable"]["foulee_m"] <= 1.78 for b in blocs))
verifier("courbe : cadence et temps de contact par minute, finesse des données",
         res_ld["courbe"][0].get("cadence") == 170 and res_ld["courbe"][0].get("contact_ms") == 250 and res_ld["mesure_toutes_les_s"] == 1.0)
verifier("courbe : pas de bloc rapide sur un footing régulier", courbe.blocs_rapides({**serie_ld, "dist": [t * 3.0 for t in TL]}) == [])
z = courbe.zoom(serie_ld, 10, 12)
verifier("courbe : zoom point par point sur 2 min", 100 <= len(z["points"]) <= 121 and z["pas_s"] == 1.0
         and max(p.get("cadence") or 0 for p in z["points"]) == 190)
z_long = courbe.zoom(serie_ld, 0, 25)
verifier("courbe : zoom long ramené à 400 points au plus", len(z_long["points"]) <= 400 and z_long["pas_s"] > 1)

# ---------- Tracé GPS d'une sortie ----------
import trace_gps  # noqa: E402
poly = {"geoPolylineDTO": {"polyline": [{"lat": 45.2344 + i * 0.00001, "lon": 2.0817, "altitude": 540.0 + i * 0.1} for i in range(2000)]}}
pts = trace_gps.points_de(poly)
verifier("tracé : points lus dans geoPolylineDTO", len(pts) == 2000 and pts[0][:2] == (45.2344, 2.0817))
res = trace_gps.resumer(pts, 10)
verifier("tracé : distance juste (~2,2 km)", abs(res["distance_km"] - 2.22) < 0.05)
verifier("tracé : un point tous les 10 m environ", 200 <= res["nombre"] <= 240 and res["points"][-1][0] == round(pts[-1][0], 6))
mesures = {"metricDescriptors": [{"key": "directLatitude", "metricsIndex": 0}, {"key": "directLongitude", "metricsIndex": 1},
                                 {"key": "directElevation", "metricsIndex": 2}],
           "activityDetailMetrics": [{"metrics": [45.0, 2.0, 500.0]}, {"metrics": [None, None, 501.0]}, {"metrics": [45.001, 2.0, 502.0]}]}
verifier("tracé : à défaut, mesures directLatitude / directLongitude", trace_gps.points_de(mesures) == [(45.0, 2.0, 500.0), (45.001, 2.0, 502.0)])
verifier("tracé : sans GPS, indisponible", "indisponible" in trace_gps.resumer(trace_gps.points_de({}), 10))
verifier("tracé : 5 000 points au plus", len(trace_gps.alleger(pts * 10, 0.1)) <= trace_gps.POINTS_MAX)
g = trace_gps.gpx(pts[:3], "Boucle <test>")
verifier("tracé : GPX valide", g.startswith("<?xml") and g.count("<trkpt") == 3 and "Boucle &lt;test&gt;" in g and "<ele>540.0</ele>" in g)

# ---------- Carte d'une sortie et place des meilleurs efforts en montée ----------
import carte  # noqa: E402
import terrains as _ter  # noqa: E402


def _sortie(gps: bool = True) -> dict:
    """1 km plat, 2 km à +10 % (plus vite du km 1,5 au km 2,4), 1 km plat ; un point par seconde."""
    d, alt, lignes = 0.0, 500.0, []
    t = 0
    while d < 4000:
        monte = 1000 <= d < 3000
        v = 3.0 if monte and 1500 <= d < 2400 else 2.0 if monte else 3.5
        lignes.append({"metrics": [d, alt, t, 300 if v == 3.0 else 200, 165 if v == 3.0 else 140] + ([45.0 + d / 111195, 6.0] if gps else [])})
        d, alt, t = d + v, alt + (v / 10 if monte else 0), t + 1
    cles = ["sumDistance", "directElevation", "sumElapsedDuration", "directPower", "directHeartRate"] + (["directLatitude", "directLongitude"] if gps else [])
    return {"metricDescriptors": [{"key": k, "metricsIndex": i} for i, k in enumerate(cles)], "activityDetailMetrics": lignes}


sortie = _sortie()
trace = carte.positions(sortie)
vue = carte.construire(sortie, trace, "trail")
verifier("carte : au plus 700 points, du départ à l'arrivée", 300 < len(vue["points"]) <= carte.POINTS_CARTE and vue["points"][0][0] == 0 and vue["points"][-1][0] == vue["distance_m"])
verifier("carte : position alignée sur la distance", vue["gps"] and all(abs(p[2] - (45.0 + p[0] / 111195)) < 1e-4 for p in vue["points"]))
e300 = vue["efforts"]["vam"]["300"]
verifier("carte : effort de 5 min placé sur la partie rapide", 1450 <= e300["de_m"] and e300["a_m"] <= 2450 and e300["puissance"] == 300 and e300["fc"] == 165)
records = _ter.analyser(sortie, "course")["efforts"]["montee"]
verifier("carte : mêmes valeurs que les records", all(abs(vue["efforts"]["vam"][d]["vam"] - m["vam"]) <= 1 for d, m in records.items())
         and all(abs(60 / vue["efforts"]["vap"][d]["vap_min_km"] - m["vitesse_vap"] * 3.6) < 0.1 for d, m in records.items()))
verifier("carte : pas de VAP à vélo ni à ski", "vap" not in carte.construire(sortie, trace, "velo")["efforts"] and "vap" not in carte.construire(sortie, trace, "ski_rando")["efforts"])
verifier("carte : allure et puissance placées aussi, mêmes valeurs que les records", all(abs(vue["efforts"][m][d][m] - r[m]) <= 1e-3 * r[m] + 0.001 for d, r in records.items() for m in ("vitesse", "puissance")))
sans = carte.construire(_sortie(False), carte.positions(_sortie(False)), "trail")
verifier("carte : sans GPS, le profil seul", not sans["gps"] and sans["points"][5][2] is None and sans["efforts"]["vam"])
verifier("carte : sans profil, indisponible", "indisponible" in carte.construire({}, [], "trail"))
poly_c = {**_sortie(False), "geoPolylineDTO": {"polyline": [{"lat": 45 + i / 1000, "lon": 6} for i in range(37)]}}
verifier("carte : à défaut, tracé ramené à la distance de la montre", abs(carte.positions(poly_c)[-1][0] - 4000) < 5)


def _cote_repetee(gain: float, n: int) -> dict:
    """n côtes à 8 % de `gain` mètres, redescendues, avec 200 m de plat entre elles ; un point par seconde."""
    d, alt, t, lignes = 0.0, 100.0, 0, []
    for _ in range(n):
        for pente, longueur, v in ((0, 200, 3.0), (0.08, gain / 0.08, 3.0), (-0.08, gain / 0.08, 3.0)):
            for _ in range(round(longueur / v)):
                lignes.append({"metrics": [d, alt, t, 300 if pente > 0 else 200, 160]})
                d, alt, t = d + v, alt + v * pente, t + 1
    cles = ["sumDistance", "directElevation", "sumElapsedDuration", "directPower", "directHeartRate"]
    return {"metricDescriptors": [{"key": k, "metricsIndex": i} for i, k in enumerate(cles)], "activityDetailMetrics": lignes}


b_40 = carte.construire(_cote_repetee(40, 5), [], "trail")["blocs"]
verifier("blocs : 5 côtes répétées, une par une", b_40["source"] == "relief" and len(b_40["liste"]) == 5
         and all(abs(b["duree_s"] - 167) < 12 and abs(b["denivele_m"] - 40) <= 3 and abs(b["vam"] - 864) < 15 and b["vap_min_km"] < 5.55 for b in b_40["liste"]))
verifier("blocs : profil de chaque côte, du pied au sommet", all(2 < len(b["profil"]) <= carte.POINTS_BLOC and b["profil"][-1][1] - b["profil"][0][1] > 35 for b in b_40["liste"]))
verifier("blocs : côtes courtes répétées reconnues", len(carte.construire(_cote_repetee(12, 6), [], "course")["blocs"]["liste"]) == 6)
verifier("blocs : deux petites bosses ne font pas une séance de côtes", carte.construire(_cote_repetee(12, 2), [], "course")["blocs"]["liste"] == [])
_tour = lambda type_, m, etape=None: {"intensityType": type_, "distance": m, "wktStepIndex": etape}
_seance = {"lapDTOs": [_tour("WARMUP", 500, 0), _tour("ACTIVE", 300, 1), _tour("RECOVERY", 100, 2), _tour("ACTIVE", 300, 1), _tour("ACTIVE", 200, 1), _tour("RECOVERY", 100, 2), _tour("COOLDOWN", 500, 4)]}
verifier("tours : blocs d'effort, tour automatique recollé", carte.tours_effort(_seance) == [[500, 800], [900, 1400]])
_vraie = [("WARMUP", 2505, 900, 0)] + [("ACTIVE", 80, 20, 1), ("RECOVERY", 90, 40, 2)] * 3 + [("ACTIVE", 550, 150, 4), ("RECOVERY", 450, 170, 5)] * 6 + [("COOLDOWN", 1000, 340, 7)]
_blocs = carte.tours_effort({"lapDTOs": [{"intensityType": i, "distance": d, "duration": t, "wktStepIndex": e} for i, d, t, e in _vraie]})
verifier("tours : 6 blocs, sans les 3 accélérations d'échauffement", len(_blocs) == 6 and _blocs[0] == [3015, 3565])
verifier("tours : une sortie libre n'a pas de blocs", carte.tours_effort({"lapDTOs": [_tour("ACTIVE", 1000), _tour("ACTIVE", 1000)]}) == [] and carte.tours_effort({}) == [])
b_m = carte.construire(sortie, trace, "trail", [[1000, 1500], [2000, 2400]])["blocs"]
verifier("blocs : ceux de la montre priment", b_m["source"] == "montre" and [round(b["de_m"], -1) for b in b_m["liste"]] == [1000, 2000] and b_m["liste"][1]["puissance"] >= 299)


# Les mêmes blocs pour Claude (courbe_activite), quelle que soit la montre
def _avec_cadence(details, cle="directRunCadence"):
    n = len(details["metricDescriptors"])
    return {"metricDescriptors": [*details["metricDescriptors"], {"key": cle, "metricsIndex": n}],
            "activityDetailMetrics": [{"metrics": [*p["metrics"], 170 if "Run" in cle else 85]} for p in details["activityDetailMetrics"]]}


bc = carte.blocs_coach(_cote_repetee(40, 5), False, True)
verifier("coach : 5 bosses chiffrées, récupération et tiers", bc["nombre"] == 5 and len(bc["liste"]) == 5
         and all(abs(b["vam"] - 864) < 15 and b["allure"] == "5:33" and b["vap"].startswith("4:") and b["fc_depart"] == 160
                 and len(b["par_tiers"]["vam"]) == 3 for b in bc["liste"])
         and 200 < bc["liste"][0]["recuperation_s"] < 260 and "recuperation_s" not in bc["liste"][-1])
verifier("coach : évolution du premier au dernier", abs(bc["premier_au_dernier"]["vam_pct"]) < 2 and bc["premier_au_dernier"]["fc_bpm"] == 0)
bv = carte.blocs_coach(_cote_repetee(40, 5), True, False)
verifier("coach : à vélo, vitesse et watts, sans VAP", bv["liste"][0]["vitesse_kmh"] == 10.8 and bv["liste"][0]["puissance"] >= 295 and "vap" not in bv["liste"][0])
# Approche longue et douce qui enchaîne sur la 1re côte (une seule montée), puis 4 côtes : l'évolution se lit sur ces 4
_app = _cote_repetee(40, 5)
_dec = [[i * 3.0, 100 + i * 0.12, i, 250, 150] for i in range(500)]
for _q in _app["activityDetailMetrics"]:
    _dec.append([_q["metrics"][0] + 1500, _q["metrics"][1] + 60, _q["metrics"][2] + 500, *_q["metrics"][3:]])
ba = carte.blocs_coach({**_app, "activityDetailMetrics": [{"metrics": m} for m in _dec]}, False, True)
verifier("coach : montée d'approche laissée hors de la comparaison", ba["nombre"] == 5 and ba["premier_au_dernier"]["blocs_compares"] == [2, 3, 4, 5])
verifier("coach : pas de bosse, rien à dire", carte.blocs_coach(_cote_repetee(12, 2), False, True) is None)
bp = carte.blocs_coach(sortie, False, True, [[0, 300], [400, 700]])
verifier("coach : fraction sur le plat, allure par tiers et pas de VAM", "vam" not in bp["liste"][0] and len(bp["liste"][0]["par_tiers"]["allure"]) == 3)


# Puissance estimée à vélo sans capteur : 75 kg à 4 m/s dans 8 % ≈ 85 × 9,81 × (0,08 + 0,006) × 4 / 0,97 + air ≈ 308 W
def _sans(details, *cles):
    i = [d["metricsIndex"] for d in details["metricDescriptors"] if d["key"] in cles]
    return {"metricDescriptors": [d for d in details["metricDescriptors"] if d["key"] not in cles],
            "activityDetailMetrics": [{"metrics": [None if k in i else m for k, m in enumerate(p["metrics"])]} for p in details["activityDetailMetrics"]]}


verifier("watts estimés : formule", 300 <= carte.puissance_estimee({"pente": 8.0, "vitesse": 4.0}, 75) <= 315)
verifier("watts estimés : ni sur le plat, ni à la place d'une mesure", carte.puissance_estimee({"pente": 2.0, "vitesse": 9.0}, 75) is None
         and carte.puissance_estimee({"pente": 8.0, "vitesse": 4.0, "puissance": 250}, 75) is None)
verifier("watts estimés : ni home trainer, ni vélo électrique, ni course", [carte.estimable(s, t) for s, t in (
    ("velo", "road_biking"), ("velo", "MountainBikeRide"), ("velo", "mountain_biking"), ("velo", "gravel_cycling"), ("velo", None),
    ("velo", "virtual_ride"), ("velo", "indoor_cycling"), ("velo", "e_bike_mountain"), ("velo", "EBikeRide"), ("velo", "EMountainBikeRide"), ("trail", "trail_running"))]
    == [True] * 5 + [False] * 6)
_velo_nu = _sans(_cote_repetee(40, 5), "directPower")


class _BaseCoach:
    def __init__(self, series): self.series = series
    def lire_serie(self, uid, ident): return self.series.get(ident)
    def ecrire_serie(self, uid, ident, contenu): self.series[ident] = contenu
    profil, fiche = {}, {}
    def lire_etat(self, uid): return {"profil": self.profil}
    def lire_fiche(self, uid, ident): return self.fiche


_z = lambda x: gzip.compress(json.dumps(x).encode())
from garmin import Garmins as _GC  # noqa: E402
_interdit = lambda *a: (_ for _ in ()).throw(AssertionError("Garmin appelé"))
for _source in ("polar-1", "fichier-ab", "intervals-i5"):
    _g = _GC.__new__(_GC)
    _g.base, _g.appeler = _BaseCoach({_source: _z(_avec_cadence(_cote_repetee(40, 5)))}), _interdit
    _c = _g.courbe("u", _source)
    verifier(f"coach : bosses dans courbe_activite pour {_source}", _c.get("bosses_et_blocs", {}).get("nombre") == 5 and "vap" in _c["bosses_et_blocs"]["liste"][0])
_g.base.series["intervals-i5.tours"] = _z([[0, 300], [900, 1200]])
verifier("coach : tours gardés à l'import lus sans Garmin", _g.courbe("u", "intervals-i5")["bosses_et_blocs"]["source"].startswith("blocs d'effort"))
_gv = _GC.__new__(_GC)
_gv.base, _gv.appeler = _BaseCoach({"polar-v": _z(_velo_nu), "polar-w": _z(_cote_repetee(40, 5))}), _interdit
_gv.base.fiche, _gv.traceurs = {"sport": "velo", "type": "road_biking"}, {}
verifier("watts estimés : poids inconnu signalé", _gv.carte("u", "polar-v", "velo").get("poids_manquant") is True and "poids_manquant" not in _gv.carte("u", "polar-w", "velo"))
_gv.base.profil = {"poids": "75"}
_cv, _bv = _gv.carte("u", "polar-v", "velo"), _gv.courbe("u", "polar-v")
verifier("watts estimés : dans la carte et pour le coach, vélo sans capteur de cadence reconnu", all(200 < b["puissance_estimee"] < 245 and "puissance" not in b for b in _cv["blocs"]["liste"])
         and "poids_manquant" not in _cv and _bv["sport"] == "velo" and _bv["bosses_et_blocs"]["liste"][0]["puissance_estimee"] == _cv["blocs"]["liste"][0]["puissance_estimee"])
verifier("watts mesurés : pas d'estimation à côté", all(b.get("puissance") and "puissance_estimee" not in b for b in _gv.carte("u", "polar-w", "velo")["blocs"]["liste"]))
_g.traceurs = {"intervals": lambda uid, ident: [[0, 45.0, 6.0], [5000, 45.1, 6.0]]}
verifier("carte : tracé d'une autre source, gardé à la première ouverture", _g.carte("u", "intervals-i5", "trail")["gps"] and "intervals-i5.gps" in _g.base.series)
_g.traceurs = {"polar": _interdit}
_g.base.series["polar-9"] = _z(_cote_repetee(40, 5))
_c9 = _g.carte("u", "polar-9", "trail")
verifier("carte : Polar ne donne plus le tracé, profil et blocs quand même", _c9["trace_manque"] == "source" and len(_c9["blocs"]["liste"]) == 5 and "polar-9.gps" not in _g.base.series)
polar.requests.request = _faux_request
try:
    _pos = _p.positions("u", "polar-1")
finally:
    polar.requests.request = _vrai_request
verifier("carte : tracé Polar lu dans le vrai fichier FIT", len(_pos) > 100 and abs(_pos[0][1] - 57.38) < 0.1 and abs(_pos[0][2] + 4.43) < 0.1 and _pos[-1][0] > 4000)
import intervals as _iv  # noqa: E402
verifier("carte : tracé intervals.icu, deux formes", _iv.vers_positions([{"type": "distance", "data": [0, 10]}, {"type": "latlng", "data": [45.0, 45.1], "data2": [6.0, 6.1]}])
         == _iv.vers_positions([{"type": "distance", "data": [0, 10]}, {"type": "latlng", "data": [[45.0, 6.0], [45.1, 6.1]]}]) == [[0, 45.0, 6.0], [10, 45.1, 6.1]])


class _BaseSeries:
    def __init__(self):
        self.series = {}

    def lire_serie(self, uid, ident):
        return self.series.get((uid, ident))

    def ecrire_serie(self, uid, ident, contenu):
        self.series[(uid, ident)] = contenu

    def lire_fiche(self, uid, ident):
        return {}


import garmin as _gm  # noqa: E402
_gc = _gm.Garmins(_BaseSeries(), set())
_appels = []
_gc.appeler = lambda uid, nom, *args: _appels.append(nom) or (_seance if nom == "get_activity_splits" else sortie)
_v1, _v2 = _gc.carte("u1", "123", "trail"), _gc.carte("u1", "123", "trail")
verifier("carte : tracé gardé, plus d'appel à Garmin ensuite", _v1 == _v2 and _v1["gps"] and sorted(_appels) == ["get_activity_details", "get_activity_details", "get_activity_splits"] and _v1["blocs"]["source"] == "montre" and ("u1", "123.gps") in _gc.base.series)
verifier("carte : la copie du profil reste sans coordonnées", b"directLatitude" not in __import__("gzip").decompress(_gc.base.series[("u1", "123")]))


def _expire(*_):
    raise _gm.ConnexionExpiree(_gm.EXPIREE)


del _gc.base.series[("u1", "123.gps")]
_gc.appeler = _expire
_v3 = _gc.carte("u1", "123", "trail")
verifier("carte : connexion expirée, le profil gardé reste affiché", _v3["trace_manque"] == "expire" and not _v3["gps"] and len(_v3["points"]) > 300)
verifier("carte : une sortie importée d'un fichier n'appelle pas Garmin", "indisponible" in _gc.carte("u1", "fichier-abc", "trail"))

# ---------- Demande d'avis envoyée par l'app ----------
from datetime import datetime as _dt  # noqa: E402

maintenant = _dt.now().isoformat()
d_app = serveur._demande_app({**etat_s, "demandeCoach": {"type": "avis_seance", "date": maintenant, "activite": "100", "seance": "s1", "question": "Jambes lourdes ?"}})
verifier("demande de l'app : renvoyée avec la séance prévue", (d_app or {}).get("activite") == "100" and (d_app.get("seance_prevue") or {}).get("titre") == "Footing")
verifier("demande de l'app : ignorée une fois traitée", serveur._demande_app({**etat_s, "demandeCoach": {"type": "avis_seance", "date": maintenant, "traitee": True}}) is None)
verifier("demande de l'app : ignorée si ancienne", serveur._demande_app({**etat_s, "demandeCoach": {"type": "avis_seance", "date": "2020-01-01T00:00:00"}}) is None)

# ---------- Demandes des autres boutons (bilan, plan…) : données prévu / réalisé ----------
sem = serveur.semaines_prevu_realise(etat_s, acts, AJD)
verifier("semaines prévu / réalisé : 4 semaines, la dernière en cours", len(sem) == 4 and sem[-1]["en_cours"] and not sem[0]["en_cours"])
verifier("semaines prévu / réalisé : séances et sorties de la semaine en cours", len(sem[-1]["seances_prevues"]) == 2 and sem[-1]["sorties"] >= 1)
d_bilan = serveur._demande_app({**etat_s, "demandeCoach": {"type": "bilan", "date": maintenant}}, acts)
verifier("demande bilan : semaines et plan actuel joints", len((d_bilan or {}).get("semaines", [])) == 4 and (d_bilan.get("plan_actuel") or {}).get("fin"))
for type_ in ("verifier", "jour", "bilan", "suite", "plan", "premier", "cycle", "analyse", "intensite", "puissance", "terrain", "avis_seance"):
    section = serveur.CONSIGNES.split("DEMANDES ENVOYÉES DEPUIS L'APP")[-1]
    verifier(f"consignes : méthode pour la demande {type_}", re.search(r"(^|- |, |et )" + type_ + r" (\(|:)", section, re.M) is not None)

# ---------- Import de fichiers (FIT, GPX, TCX, zip) ----------
import gzip as _gz  # noqa: E402
import io as _io  # noqa: E402
import zipfile as _zip  # noqa: E402

import fichiers  # noqa: E402

FIT = open(os.path.join(os.path.dirname(__file__), "fichiers", "course.fit"), "rb").read()
lu_fit = fichiers.lire_fichier("course.fit", FIT)
act_fit = fichiers.vers_activite(lu_fit, "course.fit") if lu_fit else {}
verifier("fichier FIT : sortie lue (sport, distance, durée, FC, D+)", act_fit.get("sport") == "course"
         and 4.5 < (act_fit.get("distance_km") or 0) < 5.2 and 40 < (act_fit.get("duree_min") or 0) < 48
         and act_fit.get("fc_moy") == 147 and (act_fit.get("denivele_m") or 0) > 50)
det = fichiers.vers_details(lu_fit, False) if lu_fit else None
serie_fit = terrains_ok = None
if det:
    import terrains  # noqa: E402
    serie_fit = terrains.lire_series(det, False)
verifier("fichier FIT : profil lisible par la courbe et l'analyse par terrain", bool(serie_fit) and bool(courbe.resumer(serie_fit, False)["courbe"]))
verifier("fichier FIT : même fichier, même identifiant (pas de doublon au réimport)",
         fichiers.vers_activite(fichiers.lire_fichier("x.fit", FIT), "x.fit")["id"] == act_fit.get("id"))

GPX = """<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1" xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">
<trk><type>running</type><trkseg>""" + "".join(
    f'<trkpt lat="{48.85 + i * 0.00002:.6f}" lon="2.35"><ele>{30 + (i % 20)}</ele><time>2026-11-20T07:{i // 60:02d}:{i % 60:02d}Z</time>'
    f'<extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>{130 + i % 10}</gpxtpx:hr></gpxtpx:TrackPointExtension></extensions></trkpt>'
    for i in range(0, 1800, 5)) + "</trkseg></trk></gpx>"
lu_gpx = fichiers.lire_fichier("sortie.gpx", GPX.encode())
act_gpx = fichiers.vers_activite(lu_gpx, "sortie.gpx") if lu_gpx else {}
verifier("fichier GPX : sortie lue (course, heure de Paris, distance GPS, FC)", act_gpx.get("sport") == "course"
         and act_gpx.get("debut", "").startswith("2026-11-20 08:00") and 3.5 < (act_gpx.get("distance_km") or 0) < 4.5
         and 130 <= (act_gpx.get("fc_moy") or 0) <= 140)

TCX = """<?xml version="1.0"?><TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
<Activities><Activity Sport="Biking"><Lap><Track>""" + "".join(
    f"<Trackpoint><Time>2026-11-21T09:{i // 60:02d}:{i % 60:02d}Z</Time><AltitudeMeters>{100 + i / 30:.1f}</AltitudeMeters>"
    f"<DistanceMeters>{i * 8}</DistanceMeters><HeartRateBpm><Value>{125 + i % 5}</Value></HeartRateBpm></Trackpoint>"
    for i in range(0, 3000, 4)) + "</Track></Lap></Activity></Activities></TrainingCenterDatabase>"
lu_tcx = fichiers.lire_fichier("velo.tcx", TCX.encode())
act_tcx = fichiers.vers_activite(lu_tcx, "velo.tcx") if lu_tcx else {}
verifier("fichier TCX : sortie lue (vélo, distance, D+, FC)", act_tcx.get("sport") == "velo"
         and 23 < (act_tcx.get("distance_km") or 0) < 25 and (act_tcx.get("denivele_m") or 0) > 80 and (act_tcx.get("fc_max") or 0) == 129)

paquet = _io.BytesIO()
with _zip.ZipFile(paquet, "w") as z:  # comme l'archive Strava : activities/*.fit.gz, *.gpx, plus des fichiers à ignorer
    z.writestr("activities/1.fit.gz", _gz.compress(FIT))
    z.writestr("activities/2.gpx", GPX)
    z.writestr("activities.csv", "id,nom")
verifier("archive zip : sorties .fit.gz et .gpx trouvées, le reste ignoré",
         [n for n, _ in fichiers.fichiers_du_paquet("export.zip", paquet.getvalue())] == ["activities/1.fit.gz", "activities/2.gpx"])
# Export complet du compte Polar : séances training-session-….json, forme récente et exportVersion 2.x
POLAR_A = {"identifier": {"id": "1"}, "startTime": "2025-03-02T09:00:00.000", "durationMillis": 600000,
           "distanceMeters": 2000.0, "hrAvg": 140, "hrMax": 160, "calories": 150, "trainingLoad": 42.5, "sport": {"id": "27"},
           "exercises": [{"startTime": "2025-03-02T09:00:00.000", "durationMillis": 600000, "distanceMeters": 2000.0,
                          "sport": {"id": "27"},
                          "samples": {"samples": [
                              {"type": "HEART_RATE", "intervalMillis": 1000, "values": [130 + i % 20 for i in range(600)]},
                              {"type": "DISTANCE", "intervalMillis": 1000, "values": [i * 3.33 for i in range(600)]},
                              {"type": "ALTITUDE", "intervalMillis": 1000, "values": ["NaN"] + [100 + i * 0.1 for i in range(1, 600)]}]},
                          "routes": {"route": {"wayPoints": [{"latitude": 45.9, "longitude": 6.8, "elapsedMillis": i * 1000}
                                                             for i in range(0, 600, 10)]}}}]}
lu_pa = fichiers.lire_fichier("polar/training-session-2025-03-02T09:00:00-1-a.json", json.dumps(POLAR_A).encode())
act_pa = fichiers.vers_activite(lu_pa, "training-session-2025-03-02T09:00:00-1-a.json") if lu_pa else {}
verifier("export Polar (forme récente) : trail, 2 km, 10 min, FC, charge, D+ des altitudes",
         act_pa.get("sport") == "trail" and act_pa.get("distance_km") == 2.0 and act_pa.get("duree_min") == 10.0
         and act_pa.get("fc_moy") == 140 and act_pa.get("charge") == 42.5 and (act_pa.get("denivele_m") or 0) > 50
         and act_pa.get("debut") == "2025-03-02 09:00:00" and act_pa.get("nom") == "Séance Polar")
verifier("export Polar : « NaN » ignoré, GPS rattaché, profil gardé pour l'analyse par terrain",
         lu_pa["points"][0]["alt"] is None and lu_pa["points"][10]["lat"] == 45.9
         and fichiers.vers_details(lu_pa, False) is not None)
POLAR_B = {"exportVersion": "2.6", "startTime": "2025-03-03T18:00:00.000", "stopTime": "2025-03-03T19:00:00.000",
           "duration": "PT3600S", "averageHeartRate": 120, "maximumHeartRate": 150, "kiloCalories": 500,
           "exercises": [{"startTime": "2025-03-03T18:00:00.000", "sport": "ROAD_BIKING", "distance": 30000, "ascent": 250,
                          "samples": {"heartRate": [{"dateTime": f"2025-03-03T18:{m:02d}:00.000", "value": 110 + m} for m in range(60)],
                                      "distance": [{"dateTime": f"2025-03-03T18:{m:02d}:00.000", "value": m * 500} for m in range(60)]}}]}
lu_pb = fichiers.lire_fichier("training-session-2025-03-03T18:00:00-2-b.json", json.dumps(POLAR_B).encode())
act_pb = fichiers.vers_activite(lu_pb, "training-session-2025-03-03T18:00:00-2-b.json") if lu_pb else {}
verifier("export Polar (exportVersion 2.x) : vélo, 30 km, 1 h, 250 m D+, FC point par point",
         act_pb.get("sport") == "velo" and act_pb.get("distance_km") == 30.0 and act_pb.get("duree_min") == 60.0
         and act_pb.get("denivele_m") == 250 and act_pb.get("fc_max") == 150 and lu_pb["points"][5]["fc"] == 115)
paquet_polar = _io.BytesIO()
with _zip.ZipFile(paquet_polar, "w") as z:  # export « Télécharger mes données » : séances, plus des fichiers à ignorer
    z.writestr("polar-user-data-export/training-session-2025-03-02-1-a.json", json.dumps(POLAR_A))
    z.writestr("polar-user-data-export/account-data-1.json", "{}")
    z.writestr("polar-user-data-export/activity-2025-03-02-1.json", "{}")
TROUS = {**POLAR_A, "exercises": [{**POLAR_A["exercises"][0], "samples": {"samples": [
    {"type": "ALTITUDE", "intervalMillis": 1000, "values": [0.0] * 5 + [270.0 + i * 0.05 for i in range(200)]},
    {"type": "DISTANCE", "intervalMillis": 1000, "values": [i * 3.0 for i in range(205)]}]}}]}
TROUS["exercises"][0]["samples"]["samples"][0]["values"][100] = 12.0  # décroché d'une seconde
lu_trous = fichiers.lire_fichier("training-session-t.json", json.dumps(TROUS).encode())
verifier("export Polar : altitude à 0 et pic d'une seconde écartés (D+ ≈ 10 m, pas 500)",
         lu_trous["points"][0]["alt"] is None and lu_trous["points"][100]["alt"] is None
         and 5 <= (fichiers.resumer({**lu_trous, "denivele_m": None})["denivele_m"] or 0) <= 15)
FOU = {**POLAR_A, "distanceMeters": 630000.0, "exercises": [{**POLAR_A["exercises"][0], "samples": {"samples": []}, "distanceMeters": 630000.0}]}
verifier("distance impossible pour le sport (630 km en 10 min) écartée",
         fichiers.vers_activite(fichiers.lire_fichier("training-session-f.json", json.dumps(FOU).encode()), "f")["distance_km"] is None)
verifier("Polar : TRIATHLON_CYCLING / _SWIMMING / _RUNNING → vélo, natation, course ; TRIATHLON reste triathlon",
         [polar.sport_cloach(x, x) for x in ("TRIATHLON_CYCLING", "triathlon_swimming", "TRIATHLON_RUNNING", "TRIATHLON", "FREE_MULTISPORT")]
         == ["velo", "natation", "course", "triathlon", "triathlon"])
verifier("export Polar en zip : seules les séances sont prises",
         [n for n, _ in fichiers.fichiers_du_paquet("export.zip", paquet_polar.getvalue())] == ["polar-user-data-export/training-session-2025-03-02-1-a.json"])
verifier("lien de partage Drive → téléchargement direct",
         fichiers.lien_telechargement("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012345/view?usp=drive_web")
         == "https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOpQrStUvWxYz012345&export=download&confirm=t")
try:
    fichiers.lien_telechargement("http://exemple.org/a.zip")
    verifier("adresse non https refusée", False)
except ValueError:
    verifier("adresse non https refusée", True)
verifier("sorties d'une archive : séances Polar, FIT, GPX ; pas le reste",
         [fichiers.est_sortie(m) for m in ("x/training-session-1.json", "a/1.fit.gz", "b.gpx", "account-data.json", "__MACOSX/1.fit")]
         == [True, True, True, False, False])
verifier("JSON qui n'est pas une séance Polar : ignoré sans erreur",
         fichiers.lire_fichier("training-session-x.json", b"{}") is None and fichiers.lire_fichier("training-session-y.json", b"pas du json") is None)
verifier("fichier illisible : ignoré sans erreur", fichiers.lire_fichier("x.fit", b"pas un fit") is None and fichiers.lire_fichier("x.gpx", b"<rien") is None)
existante = [{"id": "polar-1", "debut": act_gpx.get("debut", "")[:16].replace(" ", "T") + ":40", "sport": "trail"}]
verifier("doublon : même sortie arrivée par Polar (même famille, 3 min près) ignorée", fichiers.doublon(act_gpx, existante))
verifier("doublon : autre sport le même jour gardé", not fichiers.doublon(act_gpx, [{**existante[0], "sport": "velo"}]))

# ---------- Sport d'une activité « Autre » d'après son nom ----------
import garmin as _garmin  # noqa: E402
for type_, nom, attendu in (("other", "Renfo", "renfo"), ("other", "Séance gainage", "renfo"), ("other", "Natation piscine", "natation"),
                            ("other", "Footing", "course"), ("other", "Balade", "autre"), ("running", "Renfo", "course"),
                            ("strength_training", "", "renfo")):
    verifier(f"Garmin {type_} « {nom} » → {attendu}", _garmin.sport_cloach(type_, nom) == attendu)

# ---------- intervals.icu ----------
import intervals  # noqa: E402

base_iv = {"id": "i555", "start_date_local": "2026-11-20T07:15:00", "type": "TrailRun", "name": "Trail du matin",
           "distance": 15400.0, "moving_time": 6000, "total_elevation_gain": 820.0, "average_heartrate": 141,
           "max_heartrate": 170, "icu_training_load": 120, "source": "SUUNTO"}
a_iv = intervals.vers_activite(base_iv)
verifier("intervals.icu : sortie Suunto convertie", a_iv and a_iv["id"] == "intervals-i555" and a_iv["source"] == "intervals"
         and a_iv["sport"] == "trail" and a_iv["distance_km"] == 15.4 and a_iv["duree_min"] == 100.0
         and a_iv["denivele_m"] == 820 and a_iv["charge"] == 120)
verifier("intervals.icu : sortie venue de Strava écartée (coquille vide)",
         intervals.vers_activite({**base_iv, "source": "STRAVA"}) is None
         and intervals.vers_activite({"id": "x", "start_date_local": "2026-11-20T07:00:00", "_note": "STRAVA activities are not available via the API"}) is None)
verifier("intervals.icu : sortie venue de Garmin écartée", intervals.vers_activite({**base_iv, "source": "GARMIN_CONNECT"}) is None)
for type_, attendu in (("Run", "course"), ("VirtualRide", "velo"), ("Ride", "velo"), ("Swim", "natation"),
                       ("WeightTraining", "renfo"), ("BackcountrySki", "ski_rando"), ("Hike", "autre")):
    verifier(f"intervals.icu : type {type_} → {attendu}", intervals.sport_de(type_) == attendu)
flux = [{"type": "time", "data": list(range(0, 600, 2))}, {"type": "distance", "data": [i * 6.0 for i in range(300)]},
        {"type": "altitude", "data": [100 + i * 0.2 for i in range(300)]}, {"type": "heartrate", "data": [140 + i % 10 for i in range(300)]},
        {"type": "cadence", "data": [85] * 300}]
det_iv = intervals.vers_details(flux, False)
import terrains as _terrains  # noqa: E402
serie_iv = _terrains.lire_series(det_iv, False) if det_iv else None
verifier("intervals.icu : mesures point par point lisibles par la courbe (cadence en pas par minute)",
         bool(serie_iv) and bool(courbe.resumer(serie_iv, False)["courbe"]) and max(c for c in serie_iv["cadence"] if c) == 170)
verifier("intervals.icu : mesures incomplètes ignorées", intervals.vers_details([{"type": "time", "data": [1, 2]}], False) is None)

# ---------- Zones ----------
verifier("zone d'une FC", zones.zone_de(150, [130, 145, 160, 170]) == 2)


verifier("Daniels : un semi en 1 h 42 vaut un VDOT de 45 environ", 44 < zones.vdot(21430, 102 * 60) < 46)
_al = zones.allures_course([{"id": "s", "sport": "course", "jour": "2026-11-29", "distance_km": 21.43, "duree_min": 102,
                             "denivele_m": 97},
                            {"id": "v", "sport": "course", "jour": "2026-11-20", "distance_km": 10, "duree_min": 40,
                             "denivele_m": 400},
                            {"id": "t", "sport": "trail", "jour": "2026-11-21", "distance_km": 10, "duree_min": 40, "denivele_m": 0}],
                           _date(2026, 12, 6))
verifier("allures : meilleure sortie plate de course (ni vallonnée, ni trail), seuils et 5 zones en ordre",
         _al and _al["reference"]["id"] == "s" and _al["seuil1"]["vitesse"] < _al["seuil2"]["vitesse"]
         and 4 * 60 + 40 < 1000 / _al["seuil2"]["vitesse"] < 4 * 60 + 52
         and [z["vitesse"][1] for z in _al["zones"][:4]] == sorted(z["vitesse"][1] for z in _al["zones"][:4]))
verifier("allures : une sortie exclue des records d'allure ne compte pas",
         zones.allures_course([{"id": "s", "sport": "course", "jour": "2026-11-29", "distance_km": 21.43, "duree_min": 102,
                                "denivele_m": 97}], _date(2026, 12, 6), {"s"}) is None)
_zc = zones.calculer([{"id": "s", "sport": "course", "jour": "2026-11-29", "distance_km": 21.43, "duree_min": 102,
                       "denivele_m": 97}], _date(2026, 12, 6), {"pied": {"reference": "allure"}})
verifier("zones sans cardio : allures et référence quand même", _zc["pied"]["reference"] == "allure" and _zc["pied"]["allures"])
verifier("corrections : la référence cardio / allure est gardée", __import__("garmin")._manuel_propre(
    {"pied": {"reference": "allure", "fc_max": "abc"}, "velo": {"reference": "allure"}}) == {"pied": {"reference": "allure"}})


def _sorties_derive(points):
    return [{"terrains": {"fc": {"derive": {"fc": fc, "decouplage": dec, "cv": 0.1, "duree_s": 3600}}}} for fc, dec in points]


nette = zones.seuil1_derive(_sorties_derive([(130 + 3 * i, -2 + 1.5 * i) for i in range(10)]), "pied", 175)
verifier("seuil 1 par la dérive : droite nette gardée", nette.get("fc") == 144 and "ecartee" not in nette)
floue = zones.seuil1_derive(_sorties_derive([(130 + 3 * i, d) for i, d in enumerate([8, -5, 20, 0, 6, -10, 15, 2, 25, 4])]),
                            "pied", 175)
verifier("seuil 1 par la dérive : droite floue écartée", "fc" not in floue and floue.get("ecartee", {}).get("motif"))
collee = zones.seuil1_derive(_sorties_derive([(140 + 3 * i, -10 + 1.2 * i) for i in range(10)]), "pied", 171)
verifier("seuil 1 par la dérive : trop près du seuil 2, écarté", "fc" not in collee and "seuil 2" in collee["ecartee"]["motif"])


# Connexion Garmin expirée : jetons refusés → ConnexionExpiree (message pour Claude), signalée par la route etat
class _BaseJetons:
    def lire_jetons_garmin(self, uid):
        return "{}"

    def ecrire_jetons_garmin(self, uid, jetons):
        pass


class _GarminRefuse:
    def login(self, *_):
        raise garminconnect.GarminConnectAuthenticationError("Username and password are required")


_vrai_garmin = _garmin.Garmin
_garmin.Garmin = _GarminRefuse
_g = _garmin.Garmins(_BaseJetons(), set())
try:
    _g.appeler("u1", "get_activities_by_date", "2026-01-01", "2026-01-02")
    _expiree = None
except _garmin.ConnexionExpiree as e:
    _expiree = e
verifier("Garmin : jetons refusés → ConnexionExpiree", _expiree is not None)
verifier("Garmin : ConnexionExpiree est un CompteAbsent (outils MCP)", isinstance(_expiree, _garmin.CompteAbsent))
verifier("Garmin : compte marqué expiré", "u1" in _g._expirees)
r = None
try:
    _g._importer("u1", {"debut": "2026-01-01", "fin": "2026-01-02"})
except _garmin.ConnexionExpiree:
    r = "expiree"
verifier("Garmin : l'import laisse passer ConnexionExpiree (réponse « expire » à l'app)", r == "expiree")
_g.oublier("u1")
verifier("Garmin : débrancher efface l'expiration", "u1" not in _g._expirees)
_garmin.Garmin = _vrai_garmin

if ECHECS:
    print(f"✗ Serveur : {len(ECHECS)} problème(s)\n  - " + "\n  - ".join(ECHECS))
    sys.exit(1)
print(f"✓ Serveur : {len(outils)} outils, garde-fous, calendrier, cycle, {len(types)} séances types, conversion Garmin, "
      f"{len(methodes)} méthodes garminconnect")
