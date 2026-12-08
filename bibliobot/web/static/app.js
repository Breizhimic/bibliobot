/* BiblioBot - client PWA.
   Le telephone filme et affiche ; tout le traitement reste sur le PC. */
'use strict';

/* Version de l'interface : doit correspondre a BUILD dans web/app.py.
   Le serveur refuse les envois d'une version inconnue (ancienne app en cache). */
const BUILD = '2026-09-14.2';

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const etat = {
  vue: 'scanner',
  job: null,
  sondage: null,
  dernierScan: [],
  recherche: [],
};

/* ------------------------------------------------------------ navigation */
function montrer(nom) {
  etat.vue = nom;
  $$('.vue').forEach((v) => v.classList.toggle('active', v.id === `vue-${nom}`));
  $$('#onglets button').forEach((b) => b.classList.toggle('actif', b.dataset.vue === nom));
  if (nom === 'catalogue') chargerCatalogue();
  if (nom === 'recherche') $('#recherche').focus({ preventScroll: true });
}

$$('#onglets button').forEach((b) => b.addEventListener('click', () => montrer(b.dataset.vue)));

/* ------------------------------------------------------------ connexion */
async function verifierConnexion() {
  const badge = $('#etat');
  try {
    const r = await fetch('/api/stats', { cache: 'no-store' });
    const s = await r.json();
    badge.textContent = `${s.volumes} volume${s.volumes > 1 ? 's' : ''} · PC connecté`;
    badge.className = 'etat ok';
  } catch {
    badge.textContent = 'PC injoignable';
    badge.className = 'etat ko';
  }
}

/* ------------------------------------------------------- suggestions lieu */
async function chargerLieux() {
  try {
    const r = await fetch('/api/shelves');
    const data = await r.json();
    $('#liste-meubles').innerHTML = data.meubles
      .map((m) => `<option value="${echapper(m.nom)}">`).join('');
    const etageres = new Set();
    data.meubles.forEach((m) => m.etageres.forEach((e) => e.nom && etageres.add(e.nom)));
    $('#liste-etageres').innerHTML = Array.from(etageres)
      .map((e) => `<option value="${echapper(e)}">`).join('');
  } catch { /* pas bloquant */ }
}

/* ---------------------------------------------------------------- envoi */
$('#input-video').addEventListener('change', (e) => envoyer(e.target.files));
$('#input-photos').addEventListener('change', (e) => envoyer(e.target.files));

function envoyer(fichiers, mode = '') {
  if (!fichiers || !fichiers.length) return;

  const form = new FormData();
  form.append('meuble', $('#meuble').value.trim());
  form.append('etagere', $('#etagere').value.trim());
  form.append('mode', mode);
  form.append('client', BUILD);
  Array.from(fichiers).forEach((f) => form.append('files', f, f.name));

  $('#resultat').hidden = true;
  $('#progression').hidden = false;
  $('#progress-titre').textContent = mode === 'sequence' ? 'Envoi des images…' : 'Envoi…';
  $('#progress-message').textContent = taille(fichiers);
  majBarre(0);
  activerBoutons(false);

  // XHR et non fetch : c'est le seul moyen d'avoir la progression d'un envoi
  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/scan');
  xhr.upload.addEventListener('progress', (ev) => {
    if (ev.lengthComputable) majBarre(0.5 * (ev.loaded / ev.total));
  });
  xhr.addEventListener('load', () => {
    if (xhr.status >= 200 && xhr.status < 300) {
      const data = JSON.parse(xhr.responseText);
      etat.job = data.job.id;
      $('#progress-titre').textContent = 'Analyse en cours…';
      demanderNotifications();
      sonder();
    } else {
      echec(`Envoi refusé (${xhr.status})`);
    }
  });
  xhr.addEventListener('error', () => echec('Connexion au PC perdue'));
  xhr.send(form);
}

function taille(fichiers) {
  const octets = Array.from(fichiers).reduce((t, f) => t + f.size, 0);
  return `${fichiers.length} fichier(s), ${(octets / 1e6).toFixed(0)} Mo`;
}

