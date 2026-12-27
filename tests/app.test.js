// Vérification de l'app dans un vrai navigateur (Playwright + Chromium), sans réseau :
// Supabase et le serveur sont simulés, l'état du compte est riche (plan, cycle, calendrier, mémoire, avis…).
// On parcourt les quatre onglets, on ouvre les cartes repliables et les fenêtres, on remplit les formulaires,
// on joue des cas particuliers (plan qui se termine, pas de plan, déconnecté, nouveau compte) et on vérifie :
//  - aucune erreur JavaScript ni console.error ;
//  - chaque bouton ou lien qui ouvre Claude a bien une adresse (le bug du 27/11 : liens morts) ;
//  - les éléments principaux de chaque onglet sont affichés ;
//  - pas de défilement horizontal sur un écran de téléphone, en clair comme en sombre.
// Lancement : node tests/app.test.js (ou tests/verifier.sh, qui fait tout).
const path = require('path');
const http = require('http');
const fs = require('fs');
const { chromium } = require('playwright');
const { execFileSync } = require('child_process');
const os = require('os');
// Envois au serveur d'import de fichiers (pour vérifier le découpage des archives)
const ENVOIS_FICHIERS = [];

const RACINE = path.join(__dirname, '..', 'docs');
const jour = (d) => { const x = new Date(); x.setDate(x.getDate() + d); return x.toISOString().slice(0, 10); };
const lundi = (() => { const x = new Date(); x.setDate(x.getDate() - ((x.getDay() + 6) % 7)); return x.toISOString().slice(0, 10); })();
const decale = (j, d) => { const x = new Date(j + 'T12:00:00'); x.setDate(x.getDate() + d); return x.toISOString().slice(0, 10); };

// Activités : une sortie par jour ou presque sur 8 semaines, plusieurs sports
const ACTIVITES = [];
for (let i = 0; i < 56; i++) {
  if (i % 7 === 3) continue;
  const sport = ['course', 'trail', 'velo', 'course', 'renfo', 'course', 'velo'][i % 7];
  ACTIVITES.push({
    id: String(1000 + i), jour: jour(-i), debut: `${jour(-i)}T07:00:00`, sport, type: sport === 'velo' ? 'road_biking' : 'running',
    nom: `Sortie ${i}`, distance_km: sport === 'renfo' ? 0 : 8 + (i % 5), duree_min: 40 + (i % 6) * 10, denivele_m: sport === 'trail' ? 600 : 80,
    charge: 60 + i, fc_moy: 140, puissance_moy: 220, tv: 7,
  });
}
const seance = (id, j, sport, titre, extra = {}) => ({ id, jour: j, sport, titre, objectif: `But de ${titre}`, duree: 45, intensite: 'facile', details: 'Détails.', ...extra });
const ETAT = {
  maj: Date.now(),
  profil: { prenom: 'Test', niveau: 'intermediaire', objectif: 'Trail 42 km', dateObjectif: jour(70), seancesSemaine: 4, ftp: 250, poids: 70, sportPrioritaire: 'trail' },
  garmin: { connecte: true, nom: 'Test', dernierImport: jour(0) },
  journal: [{ id: 'j1', date: jour(-2), sport: 'natation', duree: 30, ressenti: 3, notes: 'Piscine' }],
  commentaires: { 1000: { ressenti: 4, notes: 'Bien', date: jour(0) } },
  plan: {
    cree: jour(-3), resume: 'Plan de test', conseils: ['Dormir'],
    semaines: [0, 1, 2].map((k) => ({
      debut: decale(lundi, 7 * k), theme: `Semaine ${k + 1}`,
      seances: [
        seance(`a${k}`, decale(lundi, 7 * k + 1), 'course', 'Fractionné', {
          intensite: 'soutenu',
          etapes: [{ type: 'echauffement', duree_s: 900, cible: { type: 'zone_fc', zone: 2 } },
            { type: 'repetition', repetitions: 5, etapes: [{ type: 'effort', duree_s: 180, cible: { type: 'zone_fc', zone: 4 } }, { type: 'recuperation', duree_s: 120 }] },
            { type: 'retour_au_calme', duree_s: 600 }],
          alternatives: [{ pour: 'Sur tapis', sport: 'course', titre: 'Fractionné tapis', duree: 45, intensite: 'soutenu' }],
        }),
        seance(`b${k}`, decale(lundi, 7 * k + 2), 'renfo', 'Renfo', { etat: k === 0 ? 'fait' : '', exercices: [{ nom: 'Squat', series: 3, repetitions: '10', repos_s: 60 }] }),
        seance(`c${k}`, decale(lundi, 7 * k + 4), 'velo', 'Home trainer', { etapes: [{ type: 'effort', duree_s: 1200, cible: { type: 'ftp', min: 70, max: 80 } }] }),
        seance(`d${k}`, decale(lundi, 7 * k + 6), 'trail', 'Sortie longue', { duree: 120 }),
        // Une séance aujourd'hui, quel que soit le jour de la semaine (le test ne dépend pas de la date)
        ...(k === 0 ? [seance('auj', jour(0), 'course', 'Footing du jour')] : []),
      ],
    })),
  },
  cycle: {
    cree: jour(-3), objectif: { nom: 'Trail 42 km', date: jour(70) },
    phases: [{ nom: 'foncier', debut: jour(-10), fin: jour(20), but: 'Volume' }, { nom: 'developpement', debut: jour(21), fin: jour(48) },
      { nom: 'specifique', debut: jour(49), fin: jour(62) }, { nom: 'affutage', debut: jour(63), fin: jour(70) }, { nom: 'recuperation', debut: jour(71), fin: jour(77) }],
  },
  evenements: [{ id: 'e1', nom: 'Cross', date: jour(0), type: 'C', sport: 'course' }, { id: 'e2', nom: 'Semi', date: jour(30), type: 'B', notes: '21 km' },
    { id: 'e3', nom: 'Vacances', date: jour(40), fin: jour(45), type: 'indispo' }],
  memoire: [{ id: 'm1', date: jour(-5), categorie: 'sante', texte: 'Gêne au mollet gauche' }],
  avisDuJour: { date: jour(0), verdict: 'garder', explication: 'Bonne forme.' },
  avisSeances: { 1001: { date: jour(-1), texte: 'Bonne séance.' } },
  analyse: { date: jour(-2), texte: 'Analyse de test.' },
};

const RENVOIS = [];
// Carte d'une sortie, dans la vraie forme de carte.construire() : 10 km, une montée de 300 m entre les km 2 et 5, puis la descente
const PARCOURS = Array.from({ length: 401 }, (_, i) => {
  const d = i * 25;
  return [d, d < 2000 ? 500 : d < 5000 ? 500 + (d - 2000) / 10 : Math.max(500, 800 - (d - 5000) / 12), 45.2 + 0.02 * Math.sin(d / 1600), 6.4 + 0.03 * Math.cos(d / 1600)];
});
const portion = (de, a, duree) => ({ de_m: de, a_m: a, duree_s: duree, denivele_m: Math.round((a - de) / 10), pente: 10, vam: 1080, vitesse: 3, vap_min_km: 3.72, puissance: 310, fc: 165, fc_max: 172 });
const bloc = (de, a, duree, fc) => ({ ...portion(de, a, duree), vam: Math.round((a - de) * 360 / duree), fc, fc_max: fc + 6, profil: Array.from({ length: 21 }, (_, i) => [de + (a - de) * i / 20, 500 + (de - 2000 + (a - de) * i / 20) / 10]) });
const CARTE = { distance_m: 10000, blocs: { source: 'relief', liste: [bloc(2000, 2600, 190, 158), bloc(3000, 3600, 185, 163), bloc(4000, 4600, 180, 167)] }, format: ['distance_m', 'altitude_m', 'lat', 'lon'], points: PARCOURS, gps: true,
  efforts: { vam: { 60: portion(2500, 2680, 60), 300: portion(3000, 3900, 300) }, vap: { 60: portion(4000, 4180, 60), 300: portion(4000, 4900, 300) }, vitesse: { 300: portion(3100, 4000, 300) }, puissance: { 60: portion(2100, 2280, 60) } } };
// Analyses par terrain d'un trail et d'une sortie vélo, telles que l'app les lit (colonnes de activites.terrains)
const TERRAINS = ['trail', 'velo'].map((sport, i) => ({ id: String(1001 + i), jour: jour(-1 - i), nom: `Sortie ${1 + i}`, sport, type: sport === 'velo' ? 'road_biking' : 'running', v: 7, temps_s: 3600,
  efforts: { montee: { 60: { vam: 1080, puissance: 310, vitesse: 3 }, 300: { vam: 1080, puissance: 300, vitesse: 3, ...(sport === 'trail' ? { vitesse_vap: 4.48 } : {}) } }, plat: { 300: { vitesse: 4, puissance: 280 } } } }));
