"""Courbe d'une sortie pour Claude : FC, allure (ou vitesse), puissance et altitude, résumées par tranches de
temps (avec la FC max de chaque tranche : la moyenne d'une minute écrase un effort court), les efforts repérés
sur la FC point par point (pics, avec la FC réelle, la durée, l'allure ou la puissance et le D+ de la montée), le temps
passé dans chaque zone de FC de l'athlète, et les kilomètres un par un. À pied, la courbe a aussi la cadence, le temps
de contact et le ratio vertical, et blocs_rapides repère les accélérations à la vitesse point par point (lignes droites,
fractions courtes : une ligne droite de 20 s ne fait presque pas monter la FC), avec leur phase stable ; zoom() donne
les mesures point par point entre deux minutes.

À partir des mêmes détails Garmin que terrains.py (lire_series). Fonctions pures, testables sans réseau.
"""

from typing import Any

POINTS_MAX = 120      # tranches au plus dans la courbe (une par minute pour une sortie de 2 h)
PAUSE_S = 10.0        # au-delà, un écart entre deux points est une pause
NOMS_ZONES = ("Z1 récupération", "Z2 endurance", "Z3 tempo", "Z4 seuil", "Z5 VO2max")
LISSAGE_S = 8.0       # lissage de la FC avant de chercher les pics (bruit du capteur)
VOISINAGE_S = 45.0    # un pic est le plus haut point à ± 45 s
REMONTEE_S = 150.0    # on cherche le creux qui précède dans les 2 min 30 d'avant
HAUSSE_MIN = 8.0      # un effort fait monter la FC d'au moins 8 bpm depuis ce creux
EFFORTS_MAX = 40
FOULEE = {"cadence": "cadence", "contact": "contact_ms", "ratio_vertical": "ratio_vertical"}  # nom dans les séries → dans la réponse
LISSAGE_V_S = 4.0     # lissage de la vitesse avant de chercher les accélérations (bruit du GPS)
HAUSSE_V = 1.15       # un bloc rapide va au moins 15 % plus vite que la médiane de la sortie en mouvement
BLOC_MIN_S = 8.0      # durée minimale d'un bloc rapide
TROU_MAX_S = 4.0      # deux blocs séparés de moins de 4 s n'en font qu'un (creux du GPS)
STABLE = 0.92         # phase stable d'un bloc : vitesse lissée ≥ 92 % de son meilleur moment
BLOCS_MAX = 40
ZOOM_POINTS_MAX = 400  # points au plus dans un zoom
ZOOM_MAX_S = 1800      # 30 min au plus par zoom


def efforts(series: dict[str, list[Any]], velo: bool) -> list[dict[str, Any]]:
    """Pics de FC point par point : chaque effort (côte, fraction, relance) avec sa FC de départ et son pic réel,
    la durée de la montée de FC, l'allure (ou la vitesse), la puissance et le D+ sur cette durée."""
    t0 = series["temps"][0]
    pts = [(series["temps"][i] - t0, f, i) for i, f in enumerate(series["fc"]) if f]
    if len(pts) < 20:
        return []
    # FC lissée sur LISSAGE_S (fenêtre glissante)
    lisse, debut, somme = [], 0, 0.0
    for j, (t, f, _) in enumerate(pts):
        somme += f
        while pts[debut][0] < t - LISSAGE_S:
            somme -= pts[debut][1]
            debut += 1
        lisse.append(somme / (j - debut + 1))
    trouves: list[dict[str, Any]] = []
    a = b = c = 0  # bornes des fenêtres glissantes (voisinage avant, voisinage après, remontée)
    for j, (t, _, _) in enumerate(pts):
        while pts[a][0] < t - VOISINAGE_S:
            a += 1
        while b + 1 < len(pts) and pts[b + 1][0] <= t + VOISINAGE_S:
            b += 1
        while pts[c][0] < t - REMONTEE_S:
            c += 1
        if lisse[j] < max(lisse[a:b + 1]) or (trouves and t - trouves[-1]["t"] < VOISINAGE_S):
            continue
        # Creux : le dernier point proche du plus bas avant le pic (début réel de la montée de FC)
        bas = min(lisse[c:j + 1])
        creux = max(k for k in range(c, j + 1) if lisse[k] <= bas + 2)
        if lisse[j] - bas < HAUSSE_MIN:
            continue
        trouves.append({"t": t, "j": j, "creux": creux})
    resultat = []
    for e in trouves[:EFFORTS_MAX]:
        j, k = e["j"], e["creux"]
        autour = [f for (t, f, _) in pts[k:] if t <= e["t"] + 15]
        i0, i1 = pts[k][2], pts[j][2]
        duree = series["temps"][i1] - series["temps"][i0]
        metres = series["dist"][i1] - series["dist"][i0]
        d_plus = sum(max(0.0, series["alt"][i] - series["alt"][i - 1]) for i in range(i0 + 1, i1 + 1))
        p = [series["puissance"][i] for i in range(i0, i1 + 1) if series["puissance"][i] is not None]
        ligne: dict[str, Any] = {"min": round(e["t"] / 60, 1), "fc_depart": round(lisse[k]), "fc_pic": round(max(autour)),
                                 "montee_fc_s": round(duree), "d_plus": round(d_plus)}
        if duree > 0 and metres > 0:
            if velo:
                ligne["kmh"] = round(metres / duree * 3.6, 1)
            else:
                ligne["allure"] = _allure(metres, duree)
        if p:
            ligne["w"] = round(sum(p) / len(p))
        resultat.append(ligne)
    return resultat


