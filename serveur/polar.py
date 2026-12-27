"""Comptes Polar des utilisateurs de Cloach (montres Polar, par l'API officielle Polar AccessLink v3).

Branchement (OAuth 2) :
- l'app demande à /polar/lien l'adresse d'autorisation (avec son jeton de connexion Cloach) ;
- l'utilisateur accepte sur flow.polar.com, qui le renvoie sur /polar/retour avec un code ;
- le serveur échange ce code contre un jeton (authentification HTTP Basic du client), inscrit l'utilisateur
  auprès d'AccessLink (POST /v3/users, 409 = déjà inscrit), garde le jeton chiffré (table polar_comptes)
  et renvoie l'utilisateur dans l'app.
Ensuite, /polar/importer copie les sorties d'une période dans la table activites, comme l'import Garmin.

Limite de Polar : l'API ne renvoie que les sorties envoyées sur Polar Flow ces 30 derniers jours, et
seulement après le branchement. Le passé s'importe depuis l'export des données de Polar (à venir).
Le jeton Polar n'expire pas ; débrancher retire l'inscription (DELETE /v3/users/{id}), ce qui le révoque.

Variables : POLAR_CLIENT_ID et POLAR_CLIENT_SECRET (client créé sur https://admin.polaraccesslink.com,
adresse de retour = <serveur>/polar/retour).
"""

import asyncio
import base64
import gzip
import hashlib
import hmac
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import urlencode

import requests
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from donnees import Supabase

API = "https://www.polaraccesslink.com/v3"
AUTORISATION = "https://flow.polar.com/oauth2/authorization"
JETON = "https://polarremote.com/v2/oauth2/token"

# Sports de Polar (champ detailed-sport-info, sinon sport) → sports de Cloach, par mots-clés, dans l'ordre :
# le trail avant la course, le triathlon avant la natation et le vélo
MOTS_SPORTS = [
    ("triathlon", ("TRIATHLON", "DUATHLON", "MULTISPORT", "SWIMRUN")),
    ("trail", ("TRAIL",)),
    ("ski_rando", ("BACKCOUNTRY", "SKI_TOURING", "SKIMO", "TELEMARK")),
    ("course", ("RUNNING", "JOGGING", "TREADMILL", "TRACK_AND_FIELD", "ORIENTEERING")),
    ("velo", ("CYCLING", "BIKING", "BIKE", "SPINNING", "INDOOR_CYCLING", "GRAVEL")),
    ("natation", ("SWIMMING",)),
    ("renfo", ("STRENGTH", "CORE", "CIRCUIT", "CROSSFIT", "GYM", "YOGA", "PILATES", "FUNCTIONAL", "BODY_AND_MIND",
               "STRETCHING", "CROSS_TRAINER", "ROWING", "HIIT", "WEIGHT")),
    ("tennis", ("TENNIS",)),
    ("padel", ("PADEL", "SQUASH", "BADMINTON", "PICKLEBALL")),
    ("foot", ("SOCCER", "FOOTBALL", "FUTSAL")),
    ("basket", ("BASKETBALL",)),
]