function majBarre(ratio) {
  $('#barre-remplissage').style.width = `${Math.round(ratio * 100)}%`;
  $('#progress-pct').textContent = `${Math.round(ratio * 100)} %`;
}

function activerBoutons(actif) {
  ['#btn-scanner', '#btn-photos'].forEach((s) => {
    $(s).setAttribute('aria-disabled', actif ? 'false' : 'true');
  });
}

function echec(message) {
  $('#progress-titre').textContent = 'Échec';
  $('#progress-message').textContent = message;
  activerBoutons(true);
}

/* ------------------------------------------------------- suivi de tache */
function sonder() {
  clearInterval(etat.sondage);
  etat.sondage = setInterval(async () => {
    try {
      const r = await fetch(`/api/jobs/${etat.job}`, { cache: 'no-store' });
      const job = await r.json();
      $('#progress-message').textContent = job.message || '';
      majBarre(0.5 + 0.5 * (job.avancement || 0));

      if (job.statut === 'termine') {
        clearInterval(etat.sondage);
        majBarre(1);
        afficherResultat(job.resultat);
        activerBoutons(true);
        verifierConnexion();
        chargerLieux();
      } else if (job.statut === 'erreur') {
        clearInterval(etat.sondage);
        echec(job.erreur || 'erreur inconnue');
      }
    } catch {
      $('#progress-message').textContent = 'PC injoignable, nouvelle tentative…';
    }
  }, 1200);
}

/* -------------------------------------------------------------- resultat */
function afficherResultat(resultat) {
  const { stats, livres } = resultat;
  etat.dernierScan = livres;
  $('#progression').hidden = true;

  const douteux = livres.filter((l) => l.confiance < 0.7).length;
  const alertes = (stats.alertes || [])
    .map((a) => `<p class="alerte grave">${echapper(a)}</p>`).join('');
  const bloc = $('#resultat');
  bloc.hidden = false;
  bloc.innerHTML = `
    ${alertes}
    <div class="carte">
      <div class="ligne-progress">
        <strong>${livres.length} livre(s) détecté(s)</strong>
        <span class="aide">${stats.images} image(s)</span>
      </div>
      <p class="aide">
        ${stats.ajoutes} nouveau(x) · ${stats.mis_a_jour} mis à jour ·
        ${stats.vues_par_livre} vue(s) par livre
        ${douteux ? ` · <b>${douteux} à vérifier</b>` : ''}
      </p>
      ${texteCatalogue(stats.catalogue)}
    </div>
    ${livres.map(carteLivre).join('')}`;

  bloc.querySelectorAll('.livre').forEach(brancherEdition);
  notifier(`${livres.length} livre(s) indexé(s)`,
           `${$('#meuble').value} ${$('#etagere').value}`.trim());
}

function carteLivre(l) {
  const classe = l.confiance >= 0.7 ? 'b-vert' : (l.confiance >= 0.45 ? 'b-orange' : 'b-rouge');
  const vignette = l.miniature
    ? `<img src="/api/thumb/${encodeURIComponent(l.miniature)}" alt="">`
    : '<img alt="">';
  return `
  <div class="livre verif ${l.confiance < 0.7 ? 'douteux' : ''}" data-cle="${echapper(l.cle)}">
    ${vignette}
    <div class="infos">
      <div class="titre">${nomLivre(l)}</div>
      ${ligneAuteur(l)}
      <div class="lieu">${l.position ? `${ordinal(l.position)} position` : ''}
        ${l.vues > 1 ? ` · lu sur ${l.vues} images` : ''}</div>
      <div class="edition">
        <input class="e-titre" value="${echapper(l.titre)}" placeholder="Titre">
        <input class="e-tome" value="${l.tome ?? ''}" placeholder="Tome" inputmode="numeric">
        <button class="e-ok">Valider</button>
      </div>
    </div>
    <span class="badge ${classe}">${l.confiance.toFixed(2)}</span>
  </div>`;
}