const CARTES_DEMANDEES = [];
const ATTENTE_MAX = 6000; // ms, voir attendu()
const REPARTITION = {
  semaines: [0, 1, 2, 3].map((k) => ({ debut: decale(lundi, -7 * k), secondes: [1800, 9000, 1200, 900, 300], sorties: 4 })),
  total: [7200, 36000, 4800, 3600, 1200], sans_detail: 2,
};
ETAT.zones = {
  date: jour(-1), fc_repos: 48,
  pied: {
    fc_max: { valeur: 188, methode: 'deuxième plus haute' }, bornes_fc: [140, 152, 165, 172],
    seuil1: { fc: 152, vitesse: 3.4, methode: 'dérive', confiance: 'moyenne' }, seuil2: { fc: 172, vitesse: 4.0, puissance: 300, methode: 'FC tenue', confiance: 'bonne' },
    zones: [1, 2, 3, 4, 5].map((z) => ({ zone: z, nom: `Z${z}`, fc: [120 + 10 * z, 130 + 10 * z], vitesse: [2.5 + z / 5, 2.7 + z / 5] })),
    // Zones d'allure (zones.allures_course()) et référence choisie
    reference: 'fc',
    allures: {
      vdot: 44.9, reference: { id: 'r1', jour: jour(-7), nom: 'Course', distance_km: 21.43, duree_min: 102 },
      seuil1: { vitesse: 3.19 }, seuil2: { vitesse: 3.5 }, sorties: 30, methode: 'VDOT', confiance: 'moyenne',
      zones: [[null, 2.72], [2.72, 3.19], [3.19, 3.4], [3.4, 3.66], [3.66, null]].map((v, k) => ({ zone: k + 1, nom: `Z${k + 1}`, vitesse: v })),
    },
  },
};

// Petit serveur de fichiers pour docs/
function serveur() {
  return new Promise((ok) => {
    const s = http.createServer((req, res) => {
      const f = path.join(RACINE, decodeURIComponent(req.url.split('?')[0]).replace(/^\/$/, '/index.html'));
      if (!f.startsWith(RACINE) || !fs.existsSync(f)) { res.writeHead(404); return res.end(); }
      res.writeHead(200, { 'Content-Type': { '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript' }[path.extname(f)] || 'application/octet-stream' });
      fs.createReadStream(f).pipe(res);
    }).listen(0, () => ok(s));
  });
}