# Numéros de sport de Polar (export « Télécharger mes données » : sport = { "id": "27" }) → noms d'AccessLink
SPORTS_PAR_ID = {
    "1": "RUNNING", "2": "CYCLING", "3": "WALKING", "4": "JOGGING", "5": "MOUNTAIN_BIKING", "6": "CROSS_COUNTRY_SKIING",
    "7": "DOWNHILL_SKIING", "8": "ROWING", "9": "NORDIC_WALKING", "10": "SKATING", "11": "HIKING", "12": "TENNIS",
    "13": "SQUASH", "14": "BADMINTON", "15": "STRENGTH_TRAINING", "16": "OTHER_OUTDOOR", "17": "TREADMILL_RUNNING", "18": "INDOOR_CYCLING",
    "19": "ROAD_RUNNING", "20": "CIRCUIT_TRAINING", "22": "SNOWBOARDING", "23": "SWIMMING", "24": "XC_SKIING_FREESTYLE", "25": "XC_SKIING_CLASSIC",
    "27": "TRAIL_RUNNING", "28": "ICE_SKATING", "29": "INLINE_SKATING", "30": "ROLLER_BLADING", "32": "GROUP_EXERCISE", "33": "YOGA",
    "34": "HIIT", "35": "GOLF", "36": "TRACK_AND_FIELD_RUNNING", "38": "ROAD_BIKING", "39": "SOCCER", "40": "CRICKET",
    "41": "BASKETBALL", "42": "BASEBALL", "43": "RUGBY", "44": "FIELD_HOCKEY", "45": "VOLLEYBALL", "46": "ICE_HOCKEY",
    "47": "AMERICAN_FOOTBALL", "48": "HANDBALL", "49": "BEACH_VOLLEYBALL", "50": "FUTSAL", "51": "FLOORBALL", "52": "DANCING",
    "53": "TROTTING", "54": "RIDING", "55": "CROSS_TRAINER", "56": "FITNESS_MARTIAL_ARTS", "57": "FUNCTIONAL_TRAINING", "58": "BOOTCAMP",
    "59": "ROLLER_SKIING_FREESTYLE", "60": "ROLLER_SKIING_CLASSIC", "61": "AEROBICS", "62": "AQUATICS", "63": "FITNESS_STEP", "64": "BODY_AND_MIND",
    "65": "PILATES", "66": "STRETCHING", "67": "FITNESS_DANCING", "68": "TRIATHLON", "69": "DUATHLON", "70": "OFFROADTRIATHLON",
    "71": "OFFROADDUATHLON", "72": "TRIATHLON_RUNNING", "73": "TRIATHLON_SWIMMING", "74": "TRIATHLON_CYCLING", "75": "DUATHLON_RUNNING", "76": "DUATHLON_CYCLING",
    "77": "OFFROADTRIATHLON_RUNNING", "78": "OFFROADTRIATHLON_SWIMMING", "79": "OFFROADTRIATHLON_CYCLING", "80": "OFFROADDUATHLON_RUNNING", "81": "OFFROADDUATHLON_CYCLING", "82": "FREE_MULTISPORT",
    "83": "OTHER_INDOOR", "84": "ORIENTEERING", "85": "ORIENTEERING_SKI", "86": "ORIENTEERING_MTB", "87": "BIATHLON", "88": "WATERSPORTS_SAILING",
    "89": "PARASPORTS_WHEELCHAIR", "90": "FRISBEEGOLF", "91": "TABLE_TENNIS", "92": "ULTRARUNNING_RUNNING", "94": "VERTICALSPORTS_WALLCLIMBING", "95": "WATERSPORTS_KAYAKING",
    "96": "WATERSPORTS_CANOEING", "100": "WATERSPORTS_KITESURFING", "101": "WATERSPORTS_WINDSURFING", "102": "WATERSPORTS_SURFING", "103": "POOL_SWIMMING", "104": "FINNISH_BASEBALL",
    "105": "OPEN_WATER_SWIMMING", "107": "WATERSPORTS_WAKEBOARDING", "108": "WATERSPORTS_WATERSKI", "109": "BOXING", "110": "KICKBOXING_MARTIAL_ARTS", "111": "MOBILITY_DYNAMIC",
    "112": "TELEMARK_SKIING", "113": "BACKCOUNTRY_SKIING", "114": "GYMNASTICK", "115": "JUDO_MARTIAL_ARTS", "116": "SNOWSHOE_TREKKING", "117": "INDOOR_ROWING",
    "118": "SPINNING", "119": "STREET_DANCING", "120": "LATIN_DANCING", "121": "SHOW_DANCING", "122": "BALLET_DANCING", "123": "JAZZ_DANCING",
    "124": "MODERN_DANCING", "125": "BALLROOM_DANCING", "126": "CORE", "127": "MOBILITY_STATIC", "128": "LES_MILLS_BODYPUMP", "129": "LES_MILLS_BODYATTACK",
    "130": "LES_MILLS_BODYCOMBAT", "131": "LES_MILLS_GRIT_CARDIO", "132": "LES_MILLS_GRIT_STRENGTH", "133": "LES_MILLS_GRIT_PLYO", "134": "LES_MILLS_SHBAM", "135": "LES_MILLS_RPM",
    "136": "LES_MILLS_BODYJAM", "137": "LES_MILLS_BODYSTEP", "138": "LES_MILLS_SPRINT", "139": "LES_MILLS_BODYVIVE", "140": "LES_MILLS_BODYBALANCE", "141": "LES_MILLS_TRIP",
    "142": "LES_MILLS_CXWORKS", "143": "LES_MILLS_BARRE", "144": "FITNESS_BOXING", "147": "CURLING", "148": "KETTLEBELL", "149": "KICKBIKE",
    "153": "OBSTACLE_COURSE_RACING", "154": "RINGETTE", "155": "SHOOTING_SPORT_OUTDOOR", "156": "SKATEBOARDING", "157": "SUP", "158": "TAEKWONDO_MARTIAL_ARTS",
    "163": "WATER_RUNNING", "164": "WATER_EXERCISE", "173": "MOTORSPORTS", "174": "MOTORSPORTS_HARD_ENDURO", "175": "MOTORSPORTS_CAR_RACING", "176": "PADEL",
    "177": "E_BIKE", "178": "CROSS_COUNTRY_RUNNING", "179": "VERTICALSPORTS_OUTCLIMBING", "180": "MOTORSPORTS_ENDURO", "181": "MOTORSPORTS_ROADRACING", "182": "MOTORSPORTS_SNOCROSS",
    "183": "MOTORSPORTS_MOTOCROSS", "184": "JUMP_ROPE", "185": "STAIR_WORKOUT", "186": "ULTIMATE", "187": "PARASPORTS_SLED_HOCKEY", "188": "PICKLEBALL",
    "189": "PARASPORTS_HAND_CYCLING", "190": "AGILITY", "191": "ESPORTS", "192": "PARASPORTS_WHEELCHAIR_BASKETBALL", "193": "PARASPORTS_WHEELCHAIR_TENNIS", "194": "SHOOTING_SPORT_INDOOR",
    "195": "GRAVEL", "196": "PARASPORTS_WATER_SKIING", "197": "BEACH_TENNIS", "202": "HYROX", "203": "RUCKING", "204": "CALISTHENICS",
    "205": "SKIERG",
}

