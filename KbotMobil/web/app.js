import { folosesteCheie, suportaCheie } from './passkey.js';
import {
  abonamentLocal, activeazaPush, dezactiveazaPush, eliminaLocal, inregistreazaWorker, motivIndisponibil,
} from './push-client.js';

const el = v_id => document.getElementById(v_id);

function pregatesteInstalarea() {
  const panou = el('instalare');
  if (!panou || window.matchMedia('(display-mode: standalone)').matches || navigator.standalone === true) return;

  const buton = el('instaleaza');
  const info = el('instalare-info');
  let dialogInstalare;
  let instalata = false;

  window.addEventListener('beforeinstallprompt', p_eveniment => {
    p_eveniment.preventDefault();
    if (instalata) return;
    dialogInstalare = p_eveniment;
    if (info.textContent) info.textContent = 'Dialogul este disponibil. Apasă Instalează KBOT Mobil.';
  });

  function marcheazaInstalata() {
    instalata = true;
    dialogInstalare = undefined;
    panou.hidden = true;
  }

  window.addEventListener('appinstalled', marcheazaInstalata);

  buton.addEventListener('click', async () => {
    if (panou.hidden) return;
    const dialog = dialogInstalare;
    if (!dialog && typeof navigator.install !== 'function') {
      const dispozitivApple = /iPhone|iPad|iPod/.test(navigator.userAgent)
        || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
      info.textContent = dispozitivApple
        ? 'În Safari, apasă Partajează, apoi Adaugă pe ecranul principal.'
        : 'Instalarea directă este momentan indisponibilă în această filă.';
      return;
    }

    dialogInstalare = undefined;
    buton.disabled = true;
    info.textContent = '';
    try {
      if (dialog) {
        const { outcome } = await dialog.prompt();
        if (outcome === 'dismissed') info.textContent = 'Instalarea a fost anulată.';
      } else {
        await navigator.install();
        marcheazaInstalata();
      }
    } catch {
      info.textContent = 'Browserul nu a finalizat instalarea.';
    } finally {
      buton.disabled = false;
    }
  });

  return p_permisa => {
    panou.hidden = instalata || !p_permisa;
    if (!p_permisa) info.textContent = '';
  };
}

const actualizeazaInstalarea = pregatesteInstalarea();