// Ouvre l'app dans un onglet neuf, avec un état de compte donné (null = nouveau compte) et une session ou non
async function ouvrir(navigateur, base, { theme = 'light', etat = ETAT, session = true, local = {}, activites = null, polar = { configure: true, connecte: false }, adresse = '/index.html', garminExpire = false, carte = 'gps', terrains = false } = {}) {
  const erreurs = [], verifs = [];
  const page = await navigateur.newPage({ viewport: { width: 390, height: 844 }, colorScheme: theme });
  // CLOACH_LENTEUR=4 : processeur ralenti 4 fois, pour vérifier que les tests tiennent sur une machine lente comme celle de GitHub
  if (Number(process.env.CLOACH_LENTEUR) > 1) {
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Emulation.setCPUThrottlingRate', { rate: Number(process.env.CLOACH_LENTEUR) });
  }
  page.on('pageerror', (e) => erreurs.push(`erreur JS : ${e.message}${process.env.PILE ? '\n' + e.stack : ''}`));
  page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) erreurs.push(`console.error : ${m.text()}`); });
  page.on('dialog', (d) => d.accept(d.type() === 'prompt' ? 'SUPPRIMER' : undefined));
  await page.route('**/*', (r) => {
    const u = r.request().url();
    if (u.startsWith(base)) return r.continue();
    if (u.includes('/rest/v1/donnees')) return r.fulfill({ json: r.request().method() === 'GET' && etat ? [{ data: etat }] : [] });
    if (terrains && u.includes('terrains=not.is.null')) return r.fulfill({ json: TERRAINS });
    if (u.includes('/rest/v1/activites')) return r.fulfill({ json: etat ? (activites || ACTIVITES) : [] });
    if (u.includes('/rest/v1/')) return r.fulfill({ json: [] });
    // Connexion par mot de passe : adresse pas encore confirmée (réponse de Supabase Auth) ; renvoi de l'e-mail noté
    if (u.includes('/auth/v1/token?grant_type=password')) return r.fulfill({ status: 400, json: { code: 400, error_code: 'email_not_confirmed', msg: 'Email not confirmed' } });
    if (u.includes('/auth/v1/resend')) { RENVOIS.push(JSON.parse(r.request().postData() || '{}')); return r.fulfill({ json: {} }); }
    if (u.includes('/auth/v1/')) return r.fulfill({ json: {} });
    // Réponses du serveur dans leur vraie forme (voir zones.repartition(), garmin.py)
    // Connexion Garmin expirée (jetons refusés par Garmin) : réponses du serveur dans leur vraie forme (garmin.py)
    if (garminExpire && u.includes('/garmin/connexion')) { garminExpire = false; return r.fulfill({ json: { connecte: true, nom: 'Test' } }); }
    if (garminExpire && u.includes('/garmin/etat')) return r.fulfill({ json: { connecte: true, expire: true, admin: false } });
    if (garminExpire && u.includes('/garmin/')) return r.fulfill({ status: 400, json: { erreur: 'Ta connexion à Garmin a expiré : rebranche ton compte Garmin (Profil → Garmin) pour reprendre l\'import.', expire: true } });
    if (u.includes('/garmin/carte')) {
      const corps = JSON.parse(r.request().postData() || '{}');
      CARTES_DEMANDEES.push(corps);
      if (carte === 'sans-gps') return r.fulfill({ json: { ...CARTE, gps: false, points: PARCOURS.map(([d, alt]) => [d, alt, null, null]) } });
      return r.fulfill({ json: CARTE });
    }
    if (u.includes('/garmin/repartition')) return r.fulfill({ json: REPARTITION });
    if (u.includes('/garmin/records')) return r.fulfill({ json: { records: [] } });
    if (u.includes('/garmin/zones')) {
      const manuel = JSON.parse(r.request().postData() || '{}').manuel;
      const z = JSON.parse(JSON.stringify(ETAT.zones));
      if (manuel) { z.manuel = manuel; z.pied.reference = manuel.pied?.reference || 'fc'; }
      return r.fulfill({ json: z });
    }
    if (u.includes('/fichiers/importer')) { ENVOIS_FICHIERS.push(JSON.parse(r.request().postData() || '{}')); return r.fulfill({ json: { importees: 2, doublons: 1, illisibles: 0 } }); }
    if (u.includes('/importer')) return r.fulfill({ json: { nombre: u.includes('/polar/') ? 3 : 0 } });
    if (u.includes('/intervals/brancher')) return r.fulfill({ json: { connecte: true, nom: 'Test Intervals' } });
    if (u.includes('/intervals/etat')) return r.fulfill({ json: { connecte: !!etat?.intervals?.connecte } });
    if (u.includes('/polar/etat')) return r.fulfill({ json: polar });
    if (u.includes('/polar/lien')) return r.fulfill({ json: { url: base + '/index.html#polar=annule' } });
    if (u.includes('/polar/')) return r.fulfill({ json: polar });
    if (u.includes('/garmin/') || u.includes('/strava/')) return r.fulfill({ json: { connecte: !!etat?.garmin?.connecte } });
    if (u.startsWith('https://cloach.pstrauss.org')) return r.fulfill({ body: '' });
    return r.abort();
  });
  await page.addInitScript(({ etat, session, local }) => {
    if (session) localStorage.setItem('cloach-session', JSON.stringify({ access_token: 'a.b.c', refresh_token: 'x', expires_at: Date.now() / 1000 + 3600, user: { id: 'u', email: 'test@exemple.fr' } }));
    if (etat) localStorage.setItem('cloach-etat', JSON.stringify(etat));
    localStorage.setItem('cloach-dernier-import', String(Date.now()));
    for (const [k, v] of Object.entries(local)) localStorage.setItem(k, v);
  }, { etat, session, local });
  await page.goto(base + adresse);
  await page.waitForTimeout(1500);

  const nom = (n) => `${theme} : ${n}`;
  // Une vérification donnée sous forme de fonction est relue jusqu'à ATTENTE_MAX ms : sur une machine lente (GitHub),
  // l'affichage peut arriver après la pause fixe qui précède, et un seul coup d'œil faisait échouer le test à tort
  const attendu = async (n, condition) => {
    const lire = async () => { try { return !!(await (typeof condition === 'function' ? condition() : condition)); } catch { return false; } };
    let ok = await lire();
    for (const fin = Date.now() + ATTENTE_MAX; !ok && typeof condition === 'function' && Date.now() < fin;) {
      await new Promise((r) => setTimeout(r, 150));
      ok = await lire();
    }
    if (!ok) verifs.push(nom(n));
  };
  const liensClaude = async (ou) => {
    const morts = await page.$$eval(`${ou} [data-question], ${ou} a[target="_blank"]`, (as) => as
      .filter((a) => a.offsetParent !== null || a.closest('details'))
      .filter((a) => !/^https?:\/\//.test(a.getAttribute('href') || ''))
      .map((a) => a.textContent.trim().slice(0, 40) || a.outerHTML.slice(0, 60)));
    for (const m of morts) verifs.push(nom(`lien sans adresse dans ${ou} : « ${m} »`));
  };
  const lienVersClaude = (selecteur) => page.$eval(selecteur, (a) => /^https:\/\/claude\.ai\//.test(a.href));
  const largeur = async (onglet) => {
    const trop = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (trop > 1) verifs.push(nom(`défilement horizontal de ${trop} px dans l'onglet ${onglet}`));
  };
  const onglet = async (o) => { await page.click(`[data-onglet="${o}"]`); await page.waitForTimeout(400); };
  const fermer = async () => { await page.close(); return [...erreurs.map(nom), ...verifs]; };
  return { page, verifs, nom, attendu, liensClaude, lienVersClaude, largeur, onglet, fermer };
}

// Parcours complet avec un compte bien rempli : quatre onglets, cartes, fenêtres, formulaires
async function parcoursComplet(navigateur, base, theme) {
  const t = await ouvrir(navigateur, base, { theme });
  const { page, attendu, liensClaude, lienVersClaude, largeur, onglet } = t;
  try {
    // Calendrier
    await attendu('bandeau de 7 jours', () => page.$$eval('#bandeau button', (b) => b.length === 7));
    await attendu('détail du jour', () => page.$eval('#carteJour', (e) => e.textContent.length > 20));
    await attendu('repère du calendrier (Cross) dans le jour', () => page.$eval('#carteJour', (e) => e.textContent.includes('Cross')));
    const demande = await page.$('#carteJour .demande-avis summary');
    if (demande) {
      await demande.click();
      await page.fill('#carteJour .demande-avis textarea', 'Question test');
      await attendu('question en plus dans le lien de l\'avis', () => page.$eval('#carteJour .demande-avis [data-question-avis]', (a) => decodeURIComponent(a.href).includes('Question test')));
      await attendu('question de l\'avis courte (sans consignes ni identifiants)', () => page.$eval('#carteJour .demande-avis [data-question-avis]', (a) => {
        const q = decodeURIComponent(a.href);
        return q.length < 400 && !/contexte_du_jour|courbe_activite|\d{6,}/.test(q.replace(/^https:\/\/claude\.ai\/new\?q=/, ''));
      }));
      await page.evaluate(() => { window.open = () => null; document.querySelector('#carteJour .demande-avis [data-question-avis]').addEventListener('click', (e) => e.preventDefault(), { once: true }); });
      await page.click('#carteJour .demande-avis [data-question-avis]'); await page.waitForTimeout(400);
      await attendu('demande d\'avis enregistrée pour Claude (activité, question)', () => page.evaluate(() => etat.demandeCoach?.type === 'avis_seance' && !!etat.demandeCoach.activite && etat.demandeCoach.question === 'Question test'));
    } else t.verifs.push(t.nom('pas de « Demander l\'avis du coach » sous la sortie du jour'));
    await liensClaude('[data-vue="jour"]');
    await largeur('Calendrier');
    await page.click('#semainePrecedente'); await page.waitForTimeout(200);
    await page.click('#semaineSuivante'); await page.waitForTimeout(200);

    // Fenêtre « Séance faite » (bouton d'état d'une séance), puis validation
    const btnSeance = page.locator('[data-vue="jour"] [data-seance]').first();
    if (await btnSeance.count()) {
      await btnSeance.click(); await page.waitForTimeout(400);
      await attendu('fenêtre « Séance faite » ouverte', () => page.$eval('#dlgSeance', (d) => d.open));
      await page.fill('#s-commentaire', 'Commentaire test');
      await page.click('#btnSeanceValider'); await page.waitForTimeout(500);
      await attendu('fenêtre « Séance faite » refermée après validation', () => page.$eval('#dlgSeance', (d) => !d.open));
    } else t.verifs.push(t.nom('aucun bouton d\'état de séance dans le Calendrier'));

    // Fenêtre « Ajouter une séance sans montre » (journal), puis enregistrement
    const avant = await page.evaluate(() => etat.journal.length);
    await page.click('#btnAjoutJournal'); await page.waitForTimeout(300);
    await attendu('fenêtre du journal ouverte', () => page.$eval('#dlgJournal', (d) => d.open));
    await page.fill('#j-duree', '35');
    await page.fill('#j-notes', 'Séance sans montre');
    await page.click('#formJournal button[type="submit"]'); await page.waitForTimeout(500);
    await attendu('séance sans montre ajoutée au journal', () => page.evaluate((n) => etat.journal.length === n + 1, avant));
    await attendu('fenêtre du journal refermée', () => page.$eval('#dlgJournal', (d) => !d.open));

    // Plan
    await onglet('plan');
    await attendu('en-tête du plan', () => page.$eval('#enTetePlan', (e) => e.textContent.includes('Mon plan')));
    await attendu('bande du cycle', () => page.$('#enTetePlan .bande-cycle'));
    await attendu('séances de la semaine', () => page.$$eval('#semaines .seance', (s) => s.length > 0));
    await attendu('bouton « réajuster » avec un lien vers Claude', () => lienVersClaude('#btnPlan'));
    await attendu('questions des boutons courtes (sans consignes)', () => page.evaluate(() => Object.keys(QUESTIONS).every((k) => {
      const q = QUESTIONS[k](); return q.length < 200 && !/contexte_du_jour|enregistre|_/.test(q);
    })));
    await page.fill('#demandePlan', 'plus de vélo');
    await attendu('demande facultative ajoutée au lien du plan', () => page.$eval('#btnPlan', (a) => decodeURIComponent(a.href).includes('plus de vélo')));
    await page.evaluate(() => document.querySelector('#btnPlan').addEventListener('click', (e) => e.preventDefault(), { once: true }));
    await page.click('#btnPlan'); await page.waitForTimeout(400);
    await attendu('demande de plan enregistrée pour Claude (type et précision)', () => page.evaluate(() => etat.demandeCoach?.type === 'plan' && etat.demandeCoach.question === 'plus de vélo'));
    const lignes = page.locator('#semaines .compacte');
    for (let i = 0; i < await lignes.count(); i++) { await lignes.nth(i).click().catch(() => {}); }
    const semaines = page.locator('[data-semaine-plan]');
    for (let i = 0; i < await semaines.count(); i++) { await semaines.nth(i).click(); await page.waitForTimeout(150); }
    await liensClaude('[data-vue="plan"]');
    await largeur('Plan');

    // Stats : ouvrir toutes les cartes repliables, puis changer de période et de sport
    await onglet('stats');
    await attendu('tuiles des stats', () => page.$$eval('#tuiles > *', (t) => t.length >= 4));
    const cartes = page.locator('[data-vue="stats"] details.repli:not([hidden]) > summary');
    for (let i = 0; i < await cartes.count(); i++) { await cartes.nth(i).click(); await page.waitForTimeout(250); }
    // Forme et fatigue : zoom sur 2 semaines (un point par jour, 14 marqueurs par courbe), puis retour à 6 mois
    if (await page.isVisible('#graphForme')) {
      await page.click('#periodeForme button:has-text("2 sem.")');
      await attendu('forme sur 2 semaines', () => page.$$eval('#graphForme circle.point', (c) => c.length === 14));
      await page.click('#periodeForme button:has-text("6 mois")');
      await attendu('forme sur 6 mois sans marqueurs', () => page.$$eval('#graphForme circle.point', (c) => c.length === 0));
    } else await attendu('carte forme visible', () => (false));
    const filtres = page.locator('#filtrePeriode button, #filtreSport button');
    for (let i = 0; i < await filtres.count(); i++) { await filtres.nth(i).click().catch(() => {}); await page.waitForTimeout(120); }
    await liensClaude('[data-vue="stats"]');
    await largeur('Stats');

    // Profil : calendrier (ajout d'une indisponibilité, retrait), mémoire
    await onglet('profil');
    await attendu('carte « Mon calendrier »', () => page.$eval('#evenements', (e) => e.textContent.includes('Semi')));
    await page.click('#ajoutEvenement summary');
    await page.selectOption('#e-type', 'indispo');
    await page.fill('#e-nom', 'Déplacement test');
    await page.fill('#e-date', jour(10)); await page.fill('#e-fin', jour(12));
    await page.click('#formEvenement button[type="submit"]'); await page.waitForTimeout(400);
    await attendu('indisponibilité ajoutée au calendrier', () => page.evaluate(() => etat.evenements.some((e) => e.nom === 'Déplacement test' && e.fin)));
    await page.click('[data-retirer-evt="e2"]'); await page.waitForTimeout(400);
    await attendu('événement retiré du calendrier', () => page.evaluate(() => !etat.evenements.some((e) => e.id === 'e2')));
    await attendu('carte mémoire', () => page.$eval('#carteMemoire', (e) => !e.hidden));
    await attendu('zones : choix des repères cardio / allure', () => page.$eval('#referenceZones', (e) => !e.hidden && e.textContent.includes('allure')));
    await page.click('#referenceZones [data-cle="allure"]'); await page.waitForTimeout(500);
    await attendu('zones d\'allure affichées (VDOT, allures aux seuils, 5 zones)', () => page.$eval('#zones', (e) => e.textContent.includes('VDOT')
      && e.textContent.includes('/km') && e.querySelectorAll('tbody tr').length === 5));
    await attendu('choix « allure » enregistré dans les corrections', () => page.evaluate(() => etat.zones?.manuel?.pied?.reference === 'allure'));
    await liensClaude('[data-vue="profil"]');
    await largeur('Profil');

    // Réaffichage complet : les liens Claude restent bons partout
    await page.evaluate(() => toutAfficher());
    await onglet('jour');
    await liensClaude('body');
  } catch (e) {
    t.verifs.push(t.nom(`arrêt du test : ${e.message.split('\n')[0]}`));
  }
  return t.fermer();
}

// Cas particuliers : plan qui se termine, pas de plan, invitation au calendrier, déconnecté, nouveau compte
async function casParticuliers(navigateur, base) {
  let problemes = [];
  const cas = async (nomCas, options, verifier) => {
    const t = await ouvrir(navigateur, base, options);
    try { await verifier(t); } catch (e) { t.verifs.push(t.nom(`arrêt du test : ${e.message.split('\n')[0]}`)); }
    problemes = problemes.concat((await t.fermer()).map((p) => `${nomCas} · ${p}`));
  };

  // Plan qui se termine dans 2 jours
  const planCourt = { ...ETAT, plan: { ...ETAT.plan, semaines: [{ debut: jour(-12), seances: [seance('f1', jour(-1), 'course', 'Footing'), seance('f2', jour(2), 'trail', 'Sortie longue')] }] } };
  await cas('plan qui se termine', { etat: planCourt }, async ({ page, attendu, lienVersClaude, onglet, liensClaude }) => {
    await attendu('relance « ton plan se termine » dans le Calendrier', () => page.$eval('#relanceJour', (e) => e.textContent.includes('se termine')));
    await attendu('lien « Demander la suite » vers Claude', () => lienVersClaude('#relanceJour a'));
    await onglet('plan');
    await attendu('relance dans l\'onglet Plan', () => page.$eval('#enTetePlan', (e) => e.textContent.includes('se termine')));
    await liensClaude('body');
  });

  // Plan terminé depuis 5 jours
  const planFini = { ...ETAT, plan: { ...ETAT.plan, semaines: [{ debut: jour(-20), seances: [seance('g1', jour(-5), 'course', 'Footing')] }] } };
  await cas('plan terminé', { etat: planFini }, async ({ page, attendu }) => {
    await attendu('relance « ton plan est terminé »', () => page.$eval('#relanceJour', (e) => e.textContent.includes('terminé')));
  });

  // Connexion Garmin expirée : carte « Rebrancher Garmin » dans le Calendrier et le Profil, puis rebranchement
  await cas('connexion Garmin expirée', { etat: ETAT, garminExpire: true }, async ({ page, attendu, onglet }) => {
    await attendu('carte « connexion expirée » dans le Calendrier', () => page.$eval('#relanceJour', (e) => e.textContent.includes('expiré')));
    await attendu('pas de « Garmin ne répond pas » dans la forme du jour', () => page.evaluate(() => !document.body.innerText.includes('Garmin ne répond pas')));
    await onglet('profil');
    await attendu('Profil : connexion expirée et bouton « Rebrancher Garmin »', () => page.$eval('#blocGarmin', (e) => e.textContent.includes('expiré') && !!e.querySelector('[data-rebrancher-garmin]')));
    await page.click('#blocGarmin [data-rebrancher-garmin]');
    await attendu('fenêtre de connexion Garmin ouverte', () => page.$eval('#dlgGarmin', (d) => d.open));
    await page.fill('#g-email', 'test@exemple.fr');
    await page.fill('#g-mdp', 'motdepasse');
    await page.click('#btnGarminValider');
    await attendu('après rebranchement : Garmin branché, plus d\'alerte', () => page.$eval('#blocGarmin', (e) => e.textContent.includes('branché') && !e.textContent.includes('expiré')));
  });

  // Carte et profil d'une sortie : ouverture, déplacement sur le profil, meilleur effort en montée, fermeture
  for (const theme of ['light', 'dark']) {
    await cas(`carte d'une sortie ${theme}`, { etat: ETAT, theme }, async ({ page, attendu }) => {
      const avant = CARTES_DEMANDEES.length;
      await page.click('#carteJour [data-carte]');
      await attendu('carte : fond, tracé coloré selon la pente', () => page.$eval('#carteGps', (e) => !e.hidden && e.querySelectorAll('path.trace').length >= 3 && !!e.querySelector('path.pente-m2') && !!e.querySelector('path.pente-d2')));
      await attendu('fond IGN en France', () => page.$eval('#carteGps', (e) => e.textContent.includes('© IGN')));
      await attendu('profil coloré', () => page.$$eval('#profilCarte polygon', (p) => p.length >= 3));
      await attendu('sport envoyé au serveur', () => CARTES_DEMANDEES[avant]?.sport === 'course');
      await page.$eval('#profilCarte input', (i) => { i.value = 4000; i.dispatchEvent(new Event('input')); });
      await attendu('point du profil : km, altitude et pente', () => page.$eval('#texteProfil', (e) => /Km 4 · 700 m d'altitude · pente 10 %/.test(e.textContent)));
      await attendu('point sur la carte', () => page.$('#carteGps .point-carte'));
      await page.click('#effortsCarte [data-duree-effort="300"]');
      await attendu('effort de 5 min : valeur et place', () => page.$eval('#detailEffortCarte', (e) => /1.080 m\/h pendant 5 min, du km 3 au km 3,9/.test(e.textContent)));
      await attendu('effort surligné sur la carte et le profil', () => page.evaluate(() => !!document.querySelector('#carteGps path.trace.effort') && !!document.querySelector('#profilCarte .crete.effort')));
      await page.click('#effortsCarte [data-mesure-effort="puissance"]');
      await attendu('mesure sans cette durée : retour à toute la sortie', () => page.evaluate(() => !document.querySelector('#carteGps path.trace.effort') && document.querySelector('[data-duree-effort=""]').getAttribute('aria-pressed') === 'true'));
      await attendu('pas de défilement horizontal dans la fenêtre', () => page.$eval('#dlgCarte', (d) => d.scrollWidth <= d.clientWidth + 1));
      if (process.env.CAPTURES) { await page.click('#effortsCarte [data-mesure-effort="vam"]'); await page.screenshot({ path: `${process.env.CAPTURES}/carte-${theme}.png` }); await page.click('#effortsCarte [data-duree-effort="300"]'); await page.screenshot({ path: `${process.env.CAPTURES}/effort-${theme}.png` }); }
      // Blocs de la séance : tableau, puis un bloc sur la carte avec son profil
      await attendu('blocs : une ligne par montée, temps, VAM et VAP', () => page.$eval('#blocsCarte', (z) => z.querySelectorAll('tbody tr').length === 3 && /3:05.*60 m.*10 %.*1.168.*3:43.*310.*163/.test(z.querySelector('[data-bloc="1"]').innerText.replace(/\s+/g, ' '))));
      await page.click('#blocsCarte [data-bloc="1"]');
      await attendu('bloc : surligné sur la carte, efforts désélectionnés', () => page.evaluate(() => !!document.querySelector('#carteGps path.trace.effort') && document.querySelector('[data-duree-effort=""]').getAttribute('aria-pressed') === 'true'));
      await attendu('bloc : son profil seul, en mètres', () => page.$eval('#profilCarte svg', (s) => s.textContent.includes('600 m') && !s.textContent.includes(' km')));
      await attendu('bloc : place et allure', () => page.$eval('#detailBloc', (e) => e.textContent.includes('Montée 2, du km 3 au km 3,6') && e.textContent.includes('5:33 /km')));
      await page.$eval('#profilCarte input', (i) => { i.value = 3300; i.dispatchEvent(new Event('input')); });
      await attendu('bloc : point du profil depuis le pied', () => page.$eval('#texteProfil', (e) => /À 300 m du pied · 630 m d'altitude · pente 10 %/.test(e.textContent)));
      if (process.env.CAPTURES) { await page.$eval('#dlgCarte', (d) => { d.scrollTop = 130; }); await page.screenshot({ path: `${process.env.CAPTURES}/bloc-${theme}.png` }); }
      await attendu('blocs : pas de défilement horizontal', () => page.$eval('#dlgCarte', (d) => d.scrollWidth <= d.clientWidth + 1));
      await page.click('#blocsCarte [data-bloc="1"]');
      await attendu('bloc touché à nouveau : toute la sortie', () => page.evaluate(() => !document.querySelector('#carteGps path.trace.effort') && document.querySelector('#profilCarte svg').textContent.includes('10 km')));
      await page.click('#btnCarteFermer');
      await attendu('fermeture : carte retirée', () => page.evaluate(() => !document.querySelector('#dlgCarte').open && !document.querySelector('#carteGps .leaflet-pane')));
      await page.click('#carteJour [data-carte]');
      await attendu('réouverture sans nouvel appel au serveur', () => page.$eval('#carteGps', (e) => !e.hidden && !!e.querySelector('path.trace')));
      await attendu('un seul appel par sortie', () => CARTES_DEMANDEES.length === avant + 1);
    });
  }
  await cas('bosses proposées', { etat: ETAT }, async ({ page, attendu }) => {
    await page.click('#carteJour [data-carte]');
    await attendu('bosses : puces et numéros dès l\'ouverture', () => page.evaluate(() => document.querySelectorAll('#bossesCarte .puce').length === 4 && document.querySelectorAll('#profilCarte .num').length === 3 && document.querySelectorAll('#carteGps .num-bosse').length === 3));
    await attendu('bosses : dénivelé et temps', () => page.$eval('#bossesCarte [data-bloc="1"]', (b) => /^2\s*60 m D\+ · 3:05$/.test(b.textContent.trim())));
    if (process.env.CAPTURES) await page.screenshot({ path: `${process.env.CAPTURES}/bosses.png` });
    await page.click('#bossesCarte [data-bloc="1"]');
    await attendu('bosse touchée : carte, profil et tableau suivent', () => page.evaluate(() => !!document.querySelector('#carteGps path.trace.effort') && document.querySelector('#blocsCarte tr.choisie').dataset.bloc === '1' && document.querySelector('#carteGps .num-bosse.choisie').textContent === '2'));
    await page.click('#bossesCarte [data-bloc=""]');
    await attendu('« Toute la sortie » : retour', () => page.evaluate(() => vueCarte.bloc === null && !document.querySelector('#carteGps path.trace.effort')));
    await attendu('repère de la carte touché : la bosse s\'ouvre', async () => { await page.evaluate(() => { if (vueCarte.bloc === null) document.querySelectorAll('#carteGps .num-bosse')[2].click(); }); return page.evaluate(() => vueCarte.bloc === 2); });
    // Watts : mesurés (W/kg avec le poids), sinon estimés à vélo, toujours marqués
    await page.evaluate(() => { etat.profil.poids = '62'; redessinerPortion(); });
    await attendu('watts mesurés, avec W/kg', () => page.$eval('#detailBloc', (e) => e.textContent.includes('310 W (5 W/kg)') && !e.textContent.includes('≈')));
    await page.evaluate(() => { vueCarte.a = { ...vueCarte.a, sport: 'velo' }; vueCarte.d.blocs.liste = vueCarte.d.blocs.liste.map(({ puissance, vap_min_km, ...b }) => ({ ...b, puissance_estimee: 248 })); redessinerPortion(); });
    await attendu('watts estimés : marqués et expliqués', () => page.evaluate(() => document.querySelector('#blocsCarte [data-bloc="1"]').innerText.includes('≈ 248') && document.querySelector('#noteWatts').textContent.includes('estimée') && document.querySelector('#detailBloc').textContent.includes('≈ 248 W (4 W/kg)')));
    if (process.env.CAPTURES) { await page.$eval('#blocsCarte', (z) => z.scrollIntoView()); await page.screenshot({ path: `${process.env.CAPTURES}/watts.png` }); }
    await page.evaluate(() => { vueCarte.d.poids_manquant = true; vueCarte.d.blocs.liste.forEach((b) => delete b.puissance_estimee); redessinerPortion(); });
    await attendu('poids inconnu : invitation à le remplir', () => page.$eval('#noteWatts', (e) => e.textContent.includes('Indique ton poids')));
    // Longue sortie : les plus fortes seulement, puis toutes à la demande ; côtes répétées au même sommet : un seul repère
    await page.evaluate(() => {
      const l = vueCarte.d.blocs.liste, modele = l[0];
      vueCarte.d.blocs.liste = Array.from({ length: 14 }, (_, i) => ({ ...modele, denivele_m: i % 7 === 6 ? 5 : 40 + i }));
      vueCarte.bloc = null;
      redessinerPortion();
    });
    await attendu('longue sortie : 8 bosses au plus, sans les petites', () => page.evaluate(() => document.querySelectorAll('#bossesCarte .puce').length === 9 && !document.querySelector('#bossesCarte [data-bloc="6"]') && document.querySelectorAll('#blocsCarte tbody tr').length === 8));
    await attendu('côtes répétées : un seul repère', () => page.$$eval('#carteGps .num-bosse', (r) => r.length === 1));
    await page.click('[data-toutes-montees]');
    await attendu('toutes les montées à la demande', () => page.$$eval('#blocsCarte tbody tr', (r) => r.length === 14));
    await attendu('bosses : pas de défilement horizontal', () => page.$eval('#dlgCarte', (d) => d.scrollWidth <= d.clientWidth + 1));
  });
  await cas('fermer la carte', { etat: ETAT }, async ({ page, attendu }) => {
    await page.setViewportSize({ width: 390, height: 560 });
    await page.click('#carteJour [data-carte]');
    await attendu('carte ouverte', () => page.$('#carteGps path.trace'));
    await page.$eval('#dlgCarte', (d) => { d.scrollTop = d.scrollHeight; });
    await attendu('« Fermer » reste visible en bas de la fenêtre', () => page.evaluate(() => { const b = document.querySelector('#btnCarteFermer'), r = b.getBoundingClientRect(); return document.querySelector('#dlgCarte').scrollTop > 50 && document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === b; }));
    if (process.env.CAPTURES) await page.screenshot({ path: `${process.env.CAPTURES}/fermer.png` });
    await page.mouse.click(195, 3);
    await attendu('toucher à côté ferme la carte', () => page.$eval('#dlgCarte', (d) => !d.open));
  });
  await cas('sortie sans GPS', { etat: ETAT, carte: 'sans-gps' }, async ({ page, attendu }) => {
    await page.click('#carteJour [data-carte]');
    await attendu('sans GPS : profil seul, avec une explication', () => page.evaluate(() => document.querySelector('#carteGps').hidden && !!document.querySelector('#profilCarte polygon') && document.querySelector('#statutCarte').textContent.includes('Pas de GPS')));
    await attendu('sans GPS : Leaflet pas chargé', () => page.evaluate(() => !window.L));
  });

  // Hors Garmin : bouton et message selon la source
  await cas('carte selon la source', { etat: ETAT }, async ({ page, attendu }) => {
    await attendu('carte : bouton pour Garmin, Polar et intervals.icu, profil pour un fichier', () => page.evaluate(() => ['123', 'polar-1', 'intervals-i5', 'fichier-ab']
      .map((id) => htmlLienCarte({ id, sport: 'trail', distance_km: 10 }).includes('Carte et profil')).join()  === 'true,true,true,false'));
  });

  // Record de montée touché dans « Selon le relief » : la carte s'ouvre sur la portion, puis lien vers le Calendrier
  await cas('record de montée sur la carte', { etat: ETAT, terrains: true }, async ({ page, attendu, onglet }) => {
    await onglet('stats');
    await page.click('#carteTerrain summary');
    await page.click('#tableEfforts tr[data-duree="300"]');
    for (const [mesure, texte] of [['vam', 'm/h'], ['vap', 'VAP 3:43 /km'], ['vitesse', '5:33 /km']]) {
      await page.click(`#detailEffort [data-mesure-record="${mesure}"]`);
      await attendu(`record ${mesure} : portion surlignée`, () => page.evaluate(([m, t]) => !!document.querySelector('#carteGps path.trace.effort') && document.querySelector(`[data-mesure-effort="${m}"]`).getAttribute('aria-pressed') === 'true'
        && document.querySelector('#detailEffortCarte b').textContent.includes(t), [mesure, texte]));
      await page.click('#btnCarteFermer');
    }
    await attendu('fermeture : toujours dans Stats', () => page.$eval('#carteTerrain', (e) => e.offsetParent !== null));
    await page.click('#detailEffort [data-mesure-record="puissance"]');
    await attendu('effort introuvable sur la carte : toute la sortie', () => page.evaluate(() => !!document.querySelector('#carteGps path.trace') && !document.querySelector('#carteGps path.trace.effort')));
    await page.click('#btnCarteJour');
    await attendu('lien vers la sortie dans le Calendrier', () => page.$eval('#carteJour', (e) => e.offsetParent !== null && e.textContent.includes('Sortie 1') && !document.querySelector('#dlgCarte').open));
    await page.click('#carteJour [data-carte]');
    await attendu('ouverte du Calendrier : pas de lien vers le Calendrier', () => page.$eval('#btnCarteJour', (b) => b.hidden));
    await page.click('#btnCarteFermer');
    await onglet('stats');
    await page.click('#vueTerrain .puce:has-text("Plat")');
    await page.click('#tableEfforts tr[data-duree="300"]');
    await attendu('record à plat : ouvre toujours le Calendrier', () => page.evaluate(() => !!document.querySelector('#detailEffort [data-aller-jour]') && !document.querySelector('#detailEffort [data-carte]')));
    await page.click('#vueTerrain .puce:has-text("Montée")');
    await page.click('#sportTerrain .puce:has-text("Vélo")');
    await page.click('#tableEfforts tr[data-duree="300"]');
    await page.click('#detailEffort [data-mesure-record="vitesse"]');
    await attendu('vélo : vitesse en km/h', () => page.evaluate(() => document.querySelector('#detailEffortCarte b').textContent.includes('10,8 km/h') && document.querySelector('[data-mesure-effort="vitesse"]').textContent === 'Vitesse'));
    if (process.env.CAPTURES) { await page.screenshot({ path: `${process.env.CAPTURES}/record-carte.png` }); await page.click('#btnCarteFermer'); await page.locator('#detailEffort').scrollIntoViewIfNeeded(); await page.screenshot({ path: `${process.env.CAPTURES}/records.png` }); }
  });

  // Plan long : pas de relance
  await cas('plan en cours', { etat: ETAT }, async ({ page, attendu }) => {
    await attendu('pas de relance tant que le plan dure', () => page.$eval('#relanceJour', (e) => e.textContent.trim() === ''));
  });

  // Pas de plan, guide masqué : relance « premier plan »
  const sansPlan = { ...ETAT, plan: null, cycle: null };
  await cas('sans plan', { etat: sansPlan, local: { 'cloach-guide': JSON.stringify({ masque: true }) } }, async ({ page, attendu, lienVersClaude, onglet, liensClaude }) => {
    await attendu('relance « premier plan » dans le Calendrier', () => page.$eval('#relanceJour', (e) => e.textContent.includes('premier plan')));
    await attendu('lien « premier plan » vers Claude', () => lienVersClaude('#relanceJour a'));
    await onglet('plan');
    await liensClaude('body');
  });

  // Calendrier vide de courses B/C et d'indisponibilités : invitation, masquable
  const sansCalendrier = { ...ETAT, evenements: [] };
  await cas('invitation au calendrier', { etat: sansCalendrier }, async ({ page, attendu, onglet }) => {
    await onglet('plan');
    await attendu('invitation à remplir le calendrier', () => page.$('#enTetePlan .invitation-calendrier'));
    await page.click('[data-masquer-invitation]'); await page.waitForTimeout(200);
    await attendu('invitation masquée après ✕', () => page.$eval('#enTetePlan', (e) => !e.querySelector('.invitation-calendrier')));
    await page.evaluate(() => afficherPlan());
    await attendu('invitation toujours masquée après réaffichage', () => page.$eval('#enTetePlan', (e) => !e.querySelector('.invitation-calendrier')));
  });
  await cas('calendrier rempli', { etat: ETAT }, async ({ page, attendu, onglet }) => {
    await onglet('plan');
    await attendu('pas d\'invitation quand le calendrier a des courses', () => page.$eval('#enTetePlan', (e) => !e.querySelector('.invitation-calendrier')));
  });

  // Déconnecté : formulaire de connexion, aucun lien mort
  await cas('déconnecté', { etat: null, session: false }, async ({ page, attendu, onglet, liensClaude, largeur }) => {
    for (const o of ['plan', 'stats', 'profil']) { await onglet(o); await largeur(o); }
    await attendu('formulaire de connexion', () => page.$('#blocCompte input[type="password"], #blocCompte input[type="email"]'));
    await attendu('pas de renvoi proposé d\'emblée', () => page.$eval('#renvoiConfirmation', (e) => e.hidden));
    await page.fill('#c-email', 'nouveau@exemple.fr'); await page.fill('#c-mdp', 'motdepasse1');
    await page.click('#formCompte button[type="submit"]'); await page.waitForTimeout(400);
    await attendu('adresse non confirmée : renvoi de l\'e-mail proposé', () => page.$eval('#renvoiConfirmation', (e) => !e.hidden));
    await page.click('#btnRenvoi'); await page.waitForTimeout(400);
    await attendu('e-mail de confirmation renvoyé à la bonne adresse', () => (RENVOIS.some((c) => c.type === 'signup' && c.email === 'nouveau@exemple.fr')));
    await attendu('message après renvoi', () => page.$eval('#statutCompte', (e) => e.textContent.includes('indésirables')));
    await liensClaude('body');
  });

  // Polar : carte visible sans montre branchée, masquée quand Garmin est branché ou quand le serveur n'a pas de client Polar
  const sansMontre = { ...ETAT, garmin: { connecte: false } };
  await cas('sans montre, Polar configuré', { etat: sansMontre }, async ({ page, attendu, onglet, verifs }) => {
    await onglet('profil');
    await attendu('carte Polar avec « Brancher »', () => page.$eval('#cartePolar', (c) => !c.hidden && !!c.querySelector('[data-brancher-source="polar"]')));
    await attendu('carte d\'import de fichiers visible sans montre', () => page.$eval('#carteFichiers', (c) => !c.hidden && c.textContent.includes('Strava')));
    await attendu('carte intervals.icu visible sans montre', () => page.$eval('#carteIntervals', (c) => !c.hidden && !!c.querySelector('#formIntervals')));
    await page.setInputFiles('#choixFichiers', [{ name: 'sortie.fit', mimeType: 'application/octet-stream', buffer: Buffer.from('FIT') }]);
    await page.waitForTimeout(600);
    await page.waitForFunction(() => /importée|Échec/.test(document.querySelector('#statutFichiers').textContent), null, { timeout: 5000 }).catch(() => {});
    const statutImport = await page.$eval('#statutFichiers', (z) => z.textContent);
    if (!(statutImport.includes('2 sorties importées') && statutImport.includes('1 déjà présente'))) verifs.push(`import de fichiers : résultat affiché (« ${statutImport} »)`);

    // Archive façon Strava (photos, CSV, sorties compressées ou non, séances JSON de l'export Polar) : découpée dans l'app, seules les sorties partent,
    // dans un zip que Python relit sans erreur (CRC compris) avec les contenus d'origine
    const dossier = fs.mkdtempSync(path.join(os.tmpdir(), 'cloach-zip-'));
    const archive = path.join(dossier, 'export_strava.zip');
    execFileSync('python3', ['-c', `
import zipfile, os, gzip
with zipfile.ZipFile(${JSON.stringify(archive)}, 'w') as z:
    z.writestr('activities.csv', 'id,nom\\n1,Footing', compress_type=zipfile.ZIP_DEFLATED)
    z.writestr('media/photo.jpg', os.urandom(2_000_000), compress_type=zipfile.ZIP_STORED)
    z.writestr('activities/111.fit.gz', gzip.compress(b'FIT' * 5000), compress_type=zipfile.ZIP_STORED)
    z.writestr('activities/222.gpx', '<gpx>' + 'x' * 20000 + '</gpx>', compress_type=zipfile.ZIP_DEFLATED)
    z.writestr('activities/333.tcx.gz', gzip.compress(b'<tcx/>' * 3000), compress_type=zipfile.ZIP_DEFLATED)
    z.writestr('polar/training-session-2025-01-01T10:00:00-1-a.json', '{"exercises": []}' * 100, compress_type=zipfile.ZIP_DEFLATED)
    z.writestr('polar/account-data-1.json', '{}', compress_type=zipfile.ZIP_DEFLATED)
`]);
    ENVOIS_FICHIERS.length = 0;
    await page.setInputFiles('#choixFichiers', archive);
    // Attente généreuse : la machine de GitHub, plus lente, dépassait parfois 8 s pour lire et découper l'archive
    await page.waitForFunction(() => /importée|Échec/.test(document.querySelector('#statutFichiers').textContent), null, { timeout: 30000 }).catch(() => {});
    for (let i = 0; i < 50 && !ENVOIS_FICHIERS.some((e) => /^paquet-/.test(e.nom || '')); i++) await page.waitForTimeout(200);
    const paquets = ENVOIS_FICHIERS.filter((e) => /^paquet-/.test(e.nom || ''));
    fs.writeFileSync(path.join(dossier, 'envoi.b64'), paquets[0]?.contenu || '');
    let relu = '';
    try {
      relu = execFileSync('python3', ['-c', `
import zipfile, base64, io, sys
src = zipfile.ZipFile(sys.argv[1])
z = zipfile.ZipFile(io.BytesIO(base64.b64decode(open(sys.argv[2]).read())))
assert z.testzip() is None
noms = sorted(z.namelist())
assert noms == ['111.fit.gz', '222.gpx', '333.tcx.gz', 'training-session-2025-01-01T10:00:00-1-a.json'], noms
complets = {n.split('/')[-1]: n for n in src.namelist()}
for n in noms:
    assert z.read(n) == src.read(complets[n])
print('ok')
`, archive, path.join(dossier, 'envoi.b64')]).toString().trim();
    } catch (e) { relu = e.stderr?.toString().trim().split('\n').pop() || e.message; }
    if (paquets.length !== 1 || relu !== 'ok') verifs.push(`archive zip découpée dans l'app : ${paquets.length} paquet(s), relecture « ${relu} »`);
    fs.rmSync(dossier, { recursive: true, force: true });
  });
  await cas('sans montre, Polar pas configuré', { etat: sansMontre, polar: { configure: false, connecte: false } }, async ({ page, attendu, onglet }) => {
    await onglet('profil');
    await attendu('carte Polar masquée', () => page.$eval('#cartePolar', (c) => c.hidden));
  });
  await cas('Garmin branché', { etat: ETAT }, async ({ page, attendu, onglet }) => {
    await onglet('profil');
    await attendu('carte Polar masquée quand Garmin est branché', () => page.$eval('#cartePolar', (c) => c.hidden));
    await attendu('import de fichiers jamais montré à un compte Garmin', () => page.$eval('#carteFichiers', (c) => c.hidden));
    await attendu('intervals.icu jamais montré à un compte Garmin', () => page.$eval('#carteIntervals', (c) => c.hidden));
  });
  const avecPolar = { ...ETAT, garmin: { connecte: false }, polar: { connecte: true, nom: 'Test Polar', dernierImport: jour(-1) } };
  await cas('Polar branché', { etat: avecPolar, polar: { configure: true, connecte: true, nom: 'Test Polar' } }, async ({ page, attendu, onglet, liensClaude }) => {
    await attendu('« Mes dernières sorties » proposé avec Polar', () => page.$eval('#btnRecuperer', (b) => !b.hidden));
    await onglet('profil');
    await attendu('carte Polar « branché »', () => page.$eval('#blocPolar', (b) => b.textContent.includes('branché') && b.textContent.includes('Test Polar')));
    await attendu('import de fichiers présenté pour l\'historique Polar', () => page.$eval('#carteFichiers', (c) => !c.hidden && c.textContent.includes('historique Polar')));
    await attendu('pas d\'alerte « historique Polar » quand des sorties sont là', () => page.$eval('#relanceJour', (e) => !e.querySelector('#relancePolar')));
    await attendu('intervals.icu masqué quand Polar est branché', () => page.$eval('#carteIntervals', (c) => c.hidden));
    await page.click('[data-importer-source="polar"]'); await page.waitForTimeout(500);
    await attendu('récupération des 30 derniers jours Polar', () => page.$eval('#statutPolar', (s) => s.textContent.includes('3 sorties')));
    await liensClaude('body');
  });
  await cas('retour de Polar', { etat: sansMontre, polar: { configure: true, connecte: true, nom: 'Test Polar' }, adresse: '/index.html#polar=ok' }, async ({ page, attendu }) => {
    await page.waitForTimeout(800);
    await attendu('compte Polar noté branché après le retour', () => page.evaluate(() => etat.polar?.connecte === true && sourceActive() === 'polar'));
    await attendu('sorties Polar récupérées après le retour', () => page.evaluate(() => !!etat.polar?.dernierImport));
    await attendu('adresse nettoyée après le retour', () => page.evaluate(() => !location.hash));
  });

  // Séance validée « faite » avant que la montre n'envoie la sortie : la sortie s'y rattache (pas de double compte)
  const faiteAvant = { ...ETAT, avisSeances: { 'seance:v1': { date: jour(-2), texte: 'Avis avant la trace.' } },
    plan: { ...ETAT.plan, semaines: [{ debut: jour(-6), seances: [seance('v1', jour(-2), 'velo', 'Sortie vélo', { etat: 'fait', ressenti: 4, commentaire: 'Bonnes jambes' })] }] } };
  await cas('séance faite avant la trace', { etat: faiteAvant }, async ({ page, attendu }) => {
    await page.waitForTimeout(500);
    await attendu('sortie rattachée à la séance déjà validée', () => page.evaluate(() => toutesSeances()[0].activite === '1002' && toutesSeances()[0].etat === 'fait'));
    await attendu('ressenti et commentaire reportés sur la sortie', () => page.evaluate(() => etat.commentaires['1002']?.notes === 'Bonnes jambes' && etat.commentaires['1002']?.ressenti === 4));
    await attendu('avis du coach reporté sur la sortie', () => page.evaluate(() => etat.avisSeances['1002']?.texte === 'Avis avant la trace.' && !etat.avisSeances['seance:v1']));
    await attendu('une seule icône ce jour-là dans la bande de la semaine', () => page.evaluate((j) => {
      const b = document.querySelector(`#bandeau [data-jour="${j}"] .icones`);
      return !b || [...b.textContent.trim()].filter((c) => c === '🚴').length <= 1;
    }, jour(-2)));
  });

  // Même cas, séance plus ancienne que 14 jours (cas du 10/11 de Jérôme, vu le 27/11)
  const faiteAncienne = { ...ETAT, plan: { ...ETAT.plan, semaines: [{ debut: jour(-20), seances: [seance('v2', jour(-16), 'velo', 'Sortie vélo', { etat: 'fait' })] }] } };
  await cas('séance faite il y a 16 jours', { etat: faiteAncienne }, async ({ page, attendu }) => {
    await page.waitForTimeout(500);
    await attendu('sortie rattachée à une séance validée il y a 16 jours', () => page.evaluate(() => toutesSeances()[0].activite === '1016'));
  });
  // Bande de la semaine : une séance faite sans trace ne s'ajoute pas à une sortie du même sport (même avant le rattachement)
  await cas('bande sans double compte', { etat: faiteAncienne }, async ({ page, attendu }) => {
    await page.evaluate(() => { toutesSeances()[0].activite = undefined; jourChoisi = decaler(jourISO(), -16); afficherJour(); });
    await attendu('une seule icône vélo le jour de la séance', () => page.evaluate((j) => {
      const b = document.querySelector(`#bandeau [data-jour="${j}"] .icones`);
      return !!b && [...b.textContent].filter((c) => c === '🚴').length === 1;
    }, jour(-16)));
  });

  // Jours inversés (cas de Jérôme, 25-26/11) : course prévue J-4 cochée sans trace, faite J-5 ; renfo prévu J-5 fait J-4
  const inverses = { ...ETAT, plan: { ...ETAT.plan, semaines: [{ debut: jour(-8), seances: [
    seance('r1', jour(-5), 'renfo', 'Renfo', { etat: 'fait' }), seance('c1', jour(-4), 'course', 'Footing', { etat: 'fait' })] }] } };
  await cas('jours inversés', { etat: inverses }, async ({ page, attendu }) => {
    await page.waitForTimeout(500);
    await attendu('course rattachée à la sortie de la veille, notée « faite le »', () => page.evaluate((j) => {
      const c = toutesSeances().find((x) => x.id === 'c1');
      return c.activite === '1005' && c.faiteLe === j;
    }, jour(-5)));
    await attendu('pas d\'icône de course le jour prévu (la sortie est la veille)', () => page.evaluate((j) => {
      jourChoisi = j; afficherJour();
      const b = document.querySelector(`#bandeau [data-jour="${j}"] .icones`);
      return !!b && !b.textContent.includes('🏃');
    }, jour(-4)));
    // Le renfo fait le lendemain : « Faite le » dans la fenêtre
    await page.evaluate((j) => { jourChoisi = j; afficherJour(); }, jour(-5));
    await page.click('#carteJour [data-seance="r1"]'); await page.waitForTimeout(300);
    await attendu('champ « Faite le » proposé', () => page.$eval('#s-jourLabel', (l) => !l.hidden));
    await page.fill('#s-jour', jour(-4));
    await page.dispatchEvent('#s-jour', 'change'); await page.waitForTimeout(300);
    const aucune = page.locator('#formSeance input[name="activite"][value=""]');
    if (await aucune.count()) await aucune.check();
    await page.click('#btnSeanceValider'); await page.waitForTimeout(500);
    await attendu('renfo noté fait le lendemain', () => page.evaluate((j) => toutesSeances().find((x) => x.id === 'r1').faiteLe === j, jour(-4)));
    await attendu('renfo affiché dans « Réalisé » le jour réel', () => page.evaluate((j) => {
      jourChoisi = j; afficherJour();
      return document.querySelector('#carteJour').textContent.includes('Prévue');
    }, jour(-4)));
  });

  // Avis du coach mis en forme (intertitres en gras, listes), HTML échappé
  const avisForme = { ...ETAT, avisSeances: { 1001: { date: jour(-1), texte: '**Dans ta préparation.** Semaine 1 <img src=x onerror=alert(1)>\n\n**Déroulé.**\n- **Intensité :** 78 % Z1\n- Départ propre' } } };
  await cas('avis mis en forme', { etat: avisForme }, async ({ page, attendu }) => {
    await page.evaluate((j) => { jourChoisi = j; afficherJour(); }, jour(-1));
    await attendu('avis : intertitres en gras et liste', () => page.$eval('#carteJour .texte-coach', (t) => !!t.querySelector('p b') && t.querySelectorAll('ul li').length === 2));
    await attendu('avis : HTML échappé', () => page.$eval('#carteJour .texte-coach', (t) => !t.querySelector('img') && t.textContent.includes('<img')));
  });

  // Mode aperçu (administrateurs) : compte fictif, aucune requête réelle, le vrai compte n'est pas touché
  for (const type of ['polar', 'intervals', 'fichiers', 'garmin']) {
    const page = await navigateur.newPage({ viewport: { width: 390, height: 844 } });
    const erreursA = [], sorties = [];
    page.on('pageerror', (e) => erreursA.push(e.message));
    await page.route('**/*', (r) => {
      const u = r.request().url();
      if (u.startsWith(base)) return r.continue();
      sorties.push(u);
      return r.abort();
    });
    await page.addInitScript((etatReel) => {
      if (sessionStorage.getItem('dejaPrepare')) return;
      sessionStorage.setItem('dejaPrepare', '1');
      localStorage.setItem('cloach-session', JSON.stringify({ access_token: 'VRAI', refresh_token: 'x', expires_at: Date.now() / 1000 + 3600, user: { id: 'vrai' } }));
      localStorage.setItem('cloach-etat', JSON.stringify({ ...etatReel, profil: { prenom: 'VRAI' } }));
    }, ETAT);
    await page.goto(`${base}/index.html#apercu=${type}`);
    await page.waitForTimeout(1500);
    for (const o of ['plan', 'stats', 'profil', 'jour']) { await page.click(`[data-onglet="${o}"]`); await page.waitForTimeout(250); }
    await page.click('[data-onglet="profil"]'); await page.waitForTimeout(250);
    const verif = await page.evaluate((t) => ({
      bandeau: !!document.querySelector('.bandeau-apercu'),
      polar: !document.querySelector('#cartePolar').hidden && document.querySelector('#blocPolar').textContent.includes('branché'),
      fichiers: !document.querySelector('#carteFichiers').hidden,
      garmin: document.querySelector('#blocGarmin').textContent.includes('branché'),
      prenom: etat.profil?.prenom,
    }), type);
    const p = (m) => problemes.push(`aperçu ${type} · ${m}`);
    if (!verif.bandeau) p('bandeau « Aperçu » absent');
    if (verif.prenom !== 'Démo') p(`compte fictif non chargé (prénom ${verif.prenom})`);
    if (type === 'polar' && !(verif.polar && verif.fichiers)) p('carte Polar branchée et import d\'historique attendus');
    if (type === 'fichiers' && !verif.fichiers) p('carte d\'import de fichiers attendue');
    if (type === 'garmin' && verif.fichiers) p('import de fichiers montré à un compte Garmin');
    if (type === 'intervals' && verif.fichiers) p('import de fichiers montré à un compte intervals.icu');
    if (sorties.some((u) => /supabase\.co|api\.cloach/.test(u))) p(`requête réelle partie : ${sorties.find((u) => /supabase\.co|api\.cloach/.test(u))}`);
    for (const e of erreursA) p(`erreur JS : ${e}`);
    // Le vrai compte n'a pas bougé (relu sans le mode aperçu)
    await page.goto(`${base}/index.html`);
    const apres = await page.evaluate(() => JSON.parse(localStorage.getItem('cloach-etat') || '{}').profil?.prenom);
    if (apres !== 'VRAI') p(`vrai compte modifié par l'aperçu (prénom ${apres})`);
    await page.close();
  }

  // intervals.icu : branchement par clé d'API, puis la source passe à intervals.icu et l'import de fichiers disparaît
  await cas('branchement intervals.icu', { etat: { ...ETAT, garmin: { connecte: false } } }, async ({ page, attendu, onglet }) => {
    await onglet('profil');
    await page.fill('#iv-athlete', 'i123456'); await page.fill('#iv-cle', 'abcdefghij1234567890');
    await page.click('#formIntervals button[type="submit"]'); await page.waitForTimeout(600);
    await attendu('compte intervals.icu noté branché', () => page.evaluate(() => etat.intervals?.connecte === true && sourceActive() === 'intervals'));
    await attendu('carte intervals.icu « branché »', () => page.$eval('#blocIntervals', (b) => b.textContent.includes('Test Intervals')));
    await attendu('import de l\'historique proposé après le branchement', () => page.$eval('#dlgImport', (d) => d.open));
    await page.evaluate(() => document.querySelector('#dlgImport').close());
    await attendu('import de fichiers masqué avec intervals.icu', () => page.$eval('#carteFichiers', (c) => c.hidden));
    await page.evaluate(() => etapesGuide().find((e) => e.titre.startsWith('Importer')).actions[0][1]());
    await attendu('« Bien démarrer » : l\'étape historique ouvre l\'import intervals.icu', () => page.$eval('#dlgImport', (d) => d.open));
    await page.evaluate(() => document.querySelector('#dlgImport').close());
  });

  // Polar branché sans aucune sortie : Polar ne donne pas le passé, l'app explique et mène à l'import de fichiers
  await cas('Polar sans sortie', { etat: avecPolar, activites: [], polar: { configure: true, connecte: true, nom: 'Test Polar' } }, async ({ page, attendu }) => {
    await page.waitForTimeout(400);
    await attendu('alerte « historique Polar » dans le Calendrier', () => page.$eval('#relanceJour', (e) => e.textContent.includes('après') && !!e.querySelector('[data-voir-fichiers]')));
    await page.click('[data-voir-fichiers]'); await page.waitForTimeout(500);
    await attendu('le bouton mène à la carte d\'import, avec l\'export du compte Polar', () => page.$eval('#carteFichiers', (c) => !c.hidden && c.textContent.includes('Télécharger mes données') && !document.querySelector('#vueProfil, [data-vue="profil"]')?.hidden));
  });

  // Nouveau compte : connecté, rien sur le serveur : carte « Bien démarrer »
  await cas('nouveau compte', { etat: null }, async ({ page, attendu, onglet, liensClaude }) => {
    await attendu('carte « Bien démarrer »', () => page.$eval('#carteGuide', (e) => !e.hidden));
    for (const o of ['plan', 'stats', 'profil', 'jour']) await onglet(o);
    await liensClaude('body');
  });
  return problemes;
}

(async () => {
  const s = await serveur();
  const base = `http://localhost:${s.address().port}`;
  const navigateur = await chromium.launch();
  let problemes = [];
  try {
    for (const theme of ['light', 'dark']) {
      try { problemes = problemes.concat(await parcoursComplet(navigateur, base, theme)); }
      catch (e) { problemes.push(`${theme} : arrêt du test : ${e.message.split('\n')[0]}`); }
    }
    problemes = problemes.concat(await casParticuliers(navigateur, base));
  } finally {
    await navigateur.close();
    s.close();
  }
  const uniques = [...new Set(problemes)];
  if (uniques.length) {
    console.error(`✗ App : ${uniques.length} problème(s)\n  - ` + uniques.join('\n  - '));
    process.exit(1);
  }
  console.log('✓ App : parcours complet en clair et en sombre (onglets, cartes, fenêtres, formulaires, liens Claude), relances, invitation, déconnecté, nouveau compte');
})();
