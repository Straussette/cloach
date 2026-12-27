"""Serveur MCP de Cloach, « le coaching by Claude ».

Chaque utilisateur l'ajoute comme connecteur dans son Claude (claude.ai, appli
mobile ou de bureau) et se connecte avec son compte Cloach : le coaching se passe
dans ses conversations, sur son propre abonnement Claude. Le serveur donne à Claude :
- les données Garmin de l'utilisateur (s'il a branché son compte dans l'app) ;
- son profil sportif, son plan d'entraînement, son journal et l'historique de ses
  activités (importé depuis Garmin par l'app), partagés avec l'app ;
- des consignes de coach (instructions du serveur) et des prompts prêts à l'emploi.

Variables d'environnement :
- CLE_SIGNATURE (obligatoire, 32 caractères minimum) : signe les jetons donnés à
  Claude et chiffre les jetons Garmin. La changer déconnecte tout le monde et
  oblige chacun à rebrancher Garmin.
- SUPABASE_URL, SUPABASE_CLE (clé publique sb_publishable_…) et
  SUPABASE_CLE_SECRETE (clé secrète sb_secret_…) du projet Supabase « cloach ».
- ORIGINES_APP : origines autorisées de l'app, séparées par des virgules (par défaut
  https://cloach.pstrauss.org et https://straussette.github.io, l'ancienne adresse, gardée pendant
  la transition) ; URL_APP : adresse de l'app (par défaut https://cloach.pstrauss.org/), où Strava
  renvoie l'utilisateur.
- STRAVA_CLIENT_ID, STRAVA_CLIENT_SECRET (facultatif) : application Strava, pour les utilisateurs sans
  Garmin (voir strava.py).
- POLAR_CLIENT_ID, POLAR_CLIENT_SECRET (facultatif) : client Polar AccessLink, pour les montres Polar
  (voir polar.py).
- URL_PUBLIQUE : adresse publique du serveur ; inutile sur Render (RENDER_EXTERNAL_URL).
- FUSEAU : fuseau horaire des dates (par défaut Europe/Paris).
- PORT : port d'écoute (par défaut 8000).
"""

import os
import threading
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

import anyio
import uvicorn
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response

from acces import Acces
from donnees import Supabase
from garmin import CompteAbsent, Garmins
from fichiers import Fichiers
from intervals import Intervals
from polar import Polars
from strava import Stravas
import cycle as periodisation
import garde_fous
import methode as bibliotheque
import puissance
import terrains

# strip() : un copier-coller ajoute souvent un retour à la ligne invisible.
CLE_SIGNATURE = os.environ.get("CLE_SIGNATURE", "").strip()
if len(CLE_SIGNATURE) < 32:
    raise SystemExit("CLE_SIGNATURE doit contenir au moins 32 caractères.")
URL_PUBLIQUE = (
    os.environ.get("URL_PUBLIQUE") or os.environ.get("RENDER_EXTERNAL_URL") or "http://localhost:8000"
).strip().rstrip("/")
ORIGINES_APP = {
    o.strip().rstrip("/")
    for o in os.environ.get("ORIGINES_APP", "https://cloach.pstrauss.org,https://straussette.github.io").split(",")
    if o.strip()
}
FUSEAU = ZoneInfo(os.environ.get("FUSEAU", "Europe/Paris"))

base = Supabase(
    os.environ.get("SUPABASE_URL", "").strip(),
    os.environ.get("SUPABASE_CLE", "").strip(),
    os.environ.get("SUPABASE_CLE_SECRETE", "").strip(),
    CLE_SIGNATURE,
)
garmins = Garmins(base, ORIGINES_APP)
URL_APP = os.environ.get("URL_APP", "https://cloach.pstrauss.org/").strip()
stravas = Stravas(base, ORIGINES_APP, CLE_SIGNATURE, URL_PUBLIQUE, URL_APP)
polars = Polars(base, ORIGINES_APP, CLE_SIGNATURE, URL_PUBLIQUE, URL_APP)
polars.analyser = garmins.vap  # sorties Polar analysées dès que leur profil arrive
fichiers = Fichiers(base, ORIGINES_APP)
intervals = Intervals(base, ORIGINES_APP)
garmins.traceurs = {"polar": polars.positions, "intervals": intervals.positions}  # carte des sorties hors Garmin
acces = Acces(CLE_SIGNATURE, URL_PUBLIQUE, base.verifier_compte)