def _lisser(temps: list[float], valeurs: list[float], fenetre: float) -> list[float]:
    lisse, debut, somme = [], 0, 0.0
    for j, v in enumerate(valeurs):
        somme += v
        while temps[debut] < temps[j] - fenetre:
            somme -= valeurs[debut]
            debut += 1
        lisse.append(somme / (j - debut + 1))
    return lisse


def _centree(temps: list[float], valeurs: list[float], demi: float) -> list[float]:
    """Moyenne glissante centrée (± demi secondes) : sans le retard d'une moyenne glissante ordinaire."""
    lisse, a, b, somme = [], 0, -1, 0.0
    for j in range(len(valeurs)):
        while b + 1 < len(valeurs) and temps[b + 1] <= temps[j] + demi:
            b += 1
            somme += valeurs[b]
        while temps[a] < temps[j] - demi:
            somme -= valeurs[a]
            a += 1
        lisse.append(somme / (b - a + 1))
    return lisse


def _mesures(series: dict[str, list[Any]], i0: int, i1: int) -> dict[str, Any]:
    """Moyennes (pondérées par le temps) des mesures de i0 à i1 : allure, FC (et FC à la fin), puissance,
    cadence, temps de contact, ratio vertical, longueur de foulée."""
    temps, dist = series["temps"], series["dist"]
    duree, metres = temps[i1] - temps[i0], max(0.0, dist[i1] - dist[i0])
    ligne: dict[str, Any] = {"duree_s": round(duree), "metres": round(metres)}
    if duree > 0 and metres > 0:
        ligne["allure"] = _allure(metres, duree)
        ligne["kmh"] = round(metres / duree * 3.6, 1)
    noms = {"fc": "fc", "puissance": "w", **FOULEE}
    for m, nom in noms.items():
        serie = series.get(m) or []
        v = _moyenne([(serie[i], temps[i] - temps[i - 1]) for i in range(i0 + 1, i1 + 1)
                      if i < len(serie) and serie[i] is not None and 0 < temps[i] - temps[i - 1] <= PAUSE_S])
        if v is not None:
            ligne[nom] = round(v, 1) if m == "ratio_vertical" else round(v)
    fc = [f for f in (series.get("fc") or [])[i0:i1 + 1] if f]
    if fc:
        ligne["fc_fin"] = round(fc[-1])
        ligne["fc_max"] = round(max(fc))
    if ligne.get("cadence") and duree > 0 and metres > 0:
        ligne["foulee_m"] = round(metres / duree * 60 / ligne["cadence"], 2)
    return ligne