def sport_cloach(sport: str | None, detail: str | None) -> str:
    for texte in (detail, sport):
        # Profils Polar « TRIATHLON_CYCLING », « TRIATHLON_SWIMMING »… : une seule discipline, faite par un triathlète
        t = re.sub(r"^(TRIATHLON|DUATHLON|MULTISPORT)_(?=[A-Z])", "", str(texte or "").upper())
        if not t:
            continue
        for nom, mots in MOTS_SPORTS:
            if any(m in t for m in mots) and not (nom == "foot" and "AMERICAN" in t):
                return nom
    return "autre"


def secondes(duree: str | None) -> float | None:
    """Durée ISO 8601 de Polar (PT1H2M3.5S) → secondes."""
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", str(duree or ""))
    if not m or not any(m.groups()):
        return None
    j, h, mi, s = (float(x or 0) for x in m.groups())
    return j * 86400 + h * 3600 + mi * 60 + s


def charge_polar(e: dict[str, Any]) -> float | None:
    """« Training load » de Polar : un nombre (training-load), ou training-load-pro, objet dont on prend la charge
    cardio (cardio-load), sinon la première valeur numérique."""
    if isinstance(e.get("training-load"), (int, float)):
        return float(e["training-load"])
    pro = e.get("training-load-pro")
    if isinstance(pro, (int, float)):
        return float(pro)
    if isinstance(pro, dict):
        pro = {str(k).replace("_", "-").lower(): v for k, v in pro.items()}
        for cle in ("cardio-load", "cardioload", "cardio"):
            if isinstance(pro.get(cle), (int, float)):
                return float(pro[cle])
        for v in pro.values():
            if isinstance(v, (int, float)):
                return float(v)
    return None