function brancherEdition(carte) {
  carte.addEventListener('click', (ev) => {
    if (ev.target.closest('.edition')) return;
    carte.classList.toggle('ouvert');
  });
  carte.querySelector('.e-ok').addEventListener('click', async () => {
    const form = new FormData();
    form.append('titre', carte.querySelector('.e-titre').value);
    form.append('tome', carte.querySelector('.e-tome').value);
    form.append('statut', 'corrige');
    form.append('cle', carte.dataset.cle);
    const r = await fetch('/api/books', { method: 'POST', body: form });
    if (r.ok) {
      const l = await r.json();
      carte.classList.remove('ouvert', 'douteux');
      carte.querySelector('.titre').textContent =
        l.titre + (l.tome ? ` — T.${l.tome}` : '');
      const badge = carte.querySelector('.badge');
      badge.className = 'badge b-vert';
      badge.textContent = '1.00';
    }
  });
}

/* ------------------------------------------------------------ recherche */
let minuteur = null;
$('#recherche').addEventListener('input', (e) => {
  clearTimeout(minuteur);
  minuteur = setTimeout(() => rechercher(e.target.value), 220);
});

async function rechercher(q) {
  const bloc = $('#resultats-recherche');
  if (!q.trim()) { bloc.innerHTML = ''; return; }
  const r = await fetch(`/api/books?q=${encodeURIComponent(q)}`);
  const data = await r.json();
  etat.recherche = data.livres;
  if (!data.livres.length) {
    bloc.innerHTML = '<p class="vide">Aucun livre trouvé.</p>';
    return;
  }
  bloc.innerHTML = data.livres.map((l) => `
    <div class="livre" data-cle="${echapper(l.cle)}" data-localise="${l.localise}">
      ${l.miniature ? `<img src="/api/thumb/${encodeURIComponent(l.miniature)}" alt="">` : '<img alt="">'}
      <div class="infos">
        <div class="titre">${nomLivre(l)}</div>
        ${ligneAuteur(l)}
        <div class="lieu">${lieuTexte(l)}</div>
      </div>
      ${l.localise ? '<span class="badge b-vert">Voir</span>' : ''}
    </div>`).join('');

  bloc.querySelectorAll('.livre').forEach((carte) => {
    carte.addEventListener('click', () => {
      if (carte.dataset.localise === 'true') ouvrirVisionneuse(carte.dataset.cle);
    });
  });
}

/* « Chinaman T.6 · Frères de sang » pour une BD, le titre seul pour un roman */
function nomLivre(l) {
  const serie = (l.serie || '').trim();
  const titre = (l.titre || '').trim();
  const tome = l.tome ? ` T.${l.tome}` : '';
  if (serie && titre && serie.toLowerCase() !== titre.toLowerCase()) {
    return `${echapper(serie)}${tome} · ${echapper(titre)}`;
  }
  return `${echapper(titre || serie)}${tome}`;
}

/* Bilan de la verification en ligne d'un scan */
function texteCatalogue(c) {
  if (!c || !(c.bnf + c.openlibrary + c.non_trouves)) return '';
  const hs = c.erreurs && !(c.bnf + c.openlibrary) ? ' (catalogues injoignables ?)' : '';
  return `<p class="aide">Catalogues : ${c.bnf} confirmé(s) par la BnF,
    ${c.openlibrary} par Open Library, ${c.non_trouves} non trouvé(s)${hs}</p>`;
}

/* Auteur, et catalogue qui l'a confirme (« ✓ BnF ») */
function ligneAuteur(l) {
  const source = (l.reference || '').startsWith('BnF') ? 'BnF'
    : ((l.reference || '').startsWith('Open Library') ? 'Open Library' : '');
  if (!l.auteur && !source) return '';
  return `<div class="auteur">${echapper(l.auteur || '')}
    ${source ? `<span class="source">✓ ${source}</span>` : ''}</div>`;
}

function ordinal(n) {
  return n === 1 ? '1ʳᵉ' : `${n}ᵉ`;
}

function lieuTexte(l) {
  const bouts = [];
  if (l.meuble) bouts.push(l.meuble);
  if (l.etagere) bouts.push(l.etagere);
  if (l.position) bouts.push(`${ordinal(l.position)} en partant de la gauche`);
  return bouts.length ? bouts.join(' · ') : 'emplacement inconnu';
}