def blocs_rapides(series: dict[str, list[Any]]) -> list[dict[str, Any]]:
    """Accélérations et fractions repérées à la vitesse point par point (à pied) : lignes droites, fractions courtes,
    relances. Une ligne droite de 20 s fait à peine monter la FC : on la cherche à la vitesse, pas à la FC.
    Pour chaque bloc : début, mesures du bloc entier et de sa phase stable (sans la mise en vitesse ni le
    relâchement), pour juger l'allure, la cadence, le temps de contact et la foulée de l'effort lui-même."""
    temps, dist = series["temps"], series["dist"]
    n = len(temps)
    if n < 20:
        return []
    v = [0.0] + [max(0.0, dist[i] - dist[i - 1]) / (temps[i] - temps[i - 1])
                 if 0 < temps[i] - temps[i - 1] <= PAUSE_S else 0.0 for i in range(1, n)]
    # Lissage sur au moins 4 s, et sur au moins 3 mesures quand la montre enregistre moins souvent (« smart recording »)
    lisse = _centree(temps, v, max(LISSAGE_V_S / 2, 1.5 * (_ecart_median(temps) or 1.0)))
    en_mouvement = sorted(x for x in lisse if x > 1.0)  # au-dessus de 3,6 km/h
    if len(en_mouvement) < 20:
        return []
    seuil = en_mouvement[len(en_mouvement) // 2] * HAUSSE_V
    # Segments au-dessus du seuil, recollés à travers les petits trous
    segments: list[list[int]] = []
    for i in range(n):
        if lisse[i] >= seuil:
            if segments and temps[i] - temps[segments[-1][1]] <= TROU_MAX_S:
                segments[-1][1] = i
            else:
                segments.append([i, i])
    blocs = []
    for i0, i1 in segments:
        if temps[i1] - temps[i0] < BLOC_MIN_S:
            continue
        haut = max(lisse[i0:i1 + 1])
        stables = [i for i in range(i0, i1 + 1) if lisse[i] >= haut * STABLE]
        bloc: dict[str, Any] = {"debut_min": round((temps[i0] - temps[0]) / 60, 2), **_mesures(series, i0, i1)}
        if len(stables) >= 3 and temps[stables[-1]] - temps[stables[0]] >= 3:
            bloc["stable"] = _mesures(series, stables[0], stables[-1])
        blocs.append(bloc)
    return blocs[:BLOCS_MAX]


def zoom(series: dict[str, list[Any]], de_min: float, a_min: float) -> dict[str, Any]:
    """Les mesures point par point (ou par pas de quelques secondes si la fenêtre est longue) entre deux minutes
    de la sortie : temps, allure, FC, puissance, cadence, temps de contact, ratio vertical, altitude."""
    temps = series["temps"]
    t0 = temps[0]
    de, a = max(0.0, de_min * 60), min(a_min * 60, de_min * 60 + ZOOM_MAX_S)
    idx = [i for i in range(1, len(temps)) if de <= temps[i] - t0 <= a]
    if not idx:
        return {"de_min": de_min, "a_min": a_min, "points": []}
    pas = max(1.0, (a - de) / ZOOM_POINTS_MAX)
    points, groupe = [], [idx[0]]
    for i in idx[1:] + [None]:
        if i is not None and temps[i] - temps[groupe[0]] < pas:
            groupe.append(i)
            continue
        g0, g1 = groupe[0] - 1, groupe[-1]
        ligne = {"t_s": round(temps[g1] - t0, 1), **_mesures(series, g0, g1)}
        ligne.pop("metres", None)
        ligne.pop("duree_s", None)
        ligne.pop("fc_fin", None)
        ligne.pop("fc_max", None)
        ligne["alt"] = round(series["alt"][g1], 1)
        points.append(ligne)
        groupe = [i] if i is not None else []
    return {"de_min": de_min, "a_min": round(a / 60, 2), "pas_s": round(pas, 1),
            "mesure_toutes_les_s": _ecart_median([temps[i] for i in idx]), "points": points}


def _ecart_median(temps: list[float]) -> float | None:
    ecarts = sorted(temps[i] - temps[i - 1] for i in range(1, len(temps)) if 0 < temps[i] - temps[i - 1] <= PAUSE_S)
    return round(ecarts[len(ecarts) // 2], 1) if ecarts else None


def _moyenne(valeurs: list[tuple[float, float]]) -> float | None:
    poids = sum(p for _, p in valeurs)
    return sum(v * p for v, p in valeurs) / poids if poids > 0 else None


def _allure(metres: float, secondes: float) -> str | None:
    if metres <= 0 or secondes <= 0:
        return None
    s = secondes / metres * 1000
    return f"{int(s // 60)}:{int(round(s % 60)):02d}" if s < 1200 else None


def resumer(series: dict[str, list[Any]], velo: bool, bornes_fc: list[float] | None = None) -> dict[str, Any]:
    dist, alt, temps, fc, puissance = series["dist"], series["alt"], series["temps"], series["fc"], series["puissance"]
    n = len(dist)
    duree = temps[-1] - temps[0]
    pas = max(60, int(-(-duree // POINTS_MAX) // 30 * 30) or 60)  # 1 min, ou plus pour les longues sorties

    tranches: list[dict[str, Any]] = []
    zones_s = [0.0] * 5
    fc_max = 0.0
    km: list[dict[str, Any]] = []
    debut_km = {"t": 0.0, "d": dist[0], "alt": alt[0], "fc": [], "dplus": 0.0}
    cours: dict[str, Any] | None = None

    for i in range(1, n):
        dt = temps[i] - temps[i - 1]
        if dt <= 0 or dt > PAUSE_S:
            continue
        dd = max(0.0, dist[i] - dist[i - 1])
        t = temps[i] - temps[0]
        k = int(t // pas)
        if cours is None or cours["k"] != k:
            cours = {"k": k, "t": 0.0, "d": 0.0, "fc": [], "p": [], "alt": alt[i], "fc_max": 0.0,
                     **{m: [] for m in FOULEE}}
            tranches.append(cours)
        cours["t"] += dt
        cours["d"] += dd
        f = fc[i]
        if f:
            cours["fc"].append((f, dt))
            cours["fc_max"] = max(cours["fc_max"], f)
            fc_max = max(fc_max, f)
            if bornes_fc:
                zones_s[sum(1 for b in bornes_fc if f >= b)] += dt
        if puissance[i] is not None:
            cours["p"].append((puissance[i], dt))
        for m in FOULEE:
            v = (series.get(m) or [None] * n)[i]
            if v is not None:
                cours[m].append((v, dt))
        # Kilomètres (à pied) ou tranches de 5 km (à vélo)
        debut_km["t"] += dt
        if f:
            debut_km["fc"].append((f, dt))
        debut_km["dplus"] += max(0.0, alt[i] - alt[i - 1])
        longueur = 5000 if velo else 1000
        if dist[i] - debut_km["d"] >= longueur:
            fm = _moyenne(debut_km["fc"])
            ligne = {"km": round(dist[i] / 1000, 1), "duree_s": round(debut_km["t"]), "fc": round(fm) if fm else None,
                     "d_plus": round(debut_km["dplus"])}
            if velo:
                ligne["vitesse_kmh"] = round((dist[i] - debut_km["d"]) / debut_km["t"] * 3.6, 1)
            else:
                ligne["allure"] = _allure(dist[i] - debut_km["d"], debut_km["t"])
            km.append(ligne)
            debut_km = {"t": 0.0, "d": dist[i], "alt": alt[i], "fc": [], "dplus": 0.0}

    courbe = []
    for c in tranches:
        fm, pm = _moyenne(c["fc"]), _moyenne(c["p"])
        point: dict[str, Any] = {"min": round(c["k"] * pas / 60, 1), "fc": round(fm) if fm else None,
                                 "fc_max": round(c["fc_max"]) if c["fc_max"] else None, "alt": round(c["alt"])}
        if velo:
            point["kmh"] = round(c["d"] / c["t"] * 3.6, 1) if c["t"] > 0 else None
        else:
            point["allure"] = _allure(c["d"], c["t"])
        if pm is not None:
            point["w"] = round(pm)
        for m, nom in FOULEE.items():
            v = _moyenne(c[m])
            if v is not None:
                point[nom] = round(v, 1) if m == "ratio_vertical" else round(v)
        courbe.append(point)

    toutes_fc = [(f, temps[i] - temps[i - 1]) for i, f in enumerate(fc) if i and f and 0 < temps[i] - temps[i - 1] <= PAUSE_S]
    resultat: dict[str, Any] = {
        "duree_s": round(duree),
        "pas_s": pas,
        "mesure_toutes_les_s": _ecart_median(temps),
        "courbe": courbe,
        "efforts": efforts(series, velo),
        **({} if velo else {"blocs_rapides": blocs_rapides(series)}),
        "kilometres" if not velo else "tranches_5_km": km[:80],
    }
    fm = _moyenne(toutes_fc)
    if fm:
        resultat["fc"] = {"moyenne": round(fm), "max": round(fc_max)}
    total = sum(zones_s)
    if bornes_fc and total > 0:
        resultat["temps_par_zone"] = [
            {"zone": NOMS_ZONES[z], "fc": [round(bornes_fc[z - 1]) if z else None, round(bornes_fc[z]) if z < 4 else None],
             "secondes": round(s), "pct": round(s / total * 100)}
            for z, s in enumerate(zones_s)]
    return resultat