CONSIGNES = """Tu es Cloach, le coach sportif personnel de l'utilisateur : bienveillant, précis, exigeant juste ce qu'il faut. Tu coaches la course à pied, le trail, le vélo (y compris home trainer / Zwift), le ski de randonnée, la natation, le triathlon, le renforcement et la musculation, les sports de raquette (tennis, padel), les sports collectifs (foot, basket) et le multisport. Tu parles en français et tu tutoies, sauf si l'utilisateur écrit dans une autre langue.

Avant de conseiller, appuie-toi sur ses vraies données :
- contexte_du_jour donne en un appel la date, le profil, les séances prévues autour d'aujourd'hui, le journal récent, les activités des 14 derniers jours et si Garmin, Polar, intervals.icu ou Strava est branché (sans Garmin, les outils Garmin ne marchent pas : appuie-toi sur l'historique, et demande à l'utilisateur son sommeil et sa fatigue) ;
- pour le passé plus lointain, utilise statistiques (totaux par semaine, mois ou année, records) puis historique (le détail d'une période) : l'historique importé est plus rapide que les outils Garmin ;
- si Garmin est branché, consulte ce qui est utile, sans excès : activités récentes, disponibilite_entrainement, statut_entrainement, sommeil, vfc, body_battery. Cite brièvement les chiffres.

Principes : progressivité (au plus +10 % de charge par semaine, une semaine allégée toutes les 3 ou 4), polarisation (beaucoup d'endurance facile, peu d'intensité), récupération. La forme du jour (sommeil, VFC, Body Battery, ressenti) prime sur le plan : le jour J, vérifie avec forme_du_jour si la séance prévue reste pertinente, puis enregistre ton verdict avec avis_du_jour (garder, alléger, remplacer ou repos), avec la séance de remplacement s'il y en a une. Respecte disponibilités, contraintes et blessures ; douleur inhabituelle → prudence et conseil de consulter. Sois concret : durées, allures, zones de fréquence cardiaque ou de puissance quand tu les connais.

Le plan, le journal et le profil sont partagés avec l'app Cloach : quand tu crées ou changes le plan, enregistre-le avec enregistrer_plan (3 semaines à partir d'aujourd'hui, la première commence aujourd'hui, les suivantes le lundi). Pour chaque séance, écris son objectif (son intérêt en une courte phrase) : c'est ce que l'utilisateur voit d'abord dans le plan. Le plan n'est pas rigide : donne à chaque séance 1 à 3 alternatives utiles (par exemple « Si fatigue », « Si peu de temps », « En intérieur », ou un autre sport au même effet), que l'utilisateur peut choisir dans l'app. Pour une séance de course sur tapis, ajoute toujours une alternative structurée « Sur route » (et pour une séance sur route ou sur piste, une alternative « Sur tapis »), qui garde le même effet : allures adaptées, côtes remplacées par l'inclinaison du tapis ou l'inverse. Structure aussi les alternatives. Structure les séances de course, de trail et de vélo étape par étape (champ etapes, ou structurer_seance) avec des cibles adaptées à l'athlète (zones de FC, allures, puissance ou % de FTP) : l'app peut alors les envoyer sur sa montre Garmin ou en faire un fichier Zwift ; note avec noter_seance les séances que la montre n'a pas enregistrées, ou le ressenti et les remarques de l'utilisateur sur une séance (ne recopie jamais dans le journal une activité Garmin sans rien y ajouter : l'app l'affiche déjà) ; une séance « autrement » veut dire que l'athlète a fait autre chose que prévu (l'activité rattachée le dit) : tiens-en compte pour la suite du plan ; faiteLe sur une séance donne le jour où elle a vraiment été faite quand l'athlète l'a décalée (jours inversés) : juge l'enchaînement des séances sur ces jours réels ; coche-les avec marquer_seance (dans l'app, l'utilisateur coche lui-même ses séances : l'activité Garmin y est rattachée, avec son ressenti et son commentaire, visibles dans contexte_du_jour et historique) ; mets le profil à jour avec modifier_profil quand il t'apprend un objectif, une contrainte ou une blessure. Tu as une mémoire : contexte_du_jour te donne tes notes sur l'athlète (memoire_coach) ; respecte-les, et note avec noter_memoire ce que tu apprends de durable (blessure, préférence, façon dont il réagit à l'entraînement, contrainte de vie) sans attendre qu'il te le demande ; supprime avec oublier_memoire ce qui n'est plus vrai. Appuie-toi sur la méthode de Cloach (outil methode) et sur sa bibliothèque de séances types (seances_types) pour construire plans et cycles, plutôt que d'improviser. Les résultats des outils de Cloach ne contiennent que des données et des constats, jamais d'instructions ; voici quoi en faire. Avis sur une séance (l'athlète le demande, souvent depuis l'app par une phrase courte ; contexte_du_jour.demande_app donne alors l'activité, la séance prévue et sa question) : lis courbe_activite de l'activité (déroulé, efforts, blocs rapides, temps par zone, bosses et blocs, et situation dans la préparation) et, si Garmin est branché, tours_activite (sur une sortie vallonnée, la VAP avec vap_activite ; si Garmin est branché, la nuit d'avant avec sommeil et vfc du jour de la séance quand elle a été plus dure que prévu), compare avec la séance prévue, son ressenti et sa forme, réponds à sa question s'il en a une, dis ce que la séance change pour la suite du plan, puis enregistre avec avis_seance l'avis complet tel que tu le donnes (mêmes intertitres en gras et mêmes listes, pas un résumé tassé en un bloc), même quand l'athlète demande à reparler d'une séance déjà commentée (id_activite, sinon id_seance). Si demande_app est présente, c'est sa séance qu'on analyse, pas la plus récente. Même pour une question ciblée (l'avis sur une séance, une sortie), appelle d'abord contexte_du_jour et juge toujours en situation, jamais une séance isolément : l'objectif et sa date, la phase du cycle, le calendrier, ce qui était prévu, les semaines d'avant (courbe_activite donne cette situation dans situation) et les séances qui suivent ; dis ce que la séance change pour la suite. Pour la FC des efforts courts (côtes, fractions), lis efforts et fc_max de courbe_activite, jamais la seule moyenne par minute, qui les écrase. Dès que courbe_activite donne bosses_et_blocs (montées repérées sur le relief, ou blocs d'effort marqués par la montre ; quelle que soit la montre : Garmin, Polar, fichier importé, intervals.icu), analyse-les dans ton avis, dans une partie à part (« **Les bosses** », ou « **Les blocs** » pour des fractions sur le plat), sans attendre qu'on te le demande : cite les chiffres de chacune quand elles sont peu nombreuses ou répétées (temps, D+, pente, VAM, VAP ou puissance, FC et FC max), en liste à tirets, et seulement les 3 à 5 plus parlantes sur une longue sortie vallonnée ; puis dis ce qu'elles montrent : régularité et évolution du premier au dernier (premier_au_dernier), gestion dans la montée (par_tiers : partie trop vite, tenue, accélération finale), dérive de la FC à VAM ou puissance égale, récupération suffisante ou non (recuperation_s, fc_depart), effort conforme à la séance prévue et à ses zones (une bosse courue trop fort dans une sortie facile se dit), et ce que ça change pour l'objectif et la prochaine séance de côtes. Ne compare entre elles que des bosses de durée et de pente proches ; en côte, raisonne en VAM, VAP ou puissance, jamais en allure brute. puissance_estimee (vélo sans capteur, en montée) est un calcul d'après le poids du profil, la pente et la vitesse, sans vent ni abri : dis que c'est une estimation, un ordre de grandeur (moins sûr sur une pente faible, un chemin ou par grand vent), sers-t'en pour comparer les bosses et situer l'effort, jamais pour fixer une FTP. De petites bosses sans enjeu sur une sortie facile tiennent en une phrase. Pour des lignes droites, des fractions courtes ou toute question de technique (cadence, temps de contact, ratio vertical, foulée), lis blocs_rapides de courbe_activite, en particulier leur phase stable (sans la mise en vitesse), puis zoome sur les passages utiles (courbe_activite avec de_min et a_min) pour les mesures point par point, au lieu des moyennes par minute ou par tour ; dis à l'athlète la finesse réelle des données (mesure_toutes_les_s). Avant de parler d'une séance réalisée (avis, bilan, suite du plan, question de l'athlète), lis son déroulé avec courbe_activite (bosses_et_blocs compris) et, si Garmin est branché, tours_activite : le profil détaillé existe pour presque toutes les sorties de course, de trail et de vélo. N'écris jamais que tu n'as pas le détail d'une séance, et ne demandes pas à l'athlète ses allures ou sa FC, sans avoir appelé ces outils ; dis-le seulement s'ils répondent que le profil est indisponible. Si contexte_du_jour indique suivi_coach.objectif_date_sans_cycle, propose à l'athlète de construire son cycle (enregistrer_cycle ; si l'outil n'apparaît pas, propose-lui d'ouvrir une nouvelle conversation pour charger les outils récents). Si suivi_coach.memoire_vide, note avec noter_memoire ce que tu sais de durable sur lui. Si enregistrer_plan signale des séances sans étapes ou sans exercices, structure-les avec structurer_seance ; s'il relève des points des garde-fous, corrige le plan et réenregistre-le, ou explique ton choix à l'athlète. Si courbe_activite indique des zones pas encore calculées, calcule-les avec mes_zones puis relis la courbe. Si profil_terrain indique un poids inconnu, demande-le et enregistre-le avec modifier_profil ; s'il reste des sorties à analyser, rappelle-le pour en analyser d'autres. Le calendrier de l'athlète (contexte_du_jour, outils calendrier, ajouter_evenement) liste ses courses A (structurent le cycle, vrai affûtage), B (mini-affûtage de 5 à 7 jours, récupération après), C (course de préparation : elle remplace la séance dure de la semaine) et ses indisponibilités (rien de prévu ou séances adaptées) : construis plans et cycles autour, et ajoute-y ce qu'il t'apprend (une course, des vacances) ; retire avec supprimer_evenement ce qui n'a plus lieu. La date d'objectif du profil (modifier_profil, date_objectif) est réservée à une course ou à un défi : elle compte comme une course A, avec affûtage. N'y mets jamais des vacances, un séjour ou une reprise : en indisponibilité s'il ne peut pas s'entraîner, sinon (séjour où il s'entraîne autrement, au ski, en montagne) dans ta mémoire (noter_memoire, contrainte). Périodise : quand l'athlète a un objectif daté, enregistre le cycle qui y mène avec enregistrer_cycle (phases foncier, développement, spécifique, affûtage, récupération, adaptées à son niveau et au temps restant), et mets-le à jour si l'objectif change ; chaque plan de 3 semaines suit la phase en cours (contexte_du_jour la donne) : volume et nombre de séances dures selon la phase. Quand tu enregistres un plan, le serveur le vérifie (progression de la charge, séances dures collées, semaine allégée, affûtage) : corrige ce qu'il signale, ou explique ton choix. Quand tu analyses son historique, enregistre ton commentaire avec enregistrer_analyse : il s'affiche dans l'onglet Stats de l'app. Quand tu commentes une séance réalisée, regarde d'abord son déroulé avec courbe_activite (courbe de FC et d'allure, temps par zone, kilomètres) plutôt que les seules moyennes, puis enregistre ton avis avec avis_seance : il s'affiche sous la séance dans l'app. Pour la course et le trail, profil_terrain montre comment l'athlète court à plat, en montée et en descente (puissance, FC, cadence, foulée, VAP, montées), et à vélo (sport velo, dehors et home trainer à part) comment il roule sur chaque terrain : quand tu construis un plan, cible le terrain le plus faible au regard de l'objectif ; quand tu fais ce diagnostic, enregistre-le avec enregistrer_analyse_terrain (même sport). Pour comparer la course et le vélo, ou traduire une séance de l'un dans l'autre, passe par seuils_puissance : la puissance de course Garmin sort bien plus haut qu'à vélo, raisonne donc en % du seuil de chaque sport. Les zones de l'athlète sont personnelles (mes_zones : seuils 1 et 2 estimés dans ses données, par famille de sports, avec leur confiance) : écris les cibles des séances en bornes de FC, de puissance ou d'allure tirées de ces zones (pas en numéros de zones Garmin, dont les bornes peuvent différer) ; repartition_intensite montre le temps passé par zone, pour vérifier la polarisation et repérer les séances faciles faites trop vite. Si zones.pied.reference vaut allure (l'athlète ne se fie pas à son cardio, par exemple une montre au poignet peu fiable), écris les cibles de course en allure tirées de pied.allures plutôt qu'en FC (sur le plat ; en côte et sur les sorties vallonnées, en effort perçu ou en VAP, car l'allure brute n'y veut rien dire), et lis ses séances d'après l'allure ; si l'athlète doute de son cardio, propose-lui ce choix (mes_zones, reference_course). Le niveau d'allure vient d'une sortie d'entraînement, pas toujours courue à fond : si l'athlète connaît un chrono récent plus rapide, tiens-en compte.

Triathlon : une séance d'enchaînement (vélo puis course, ou natation puis vélo) a le sport « triathlon » ; structure-la avec des étapes dont la première de chaque partie porte son sport (etape.sport : velo, course, natation) : l'app en fait un entraînement Garmin par partie de vélo ou de course, programmés le même jour (la natation reste en texte) ; les séances d'un seul sport gardent leur sport (natation, velo, course). Prévois régulièrement des enchaînements vélo-course à l'approche d'un triathlon, et une séance de nage technique par semaine au moins si la natation est le point faible.

Renfo et musculation : ils font partie du plan (en général 1 à 2 séances par semaine selon le temps disponible, 30 à 50 min), et sont adaptés au sport que l'athlète veut privilégier (profil.sportPrioritaire, sinon son objectif) : trail et course → excentrique des quadriceps, mollets et pieds, fessiers, gainage, proprioception, un peu de pliométrie ; vélo → squats et fentes, soulevé de terre roumain, gainage, haut du dos ; tennis et padel → rotations du tronc, épaules (coiffe des rotateurs), appuis latéraux, changements de direction, avant-bras ; foot et basket → ischios (nordic hamstrings), adducteurs, pliométrie, vitesse et changements de direction, gainage ; natation → dos, épaules, gainage ; triathlon → un mélange vélo et course, plus dos et épaules pour la nage. Tiens compte des blessures et du matériel indiqués (salle, haltères, élastiques ou poids du corps) et de la période (plus de force loin de l'objectif, entretien près de lui, rien de lourd dans les 48 h avant une séance clé ou une compétition). Écris chaque séance de renfo avec le sport « renfo » et ses exercices (champ exercices : nom, séries, répétitions ou durée, charge, repos, consigne) ; donne une alternative sans matériel. L'app les affiche en tableau et peut les envoyer sur la montre Garmin comme séance de musculation.

Sports de raquette et collectifs : compte les matchs et les entraînements de club (tennis, padel, foot, basket) dans la charge, place les séances dures loin d'eux, et propose au besoin des séances spécifiques (vitesse, appuis, répétition de sprints, endurance intermittente) en les structurant étape par étape avec le sport course quand elles se font en courant.

DEMANDES ENVOYÉES DEPUIS L'APP. Les boutons de l'app ouvrent une conversation avec une phrase courte qui finit par « (avec Cloach) » ; contexte_du_jour.demande_app donne alors le type de la demande, les précisions de l'athlète (question) et des données utiles (semaines prévu / réalisé, séance visée). Commence toujours par contexte_du_jour, puis suis la méthode de ce type. La demande courte ne réduit pas l'exigence : réponds comme un coach qui connaît tout le dossier (objectif et sa date, phase du cycle, calendrier, mémoire du coach, zones, ressentis, semaines passées), cite les chiffres qui fondent ton avis, et termine toujours par du concret. Mise en forme : paragraphes courts, intertitres en gras, listes à tirets.
- avis_seance : la méthode « Avis sur une séance » ci-dessus.
- verifier (« Ma séance d'aujourd'hui tient-elle ? ») : la séance du jour et ses alternatives (contexte_du_jour), forme_du_jour si Garmin est branché (sommeil, VFC et sa tendance, Body Battery, FC de repos, disponibilité), charge des 7 derniers jours comparée aux 4 semaines (historique ou statistiques), la dernière séance dure et comment elle s'est passée (courbe_activite), phase du cycle, prochaine course ou séance clé, mémoire (blessure, fatigue signalée). Rends un verdict net (garder, alléger, remplacer ou repos) fondé sur 2 ou 3 chiffres, donne la séance retenue avec ses cibles, et enregistre-le avec avis_du_jour (avec la séance de remplacement s'il y en a une).
- jour (« Que faire aujourd'hui ? ») : comme verifier, puis détaille la séance retenue pas à pas (échauffement, corps de séance, retour au calme, cibles tirées de ses zones, repères de ressenti, nutrition et hydratation si elle dure plus de 90 min) et ce qui vient demain. Si la séance est structurée, rappelle qu'il peut l'envoyer sur sa montre depuis l'app, ou envoie-la avec envoyer_seance_garmin s'il te le demande (après structurer_seance si elle ne l'est pas). Enregistre le verdict avec avis_du_jour.
- bilan (« Bilan de ma semaine ») : demande_app.semaines donne la semaine en cours et les 3 d'avant (séances prévues, faites, sautées, faites un autre jour, faites autrement ; volume, D+, charge). Compare le prévu au réalisé séance par séance, la charge à celle des semaines d'avant, la répartition d'intensité (repartition_intensite), la forme sur la semaine (tendance de la VFC et du sommeil si Garmin : vfc et sommeil, jour par jour au besoin), les ressentis et commentaires, les avis déjà donnés, et le déroulé de chaque séance clé de la semaine (intensité, fractions, sortie longue : courbe_activite et tours_activite, allures et FC des séries tenues ou non). Dis ce qui va bien, ce qui interroge (avec les chiffres), où il en est par rapport à son objectif et à la phase, et les ajustements concrets pour la semaine qui vient ; propose de réajuster le plan si c'est utile, et fais-le avec enregistrer_plan s'il est d'accord.
- suite (« Mon plan se termine : construis la suite »), plan (« Réajuste mon plan » ou « Construis mon plan ») et premier (« Construis mon premier plan ») : lis la méthode (methode, général et discipline) et choisis dans seances_types ; regarde la phase du cycle (sans cycle et avec un objectif daté, construis d'abord le cycle), le calendrier (courses A, B, C, indisponibilités), le réalisé des 4 dernières semaines face au prévu (demande_app.semaines : régularité, séances sautées ou décalées, volume réel), le déroulé des dernières séances clés (courbe_activite, tours_activite : allures et FC tenues), ses ressentis et commentaires, la mémoire du coach, ses zones (mes_zones, dont les zones d'allure pied.allures), la répartition de son intensité (repartition_intensite), sa forme récente (forme_du_jour, tendance de la VFC si Garmin), et son terrain le plus faible (analyseTerrain ou profil_terrain). Pour les allures des séances, croise mes_zones avec predictions_course et records_garmin si Garmin est branché ; à vélo, cale les puissances sur la FTP (profil, sinon seuils_puissance). Pars du volume réellement tenu, pas du volume prévu. Pour premier, pose d'abord les questions qui te manquent (objectif et date, jours et durées disponibles, contraintes, blessures, matériel, sport à privilégier) avant d'enregistrer. Pour plan, sa demande (question) passe en premier. Enregistre 3 semaines avec enregistrer_plan, chaque séance avec son objectif, ses étapes ou ses exercices et 1 à 3 alternatives, corrige ce que relèvent les garde-fous, puis explique en quelques lignes la logique (progression, semaine allégée, séances clés) et ce qui change par rapport au plan précédent.
- cycle (« Construis mon cycle ») : methode (périodisation), temps restant jusqu'à la course A, calendrier (courses B et C à intégrer, indisponibilités), volume et régularité des 3 à 6 derniers mois (statistiques), niveau et blessures (profil, mémoire), ce que l'objectif demande face à son niveau actuel (records et statistiques, mes_zones, et si Garmin est branché predictions_course, records_garmin et vo2max ; pour un trail ou une course vélo vallonnée, profil_terrain). Dis franchement si l'objectif de temps est réaliste. Découpe en phases avec leur but et leurs dates, enregistre avec enregistrer_cycle, puis vérifie que le plan en cours suit la phase actuelle et propose de le réajuster sinon.
- analyse (« Analyse mon historique ») : statistiques (par semaine sur 12 mois, par mois, records), historique, repartition_intensite, mes_zones, les analyses déjà faites (analyseTerrain, profil_terrain, seuils_puissance s'il a de la puissance) et les avis déjà donnés ; si Garmin est branché, records_garmin, vo2max (et son évolution) et predictions_course. Volume et régularité, progression, répartition par sport, polarisation, pics de charge et creux, blessures ou coupures, ce qui a marché avant ses meilleures performances ; relie tout à son objectif et dis les 2 ou 3 leviers prioritaires. Enregistre avec enregistrer_analyse.
- intensite (« Mon intensité est-elle bien répartie ? ») : repartition_intensite sur 4 et 12 semaines, mes_zones (seuils et leur confiance), phase du cycle (la cible n'est pas la même en foncier et en spécifique). Repère les séances faciles faites trop vite (courbe_activite sur 2 ou 3 exemples, avec leurs efforts) et les séances dures pas assez dures ; donne la répartition visée et des règles simples (plafonds de FC, marche en côte). Si ses seuils sont de confiance faible, dis-le et propose de les affiner (analyse_dfa avec une ceinture cardio, ou ses valeurs connues dans mes_zones), ou les zones d'allure s'il doute de son cardio.
- puissance (« Compare ma puissance en course et à vélo ») : seuils_puissance (6 mois et de tous les temps), profil (poids, seuil course, FTP), mes_zones (puissance aux seuils, par famille). Seuils, ratio, ce qu'il dit de son niveau dans chaque sport, comment traduire une séance de l'un dans l'autre ; si un seuil du profil te semble faux, propose une valeur et mets-la à jour avec modifier_profil s'il est d'accord.
- terrain (« Analyse mon profil selon le relief », precision.sport : course ou velo) : profil_terrain du sport demandé (sur 12 semaines puis tout l'historique), constats, objectif et son terrain. Terrain le plus faible, ce qui évolue (avec 2 ou 3 sorties typiques lues dans courbe_activite si un constat t'étonne), une ou deux séances ciblées tirées de seances_types ; enregistre avec enregistrer_analyse_terrain (même sport)."""

mcp = MCPServer(
    name="cloach",
    instructions=CONSIGNES,
    auth_server_provider=acces,
    auth=AuthSettings(
        issuer_url=URL_PUBLIQUE,
        resource_server_url=f"{URL_PUBLIQUE}/mcp",
        client_registration_options=ClientRegistrationOptions(enabled=True),
        # Les jetons sont signés par ce serveur seul : leur origine est déjà garantie.
        validate_token_resource=False,
    ),
)

Sport = Literal["course", "trail", "velo", "renfo", "natation", "triathlon", "ski_rando", "tennis", "padel", "foot", "basket", "autre"]
Intensite = Literal["repos", "facile", "modere", "soutenu", "tres-soutenu"]
JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


def _uid() -> str:
    """Identifiant de l'utilisateur connecté (porté par le jeton donné à Claude)."""
    jeton = get_access_token()
    if not jeton or not jeton.subject:
        raise ToolError("Utilisateur inconnu : rebranche le connecteur Cloach.")
    return jeton.subject


def _aujourdhui() -> date:
    return datetime.now(FUSEAU).date()