/* ---------------------------------------------------------- visionneuse */
function ouvrirVisionneuse(cle) {
  const livre = [...etat.recherche, ...etat.dernierScan].find((l) => l.cle === cle);
  $('#visionneuse-image').src = `/api/locate?cle=${encodeURIComponent(cle)}`;
  $('#visionneuse-legende').innerHTML = livre
    ? `<b>${echapper(livre.titre)}${livre.tome ? ` — T.${livre.tome}` : ''}</b><br>${lieuTexte(livre)}`
    : '';
  $('#visionneuse').hidden = false;
}

$('#fermer-visionneuse').addEventListener('click', () => { $('#visionneuse').hidden = true; });
$('#visionneuse').addEventListener('click', (e) => {
  if (e.target.id === 'visionneuse') $('#visionneuse').hidden = true;
});

/* ------------------------------------------------------------ catalogue */
async function chargerCatalogue() {
  const [s, rayons] = await Promise.all([
    fetch('/api/stats').then((r) => r.json()),
    fetch('/api/shelves').then((r) => r.json()),
  ]);
  $('#stats').innerHTML = `
    <div class="stat"><b>${s.volumes}</b><span>volumes</span></div>
    <div class="stat"><b>${s.series}</b><span>séries</span></div>
    <div class="stat"><b>${s.localises}</b><span>localisés</span></div>
    <div class="stat"><b>${s.a_verifier}</b><span>à vérifier</span></div>`;

  $('#liste-etageres-detail').innerHTML = rayons.meubles.map((m) => `
    <div class="rayon">
      <h3>${echapper(m.nom || 'Sans nom')}</h3>
      ${m.etageres.map((e) => `
        <div class="etagere-ligne">
          <span>${echapper(e.nom || '—')}</span><span>${e.livres} livres</span>
        </div>`).join('')}
    </div>`).join('') || '<p class="vide">Aucune étagère scannée.</p>';

  $('#top-series').innerHTML = s.top.length ? `
    <div class="rayon"><h3>Séries les plus fournies</h3>
      ${s.top.map((t) => `<div class="etagere-ligne">
        <span>${echapper(t.serie)}</span><span>${t.volumes}</span></div>`).join('')}
    </div>` : '';
}

/* --------------------------------------------------------------- scanner */
/* La camera est lue directement dans la page. Pendant le balayage, chaque
   ~120 ms on mesure la nettete sur une petite copie de l'image ; toutes les
   INTERVALLE ms on garde la plus nette de la fenetre, en pleine resolution.
   Aucune video n'est produite : iOS n'a donc rien a recompresser. */
const SCAN = {
  INTERVALLE: 650,        // une image gardee par fenetre de 650 ms
  MAX_IMAGES: 140,
  COTE_MAX: 2560,         // au-dela, le fichier grossit sans gain de lecture
  flux: null, minuteur: null, verrou: null,
  images: [], meilleur: -1, debutFenetre: 0, historique: [],
  numero: 0, enCours: 0,   // compteur d'images et encodages JPEG en attente
  petit: document.createElement('canvas'),
  grand: document.createElement('canvas'),
};

$('#btn-scanner').addEventListener('click', ouvrirScanner);
$('#scan-annuler').addEventListener('click', () => fermerScanner(false));
$('#scan-terminer').addEventListener('click', () => fermerScanner(true));