def vers_activite(e: dict[str, Any]) -> dict[str, Any] | None:
    """Sortie Polar (GET /v3/exercises) → ligne de la table activites. start-time est en heure locale.
    Selon l'appel, Polar écrit ses champs avec des tirets (start-time) ou des soulignés (start_time) : on ramène tout
    aux tirets."""
    e = {str(k).replace("_", "-"): v for k, v in e.items()}
    debut = str(e.get("start-time") or e.get("startTime") or "")
    if not (e.get("id") or e.get("exercise-id")) or len(debut) < 10:
        return None
    arrondi = lambda x, n=1: round(float(x), n) if isinstance(x, (int, float)) else None
    fc = e.get("heart-rate") or {}
    duree = secondes(e.get("duration"))
    detail = e.get("detailed-sport-info") or e.get("sport") or ""
    return {
        "id": f"polar-{e.get('id') or e.get('exercise-id')}", "source": "polar", "jour": debut[:10], "debut": debut[:19].replace("T", " "),
        "sport": sport_cloach(e.get("sport"), e.get("detailed-sport-info")),
        "type": str(detail).lower(), "nom": str(detail).replace("_", " ").capitalize()[:200],
        "distance_km": arrondi(e["distance"] / 1000, 2) if isinstance(e.get("distance"), (int, float)) and e["distance"] > 0 else None,
        "duree_min": arrondi(duree / 60) if duree else None,
        # pas de denivele_m : absent du résumé de Polar, repris du fichier FIT (_profils) et jamais écrasé par un réimport
        "fc_moy": arrondi(fc.get("average"), 0), "fc_max": arrondi(fc.get("maximum"), 0),
        # « Training load » de Polar, à la place de la charge Garmin (même ordre de grandeur, calcul différent)
        "charge": arrondi(charge_polar(e)),
        "te_aerobie": None, "te_anaerobie": None, "puissance_moy": None, "puissance_norm": None,
        "calories": arrondi(e.get("calories"), 0),
    }


def _b64(donnees: bytes) -> str:
    return base64.urlsafe_b64encode(donnees).rstrip(b"=").decode()