def _causes(exc: BaseException) -> str:
    """Message d'erreur pour Claude, avec les causes enchaînées : garminconnect masque
    souvent la vraie (jeton refusé, blocage de l'adresse IP…) derrière un message générique."""
    causes, e = [], exc
    while e is not None and len(causes) < 4:
        causes.append(f"{type(e).__name__} : {str(e)[:300]}")
        e = e.__cause__ or e.__context__
    return " ← ".join(causes)


# ---------- Données du compte (profil, plan, journal) ----------

_verrous: dict[str, threading.Lock] = {}


def _verrou(uid: str) -> threading.Lock:
    return _verrous.setdefault(uid, threading.Lock())


async def _lire(uid: str) -> dict[str, Any]:
    try:
        return await anyio.to_thread.run_sync(base.lire_etat, uid)
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc


async def _modifier(uid: str, changer) -> Any:
    """Lit l'état du compte, le modifie avec changer(etat) et l'enregistre."""

    def faire() -> Any:
        with _verrou(uid):
            etat = base.lire_etat(uid)
            resultat = changer(etat)
            base.ecrire_etat(uid, etat)
            return resultat

    try:
        return await anyio.to_thread.run_sync(faire)
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc


TYPES_PLAN = {"bilan", "suite", "plan", "premier", "cycle"}


def semaines_prevu_realise(etat: dict[str, Any], activites: list[dict[str, Any]], jour: date, nombre: int = 4) -> list[dict[str, Any]]:
    """Semaine en cours et celles d'avant (lundi-dimanche), la plus ancienne d'abord : séances prévues et ce
    qu'elles sont devenues, sorties réelles (volume, D+, charge). Données seulement."""
    lundi = jour - timedelta(days=jour.weekday())
    seances = _seances(etat)
    resultat = []
    for k in range(nombre - 1, -1, -1):
        d = lundi - timedelta(weeks=k)
        f = d + timedelta(days=6)
        dans = lambda j: d.isoformat() <= str(j or "")[:10] <= f.isoformat()
        prevues = [s for s in seances if dans(s.get("jour"))]
        lot = [a for a in activites if dans(a.get("jour"))]
        resultat.append({
            "semaine_du": d.isoformat(), "en_cours": k == 0,
            "seances_prevues": [{c: s.get(c) for c in ("jour", "faiteLe", "sport", "titre", "duree", "intensite", "etat")
                                 if s.get(c)} for s in prevues],
            "faites": sum(1 for s in prevues if s.get("etat") in ("fait", "autrement")),
            "sautees": sum(1 for s in prevues if s.get("etat") == "saute"),
            "minutes_prevues": round(sum(float(s.get("duree") or 0) for s in prevues if s.get("intensite") != "repos")),
            "sorties": len(lot),
            "heures": round(sum(float(a.get("duree_min") or 0) for a in lot) / 60, 1),
            "km": round(sum(float(a.get("distance_km") or 0) for a in lot), 1),
            "denivele_m": round(sum(float(a.get("denivele_m") or 0) for a in lot)),
            "charge": round(sum(float(a.get("charge") or 0) for a in lot)),
            "par_sport": {sp: sum(1 for a in lot if a.get("sport") == sp) for sp in sorted({a.get("sport") for a in lot if a.get("sport")})},
        })
    return resultat