async function ouvrirScanner() {
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    alert("La caméra intégrée demande une adresse sécurisée (https).\n"
          + "Ouvre l'app avec l'adresse Tailscale en https.");
    return;
  }
  SCAN.images = [];
  SCAN.numero = 0;
  SCAN.enCours = 0;
  SCAN.historique = [];
  SCAN.meilleur = -1;
  majCompteur();
  $('#scanner').hidden = false;

  try {
    SCAN.flux = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: {
        facingMode: { ideal: 'environment' },
        width: { ideal: 3840 }, height: { ideal: 2160 },
        frameRate: { ideal: 30 },
      },
    });
  } catch (err) {
    $('#scanner').hidden = true;
    alert(`Caméra inaccessible : ${err.name || err}.\n`
          + "Autorise la caméra pour ce site dans Réglages > Safari > Caméra.");
    return;
  }

  const video = $('#camera');
  video.srcObject = SCAN.flux;
  await video.play().catch(() => {});

  const piste = SCAN.flux.getVideoTracks()[0];
  piste.applyConstraints({ advanced: [{ focusMode: 'continuous' }] }).catch(() => {});
  const r = piste.getSettings();
  $('#scan-resolution').textContent = r.width ? `${r.width}×${r.height}` : 'caméra';
  if (r.width && Math.max(r.width, r.height) < 1280) {
    // on previent tout de suite plutot qu'apres un scan inutilisable
    $('#scan-guide').textContent = `Caméra limitée à ${r.width}×${r.height} : lecture difficile`;
  }

  try { SCAN.verrou = await navigator.wakeLock?.request('screen'); } catch { /* facultatif */ }

  SCAN.debutFenetre = performance.now();
  SCAN.minuteur = setInterval(echantillonner, 120);
}

function nettete(video) {
  // variance du laplacien sur une copie de 160 px de large
  const w = 160;
  const h = Math.max(1, Math.round(w * video.videoHeight / video.videoWidth));
  SCAN.petit.width = w;
  SCAN.petit.height = h;
  const ctx = SCAN.petit.getContext('2d', { willReadFrequently: true });
  ctx.drawImage(video, 0, 0, w, h);
  const d = ctx.getImageData(0, 0, w, h).data;
  const g = new Float32Array(w * h);
  for (let i = 0, j = 0; i < d.length; i += 4, j++) {
    g[j] = 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
  }
  let somme = 0, carres = 0, n = 0;
  for (let y = 1; y < h - 1; y++) {
    for (let x = 1; x < w - 1; x++) {
      const k = y * w + x;
      const lap = 4 * g[k] - g[k - 1] - g[k + 1] - g[k - w] - g[k + w];
      somme += lap; carres += lap * lap; n++;
    }
  }
  const moyenne = somme / n;
  return carres / n - moyenne * moyenne;
}

function echantillonner() {
  const video = $('#camera');
  if (video.readyState < 2 || !video.videoWidth) return;

  const score = nettete(video);

  // seuil relatif : la nettete absolue depend de la lumiere et de la scene
  const reference = SCAN.historique.length
    ? SCAN.historique.slice().sort((a, b) => a - b)[Math.floor(SCAN.historique.length * 0.7)]
    : score;
  const ratio = Math.min(1, score / Math.max(1, reference));
  const jauge = $('#scan-jauge');
  jauge.style.width = `${Math.round(ratio * 100)}%`;
  jauge.style.background = ratio > 0.8 ? 'var(--vert)' : (ratio > 0.55 ? 'var(--orange)' : 'var(--rouge)');

  if (score > SCAN.meilleur) {
    // copie pleine resolution de l'image la plus nette de la fenetre
    const echelle = Math.min(1, SCAN.COTE_MAX / Math.max(video.videoWidth, video.videoHeight));
    SCAN.grand.width = Math.round(video.videoWidth * echelle);
    SCAN.grand.height = Math.round(video.videoHeight * echelle);
    SCAN.grand.getContext('2d').drawImage(video, 0, 0, SCAN.grand.width, SCAN.grand.height);
    SCAN.meilleur = score;
  }

  const maintenant = performance.now();
  if (maintenant - SCAN.debutFenetre < SCAN.INTERVALLE) return;

  SCAN.historique.push(SCAN.meilleur);
  if (SCAN.historique.length > 30) SCAN.historique.shift();
  const acceptable = SCAN.meilleur >= 0.5 * reference;

  if (acceptable && SCAN.numero < SCAN.MAX_IMAGES) {
    // numero attribue tout de suite : l'encodage est asynchrone, et deux images
    // ne doivent jamais porter le meme nom (le serveur ecraserait la premiere)
    const nom = `frame_${String(++SCAN.numero).padStart(4, '0')}.jpg`;
    SCAN.enCours++;
    // toBlob copie l'image au moment de l'appel : le canvas peut etre reutilise
    SCAN.grand.toBlob((blob) => {
      SCAN.enCours--;
      if (blob) SCAN.images.push(new File([blob], nom, { type: 'image/jpeg' }));
      majCompteur();
    }, 'image/jpeg', 0.9);
  }
  $('#scan-guide').textContent = acceptable ? 'Balaie lentement →' : 'Trop flou : ralentis';
  SCAN.meilleur = -1;
  SCAN.debutFenetre = maintenant;
}