const TOKEN = 'kbot-mobil-token';
const CONFIRMARE_COD = 'kbot-mobil-confirmare-cod';
const alfabet = new Intl.Collator('ro', { numeric: true, sensitivity: 'base' });
const dataOra = new Intl.DateTimeFormat('ro-RO', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Europe/Bucharest' });
const dataInregistrarii = new Intl.DateTimeFormat('ro-RO', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' });
const zi = new Intl.DateTimeFormat('ro-RO', { dateStyle: 'medium', timeZone: 'UTC' });
const stare = {
  token: sessionStorage.getItem(TOKEN), pending: null, configuratie: {}, ocupat: false, actualizat: 0,
  notificariActive: false, notificariDisponibile: false, eroareWorker: '',
  expirare: null,
};

class EroareApi extends Error {
  constructor(v_mesaj, v_http, v_cod) {
    super(v_mesaj);
    this.http = v_http;
    this.cod = v_cod;
  }
}

async function cerere(v_ruta, v_date) {
  const headers = { Accept: 'application/json' };
  if (stare.token) headers['X-Kbot-Mobil-Token'] = stare.token;
  const optiuni = { headers, cache: 'no-store', credentials: 'omit', redirect: 'error' };
  if (v_date !== undefined) {
    headers['Content-Type'] = 'application/json';
    optiuni.method = 'POST';
    optiuni.body = JSON.stringify(v_date);
  }
  let raspuns;
  try {
    raspuns = await fetch(`/api/kbot-mobil/${v_ruta}`, optiuni);
  } catch (v_eroare) {
    throw new Error('Serverul KBOT nu a putut fi contactat. Verifică legătura la internet.', { cause: v_eroare });
  }
  if (!raspuns.headers.get('Content-Type')?.includes('application/json')) {
    throw new EroareApi(`Serverul KBOT a răspuns neașteptat (HTTP ${raspuns.status}).`, raspuns.status);
  }
  const date = await raspuns.json();
  if (!raspuns.ok) throw new EroareApi(date.error || 'Cererea nu a reușit.', raspuns.status, date.reason);
  return date;
}

function mesaj(v_text) {
  el('eroare').textContent = v_text;
  el('eroare').hidden = !v_text;
}

function seteazaToken(v_token) {
  window.clearTimeout(stare.expirare);
  stare.token = v_token;
  if (v_token) sessionStorage.setItem(TOKEN, v_token);
  else sessionStorage.removeItem(TOKEN);
}

function citesteConfirmareaCodului() {
  try {
    const confirmare = JSON.parse(localStorage.getItem(CONFIRMARE_COD));
    if (typeof confirmare?.token === 'string' && confirmare.expiraLa > Date.now()) return confirmare.token;
    localStorage.removeItem(CONFIRMARE_COD);
  } catch (p_eroare) {
    console.warn('KBOT Mobil: confirmarea codului nu a putut fi citită.', p_eroare.name);
  }
  return undefined;
}

function salveazaConfirmareaCodului(p_token, p_secunde) {
  try {
    if (p_token && p_secunde > 0) {
      const confirmare = { token: p_token, expiraLa: Date.now() + p_secunde * 1000 };
      localStorage.setItem(CONFIRMARE_COD, JSON.stringify(confirmare));
    } else {
      localStorage.removeItem(CONFIRMARE_COD);
    }
  } catch (p_eroare) {
    console.warn('KBOT Mobil: confirmarea codului nu a putut fi scrisă.', p_eroare.name);
  }
}

function stareControale() {
  for (const control of document.querySelectorAll('button:not(#instaleaza), form input')) control.disabled = stare.ocupat;
  el('notificari').disabled = stare.ocupat || !stare.notificariDisponibile;
}

async function executa(v_actiune) {
  if (stare.ocupat) return;
  stare.ocupat = true;
  stareControale();
  mesaj('');
  try {
    await v_actiune();
  } catch (v_eroare) {
    if (v_eroare.cod === 'SESIUNE_EXPIRATA' || v_eroare.cod === 'FARA_UNITATI' && stare.token) arataAutentificare();
    if (['COD_EXPIRAT', 'COD_EPUIZAT'].includes(v_eroare.cod)) arataParola();
    mesaj(v_eroare instanceof SyntaxError ? 'Răspunsul primit de la KBOT nu a putut fi citit.' : v_eroare.message);
  } finally {
    stare.ocupat = false;
    stareControale();
  }
}

function arataParola() {
  stare.pending = null;
  el('formular-cod').hidden = true;
  el('formular-parola').hidden = false;
  el('cod').value = '';
}

function arataAutentificare() {
  seteazaToken(null);
  actualizeazaInstalarea?.(false);
  arataParola();
  el('lista').replaceChildren();
  el('cont').textContent = '';
  el('numar-documente').textContent = '';
  el('unitati-necitite').hidden = true;
  el('setari').open = false;
  el('informatie').hidden = true;
  el('autentificare').hidden = false;
  el('status').textContent = '';
  stare.actualizat = 0;
}

async function trimiteParola() {
  const parola = el('parola');
  const date = { email: el('email').value, parola: parola.value, trust: citesteConfirmareaCodului() };
  parola.value = '';
  const rezultat = await cerere('parola', date);
  if (rezultat.token) {
    await dupaIntrare(rezultat);
    return;
  }
  stare.pending = rezultat.pending;
  el('destinatie-cod').textContent = `Codul a fost trimis la ${rezultat.email_masked}.`;
  el('formular-parola').hidden = true;
  el('formular-cod').hidden = false;
  await new Promise(v_rezolva => requestAnimationFrame(v_rezolva));
  el('cod').disabled = false;
  el('cod').focus();
}

async function dupaIntrare(v_rezultat) {
  seteazaToken(v_rezultat.token);
  programeazaExpirarea(v_rezultat.expires_in);
  arataParola();
  await reincarcaLista();
  await actualizeazaPush();
}

function programeazaExpirarea(v_secunde) {
  window.clearTimeout(stare.expirare);
  stare.expirare = window.setTimeout(() => {
    arataAutentificare();
    mesaj('Sesiunea a expirat. Autentificați-vă din nou.');
  }, v_secunde * 1000);
}

function randText(v_card, v_text) {
  const paragraf = document.createElement('p');
  paragraf.textContent = v_text;
  v_card.append(paragraf);
}

function dataSortare(v_rand) {
  if (v_rand.creat_la) return Date.parse(v_rand.creat_la);
  if (v_rand.inregistrat_la) return Date.parse(`${v_rand.inregistrat_la}Z`);
  return v_rand.data_document ? Date.parse(v_rand.data_document) : Number.NEGATIVE_INFINITY;
}

function cardDocument(v_rand) {
  const card = document.createElement('li');
  const titlu = document.createElement('h2');
  titlu.textContent = v_rand.obiect || 'Document de fundamentare';
  card.append(titlu);
  randText(card, [v_rand.unitate, v_rand.cod, `Revizia ${v_rand.revizie}`].filter(Boolean).join(' · '));
  if (v_rand.creat_la) {
    randText(card, `Creat la ${dataOra.format(new Date(v_rand.creat_la))}`);
  } else if (v_rand.inregistrat_la) {
    randText(card, `Înregistrat la ${dataInregistrarii.format(new Date(`${v_rand.inregistrat_la}Z`))}`);
  } else if (v_rand.data_document) {
    randText(card, `Data documentului ${zi.format(new Date(v_rand.data_document))}`);
  } else {
    randText(card, 'Data indisponibilă');
  }
  randText(card, v_rand.rol_autor ? `Creat de ${v_rand.rol_autor}` : 'Autor neînregistrat');
  return card;
}

async function reincarcaLista() {
  const tokenCerere = stare.token;
  el('autentificare').hidden = true;
  el('informatie').hidden = false;
  el('status').textContent = 'Se citește lista…';
  try {
    const date = await cerere('documente');
    if (stare.token !== tokenCerere) return;
    programeazaExpirarea(date.expira_in);
    const documente = date.documente.sort((v_a, v_b) => dataSortare(v_b) - dataSortare(v_a)
      || alfabet.compare(v_a.unitate, v_b.unitate) || alfabet.compare(v_a.obiect, v_b.obiect)
      || alfabet.compare(v_a.cod, v_b.cod) || v_a.revizie - v_b.revizie);
    const numar = documente.length;
    const necitite = date.unitati_necitite.sort(alfabet.compare);
    el('numar-documente').textContent = numar === 1 ? '1 document de semnat'
      : numar ? `${numar} de semnat`
        : necitite.length ? '0 documente în lista parțială' : 'Nu ai documente de semnat.';
    el('lista').replaceChildren(...documente.map(cardDocument));
    el('unitati-necitite').hidden = !necitite.length;
    el('unitati-necitite').textContent = necitite.length ? `Date incomplete pentru ${necitite.join(', ')}.` : '';
    el('cont').textContent = date.cont;
    actualizeazaInstalarea?.(date.poate_inregistra_cheie);
    el('creeaza-cheie').hidden = !(date.poate_inregistra_cheie && !date.are_cheie_activa
      && stare.configuratie.passkey && suportaCheie());
    stare.actualizat = Date.now();
  } catch (v_eroare) {
    if (stare.actualizat && v_eroare.cod !== 'SESIUNE_EXPIRATA') {
      el('unitati-necitite').hidden = false;
      el('unitati-necitite').textContent = 'Lista afișată este cea de la ultima citire reușită.';
    }
    throw v_eroare;
  } finally {
    el('status').textContent = '';
  }
}

async function actualizeazaPush() {
  const motiv = stare.eroareWorker || motivIndisponibil(stare.configuratie.push_public);
  const abonament = await abonamentLocal();
  const rezultat = abonament ? await cerere('push/stare', { endpoint: abonament.endpoint }) : { activ: false };
  stare.notificariActive = rezultat.activ;
  stare.notificariDisponibile = !motiv || rezultat.activ;
  el('notificari').checked = rezultat.activ;
  el('notificari-info').textContent = motiv || (rezultat.activ
    ? 'Primești notificări și când aplicația este închisă. Deconectarea le oprește pe acest telefon.'
    : 'Notificări oprite pe acest telefon. Activarea păstrează un singur telefon pentru cont.');
}

el('formular-parola').addEventListener('submit', v_eveniment => {
  v_eveniment.preventDefault();
  executa(trimiteParola);
});

el('formular-cod').addEventListener('submit', v_eveniment => {
  v_eveniment.preventDefault();
  executa(async () => {
    const rezultat = await cerere('cod', { pending: stare.pending, cod: el('cod').value });
    if (rezultat.trust) salveazaConfirmareaCodului(rezultat.trust, rezultat.trust_expires_in);
    await dupaIntrare(rezultat);
  });
});

el('inapoi').addEventListener('click', () => {
  arataParola();
  mesaj('');
  el('email').focus();
});

el('intra-cu-cheie').addEventListener('click', () => executa(async () => {
  await dupaIntrare(await folosesteCheie('intrare', cerere));
}));

el('creeaza-cheie').addEventListener('click', () => executa(async () => {
  await folosesteCheie('inregistrare', cerere);
  el('creeaza-cheie').hidden = true;
  el('status').textContent = 'Acces activat. Data viitoare poți folosi amprenta, Face ID sau codul telefonului.';
}));

el('reincarca').addEventListener('click', () => executa(async () => {
  await reincarcaLista();
  await actualizeazaPush();
}));

el('notificari').addEventListener('change', () => executa(async () => {
  const doreste = el('notificari').checked;
  el('notificari').checked = stare.notificariActive;
  let eroareModificare;
  try {
    if (doreste) await activeazaPush(stare.configuratie.push_public, cerere);
    else await dezactiveazaPush(cerere);
  } catch (v_eroare) {
    eroareModificare = v_eroare;
  }
  try {
    await actualizeazaPush();
  } catch (v_eroare) {
    if (!eroareModificare) throw v_eroare;
    if (v_eroare.cod === 'SESIUNE_EXPIRATA') arataAutentificare();
    throw new AggregateError([eroareModificare, v_eroare], `${eroareModificare.message} ${v_eroare.message}`);
  }
  if (eroareModificare) throw eroareModificare;
}));

el('iesire').addEventListener('click', () => executa(async () => {
  const abonament = await abonamentLocal();
  await cerere('iesire', { endpoint: abonament?.endpoint ?? null });
  salveazaConfirmareaCodului(null);
  arataAutentificare();
  await eliminaLocal(abonament);
}));

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && stare.token && Date.now() - stare.actualizat > 60000) {
    executa(reincarcaLista);
  }
});

if ('serviceWorker' in navigator) {
  navigator.serviceWorker.addEventListener('message', v_eveniment => {
    if (v_eveniment.data?.actiune === 'reincarca-documente' && stare.token) executa(reincarcaLista);
  });
  inregistreazaWorker().catch(v_eroare => {
    console.error('KbotMobil: serviciul de notificări nu a putut fi pornit.', v_eroare.name);
    stare.eroareWorker = 'Serviciul de notificări nu a putut fi pornit pe acest telefon.';
    el('notificari-info').textContent = stare.eroareWorker;
    stare.notificariDisponibile = stare.notificariActive;
    stareControale();
  });
}

async function porneste() {
  try {
    stare.configuratie = await cerere('optiuni');
    el('intra-cu-cheie').hidden = !(stare.configuratie.passkey && suportaCheie());
  } catch (v_eroare) {
    mesaj(v_eroare.message);
  }
  if (stare.token) {
    await executa(async () => {
      await reincarcaLista();
      await actualizeazaPush();
    });
  } else {
    arataAutentificare();
  }
}

porneste().catch(v_eroare => mesaj(v_eroare.message));