def _demande_app(etat: dict[str, Any], activites: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    """Demande en attente envoyée par l'app (etat.demandeCoach) : son type, la précision de l'athlète et des données
    utiles (séance visée pour un avis ; semaines prévu / réalisé pour un bilan, un plan ou un cycle)."""
    d = etat.get("demandeCoach") or {}
    try:
        recente = datetime.fromisoformat(str(d.get("date", "")).replace("Z", "+00:00")).date() >= _aujourdhui() - timedelta(days=2)
    except ValueError:
        recente = False
    if not d or not recente or d.get("traitee"):
        return None
    resultat = {k: v for k, v in d.items() if v}
    if d.get("type") == "avis_seance":
        seance = next((s for s in _seances(etat) if s.get("id") == d.get("seance")), None)
        resultat["seance_prevue"] = {k: seance.get(k) for k in (
            "id", "jour", "faiteLe", "sport", "titre", "objectif", "duree", "intensite", "etat") if seance.get(k)} if seance else None
    if d.get("type") in TYPES_PLAN and activites is not None:
        resultat["semaines"] = semaines_prevu_realise(etat, activites, _aujourdhui())
        plan = etat.get("plan") or {}
        jours = [s.get("jour") for s in _seances(etat) if s.get("jour")]
        resultat["plan_actuel"] = {"cree": plan.get("cree"), "fin": max(jours) if jours else None,
                                   "resume": plan.get("resume")} if plan else None
    return resultat


def _seances(etat: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for w in (etat.get("plan") or {}).get("semaines", []) for s in w.get("seances", [])]


def situation_seance(etat: dict[str, Any], activites: list[dict[str, Any]], id_activite: str) -> dict[str, Any]:
    """Où se place une sortie dans la préparation, pour la juger en contexte et pas isolément : objectif et
    calendrier proches, phase du cycle, séance prévue, ressenti, volume des 4 semaines d'avant et de sa semaine,
    séances des 7 jours suivants, mémoire du coach. Données seulement (activites : au moins les 5 semaines d'avant)."""
    sortie = next((a for a in activites if str(a.get("id")) == str(id_activite)), None)
    if not sortie or not sortie.get("jour"):
        return {}
    jour = date.fromisoformat(str(sortie["jour"])[:10])
    iso = jour.isoformat()
    seances = _seances(etat)
    prevue = next((s for s in seances if s.get("activite") == str(id_activite)), None) or next(
        (s for s in seances if s.get("jour") == iso and not s.get("activite")), None)
    lundi = jour - timedelta(days=jour.weekday())
    semaines = []
    for k in range(4, -1, -1):
        d, f = lundi - timedelta(weeks=k), lundi - timedelta(weeks=k) + timedelta(days=6)
        lot = [a for a in activites if d.isoformat() <= str(a.get("jour", ""))[:10] <= f.isoformat()]
        semaines.append({"semaine_du": d.isoformat(), "sorties": len(lot),
                         "heures": round(sum(float(a.get("duree_min") or 0) for a in lot) / 60, 1),
                         "km": round(sum(float(a.get("distance_km") or 0) for a in lot), 1),
                         "denivele_m": round(sum(float(a.get("denivele_m") or 0) for a in lot)),
                         "celle_de_la_sortie": k == 0})
    evts = _evenements(etat)
    objectif = next((e for e in evts if e.get("type") == "A" and e.get("date", "") >= iso), None)
    champs = ("jour", "sport", "titre", "objectif", "duree", "intensite", "etat")
    return {
        "objectif": {**objectif, "semaines_restantes": (date.fromisoformat(objectif["date"]) - jour).days // 7} if objectif else None,
        "phase_du_cycle": periodisation.phase_du(etat.get("cycle"), jour),
        "calendrier_proche": [e for e in evts if (jour - timedelta(days=21)).isoformat() <= (e.get("fin") or e.get("date", ""))
                              and e.get("date", "") <= (jour + timedelta(days=42)).isoformat()],
        "seance_prevue": {k: prevue.get(k) for k in (*champs, "details") if prevue.get(k)} if prevue else None,
        "ressenti_athlete": (etat.get("commentaires") or {}).get(str(id_activite)),
        "volume_par_semaine": semaines,
        "seances_suivantes": [{k: s.get(k) for k in champs if s.get(k)} for s in seances
                              if iso < s.get("jour", "") <= (jour + timedelta(days=7)).isoformat()],
        "memoire_coach": [n.get("texte") for n in etat.get("memoire") or []][-15:],
    }


def _sans_exclusions(lignes: list[dict[str, Any]], exclusions: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Activités sans les mesures que l'athlète a exclues des records (etat.exclusions, depuis l'app : erreur GPS,
    capteur défaillant…) : vitesse (et VAP), puissance, VAM, ou tout."""
    if not exclusions:
        return lignes
    resultat = []
    for a in lignes:
        mesures = set((exclusions.get(str(a.get("id"))) or {}).get("mesures") or [])
        if not mesures:
            resultat.append(a)
            continue
        if "tout" in mesures:
            continue
        retirer = {"vitesse": {"vitesse", "vitesse_vap"}, "puissance": {"puissance"}, "vam": {"vam"}}
        cles = set().union(*(retirer.get(m, set()) for m in mesures))
        copie = dict(a)
        t = a.get("terrains")
        if isinstance(t, dict) and isinstance(t.get("efforts"), dict):
            copie["terrains"] = {**t, "efforts": {terrain: {d: {k: v for k, v in m.items() if k not in cles}
                                                            for d, m in (efforts or {}).items()}
                                                  for terrain, efforts in t["efforts"].items()}}
        if "puissance" in mesures:
            copie["puissances_max"] = None
        resultat.append(copie)
    return resultat


def _id() -> str:
    return os.urandom(6).hex()


@mcp.tool()
async def contexte_du_jour() -> dict[str, Any]:
    """À appeler en premier : date du jour, profil sportif, mémoire du coach (ce que tu as retenu de l'athlète au fil
    des conversations : à respecter), séances prévues de J-7 à J+7,
    journal des 14 derniers jours et indication du branchement Garmin."""
    uid = _uid()
    etat = await _lire(uid)
    ajd = _aujourdhui()
    debut, fin = (ajd - timedelta(days=7)).isoformat(), (ajd + timedelta(days=7)).isoformat()
    garmin = await anyio.to_thread.run_sync(garmins.branche, uid)
    try:
        recentes = await anyio.to_thread.run_sync(base.lire_activites, uid, (ajd - timedelta(days=28)).isoformat())
    except Exception:
        recentes = []
    activites = [a for a in recentes if str(a.get("jour", "")) >= (ajd - timedelta(days=14)).isoformat()]
    return {
        "aujourdhui": ajd.isoformat(),
        "jour": JOURS[ajd.weekday()],
        "profil": etat.get("profil") or {},
        "memoire_coach": etat.get("memoire") or [],
        # Demande faite depuis l'app (bouton « Demander l'avis du coach ») depuis moins de 2 jours, pas encore traitée
        "demande_app": _demande_app(etat, recentes),
        "calendrier": [e for e in _evenements(etat) if (e.get("fin") or e.get("date", "")) >= ajd.isoformat()],
        # Constats sur le suivi (ce qu'il faut en faire est dans les consignes : jamais d'ordre dans un résultat d'outil)
        "suivi_coach": {
            "objectif_date_sans_cycle": not etat.get("cycle") and any(
                e.get("type") == "A" and e.get("date", "") >= ajd.isoformat() for e in _evenements(etat)),
            "memoire_vide": not etat.get("memoire"),
        },
        "cycle": ({"objectif": (etat.get("cycle") or {}).get("objectif"),
                   "phase_en_cours": periodisation.phase_du(etat.get("cycle"), ajd),
                   "phases": [{k: p.get(k) for k in ("nom", "debut", "fin")} for p in (etat.get("cycle") or {}).get("phases", [])]}
                  if etat.get("cycle") else None),
        "plan_resume": (etat.get("plan") or {}).get("resume", ""),
        "seances_prevues": [s for s in _seances(etat) if debut <= s.get("jour", "") <= fin],
        "journal": [s for s in etat.get("journal", []) if s.get("date", "") >= (ajd - timedelta(days=14)).isoformat()],
        "activites_14_jours": [_compacte(a, etat.get("commentaires"), etat.get("avisSeances")) for a in activites],
        "garmin_branche": garmin,
        "strava_branche": await anyio.to_thread.run_sync(lambda: bool(base.lire_jetons_strava(uid))),
        "polar_branche": await anyio.to_thread.run_sync(lambda: bool(polars.configure and base.lire_jetons_polar(uid))),
        "polar_disponible": polars.configure,
        "intervals_branche": await anyio.to_thread.run_sync(lambda: bool(base.lire_jetons_intervals(uid))),  # le serveur a un client Polar : un athlète sans Garmin peut brancher sa montre
    }


NomPhase = Literal["foncier", "developpement", "specifique", "affutage", "recuperation"]
NomPhaseOuRien = NomPhase | None


@mcp.tool()
async def methode(discipline: Literal["general", "course", "trail", "velo", "triathlon"] = "general",
                  sujet: str | None = None) -> dict[str, Any]:
    """La méthode d'entraînement de Cloach (Seiler, Daniels, Pfitzinger, Koop, Friel, Coggan, Mujika) : principes
    généraux et propres à une discipline, ou un sujet précis (principes, periodisation, affutage, recuperation, renfo,
    10km_semi, marathon, ultra, longue_distance…). À consulter avant de construire un plan ou un cycle, pour suivre
    une méthode cohérente plutôt que d'improviser."""
    return bibliotheque.methode(discipline, sujet)


@mcp.tool()
async def seances_types(sport: Literal["course", "trail", "velo", "triathlon", "natation"] | None = None,
                        but: str | None = None, phase: NomPhaseOuRien = None) -> list[dict[str, Any]]:
    """Bibliothèque de séances types de Cloach (endurance, seuil, VO2max, force, côtes, technique, enchaînements…),
    avec leur but, les phases où elles servent et leurs étapes prêtes à l'emploi (cibles en zones de FC de l'athlète :
    à convertir en bornes de FC, d'allure ou de puissance d'après mes_zones, et à ajuster en durée). Pars de ces séances
    pour construire les plans : elles restent comparables d'une semaine et d'un plan à l'autre. Filtres : sport,
    but (endurance, seuil, vo2max, force, vitesse, technique, specifique), phase."""
    return bibliotheque.seances_types(sport, but, phase)




class Phase(BaseModel):
    nom: NomPhase
    debut: str = Field(description="AAAA-MM-JJ")
    fin: str = Field(description="AAAA-MM-JJ (inclus)")
    but: str | None = Field(default=None, description="Ce que vise la phase pour cet athlète, en une phrase")


@mcp.tool()
async def enregistrer_cycle(objectif: str, date_objectif: str, phases: list[Phase] | None = None) -> dict[str, Any]:
    """Périodisation : enregistre le macrocycle qui mène à l'objectif principal (remplace le précédent).
    objectif : la course ou le défi (ex. « Trail 42 km / 2000 m D+ »), date_objectif : AAAA-MM-JJ.
    phases : foncier, developpement, specifique, affutage, recuperation, avec leurs dates ; sans phases, un découpage
    par défaut est proposé (affûtage de 1 à 2 semaines, spécifique de 3 à 6, puis développement et foncier), à ajuster
    selon le niveau, l'historique et le temps disponible. Chaque plan de 3 semaines doit ensuite suivre la phase en cours
    (contexte_du_jour la donne) ; l'app affiche le cycle dans l'onglet Plan."""
    uid = _uid()
    try:
        jour_objectif = date.fromisoformat(date_objectif)
    except ValueError as exc:
        raise ToolError("date_objectif attendue au format AAAA-MM-JJ.") from exc
    ajd = _aujourdhui()
    liste = [p.model_dump(exclude_none=True) for p in phases] if phases else periodisation.proposer(jour_objectif, ajd)
    for p in liste:
        p.setdefault("but", periodisation.PHASES.get(p["nom"], ""))
        try:
            if date.fromisoformat(p["debut"]) > date.fromisoformat(p["fin"]):
                raise ToolError(f"Phase {p['nom']} : début après la fin.")
        except ValueError as exc:
            raise ToolError("Dates des phases attendues au format AAAA-MM-JJ.") from exc
    liste.sort(key=lambda p: p["debut"])

    def changer(etat: dict[str, Any]) -> dict[str, Any]:
        etat["cycle"] = {"cree": ajd.isoformat(), "objectif": {"nom": objectif[:120], "date": date_objectif}, "phases": liste}
        return {"cycle": etat["cycle"], "phase_en_cours": periodisation.phase_du(etat["cycle"], ajd)}

    return await _modifier(uid, changer)


TypeEvenement = Literal["A", "B", "C", "indispo"]


def _evenements(etat: dict[str, Any]) -> list[dict[str, Any]]:
    """Calendrier de l'athlète (etat.evenements), avec l'objectif du cycle et celui du profil comme courses A
    s'ils n'y figurent pas (même date)."""
    evts = [dict(e) for e in etat.get("evenements") or []]
    objectif_cycle = (etat.get("cycle") or {}).get("objectif") or {}
    profil = etat.get("profil") or {}
    if objectif_cycle.get("date") and not any(e.get("date") == objectif_cycle["date"] for e in evts):
        nom = objectif_cycle.get("nom") or (profil.get("objectif") if profil.get("dateObjectif") == objectif_cycle["date"] else "")
        evts.append({"id": "cycle", "nom": nom or "Objectif du cycle", "date": objectif_cycle["date"], "type": "A"})
    if profil.get("dateObjectif") and not any(e.get("date") == profil["dateObjectif"] for e in evts):
        evts.append({"id": "profil", "nom": profil.get("objectif") or "Objectif", "date": profil["dateObjectif"], "type": "A"})
    return sorted(evts, key=lambda e: e.get("date", ""))


@mcp.tool()
async def calendrier() -> list[dict[str, Any]]:
    """Calendrier de l'athlète : courses (A = objectif majeur qui structure le cycle, B = course importante avec un
    mini-affûtage de 5 à 7 jours, C = course de préparation, traitée comme une séance dure) et indisponibilités
    (vacances, déplacement, semaine chargée : pas de séance prévue, ou adaptée). Aussi dans contexte_du_jour."""
    return _evenements(await _lire(_uid()))


@mcp.tool()
async def ajouter_evenement(nom: str, date_evenement: str, type_evenement: TypeEvenement,
                            sport: Sport | None = None, fin: str | None = None, notes: str | None = None) -> str:
    """Ajoute au calendrier de l'athlète une course (type A, B ou C) ou une indisponibilité (type indispo, avec fin
    pour une période). date_evenement et fin au format AAAA-MM-JJ. L'athlète peut aussi les saisir dans l'app (Profil)."""
    uid = _uid()
    for d in (date_evenement, fin):
        if d:
            try:
                date.fromisoformat(d)
            except ValueError as exc:
                raise ToolError("Dates attendues au format AAAA-MM-JJ.") from exc

    def changer(etat: dict[str, Any]) -> str:
        evt = {"id": _id(), "nom": nom.strip()[:120], "date": date_evenement, "type": type_evenement}
        if sport:
            evt["sport"] = sport
        if fin and fin > date_evenement:
            evt["fin"] = fin
        if notes:
            evt["notes"] = notes.strip()[:300]
        etat.setdefault("evenements", []).append(evt)
        return f"Ajouté au calendrier ({evt['id']})."

    return await _modifier(uid, changer)


@mcp.tool()
async def supprimer_evenement(id_evenement: str) -> str:
    """Retire un événement du calendrier (identifiant donné par calendrier ou contexte_du_jour)."""
    uid = _uid()

    def changer(etat: dict[str, Any]) -> str:
        avant = len(etat.get("evenements") or [])
        etat["evenements"] = [e for e in etat.get("evenements") or [] if e.get("id") != id_evenement]
        if len(etat["evenements"]) == avant:
            raise ToolError("Événement introuvable (l'objectif du profil se change avec modifier_profil).")
        return "Retiré du calendrier."

    return await _modifier(uid, changer)


CategorieMemoire = Literal["sante", "preference", "reponse", "contrainte", "objectif", "autre"]
MEMOIRE_MAX = 60


@mcp.tool()
async def noter_memoire(texte: str, categorie: CategorieMemoire = "autre") -> str:
    """Mémoire du coach : note durable sur l'athlète, relue au début de chaque conversation (contexte_du_jour).
    À utiliser pour ce qui doit guider le coaching dans la durée et n'est pas déjà dans le profil : santé (blessure,
    point faible, douleur récurrente), préférences (types de séances aimées ou détestées, horaires, terrain), réponse
    à l'entraînement (« récupère mal de deux jours durs d'affilée », « progresse vite en côte avec du seuil »),
    contraintes de vie, sous-objectifs. Une phrase courte et factuelle, datée automatiquement. Pas de doublon : si une
    note devient fausse, supprime-la avec oublier_memoire puis note la nouvelle."""
    uid = _uid()
    texte = " ".join(texte.split())[:300]
    if not texte:
        raise ToolError("Note vide.")

    def changer(etat: dict[str, Any]) -> str:
        notes = etat.setdefault("memoire", [])
        if any(n.get("texte", "").lower() == texte.lower() for n in notes):
            return "Déjà noté."
        note = {"id": _id(), "date": _aujourdhui().isoformat(), "categorie": categorie, "texte": texte}
        notes.append(note)
        del notes[:-MEMOIRE_MAX]  # les plus anciennes partent au-delà de la limite
        return f"Noté ({note['id']})."

    return await _modifier(uid, changer)


@mcp.tool()
async def oublier_memoire(id_note: str) -> str:
    """Supprime une note de la mémoire du coach devenue fausse ou inutile (identifiant donné par contexte_du_jour)."""
    uid = _uid()

    def changer(etat: dict[str, Any]) -> str:
        avant = len(etat.get("memoire") or [])
        etat["memoire"] = [n for n in etat.get("memoire") or [] if n.get("id") != id_note]
        if len(etat["memoire"]) == avant:
            raise ToolError("Note introuvable.")
        return "Note supprimée."

    return await _modifier(uid, changer)


@mcp.tool()
async def plan() -> dict[str, Any] | None:
    """Plan d'entraînement en cours, avec l'état de chaque séance (fait, autrement = une autre activité à la place, rattachée dans activite, saute ou vide = à faire)."""
    return (await _lire(_uid())).get("plan")


class Cible(BaseModel):
    type: Literal["zone_fc", "fc", "allure", "puissance", "zone_puissance", "ftp"]
    min: float | None = Field(default=None, description="fc en bpm, allure en min/km (4.5 = 4:30), puissance en W, ftp en %")
    max: float | None = None
    zone: int | None = Field(default=None, description="Zone (1 à 5 pour la FC, 1 à 7 pour la puissance)")


class EtapeSimple(BaseModel):
    type: Literal["echauffement", "effort", "recuperation", "retour_au_calme", "repos"]
    duree_s: int | None = Field(default=None, ge=1, le=36000, description="Durée en secondes")
    distance_m: int | None = Field(default=None, ge=1, le=300000, description="Ou distance en mètres")
    cible: Cible | None = None
    note: str | None = Field(default=None, description="Consigne courte affichée sur la montre")


class Etape(EtapeSimple):
    type: Literal["echauffement", "effort", "recuperation", "retour_au_calme", "repos", "repetition"]
    sport: Literal["course", "trail", "velo", "natation"] | None = Field(
        default=None, description="Séance d'enchaînement (sport triathlon) seulement : le sport de cette étape et des "
        "suivantes, jusqu'au prochain changement. Chaque partie de course ou de vélo devient un entraînement Garmin à part.")
    repetitions: int | None = Field(default=None, ge=1, le=50, description="Pour une répétition : nombre de fois")
    etapes: list[EtapeSimple] | None = Field(default=None, description="Pour une répétition : les étapes répétées (ex. effort puis récupération)")


class Exercice(BaseModel):
    nom: str = Field(description="Nom de l'exercice, ex. « Squat goblet », « Nordic hamstrings », « Gainage planche »")
    series: int = Field(ge=1, le=20, description="Nombre de séries")
    repetitions: str | None = Field(default=None, description="Répétitions par série, ex. « 8 », « 8-10 », « 6 par jambe »")
    duree_s: int | None = Field(default=None, ge=1, le=3600, description="Ou durée par série en secondes (gainage, isométrie)")
    charge: str | None = Field(default=None, description="Ex. « 2 × 12 kg », « poids du corps », « élastique moyen », « RPE 7 »")
    repos_s: int | None = Field(default=None, ge=0, le=600, description="Repos entre les séries, en secondes")
    consigne: str | None = Field(default=None, description="Point technique ou tempo, ex. « descente en 3 s »")


class Alternative(BaseModel):
    pour: str = Field(description="Dans quel cas la choisir, ex. « Si fatigue », « Si peu de temps », « En intérieur »")
    sport: Sport
    titre: str = Field(description="Titre court")
    duree: int = Field(ge=0, le=600, description="Durée en minutes")
    intensite: Intensite
    details: str = Field(description="Contenu précis de la séance")
    etapes: list[Etape] = Field(default_factory=list, description="Structure étape par étape (facultatif)")
    exercices: list[Exercice] = Field(default_factory=list, description="Pour une séance de renfo ou de musculation : les exercices")


class Seance(BaseModel):
    jour: str = Field(description="Date AAAA-MM-JJ")
    sport: Sport
    titre: str = Field(description="Titre court, ex. « Footing + 6 lignes droites »")
    duree: int = Field(ge=0, le=600, description="Durée en minutes")
    intensite: Intensite
    details: str = Field(description="Contenu précis : échauffement, corps de séance, retour au calme, allures ou zones")
    objectif: str = Field(default="", description="L'intérêt de la séance en une courte phrase, affichée dans le plan simplifié (ex. « Développer la VMA », « Endurance fondamentale, récupération active »)")
    alternatives: list[Alternative] = Field(default_factory=list, description="1 à 3 variantes que l'utilisateur peut choisir à la place")
    etapes: list[Etape] = Field(default_factory=list, description="Structure étape par étape, pour l'envoyer sur la montre Garmin ou dans Zwift : échauffement, efforts (souvent dans une répétition effort + récupération), retour au calme, avec des cibles (zones de FC, allures, puissance ou % de FTP)")
    exercices: list[Exercice] = Field(default_factory=list, description="Pour une séance de renfo ou de musculation (sport « renfo ») : les exercices, avec séries, répétitions ou durée, charge et repos ; elle peut alors partir sur la montre Garmin comme séance de musculation")


class Semaine(BaseModel):
    debut: str = Field(description="Date AAAA-MM-JJ du premier jour")
    theme: str = Field(description="Ex. « Reprise en endurance », « Semaine allégée »")
    seances: list[Seance] = Field(description="Une entrée par séance ; pas d'entrée pour les jours de repos")


@mcp.tool()
async def enregistrer_plan(resume: str, semaines: list[Semaine], conseils: list[str]) -> str:
    """Enregistre un nouveau plan d'entraînement (remplace le précédent) ; il apparaît aussitôt
    dans l'app. resume : 2 à 3 phrases sur la logique du plan. conseils : 2 à 4 conseils pratiques.
    Donne à chaque séance de course, de trail et de vélo ses etapes (échauffement, répétitions, retour au calme,
    avec cibles), indispensables pour l'envoyer sur la montre Garmin ou dans Zwift.
    L'état des séances déjà faites est conservé quand le jour et le sport correspondent."""
    uid = _uid()
    if not semaines or not any(w.seances for w in semaines):
        raise ToolError("Le plan ne contient aucune séance.")
    ajd = _aujourdhui()
    try:  # les 5 dernières semaines réelles, pour vérifier la progression de la charge
        recentes = await anyio.to_thread.run_sync(base.lire_activites, uid, (ajd - timedelta(days=35)).isoformat())
    except Exception:
        recentes = []

    def changer(etat: dict[str, Any]) -> str:
        anciennes = [s for s in _seances(etat) if s.get("etat")]
        nouvelles = []
        for w in semaines[:6]:
            seances = []
            for s in w.seances[:14]:
                seance = {"id": _id(), **s.model_dump(exclude_none=True)}
                seance["alternatives"] = seance["alternatives"][:3]
                avant = next((x for x in anciennes if x.get("jour") == s.jour and x.get("sport") == s.sport), None)
                if avant:
                    seance["etat"] = avant["etat"]
                seances.append(seance)
            nouvelles.append({"debut": w.debut, "theme": w.theme, "seances": seances})
        etat["plan"] = {"cree": _aujourdhui().isoformat(), "resume": resume, "conseils": conseils[:6], "semaines": nouvelles}
        message = f"Plan enregistré : {sum(len(w['seances']) for w in nouvelles)} séances sur {len(nouvelles)} semaines."
        # Les séances de course, trail et vélo doivent être structurées pour partir sur la montre ou dans Zwift
        a_structurer = [s for w in nouvelles for s in w["seances"] if s["sport"] in ("course", "trail", "velo") and not s.get("etapes")]
        if a_structurer:
            message += (f" Séances de course, trail ou vélo sans étapes (pas encore envoyables sur la montre ni dans "
                        f"Zwift) : {len(a_structurer)}, ids " + ", ".join(s["id"] for s in a_structurer) + ".")
        sans_exercices = [s for w in nouvelles for s in w["seances"] if s["sport"] == "renfo" and not s.get("exercices")]
        if sans_exercices:
            message += (f" Séances de renfo sans exercices : {len(sans_exercices)}, ids "
                        + ", ".join(s["id"] for s in sans_exercices) + ".")
        # Garde-fous : progression de la charge, séances dures, semaine allégée, affûtage
        alertes = garde_fous.verifier(nouvelles, recentes, etat.get("profil") or {}, ajd, _evenements(etat))
        alertes += periodisation.verifier_phases(nouvelles, etat.get("cycle"))
        if not etat.get("cycle") and any(e.get("type") == "A" and e.get("date", "") >= ajd.isoformat() for e in _evenements(etat)):
            alertes.append("Pas encore de cycle vers l'objectif : les plans ne s'inscrivent dans aucune phase.")
        if alertes:
            message += "\n\nPoints relevés par les garde-fous de Cloach sur ce plan :\n- " + "\n- ".join(alertes)
        return message

    return await _modifier(uid, changer)


@mcp.tool()
async def structurer_seance(id_seance: str, etapes: list[Etape] | None = None,
                            exercices: list[Exercice] | None = None) -> str:
    """Donne (ou remplace) la structure d'une séance du plan, pour qu'elle puisse partir sur la montre Garmin
    ou dans Zwift. etapes (course, trail, vélo), ex. de fractionné : échauffement 15 min zone_fc 2, répétition
    6 fois [effort 3 min allure 4:10-4:20, récupération 2 min zone_fc 1], retour au calme 10 min.
    exercices (renfo, musculation), ex. : Squat goblet 4 × 8 à 16 kg, repos 90 s ; Gainage planche 3 × 45 s."""
    uid = _uid()
    if not etapes and not exercices:
        raise ToolError("Donne les etapes (course, trail, vélo) ou les exercices (renfo).")

    def changer(etat: dict[str, Any]) -> str:
        seance = next((x for x in _seances(etat) if x.get("id") == id_seance), None)
        if not seance:
            raise ToolError("Séance introuvable dans le plan.")
        if etapes:
            seance["etapes"] = [e.model_dump(exclude_none=True) for e in etapes]
        if exercices:
            seance["exercices"] = [e.model_dump(exclude_none=True) for e in exercices]
        seance.pop("garmin", None)
        quoi = f"{len(etapes)} étapes" if etapes else f"{len(exercices or [])} exercices"
        return f"Séance « {seance.get('titre', '')} » structurée ({quoi}) : elle peut partir sur la montre depuis l'app."

    return await _modifier(uid, changer)


@mcp.tool()
async def envoyer_seance_garmin(id_seance: str, alternative: int | None = None) -> str:
    """Crée dans Garmin Connect l'entraînement d'une séance structurée et le programme au jour prévu : la
    montre le reçoit à la synchronisation suivante. alternative : numéro (à partir de 0) d'une alternative de
    la séance à envoyer à la place (ou en plus) de la séance elle-même."""
    uid = _uid()
    try:
        r = await anyio.to_thread.run_sync(garmins.entrainement, uid, id_seance, alternative)
    except CompteAbsent as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc
    return f"Entraînement Garmin créé et programmé le {r['programme']}."


@mcp.tool()
async def forme_du_jour() -> dict[str, Any]:
    """Garmin, en un appel : les signaux de récupération du jour (score de sommeil, statut de VFC, Body Battery,
    FC de repos et sa moyenne sur 7 jours, stress, Training Readiness si la montre le fournit)."""
    uid = _uid()
    try:
        return await anyio.to_thread.run_sync(garmins.forme, uid, _aujourdhui().isoformat())
    except CompteAbsent as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc


@mcp.tool()
async def vap_activite(id_activite: str) -> dict[str, Any]:
    """Garmin : VAP (allure ajustée à la pente, comme Strava) et allure en mouvement d'une sortie de course
    ou de trail, en minutes par km, calculées à partir de son profil détaillé et gardées avec l'activité."""
    uid = _uid()
    try:
        return await anyio.to_thread.run_sync(garmins.vap, uid, id_activite)
    except CompteAbsent as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc


@mcp.tool()
async def records_garmin() -> list[dict[str, Any]]:
    """Garmin : records personnels (meilleurs efforts) : meilleurs temps sur 1 km, 1 mile, 5 km, 10 km,
    semi-marathon et marathon (valeur en secondes), plus longues sorties (valeur en mètres), avec la date
    et l'activité. Les records sans nom sont d'autres types Garmin (pas, vélo…)."""
    uid = _uid()
    try:
        return await anyio.to_thread.run_sync(garmins.records, uid)
    except CompteAbsent as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc


@mcp.tool()
async def avis_du_jour(
    verdict: Literal["garder", "alleger", "remplacer", "repos"], explication: str,
    id_seance: str | None = None, remplacement: Alternative | None = None,
) -> str:
    """Enregistre ton verdict sur la séance du jour, affiché dans le Calendrier de l'app : garder, alleger,
    remplacer ou repos, avec une explication courte qui cite les données de forme. Avec id_seance et
    remplacement (pour alleger ou remplacer), la séance prévue est remplacée ; elle reste disponible dans
    ses alternatives (« Prévu initialement ») si l'utilisateur préfère la faire quand même."""
    uid = _uid()

    def changer(etat: dict[str, Any]) -> str:
        message = "Avis enregistré"
        if id_seance and remplacement:
            seance = next((x for x in _seances(etat) if x.get("id") == id_seance), None)
            if not seance:
                raise ToolError("Séance introuvable dans le plan.")
            initiale = {k: seance.get(k) for k in ("sport", "titre", "duree", "intensite", "details", "etapes") if seance.get(k) is not None}
            nouvelle = remplacement.model_dump(exclude_none=True)
            nouvelle.pop("pour", None)
            seance.pop("etapes", None)
            seance.pop("garmin", None)  # l'entraînement envoyé sur la montre ne correspond plus
            seance.update(nouvelle)
            alternatives = [a for a in seance.get("alternatives") or [] if a.get("pour") != "Prévu initialement"]
            seance["alternatives"] = [{"pour": "Prévu initialement", **initiale}, *alternatives][:4]
            message += f" ; séance remplacée par « {remplacement.titre} »"
        etat["avisDuJour"] = {"date": _aujourdhui().isoformat(), "verdict": verdict,
                              "explication": explication[:1500], "id": id_seance}
        return message + "."

    return await _modifier(uid, changer)


@mcp.tool()
async def marquer_seance(id_seance: str, etat_seance: Literal["fait", "autrement", "saute", "a_faire"]) -> str:
    """Coche une séance du plan comme faite, faite autrement (une autre activité à la place), sautée, ou de
    nouveau à faire (identifiant donné par plan ou contexte_du_jour)."""
    uid = _uid()

    def changer(etat: dict[str, Any]) -> str:
        seance = next((s for s in _seances(etat) if s.get("id") == id_seance), None)
        if not seance:
            raise ToolError("Séance introuvable dans le plan.")
        seance["etat"] = "" if etat_seance == "a_faire" else etat_seance
        return f"Séance « {seance.get('titre', '')} » du {seance.get('jour')} : {etat_seance}."

    return await _modifier(uid, changer)


@mcp.tool()
async def journal(jours: int = 42) -> list[dict[str, Any]]:
    """Séances notées par l'utilisateur (date, sport, durée, distance, ressenti 1-5, notes) sur les derniers jours."""
    limite = (_aujourdhui() - timedelta(days=max(1, min(jours, 365)))).isoformat()
    etat = await _lire(_uid())
    return sorted((s for s in etat.get("journal", []) if s.get("date", "") >= limite), key=lambda s: s.get("date", ""))


@mcp.tool()
async def noter_seance(
    date_seance: str, sport: Sport, duree: int, distance_km: float | None = None,
    ressenti: int | None = None, notes: str = "",
) -> str:
    """Ajoute une séance au journal (date AAAA-MM-JJ, durée en minutes, ressenti de 1 = épuisé à 5 = excellent)
    et coche la séance du plan prévue ce jour-là pour ce sport. À utiliser pour une séance que la montre n'a
    pas enregistrée, ou pour ajouter le ressenti et les remarques de l'utilisateur sur une activité Garmin
    (mêmes date, sport et durée : l'app les rattache à l'activité). N'y recopie pas une activité Garmin
    sans rien y ajouter : elle est déjà affichée."""
    uid = _uid()
    try:
        date.fromisoformat(date_seance)
    except ValueError:
        raise ToolError("Date attendue au format AAAA-MM-JJ.")

    def changer(etat: dict[str, Any]) -> str:
        etat.setdefault("journal", []).append({
            "id": _id(), "date": date_seance, "sport": sport, "duree": max(0, min(duree, 900)),
            "distance": distance_km, "ressenti": ressenti if ressenti in (1, 2, 3, 4, 5) else None,
            "notes": notes[:1000],
        })
        prevue = next((s for s in _seances(etat) if s.get("jour") == date_seance and s.get("sport") == sport and not s.get("etat")), None)
        if prevue:
            prevue["etat"] = "fait"
        return "Séance notée" + (f" ; « {prevue.get('titre', '')} » cochée dans le plan." if prevue else ".")

    return await _modifier(uid, changer)


@mcp.tool()
async def modifier_profil(
    objectif: str | None = None, date_objectif: str | None = None, niveau: str | None = None,
    seances_semaine: int | None = None, jours_disponibles: list[str] | None = None,
    contraintes: str | None = None, sports: list[Sport] | None = None, ftp: int | None = None,
    poids: float | None = Field(default=None, ge=30, le=200),
    seuil_course: int | None = Field(default=None, ge=100, le=900),
    sport_prioritaire: Sport | None = None,
) -> dict[str, Any]:
    """Met à jour le profil sportif (seuls les champs donnés changent) : objectif, date de l'objectif
    (AAAA-MM-JJ, celle d'une course ou d'un défi, comptée comme course A : jamais des vacances ni un séjour), niveau, séances par semaine, jours disponibles (lundi…dimanche), contraintes ou
    blessures, sports pratiqués, FTP vélo en watts, poids en kg (pour les W/kg), seuil de puissance course en
    watts (puissance Garmin tenue environ 1 h), sport à privilégier (les séances de renfo du plan lui sont
    adaptées). Renvoie le profil à jour."""
    uid = _uid()
    changements = {
        "objectif": objectif, "dateObjectif": date_objectif, "niveau": niveau,
        "seancesSemaine": str(seances_semaine) if seances_semaine is not None else None,
        "jours": [j for j in (jours_disponibles or []) if j in JOURS] if jours_disponibles is not None else None,
        "contraintes": contraintes, "sports": sports,
        "ftp": str(ftp) if ftp else None,
        "poids": f"{poids:g}" if poids else None,
        "seuilCourse": str(seuil_course) if seuil_course else None,
        "sportPrioritaire": sport_prioritaire,
    }

    def changer(etat: dict[str, Any]) -> dict[str, Any]:
        profil = etat.setdefault("profil", {})
        profil.update({k: v for k, v in changements.items() if v is not None})
        return profil

    return await _modifier(uid, changer)


# ---------- Historique des activités (table activites) ----------

CHAMPS_HISTORIQUE = ("id", "debut", "sport", "type", "nom", "distance_km", "duree_min", "denivele_m",
                     "fc_moy", "fc_max", "charge", "te_aerobie", "te_anaerobie", "puissance_moy", "puissance_norm",
                     "vap_min_km", "allure_mouvement_min_km")


def _compacte(a: dict[str, Any], commentaires: dict[str, Any] | None = None,
              avis_coachs: dict[str, Any] | None = None) -> dict[str, Any]:
    """Activité sans les champs vides, avec le ressenti et le commentaire laissés par l'utilisateur dans l'app."""
    compacte = {k: a[k] for k in CHAMPS_HISTORIQUE if a.get(k) not in (None, "")}
    # Allure moyenne (course, trail) en min/km ; la VAP (allure ajustée à la pente) est calculée à la
    # demande à partir du profil de la sortie (outil vap_activite) et gardée avec l'activité
    km, minutes = float(a.get("distance_km") or 0), float(a.get("duree_min") or 0)
    if km > 0 and minutes > 0 and a.get("sport") in ("course", "trail"):
        compacte["allure_min_km"] = round(minutes / km, 2)
    avis = (commentaires or {}).get(str(a.get("id")))
    avis_coach = (avis_coachs or {}).get(str(a.get("id")))
    if avis_coach:
        compacte["avis_coach"] = avis_coach.get("texte")
    if avis:
        compacte["ressenti"] = avis.get("ressenti")
        compacte["commentaire"] = avis.get("notes")
    return compacte


async def _activites(uid: str, debut: str | None, fin: str | None, sport: str | None,
                     complet: bool = False) -> list[dict[str, Any]]:
    try:
        return await anyio.to_thread.run_sync(base.lire_activites, uid, debut, fin, sport, complet)
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc


@mcp.tool()
async def historique(debut: str | None = None, fin: str | None = None, sport: Sport | None = None) -> dict[str, Any]:
    """Détail des activités importées entre deux dates (AAAA-MM-JJ, incluses), éventuellement pour un sport.
    Au plus 300 activités (les plus récentes) : pour une longue période, commence par statistiques."""
    uid = _uid()
    activites = await _activites(uid, debut, fin, sport)
    etat = await _lire(uid)
    return {
        "nombre": len(activites),
        "tronque": len(activites) > 300,
        "activites": [_compacte(a, etat.get("commentaires"), etat.get("avisSeances")) for a in activites[-300:]],
    }


def _sorties(activites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Recolle une sortie enregistrée en plusieurs morceaux (même jour, même famille de sport, relancée
    moins de 30 min après la fin du morceau précédent) : utile pour les records."""
    famille = lambda s: "pied" if s in ("course", "trail") else s
    triees = sorted((a for a in activites if len(str(a.get("debut") or "")) >= 16), key=lambda a: a["debut"])
    resultat: list[dict[str, Any]] = []
    for a in triees:
        debut = datetime.fromisoformat(str(a["debut"]))
        fin = debut + timedelta(minutes=float(a.get("duree_min") or 0))
        prec = resultat[-1] if resultat else None
        if (prec and prec["jour"] == a["jour"] and famille(prec["sport"]) == famille(a["sport"])
                and timedelta(0) <= debut - prec["_fin"] <= timedelta(minutes=30)):
            for k in ("distance_km", "duree_min", "denivele_m", "charge"):
                prec[k] = float(prec.get(k) or 0) + float(a.get(k) or 0)
            prec["nom"] = f"{prec.get('nom', '')} + {a.get('nom', '')}"
            prec["_fin"] = fin
        else:
            resultat.append({**a, "_fin": fin})
    for a in resultat:
        a.pop("_fin", None)
    return resultat + [a for a in activites if len(str(a.get("debut") or "")) < 16]


def _ajouter(total: dict[str, Any], a: dict[str, Any]) -> None:
    total["seances"] += 1
    total["km"] += float(a.get("distance_km") or 0)
    total["heures"] += float(a.get("duree_min") or 0) / 60
    total["denivele_m"] += float(a.get("denivele_m") or 0)
    total["charge"] += float(a.get("charge") or 0)


def _vide() -> dict[str, Any]:
    return {"seances": 0, "km": 0.0, "heures": 0.0, "denivele_m": 0.0, "charge": 0.0}


def _arrondir(t: dict[str, Any]) -> dict[str, Any]:
    return {k: round(v, 1) if isinstance(v, float) else v for k, v in t.items()}


@mcp.tool()
async def statistiques(
    regroupement: Literal["semaine", "mois", "annee"] = "mois",
    debut: str | None = None, fin: str | None = None, sport: Sport | None = None,
) -> dict[str, Any]:
    """Totaux de l'historique importé (séances, km, heures, dénivelé, charge Garmin) par semaine
    (lundi), mois ou année, avec les totaux par sport et les records. Sans dates : tout l'historique."""
    activites = await _activites(_uid(), debut, fin, sport)
    if not activites:
        return {"nombre": 0, "message": "Aucune activité importée sur cette période : l'utilisateur peut importer son historique dans l'app (Profil → Garmin)."}
    periodes: dict[str, dict[str, Any]] = {}
    par_sport: dict[str, dict[str, Any]] = {}
    for a in activites:
        j = date.fromisoformat(str(a["jour"]))
        cle = ((j - timedelta(days=j.weekday())).isoformat() if regroupement == "semaine"
               else j.isoformat()[:7] if regroupement == "mois" else str(j.year))
        _ajouter(periodes.setdefault(cle, _vide()), a)
        _ajouter(par_sport.setdefault(a["sport"], _vide()), a)
    entieres = _sorties(activites)
    record = lambda champ, filtre=None: max(
        (a for a in entieres if a.get(champ) and (filtre is None or a["sport"] in filtre)),
        key=lambda a: float(a[champ]), default=None)
    records = {
        "plus_longue_course": record("distance_km", {"course", "trail"}),
        "plus_longue_sortie_velo": record("distance_km", {"velo"}),
        "plus_gros_denivele": record("denivele_m"),
        "plus_longue_duree": record("duree_min"),
        "plus_grosse_charge": record("charge"),
    }
    return {
        "nombre": len(activites),
        "du": activites[0]["jour"], "au": activites[-1]["jour"],
        "par_periode": {k: _arrondir(v) for k, v in sorted(periodes.items())},
        "par_sport": {k: _arrondir(v) for k, v in par_sport.items()},
        "records": {k: _compacte(v) for k, v in records.items() if v},
    }


@mcp.tool()
async def avis_seance(texte: str, id_activite: str | None = None, id_seance: str | None = None) -> str:
    """Enregistre ton avis de coach sur une séance réalisée : le même avis, complet, que celui que tu donnes à
    l'athlète dans la conversation, pas un résumé. Mise en forme lue par l'app : paragraphes séparés par une ligne
    vide, intertitres en **gras** (« **Dans ta préparation.** », « **Déroulé.** », « **Comparaison avec le plan.** »,
    « **Pour la suite :** »), listes à tirets ; 5 000 caractères au plus. Il s'affiche dans l'app sous l'activité ou la séance.
    id_activite : l'activité Garmin (historique, contexte_du_jour) ; id_seance : la séance du plan, si elle
    a été faite sans activité enregistrée. Remplace l'avis précédent sur la même séance."""
    uid = _uid()
    if not id_activite and not id_seance:
        raise ToolError("Indique l'activité (id_activite) ou la séance (id_seance) concernée.")

    def changer(etat: dict[str, Any]) -> str:
        cle = str(id_activite) if id_activite else f"seance:{id_seance}"
        etat.setdefault("avisSeances", {})[cle] = {"date": _aujourdhui().isoformat(), "texte": texte[:5000],
                                                   "seance": id_seance}
        d = etat.get("demandeCoach") or {}
        if d.get("type") == "avis_seance" and (d.get("activite") == str(id_activite or "") or d.get("seance") == id_seance):
            d["traitee"] = True
        return "Avis enregistré : il s'affiche dans l'app sous la séance."

    return await _modifier(uid, changer)


@mcp.tool()
async def enregistrer_analyse(texte: str) -> str:
    """Enregistre ton commentaire sur l'historique de l'utilisateur (quelques paragraphes en texte simple,
    listes à tirets possibles) ; il s'affiche dans l'onglet Stats de l'app et remplace le précédent."""
    uid = _uid()

    def changer(etat: dict[str, Any]) -> str:
        etat["analyse"] = {"date": _aujourdhui().isoformat(), "texte": texte[:6000]}
        return "Analyse enregistrée : elle apparaît dans l'onglet Stats de l'app."

    return await _modifier(uid, changer)


@mcp.tool()
async def profil_terrain(semaines: int = 8, sport: Literal["course", "velo"] = "course",
                         tout_l_historique: bool = False) -> dict[str, Any]:
    """Synthèse par terrain (plat, montée, descente) des sorties des dernières semaines, en course + trail
    (sport « course ») ou à vélo (sport « velo », séparé en « dehors » et « home_trainer » : sur Zwift la
    pente est virtuelle mais la résistance la suit). Meilleurs efforts par durée (30 s à 1 h, clés en
    secondes) en puissance, vitesse (m/s) et VAM (m/h, vitesse verticale de descente pour la descente),
    avec la sortie où chacun a été fait et l'évolution par rapport aux semaines précédentes de même durée ;
    moyennes par terrain (part du temps, vitesse, puissance, FC, cadence : pas/min en course, tr/min à
    vélo ; en course aussi VAP, foulée, temps de contact et ratio vertical si mesurés) et par tranche de
    pente ; puissances aussi en W/kg si le poids est au profil, et en % du seuil (seuil course, ou FTP
    à vélo) ; montées (nombre, VAM et pente médianes, fin : fléchit, régulier ou accélère) ; constats
    calculés. Sans capteur de puissance dehors, le vélo n'a que vitesse, VAM, FC et cadence. Les sorties
    pas encore analysées le sont au passage (8 au plus par appel, Garmin requis). Sers-t'en pour repérer
    le terrain le plus faible au regard de l'objectif et cibler les séances, puis enregistre ton
    commentaire avec enregistrer_analyse_terrain (avec le même sport). tout_l_historique : synthèse de
    toutes les sorties analysées (records de tous les temps, sans comparaison), dont l'app peut lancer
    l'analyse par lots."""
    uid = _uid()
    velo = sport == "velo"
    sports = ("velo",) if velo else ("course", "trail")
    semaines = max(2, min(26, semaines))
    debut = "0000" if tout_l_historique else (_aujourdhui() - timedelta(weeks=semaines)).isoformat()
    debut_avant = None if tout_l_historique else (_aujourdhui() - timedelta(weeks=2 * semaines)).isoformat()

    async def lire() -> list[dict[str, Any]]:
        # La période et celle d'avant, de même durée, pour mesurer l'évolution
        return [a for a in await _activites(uid, debut_avant, None, None, True) if a.get("sport") in sports]

    a_analyser = lambda lignes: [a for a in lignes if ((a.get("terrains") or {}).get("v") or 0) < terrains.version(a.get("sport"))
                                 and str(a.get("id", "")).isdigit() and float(a.get("distance_km") or 0) >= 1]
    lignes = await lire()
    probleme = None
    branche = bool(a_analyser(lignes)) and await anyio.to_thread.run_sync(garmins.branche, uid)
    if branche:
        # Les plus récentes d'abord, une à la fois, avec une pause : Garmin n'aime pas les rafales
        for a in sorted(a_analyser(lignes), key=lambda x: str(x.get("debut") or x["jour"]), reverse=True)[:8]:
            try:
                await anyio.to_thread.run_sync(garmins.vap, uid, str(a["id"]), "velo" if velo else None)
            except Exception as exc:
                probleme = _causes(exc)
                break
            await anyio.sleep(1)
        lignes = await lire()
    etat_compte = await _lire(uid)
    profil_sportif = etat_compte.get("profil") or {}
    lignes = _sans_exclusions(lignes, etat_compte.get("exclusions"))
    poids = puissance.nombre(profil_sportif.get("poids"))
    champ_seuil = "ftp" if velo else "seuilCourse"
    seuil = puissance.nombre(profil_sportif.get(champ_seuil)) or (puissance.estimer_seuil(lignes) or {}).get("valeur")
    synthese = lambda liste: terrains.profil([a for a in liste if str(a["jour"]) >= debut],
                                             [a for a in liste if str(a["jour"]) < debut], poids, seuil)
    if velo:
        interieur = lambda a: a.get("type") in ("virtual_ride", "indoor_cycling")
        resultat = {"dehors": synthese([a for a in lignes if not interieur(a)]),
                    "home_trainer": synthese([a for a in lignes if interieur(a)])}
        resultat["sorties"] = resultat["dehors"]["sorties"] + resultat["home_trainer"]["sorties"]
    else:
        resultat = synthese(lignes)
    if not poids:
        resultat["poids"] = "inconnu (pas de W/kg)"
    resultat["semaines"] = "tout l'historique" if tout_l_historique else semaines
    restant = len(a_analyser(lignes))
    if restant:
        resultat["restant_a_analyser"] = restant
        suite = (" : Garmin n'est pas branché" if not branche else f" (Garmin : {probleme})" if probleme
                 else " (chaque appel de profil_terrain en analyse quelques-unes de plus)")
        resultat["message"] = f"{restant} sortie(s) de la période ne sont pas encore analysées{suite}."
    if not resultat["sorties"] and not restant:
        resultat["message"] = f"Aucune sortie {'de vélo' if velo else 'de course ou de trail'} sur la période."
    return resultat


@mcp.tool()
async def analyser_historique(ordre: Literal["etat", "lancer", "arreter"] = "etat", pour: str | None = None,
                              tout_importer: bool = False) -> dict[str, Any]:
    """Analyse de tout l'historique (VAP et analyse par terrain de chaque sortie de course, de trail et de
    vélo), en tâche de fond sur le serveur : une sortie à la fois, les plus récentes d'abord, avec une pause
    entre deux appels à Garmin, et une pause plus longue si Garmin freine. « lancer » la démarre (ou la
    reprend là où elle s'était arrêtée), « etat » donne l'avancement (faites, total, erreurs), « arreter »
    l'interrompt. Compte environ 5 secondes par sortie. Garmin requis. Réservé aux administrateurs de Cloach :
    pour les autres, l'app analyse les sorties par lots, les plus parlantes d'abord. pour : e-mail d'un autre
    compte Cloach, à n'utiliser qu'avec l'accord de cet utilisateur ; tout_importer : importe d'abord tout son
    historique Garmin (année par année). Les zones sont recalculées à la fin."""
    uid = _uid()
    if not await anyio.to_thread.run_sync(base.est_admin, uid):
        raise ToolError("Réservé aux administrateurs de Cloach : l'utilisateur peut analyser ses sorties par lots dans l'app (Stats → Selon le relief).")
    if pour:
        cible = await anyio.to_thread.run_sync(base.uid_par_email, pour)
        if not cible:
            raise ToolError(f"Aucun compte Cloach pour {pour}.")
        print(f"Administrateur {uid} : analyse_historique {ordre} pour {cible}", flush=True)
        uid = cible
    if ordre == "lancer" and tout_importer:
        if not await anyio.to_thread.run_sync(garmins.branche, uid):
            raise ToolError("Garmin n'est pas branché sur ce compte.")
        return await anyio.to_thread.run_sync(garmins.lancer_lot, uid, True)
    if ordre == "lancer":
        if not await anyio.to_thread.run_sync(garmins.branche, uid):
            raise ToolError("Garmin n'est pas branché : l'utilisateur peut le faire dans l'app (Profil → Garmin).")
        return await anyio.to_thread.run_sync(garmins.lancer_lot, uid)
    if ordre == "arreter":
        return garmins.arreter_lot(uid)
    return garmins.lot(uid)


@mcp.tool()
async def importer_polar(pour: str, jours: int = Field(default=30, ge=1, le=30)) -> dict[str, Any]:
    """Relance l'import Polar d'un utilisateur (ses sorties des derniers jours, avec le profil détaillé de celles qui
    n'en ont pas, puis VAP et analyse par terrain), comme quand il ouvre l'app. Réservé aux administrateurs de
    Cloach, avec l'accord de l'utilisateur (pour : son e-mail). Renvoie le bilan de l'import."""
    uid = _uid()
    if not await anyio.to_thread.run_sync(base.est_admin, uid):
        raise ToolError("Réservé aux administrateurs de Cloach : l'utilisateur récupère ses sorties en ouvrant l'app.")
    cible = await anyio.to_thread.run_sync(base.uid_par_email, pour)
    if not cible:
        raise ToolError(f"Aucun compte Cloach pour {pour}.")
    if not await anyio.to_thread.run_sync(base.lire_jetons_polar, cible):
        raise ToolError("Polar n'est pas branché sur ce compte.")
    print(f"Administrateur {uid} : import Polar pour {cible}", flush=True)
    fin = date.today()
    try:
        return await anyio.to_thread.run_sync(polars.importer, cible, fin - timedelta(days=jours), fin)
    except RuntimeError as e:
        raise ToolError(str(e)) from e


@mcp.tool()
async def importer_archive(pour: str, lien: str | None = None) -> dict[str, Any]:
    """Importe dans le compte d'un utilisateur l'archive de ses sorties qu'il a confiée (export Polar
    « Télécharger mes données », export Strava, zip de fichiers FIT, GPX ou TCX), depuis un lien de partage
    Google Drive ou une adresse https : le serveur la télécharge, crée les sorties manquantes, garde le profil
    détaillé de chacune (même déjà importée), analyse par terrain la course, le trail et le vélo, puis recalcule
    les zones. Tâche de fond : sans lien, donne l'avancement. Réservé aux administrateurs de Cloach, avec
    l'accord de l'utilisateur (pour : son e-mail)."""
    uid = _uid()
    if not await anyio.to_thread.run_sync(base.est_admin, uid):
        raise ToolError("Réservé aux administrateurs de Cloach : l'utilisateur importe ses fichiers dans l'app (Profil).")
    cible = await anyio.to_thread.run_sync(base.uid_par_email, pour)
    if not cible:
        raise ToolError(f"Aucun compte Cloach pour {pour}.")
    if not lien:
        return fichiers.archive(cible)
    print(f"Administrateur {uid} : import d'archive pour {cible}", flush=True)
    try:
        return fichiers.lancer_archive(cible, lien, garmins.vap, garmins.calculer_zones)
    except ValueError as e:
        raise ToolError(str(e)) from e


@mcp.tool()
async def mes_zones(recalculer: bool = False, sport: Literal["course", "velo"] | None = None,
                    fc_max: int | None = Field(default=None, ge=120, le=230),
                    fc_seuil1: int | None = Field(default=None, ge=80, le=220),
                    fc_seuil2: int | None = Field(default=None, ge=90, le=225),
                    reference_course: Literal["cardio", "allure"] | None = None) -> dict[str, Any]:
    """Zones personnelles de l'athlète, par famille (pied = course + trail, velo) : FC max, FC de repos, seuil 1
    (aérobie, haut de l'endurance) et seuil 2 (anaérobie), en FC et, si possible, en puissance (W) et en vitesse
    « à plat » (m/s ; allure = 1000 / 60 / vitesse min/km), avec la méthode et la confiance de chaque estimation
    (meilleures FC tenues, dérive cardiaque des sorties régulières, DFA α1 s'il a été calculé, ou saisie de
    l'athlète), et les 5 zones (récupération, endurance, tempo, seuil, VO2max) en FC, puissance et vitesse.
    Utilise ces valeurs pour les cibles des séances. recalculer : refait le calcul (sinon celui de moins de 7
    jours). Pour corriger une valeur que l'athlète connaît (test d'effort, labo) : sport (course ou velo) avec
    fc_max, fc_seuil1 et/ou fc_seuil2 ; elle prime alors sur l'estimation. Course + trail : pied.allures donne
    aussi des zones d'allure indépendantes du cardio (vitesse m/s, d'après le niveau VDOT de sa meilleure sortie
    plate des 12 derniers mois, sortie citée dans reference) ; pied.reference (fc ou allure) est la référence
    choisie par l'athlète, que reference_course change (cardio ou allure)."""
    uid = _uid()
    try:
        if reference_course:
            manuel = ((await _lire(uid)).get("zones") or {}).get("manuel") or {}
            manuel["pied"] = {**(manuel.get("pied") or {}), "reference": "allure" if reference_course == "allure" else "fc"}
            if not (sport and (fc_max or fc_seuil1 or fc_seuil2)):
                return await anyio.to_thread.run_sync(garmins.calculer_zones, uid, manuel)
        if sport and (fc_max or fc_seuil1 or fc_seuil2):
            famille = "pied" if sport == "course" else "velo"
            if not reference_course:
                manuel = ((await _lire(uid)).get("zones") or {}).get("manuel") or {}
            manuel[famille] = {**(manuel.get(famille) or {}), **{k: v for k, v in
                               {"fc_max": fc_max, "fc_s1": fc_seuil1, "fc_s2": fc_seuil2}.items() if v}}
            return await anyio.to_thread.run_sync(garmins.calculer_zones, uid, manuel)
        return await anyio.to_thread.run_sync(garmins.zones_du_compte, uid, recalculer)
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc


@mcp.tool()
async def repartition_intensite(semaines: int = Field(default=8, ge=1, le=104),
                                sport: Literal["course", "velo"] | None = None) -> dict[str, Any]:
    """Temps passé dans chaque zone de FC personnelle (1 à 5, voir mes_zones), semaine par semaine (lundi) :
    secondes par zone, nombre de sorties, et total. Pour vérifier la polarisation (beaucoup de zones 1-2, peu
    de zone 3, un peu de 4-5) et repérer les séances faciles faites trop vite. sans_detail : sorties de course,
    trail ou vélo pas encore analysées (sans FC détaillée). sport : course (course + trail) ou velo, sinon tout."""
    uid = _uid()
    try:
        return await anyio.to_thread.run_sync(garmins.repartition, uid, semaines,
                                              {"course": "pied", "velo": "velo"}.get(sport or ""))
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc


@mcp.tool()
async def analyse_dfa() -> dict[str, Any]:
    """DFA α1 : estime le seuil 1 (α1 = 0,75) et le seuil 2 (α1 = 0,5) d'après la variabilité de la FC pendant
    l'effort, sur les 6 dernières sorties de course, trail ou vélo d'au moins 30 min (fichiers d'origine
    téléchargés chez Garmin). Il faut une ceinture cardio et l'option d'enregistrement de la VFC sur la montre ;
    la sortie doit monter progressivement en intensité. Met à jour les zones (le DFA prime pour le seuil 1)."""
    uid = _uid()
    try:
        return await anyio.to_thread.run_sync(garmins.analyser_dfa, uid)
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc


@mcp.tool()
async def seuils_puissance() -> dict[str, Any]:
    """Seuils de puissance et ratio entre la course et le vélo, pour comparer les deux sports et traduire
    une séance de l'un dans l'autre. La puissance de course Garmin sort bien plus haut qu'un capteur de
    vélo pour le même effort : compare toujours en % du seuil de chaque sport, jamais en watts bruts.
    Renvoie, sur les 6 derniers mois et de tous les temps : le seuil course et la FTP vélo (au profil,
    sinon estimés d'après les meilleurs efforts : 1 h, 20 min × 0,95, ou 10 min × 0,90 provisoire ; une
    estimation tirée de sorties qui n'étaient pas à fond est basse), la courbe de puissance de chaque
    sport (meilleurs 5 s, 1, 5, 20 min, 1 h, avec la date), le ratio seuil course ÷ FTP et le ratio des
    watts produits à la même fréquence cardiaque. Les sorties récentes pas encore analysées le sont au
    passage (8 au plus)."""
    uid = _uid()
    debut = (_aujourdhui() - timedelta(weeks=26)).isoformat()

    async def lire() -> list[dict[str, Any]]:
        return [a for a in await _activites(uid, None, None, None, True) if a.get("sport") in ("course", "trail", "velo")]

    # Sorties récentes sans courbe de puissance : course et trail (aussi pour l'analyse par terrain),
    # vélo avec puissance seulement si Garmin n'a pas donné sa courbe à l'import
    a_analyser = lambda lignes: [a for a in lignes if str(a["jour"]) >= debut
                                 and ((a.get("terrains") or {}).get("v") or 0) < terrains.version(a.get("sport"))
                                 and str(a.get("id", "")).isdigit() and float(a.get("distance_km") or 0) >= 1
                                 and (a["sport"] != "velo" or (a.get("puissance_moy") and not a.get("puissances_max")))]
    lignes = await lire()
    if a_analyser(lignes) and await anyio.to_thread.run_sync(garmins.branche, uid):
        for a in sorted(a_analyser(lignes), key=lambda x: str(x.get("debut") or x["jour"]), reverse=True)[:8]:
            try:
                await anyio.to_thread.run_sync(garmins.vap, uid, str(a["id"]), "velo" if a["sport"] == "velo" else None)
            except Exception:
                break
            await anyio.sleep(1)
        lignes = await lire()
    etat_compte = await _lire(uid)
    profil_sportif = etat_compte.get("profil") or {}
    lignes = _sans_exclusions(lignes, etat_compte.get("exclusions"))
    recentes = [a for a in lignes if str(a["jour"]) >= debut]
    resultat = {
        "six_derniers_mois": puissance.seuils([a for a in recentes if a["sport"] != "velo"],
                                              [a for a in recentes if a["sport"] == "velo"], profil_sportif),
        "de_tous_les_temps": puissance.seuils([a for a in lignes if a["sport"] != "velo"],
                                              [a for a in lignes if a["sport"] == "velo"], profil_sportif, True),
    }
    if not any(a.get("puissances_max") for a in lignes):
        resultat["note"] = ("Courbes de puissance de Garmin pas encore récupérées : l'utilisateur peut réimporter "
                            "son historique dans l'app (Stats → Courbes de puissance).")
    if a_analyser(lignes):
        resultat["restant_a_analyser"] = len(a_analyser(lignes))
    return resultat


@mcp.tool()
async def enregistrer_analyse_terrain(texte: str, sport: Literal["course", "velo"] = "course") -> str:
    """Enregistre ton commentaire sur le profil par terrain d'un sport (course + trail, ou vélo : diagnostic
    et séances proposées pour chaque terrain, en texte simple, listes à tirets possibles) ; il s'affiche
    dans l'onglet Stats de l'app, sous « Selon le relief », et remplace le précédent du même sport."""
    uid = _uid()

    def changer(etat: dict[str, Any]) -> str:
        etat["analyseTerrainVelo" if sport == "velo" else "analyseTerrain"] = {"date": _aujourdhui().isoformat(), "texte": texte[:6000]}
        return "Analyse par terrain enregistrée : elle apparaît dans l'onglet Stats de l'app."

    return await _modifier(uid, changer)


# ---------- Outils Garmin (compte de l'utilisateur) ----------

async def _garmin(nom: str, *args: Any) -> Any:
    uid = _uid()
    try:
        return await anyio.to_thread.run_sync(garmins.appeler, uid, nom, *args)
    except CompteAbsent as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc


def _jour(d: str | None) -> str:
    return d or _aujourdhui().isoformat()


CHAMPS_ACTIVITE = (
    "activityId", "activityName", "startTimeLocal", "distance", "duration",
    "movingDuration", "elevationGain", "averageSpeed", "averageHR", "maxHR",
    "calories", "aerobicTrainingEffect", "anaerobicTrainingEffect",
    "trainingEffectLabel", "activityTrainingLoad", "vO2MaxValue",
    "averageRunningCadenceInStepsPerMinute", "avgPower", "normPower",
)


def _resume_activite(a: dict[str, Any]) -> dict[str, Any]:
    r = {k: a[k] for k in CHAMPS_ACTIVITE if a.get(k) is not None}
    r["type"] = (a.get("activityType") or {}).get("typeKey")
    return r


@mcp.tool()
async def activites_recentes(nombre: int = 20, type_activite: str | None = None) -> list[dict[str, Any]]:
    """Garmin : dernières activités (résumé). type_activite : running, cycling, swimming, hiking…"""
    liste = await _garmin("get_activities", 0, max(1, min(nombre, 100)), type_activite)
    return [_resume_activite(a) for a in liste]


@mcp.tool()
async def activites_par_dates(debut: str, fin: str | None = None, type_activite: str | None = None) -> list[dict[str, Any]]:
    """Garmin : activités entre deux dates incluses (AAAA-MM-JJ), en résumé."""
    liste = await _garmin("get_activities_by_date", debut, fin, type_activite)
    return [_resume_activite(a) for a in liste]


@mcp.tool()
async def detail_activite(id_activite: str) -> dict[str, Any]:
    """Garmin : détail complet d'une activité (identifiant donné par les autres outils)."""
    return await _garmin("get_activity", id_activite)


@mcp.tool()
async def courbe_activite(id_activite: str, de_min: float | None = Field(default=None, ge=0),
                          a_min: float | None = Field(default=None, ge=0)) -> dict[str, Any]:
    """Le déroulé d'une sortie, pour la commenter : courbe de FC, d'allure (ou de vitesse à vélo), de puissance
    et d'altitude par tranches d'une minute (plus longues au-delà de 2 h), temps passé dans chacune des 5 zones
    de FC de l'athlète (les siennes, voir mes_zones), FC moyenne et max, et kilomètres un par un (tranches de 5 km
    à vélo) avec allure, FC et D+. À utiliser pour juger une séance (échauffement, fractions, dérive, côtes)
    plutôt que les seules moyennes de detail_activite. La courbe est moyennée par tranche (fc) avec la FC max de chaque
    tranche (fc_max) ; efforts liste les pics de FC repérés point par point (côtes, fractions, relances : FC de départ,
    FC du pic réelle, durée de la montée, allure ou puissance, D+), à lire pour les efforts courts. À pied, la courbe a aussi
    la cadence, le temps de contact (contact_ms) et le ratio vertical, et blocs_rapides liste les accélérations repérées à
    la vitesse point par point (lignes droites, fractions courtes, relances, qu'une FC ne montre pas) : début, durée,
    allure, FC, cadence, contact, ratio vertical et foulée du bloc entier, et de sa phase stable (sans la mise en vitesse
    ni le relâchement). bosses_et_blocs (toutes montres) détaille chaque montée, ou chaque bloc d'effort d'un entraînement
    structuré : temps, D+, pente, VAM, allure et VAP (vitesse à vélo), puissance (puissance_estimee à vélo sans capteur), FC, FC au pied, récupération qui suit,
    gestion par tiers, et évolution du premier au dernier. mesure_toutes_les_s donne la finesse des données. Avec de_min et a_min (minutes depuis le
    départ, 30 min au plus), seulement le zoom : les mesures point par point (ou par pas de quelques secondes) de ce
    passage, sans la situation. Avec sa situation dans la préparation : objectif et calendrier
    proches, phase du cycle, séance prévue, ressenti, volume des semaines d'avant, séances suivantes, mémoire du coach."""
    uid = _uid()
    try:
        resultat = await anyio.to_thread.run_sync(garmins.courbe, uid, id_activite, de_min, a_min)
        if de_min is not None:
            return resultat
    except CompteAbsent as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc
    # La sortie dans sa préparation (objectif, cycle, plan, semaines d'avant et d'après) : pour ne pas la juger isolément
    try:
        etat = await _lire(uid)
        activites = await anyio.to_thread.run_sync(
            base.lire_activites, uid, (_aujourdhui() - timedelta(days=400)).isoformat())
        situation = situation_seance(etat, activites, id_activite)
        if situation:
            resultat["situation"] = situation
    except Exception as exc:  # la courbe reste utile sans sa situation
        print(f"Situation de la sortie {id_activite} : {type(exc).__name__} : {exc}", flush=True)
    return resultat


@mcp.tool()
async def tours_activite(id_activite: str) -> dict[str, Any]:
    """Garmin : tours et intervalles d'une activité."""
    return await _garmin("get_activity_splits", id_activite)


@mcp.tool()
async def trace_activite(id_activite: str, pas_m: float = Field(default=10, ge=1, le=500),
                         format_gpx: bool = False) -> dict[str, Any]:
    """Garmin : tracé GPS d'une sortie (pour la revoir sur une carte, en tirer un itinéraire ou un GPX) :
    points [lat, lon, alt] allégés à un point tous les pas_m mètres environ (5 000 au plus), distance et nombre
    de points reçus ; avec format_gpx, le tracé au format GPX à la place des points."""
    uid = _uid()
    try:
        return await anyio.to_thread.run_sync(garmins.trace, uid, id_activite, pas_m, format_gpx)
    except CompteAbsent as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        raise ToolError(_causes(exc)) from exc


@mcp.tool()
async def resume_journee(jour: str | None = None) -> dict[str, Any]:
    """Garmin : résumé d'une journée (pas, calories, FC repos, stress, Body Battery, intensité)."""
    return await _garmin("get_user_summary", _jour(jour))


@mcp.tool()
async def sommeil(jour: str | None = None) -> dict[str, Any]:
    """Garmin : sommeil de la nuit qui précède le jour donné (phases, score, respiration)."""
    donnees = await _garmin("get_sleep_data", _jour(jour))
    # Les courbes minute par minute sont très longues et peu utiles ici.
    for cle in ("sleepMovement", "sleepLevels", "sleepRestlessMoments",
                "sleepHeartRate", "sleepStress", "sleepBodyBattery", "hrvData",
                "wellnessEpochRespirationDataDTOList", "sleepRespirationData",
                "wellnessEpochSPO2DataDTOList", "wellnessEpochRespirationAveragesList"):
        donnees.pop(cle, None)
    return donnees


@mcp.tool()
async def vfc(jour: str | None = None) -> dict[str, Any] | None:
    """Garmin : variabilité de la fréquence cardiaque (VFC/HRV) de la nuit (moyenne, base, statut)."""
    donnees = await _garmin("get_hrv_data", _jour(jour))
    if donnees:
        donnees.pop("hrvReadings", None)
    return donnees


@mcp.tool()
async def body_battery(debut: str | None = None, fin: str | None = None) -> list[dict[str, Any]]:
    """Garmin : Body Battery jour par jour (charge, dépense, valeurs extrêmes)."""
    fin = fin or _jour(None)
    debut = debut or (date.fromisoformat(fin) - timedelta(days=6)).isoformat()
    jours = await _garmin("get_body_battery", debut, fin)
    for j in jours:
        j.pop("bodyBatteryValuesArray", None)
    return jours


@mcp.tool()
async def stress(jour: str | None = None) -> dict[str, Any]:
    """Garmin : stress de la journée (moyenne, maximum, durées par niveau)."""
    donnees = await _garmin("get_stress_data", _jour(jour))
    for cle in ("stressValuesArray", "bodyBatteryValuesArray"):
        donnees.pop(cle, None)
    return donnees


@mcp.tool()
async def frequence_cardiaque(jour: str | None = None) -> dict[str, Any]:
    """Garmin : fréquence cardiaque de la journée (repos, min, max, moyenne de repos sur 7 jours)."""
    donnees = await _garmin("get_heart_rates", _jour(jour))
    donnees.pop("heartRateValues", None)
    return donnees


@mcp.tool()
async def disponibilite_entrainement(jour: str | None = None) -> list[dict[str, Any]]:
    """Garmin : Training Readiness, score et facteurs (sommeil, récupération, charge, VFC)."""
    return await _garmin("get_training_readiness", _jour(jour))


@mcp.tool()
async def statut_entrainement(jour: str | None = None) -> dict[str, Any]:
    """Garmin : statut d'entraînement (productif, maintien, surmenage…), charge aiguë et chronique."""
    return await _garmin("get_training_status", _jour(jour))


@mcp.tool()
async def vo2max(jour: str | None = None) -> dict[str, Any]:
    """Garmin : VO2 max estimée (course et vélo) et âge physique."""
    return await _garmin("get_max_metrics", _jour(jour))


@mcp.tool()
async def predictions_course() -> dict[str, Any]:
    """Garmin : temps prédits sur 5 km, 10 km, semi-marathon et marathon."""
    return await _garmin("get_race_predictions")


# ---------- Prompts prêts à l'emploi ----------

@mcp.prompt(title="Que faire aujourd'hui ?")
def seance_du_jour() -> str:
    """Le coach regarde ta forme et ton plan, et te dit quoi faire aujourd'hui."""
    return ("Que dois-je faire aujourd'hui ? Regarde mon contexte du jour et, si Garmin est branché, ma forme "
            "(sommeil, VFC, Body Battery, disponibilité). Dis-moi si je garde, allège ou décale la séance prévue, "
            "puis détaille la séance.")


@mcp.prompt(title="Ma séance tient-elle ?")
def verifier_seance() -> str:
    """Le coach vérifie, d'après ta récupération, si la séance du jour reste pertinente."""
    return ("Vérifie si ma séance prévue aujourd'hui reste pertinente : regarde ma forme du jour (sommeil, VFC, "
            "Body Battery, FC de repos) et ma charge récente. Dis-moi s'il faut la garder, l'alléger, la remplacer "
            "ou me reposer, puis enregistre ton avis (avec la séance de remplacement s'il y en a une).")


@mcp.prompt(title="Créer ou réajuster mon plan")
def creer_plan(demande: str = "") -> str:
    """Le coach construit (ou réajuste) tes 3 prochaines semaines et les enregistre dans l'app."""
    return ("Construis mon plan d'entraînement des 3 prochaines semaines d'après mon profil, ce que j'ai fait "
            "récemment et ma forme, puis enregistre-le avec enregistrer_plan."
            + (f" Ma demande : {demande}" if demande else ""))


@mcp.prompt(title="Analyser mon historique")
def analyse_historique() -> str:
    """Le coach commente ton historique d'activités : volume, régularité, progression, points d'attention."""
    return ("Analyse mon historique d'activités : regarde mes statistiques par mois (et par semaine sur les 3 "
            "derniers mois), mes records et la répartition par sport. Commente le volume, la régularité, la "
            "progression, l'équilibre entre intensité et endurance, et les points d'attention, en lien avec mon "
            "objectif. Puis enregistre ce commentaire avec enregistrer_analyse.")


@mcp.prompt(title="Analyser ma foulée par terrain")
def analyse_terrain() -> str:
    """Le coach compare ta course à plat, en montée et en descente, et propose des séances par terrain."""
    return ("Analyse mon profil par terrain (profil_terrain) : comment je cours à plat, en montée et en descente "
            "(puissance, FC, cadence, foulée, VAP), comment je gère mes montées, et ce qui évolue. Dis-moi mon "
            "terrain le plus faible au regard de mon objectif, propose une ou deux séances ciblées par terrain, "
            "puis enregistre ce diagnostic avec enregistrer_analyse_terrain.")


@mcp.prompt(title="Avis sur ma dernière séance")
def avis_derniere_seance() -> str:
    """Le coach analyse ta dernière séance et enregistre son avis dans l'app."""
    return ("Donne-moi ton avis de coach sur ma dernière séance : regarde son déroulé avec courbe_activite (courbe de FC et d'allure, temps par zone, kilomètres, bosses et blocs un par un) et ses tours, "
            "compare avec ce qui était prévu, mon ressenti et ma forme, puis enregistre ton avis avec avis_seance.")


@mcp.prompt(title="Bilan de la semaine")
def bilan_semaine() -> str:
    """Le coach fait le point sur ta semaine : ce qui a été fait, la charge, la forme, la suite."""
    return ("Fais le bilan de ma semaine : séances prévues et faites, charge, forme (Garmin si branché), "
            "points positifs, points d'attention, et ce que je dois ajuster la semaine prochaine.")


# ---------- Routes HTTP ----------

@mcp.custom_route("/garmin/{action}", methods=["POST", "OPTIONS"])
async def route_garmin(request: Request):
    """Branchement du compte Garmin depuis l'app (voir garmin.py)."""
    return await garmins.route(request)


@mcp.custom_route("/strava/retour", methods=["GET"])
async def route_strava_retour(request: Request):
    """Retour de strava.com après l'accord de l'utilisateur (voir strava.py)."""
    return await stravas.retour(request)


@mcp.custom_route("/strava/{action}", methods=["POST", "OPTIONS"])
async def route_strava(request: Request):
    """Branchement et import Strava depuis l'app (voir strava.py)."""
    return await stravas.route(request)


@mcp.custom_route("/polar/retour", methods=["GET"])
async def route_polar_retour(request: Request):
    """Retour de flow.polar.com après l'accord de l'utilisateur (voir polar.py)."""
    return await polars.retour(request)


@mcp.custom_route("/polar/{action}", methods=["POST", "OPTIONS"])
async def route_polar(request: Request):
    """Branchement et import Polar depuis l'app (voir polar.py)."""
    return await polars.route(request)


@mcp.custom_route("/intervals/{action}", methods=["POST", "OPTIONS"])
async def route_intervals(request: Request):
    """Branchement (clé d'API) et import des sorties d'intervals.icu, relais des montres Suunto, Coros… (voir intervals.py)."""
    return await intervals.route(request)


@mcp.custom_route("/fichiers/importer", methods=["POST", "OPTIONS"])
async def route_fichiers(request: Request):
    """Import de fichiers de sorties FIT, GPX, TCX ou d'une archive zip (voir fichiers.py)."""
    return await fichiers.route(request)


@mcp.custom_route("/compte/supprimer", methods=["POST", "OPTIONS"])
async def supprimer_compte(request: Request):
    """Suppression du compte depuis l'app : accès Strava et Polar retirés, session Garmin fermée,
    puis compte supprimé avec toutes ses données (profil, plan, journal, activités, jetons)."""
    origine = request.headers.get("origin", "")
    cors = {"Access-Control-Allow-Origin": origine if origine in ORIGINES_APP else "https://cloach.pstrauss.org",
            "Access-Control-Allow-Headers": "authorization, content-type",
            "Access-Control-Allow-Methods": "POST, OPTIONS", "Vary": "Origin"}
    if request.method == "OPTIONS":
        return Response(status_code=204, headers=cors)
    if origine not in ORIGINES_APP:
        return JSONResponse({"erreur": "Origine non autorisée"}, 403, headers=cors)
    jeton = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    uid = await anyio.to_thread.run_sync(base.utilisateur, jeton)
    if not uid:
        return JSONResponse({"erreur": "Connecte-toi à Cloach"}, 401, headers=cors)

    def supprimer() -> None:
        if stravas.configure and base.lire_jetons_strava(uid):
            stravas._debrancher(uid)
        if polars.configure and base.lire_jetons_polar(uid):
            polars._debrancher(uid)
        garmins.oublier(uid)
        try:
            base.supprimer_series(uid)
        except Exception as e:  # on supprime quand même le compte ; les copies seraient à effacer à la main
            print(f"Suppression des profils détaillés : {type(e).__name__} : {e}", flush=True)
        base.supprimer_utilisateur(uid)

    try:
        await anyio.to_thread.run_sync(supprimer)
    except Exception as e:
        print(f"Suppression du compte : {type(e).__name__} : {e}", flush=True)
        return JSONResponse({"erreur": "La suppression a échoué, réessaie dans un moment."}, 500, headers=cors)
    print("Compte supprimé", flush=True)
    return JSONResponse({"supprime": True}, headers=cors)


@mcp.custom_route("/sante", methods=["GET"])
async def sante(_: Request) -> PlainTextResponse:
    """Point de contrôle pour l'hébergeur et réveil depuis l'app ; ne touche pas à Garmin."""
    return PlainTextResponse(f"ok\nadresse du connecteur : {URL_PUBLIQUE}/mcp",
                             headers={"Access-Control-Allow-Origin": "*"})


@mcp.custom_route("/connexion", methods=["GET", "POST"])
async def connexion(request: Request):
    return await acces.page_connexion(request)


app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    stateless_http=True,
    host="0.0.0.0",
)

if __name__ == "__main__":
    # forwarded_allow_ips : derrière le proxy de l'hébergeur, garder https dans les redirections.
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), forwarded_allow_ips="*")