function majCompteur() {
  const n = SCAN.images.length;
  $('#scan-compte').textContent = `${n} image${n > 1 ? 's' : ''}`;
  $('#scan-terminer').disabled = n < 2;
  if (SCAN.numero >= SCAN.MAX_IMAGES) $('#scan-guide').textContent = 'Maximum atteint : termine';
}

function fermerScanner(envoyerImages) {
  clearInterval(SCAN.minuteur);
  SCAN.flux?.getTracks().forEach((t) => t.stop());
  SCAN.flux = null;
  SCAN.verrou?.release?.().catch(() => {});
  $('#camera').srcObject = null;
  $('#scanner').hidden = true;

  if (!envoyerImages) return;
  // on attend la fin des derniers encodages JPEG avant d'envoyer
  const attendre = (essais) => {
    if (SCAN.enCours > 0 && essais > 0) return setTimeout(() => attendre(essais - 1), 100);
    const images = SCAN.images.slice().sort((a, b) => a.name.localeCompare(b.name));
    if (images.length >= 2) envoyer(images, 'sequence');
  };
  attendre(50);
}

/* -------------------------------------------------------- lecteur IA */
async function verifierLecteur() {
  const zone = $('#alerte-lecteur');
  try {
    const r = await fetch('/api/etat', { cache: 'no-store' });
    const e = await r.json();
    zone.hidden = e.lecteur === 'vision';
    zone.textContent = e.lecteur === 'vision' ? ''
      : `Lecture IA indisponible (${e.message}) : les titres seront bien moins fiables.`;
  } catch { zone.hidden = true; }
  if (!window.isSecureContext) {
    zone.hidden = false;
    zone.textContent = "Adresse non sécurisée : le scanner intégré ne peut pas s'ouvrir. "
      + "Utilise l'adresse Tailscale en https.";
  }
}

/* --------------------------------------------------------- notifications */
function demanderNotifications() {
  if ('Notification' in window && Notification.permission === 'default') {
    Notification.requestPermission().catch(() => {});
  }
}

async function notifier(titre, corps) {
  if (!('Notification' in window) || Notification.permission !== 'granted') return;
  if (document.visibilityState === 'visible') return;   // inutile si l'ecran est la
  try {
    const reg = await navigator.serviceWorker.getRegistration();
    if (reg) reg.showNotification(titre, { body: corps, icon: '/static/icon-192.png' });
  } catch { /* sans importance */ }
}

/* --------------------------------------------------------------- divers */
function echapper(t) {
  return String(t ?? '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}

/* Si le serveur a une interface plus recente que celle affichee (cache du
   telephone), on purge les caches et on recharge, une seule fois par session. */
async function verifierVersion() {
  try {
    const r = await fetch('/api/version', { cache: 'no-store' });
    const { build } = await r.json();
    if (build === BUILD || sessionStorage.getItem('bb-maj') === build) return;
    sessionStorage.setItem('bb-maj', build);
    if ('caches' in window) {
      for (const nom of await caches.keys()) await caches.delete(nom);
    }
    const regs = await navigator.serviceWorker?.getRegistrations?.() || [];
    await Promise.all(regs.map((reg) => reg.unregister()));
    location.reload();
  } catch { /* hors ligne : on garde l'interface en cache */ }
}

verifierVersion();
verifierConnexion();
verifierLecteur();
chargerLieux();
setInterval(verifierConnexion, 30000);