class Polars:
    def __init__(self, base: Supabase, origines: set[str], cle_signature: str, url_publique: str, url_app: str) -> None:
        self.base = base
        self.origines = origines
        self.cle = hashlib.sha256(b"cloach/polar-etat\0" + cle_signature.encode()).digest()
        self.url_publique = url_publique.rstrip("/")
        self.url_app = url_app
        self.client_id = os.environ.get("POLAR_CLIENT_ID", "").strip()
        self.client_secret = os.environ.get("POLAR_CLIENT_SECRET", "").strip()

    @property
    def configure(self) -> bool:
        return bool(self.client_id and self.client_secret)

    # ---------- Paramètre « state » signé : relie le retour de Polar au compte Cloach ----------

    def _etat(self, uid: str) -> str:
        corps = _b64(json.dumps({"u": uid, "exp": int(time.time()) + 15 * 60}).encode())
        return f"{corps}.{_b64(hmac.new(self.cle, corps.encode(), hashlib.sha256).digest())}"

    def _lire_etat(self, etat: str) -> str | None:
        try:
            corps, signature = etat.split(".")
            if not hmac.compare_digest(signature, _b64(hmac.new(self.cle, corps.encode(), hashlib.sha256).digest())):
                return None
            contenu = json.loads(base64.urlsafe_b64decode(corps + "=" * (-len(corps) % 4)))
        except (ValueError, json.JSONDecodeError):
            return None
        return contenu.get("u") if contenu.get("exp", 0) > time.time() else None

    # ---------- Appels à AccessLink ----------

    def _jetons(self, uid: str) -> dict[str, Any]:
        brut = self.base.lire_jetons_polar(uid)
        if not brut:
            raise RuntimeError("Aucun compte Polar branché.")
        return json.loads(brut)

    @staticmethod
    def _entetes(jeton: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {jeton}", "Accept": "application/json"}

    def _appel(self, methode: str, url: str, jeton: str) -> requests.Response:
        r = requests.request(methode, url, headers=self._entetes(jeton), timeout=30)
        if r.status_code == 429:
            raise RuntimeError("Polar limite le nombre de requêtes : réessaie dans quelques minutes.")
        if r.status_code in (401, 403):
            raise RuntimeError("Polar refuse l'accès : débranche puis rebranche ton compte Polar.")
        return r

    def _par_liste(self, jeton: str, bilan: dict[str, Any]) -> list[dict[str, Any]]:
        """GET /v3/exercises : les sorties envoyées sur Polar Flow ces 30 derniers jours (sans les consommer)."""
        r = self._appel("GET", f"{API}/exercises", jeton)
        bilan["liste"] = r.status_code
        if r.status_code == 204:
            return []
        r.raise_for_status()
        corps = r.json() if r.content else []
        if isinstance(corps, dict):  # forme { "exercises": [...] } selon les versions de l'API
            corps = corps.get("exercises") or []
        return [e for e in corps if isinstance(e, dict)]

    def _par_transaction(self, jeton: str, polar_id: str, bilan: dict[str, Any]) -> list[dict[str, Any]]:
        """Flux « transactions » d'AccessLink : les nouvelles sorties depuis le dernier passage, puis validation
        (elles ne reviennent plus ensuite : la liste ci-dessus et la table activites les gardent)."""
        r = self._appel("POST", f"{API}/users/{polar_id}/exercise-transactions", jeton)
        bilan["transaction"] = r.status_code
        if r.status_code == 204:
            return []
        r.raise_for_status()
        adresse = r.json().get("resource-uri") or ""
        if not adresse.startswith(API):
            return []
        liens = (self._appel("GET", adresse, jeton).json() or {}).get("exercises") or []
        sorties = []
        for lien in liens:
            if isinstance(lien, str) and lien.startswith(API):
                s = self._appel("GET", lien, jeton)
                if s.ok:
                    sorties.append(s.json())
        self._appel("PUT", adresse, jeton)  # validation de la transaction
        return sorties

    analyser: Callable[[str, str, str | None], Any] | None = None   # Garmins.vap, branché par serveur.py
    _sans_profil: set[str] = set()   # sorties sans profil exploitable, pour ne pas les redemander
    _denivele_lu: set[str] = set()   # sorties au profil déjà gardé dont le fichier a été relu pour le dénivelé
    PROFILS_PAR_IMPORT = 6   # fichiers FIT téléchargés au plus par import (Polar limite les requêtes)

    def _profils(self, uid: str, jeton: str, activites: list[dict[str, Any]]) -> int:
        """Profil point par point des sorties qui n'en ont pas encore, d'après leur fichier FIT
        (GET /v3/exercises/{id}/fit), gardé comme celui d'un fichier importé : courbe, VAP, analyse par terrain.
        Le dénivelé, absent du résumé Polar, est repris du fichier."""
        from fichiers import lire_fit, resumer, vers_details  # fichiers importe polar : import ici

        faits = 0
        for a in sorted(activites, key=lambda a: str(a.get("debut") or a["jour"]), reverse=True):
            if faits >= self.PROFILS_PAR_IMPORT:
                break
            ident = str(a["id"]).removeprefix("polar-")
            if a["id"] in self._sans_profil:
                continue
            deja = bool(self.base.lire_serie(uid, a["id"]))
            if deja and (a.get("denivele_m") is not None or a["id"] in self._denivele_lu):
                continue
            r = requests.request("GET", f"{API}/exercises/{ident}/fit", timeout=30,
                             headers={"Authorization": f"Bearer {jeton}", "Accept": "*/*"})
            faits += 1
            lu = lire_fit(r.content) if r.status_code == 200 and r.content else None
            details = vers_details(lu, a["sport"] == "velo") if lu else None
            if not details:  # sortie sans GPS ni altitude (piscine, salle) : on ne redemande pas
                self._sans_profil.add(a["id"])
                continue
            denivele = resumer(lu)["denivele_m"]
            if a.get("denivele_m") is None and denivele:
                self.base.completer_activite(uid, a["id"], {"denivele_m": round(denivele)})
            if deja:  # profil déjà gardé : seul le dénivelé manquait
                self._denivele_lu.add(a["id"])
                continue
            self.base.ecrire_serie(uid, a["id"], gzip.compress(json.dumps(details, separators=(",", ":")).encode()))
            if lu.get("tours"):  # blocs d'effort marqués par la montre
                self.base.ecrire_serie(uid, f"{a['id']}.tours", gzip.compress(json.dumps(lu["tours"]).encode()))
            if self.analyser and a["sport"] in ("course", "trail", "velo"):  # VAP et analyse par terrain, depuis ce profil
                self.analyser(uid, a["id"], "velo" if a["sport"] == "velo" else None)
        return faits

    def positions(self, uid: str, ident: str) -> list[list[float]]:
        """Tracé GPS d'une sortie [distance, latitude, longitude], relu dans son fichier FIT à l'ouverture de la
        carte (Polar ne donne plus les fichiers de plus de 30 jours : erreur)."""
        from fichiers import lire_fit, positions
        r = requests.request("GET", f"{API}/exercises/{ident.removeprefix('polar-')}/fit", timeout=30,
                             headers={"Authorization": f"Bearer {self._jetons(uid)['access_token']}", "Accept": "*/*"})
        lu = lire_fit(r.content) if r.status_code == 200 and r.content else None
        if not lu:
            raise RuntimeError(f"Polar ne donne pas le fichier de cette sortie ({r.status_code})")
        return positions(lu["points"])

    def importer(self, uid: str, debut: date, fin: date) -> dict[str, Any]:
        """Copie dans la table activites les sorties Polar entre deux dates incluses. Lit la liste des 30 derniers
        jours, et à défaut le flux par transactions (certains comptes n'ont rien dans la liste). Renvoie le bilan."""
        jetons = self._jetons(uid)
        jeton, polar_id = jetons["access_token"], str(jetons.get("polar_id") or "")
        bilan: dict[str, Any] = {"le": datetime.now(timezone.utc).isoformat(timespec="seconds"), "polar_id": bool(polar_id)}
        recues = self._par_liste(jeton, bilan)
        if not recues and polar_id:
            try:
                recues = self._par_transaction(jeton, polar_id, bilan)
            except (requests.RequestException, ValueError) as e:
                bilan["erreur_transaction"] = f"{type(e).__name__}"
        # Une séance que le résumé ne permet pas de lire (id ou heure de début absents) est relue en entier
        completes = []
        for e in recues:
            ident = e.get("id") or e.get("exercise-id")
            if not vers_activite(e) and ident and bilan.get("liste") == 200:
                d = self._appel("GET", f"{API}/exercises/{ident}", jeton)
                bilan["detail"] = d.status_code
                if d.ok and d.content:
                    e = {**e, **d.json()}
            completes.append(e)
        if recues:  # noms des champs reçus (sans leurs valeurs), pour comprendre une séance illisible
            bilan["champs"] = sorted({k for e in recues for k in e})[:40]
            pro = next((e.get("training_load_pro") or e.get("training-load-pro") for e in recues
                        if isinstance(e.get("training_load_pro") or e.get("training-load-pro"), dict)), None)
            if pro:
                bilan["champs_charge"] = sorted(pro)[:20]
        recues = completes
        converties = [a for a in map(vers_activite, recues) if a]
        activites = [a for a in converties if debut.isoformat() <= a["jour"] <= fin.isoformat()]
        bilan.update(recues=len(recues), illisibles=len(recues) - len(converties),
                     hors_periode=len(converties) - len(activites), gardees=len(activites),
                     sports=sorted({str(e.get("detailed-sport-info") or e.get("sport") or "") for e in recues})[:10])
        if activites:
            self.base.ecrire_activites(uid, activites)
        if converties:
            # Profil détaillé de toutes les sorties reçues déjà dans le compte, même hors de la période demandée
            # (l'app ne redemande que les derniers jours : les sorties plus anciennes l'attendraient sinon)
            try:
                jours = sorted(a["jour"] for a in converties)
                presentes = {e.get("id"): e for e in self.base.lire_activites(uid, jours[0], jours[-1])}
                bilan["profils"] = self._profils(uid, jeton, [{**a, "denivele_m": presentes[a["id"]].get("denivele_m")}
                                                             for a in converties if a["id"] in presentes])
            except Exception as e:  # le profil détaillé ne doit jamais bloquer l'import
                bilan["erreur_profils"] = type(e).__name__
        self.base.noter_import_polar(uid, bilan)
        print(f"Polar (importer) : {bilan}", flush=True)
        return bilan

    def _brancher(self, uid: str, code: str) -> None:
        r = requests.post(JETON, timeout=15, auth=(self.client_id, self.client_secret),
                          headers={"Accept": "application/json;charset=UTF-8"},
                          data={"grant_type": "authorization_code", "code": code,
                                "redirect_uri": f"{self.url_publique}/polar/retour"})
        r.raise_for_status()
        j = r.json()
        jeton, polar_id = j["access_token"], str(j.get("x_user_id") or "")
        # Inscription auprès d'AccessLink (obligatoire avant toute lecture) ; 409 : déjà inscrit
        inscription = requests.post(f"{API}/users", timeout=15, headers={**self._entetes(jeton), "Content-Type": "application/json"},
                                    json={"member-id": uid})
        if inscription.status_code not in (200, 201, 409):
            inscription.raise_for_status()
        nom = ""
        try:
            infos = inscription.json() if inscription.status_code in (200, 201) else requests.get(
                f"{API}/users/{polar_id}", headers=self._entetes(jeton), timeout=15).json()
            nom = f"{infos.get('first-name', '')} {infos.get('last-name', '')}".strip()
            polar_id = polar_id or str(infos.get("polar-user-id") or "")
        except (ValueError, requests.RequestException):
            pass
        self.base.ecrire_jetons_polar(uid, json.dumps({"access_token": jeton, "polar_id": polar_id, "nom": nom}))

    def _debrancher(self, uid: str) -> None:
        """Retire l'inscription chez Polar (ce qui révoque le jeton), puis supprime le jeton."""
        try:
            j = self._jetons(uid)
            if j.get("polar_id"):
                requests.delete(f"{API}/users/{j['polar_id']}", headers=self._entetes(j["access_token"]), timeout=10)
        except Exception:
            pass  # on supprime quand même le jeton de notre côté
        self.base.supprimer_jetons_polar(uid)

    # ---------- Routes ----------

    def _cors(self, request: Request) -> dict[str, str]:
        origine = request.headers.get("origin", "")
        return {
            "Access-Control-Allow-Origin": origine if origine in self.origines else next(iter(self.origines)),
            "Access-Control-Allow-Headers": "authorization, content-type",
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Vary": "Origin",
        }

    async def retour(self, request: Request) -> Response:
        """Polar renvoie ici l'utilisateur après son accord (GET, hors de l'app)."""
        uid = self._lire_etat(request.query_params.get("state", ""))
        code = request.query_params.get("code", "")
        if not uid or not code or request.query_params.get("error"):
            return RedirectResponse(f"{self.url_app}#polar=annule", status_code=302)
        try:
            await asyncio.to_thread(self._brancher, uid, code)
        except Exception as e:
            print(f"Polar (retour) : {type(e).__name__} : {e}", flush=True)
            return RedirectResponse(f"{self.url_app}#polar=erreur", status_code=302)
        return RedirectResponse(f"{self.url_app}#polar=ok", status_code=302)

    async def route(self, request: Request) -> Response:
        cors = self._cors(request)
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors)

        def repondre(corps: dict[str, Any], statut: int = 200) -> Response:
            return JSONResponse(corps, statut, headers=cors)

        if request.headers.get("origin", "") not in self.origines:
            return repondre({"erreur": "Origine non autorisée"}, 403)
        action = request.path_params.get("action", "")
        if not self.configure:
            # L'app masque la carte Polar tant que le serveur n'a pas de client Polar
            if action == "etat":
                return repondre({"configure": False, "connecte": False})
            return repondre({"erreur": "Polar n'est pas encore configuré sur le serveur."}, 503)
        jeton = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        uid = await asyncio.to_thread(self.base.utilisateur, jeton)
        if not uid:
            return repondre({"erreur": "Connecte-toi à Cloach"}, 401)
        try:
            corps = await request.json()
        except (ValueError, json.JSONDecodeError):
            corps = {}
        try:
            if action == "lien":
                params = {"response_type": "code", "client_id": self.client_id,
                          "redirect_uri": f"{self.url_publique}/polar/retour", "state": self._etat(uid)}
                return repondre({"url": f"{AUTORISATION}?{urlencode(params)}"})
            if action == "etat":
                brut = await asyncio.to_thread(self.base.lire_jetons_polar, uid)
                return repondre({"configure": True, "connecte": bool(brut), "nom": json.loads(brut).get("nom", "") if brut else ""})
            if action == "deconnexion":
                await asyncio.to_thread(self._debrancher, uid)
                return repondre({"connecte": False})
            if action == "importer":
                try:
                    debut = date.fromisoformat(str(corps.get("debut", "")))
                    fin = date.fromisoformat(str(corps.get("fin") or date.today().isoformat()))
                except ValueError:
                    return repondre({"erreur": "Dates attendues au format AAAA-MM-JJ"}, 400)
                if fin < debut or (fin - debut).days > 400:
                    return repondre({"erreur": "Période d'un an au plus"}, 400)
                if fin < date.today() - timedelta(days=40):
                    return repondre({"nombre": 0})  # rien chez Polar au-delà de 30 jours : inutile d'appeler
                bilan = await asyncio.to_thread(self.importer, uid, debut, fin)
                return repondre({"nombre": bilan["gardees"], "bilan": bilan})
        except Exception as e:
            print(f"Polar ({action}) : {type(e).__name__} : {e}", flush=True)
            message = str(e) if isinstance(e, RuntimeError) else "Polar ne répond pas pour le moment, réessaie plus tard."
            return repondre({"erreur": message}, 400)
        return repondre({"erreur": "Action inconnue"}, 404)
