export function suportaCheie() {
  return window.isSecureContext && Boolean(window.PublicKeyCredential && navigator.credentials);
}

export function dinBase64url(v_text) {
  const normalizat = v_text.replace(/-/g, '+').replace(/_/g, '/');
  return Uint8Array.from(atob(normalizat.padEnd(Math.ceil(normalizat.length / 4) * 4, '=')), v_caracter => v_caracter.charCodeAt(0));
}

function laBase64url(v_octeti) {
  return btoa(Array.from(new Uint8Array(v_octeti), v_octet => String.fromCharCode(v_octet)).join(''))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

function descriptor(v_credential) {
  return { ...v_credential, id: dinBase64url(v_credential.id) };
}

function optiuniBrowser(v_json, v_inregistrare) {
  if (v_inregistrare && PublicKeyCredential.parseCreationOptionsFromJSON) {
    return PublicKeyCredential.parseCreationOptionsFromJSON(v_json);
  }
  if (!v_inregistrare && PublicKeyCredential.parseRequestOptionsFromJSON) {
    return PublicKeyCredential.parseRequestOptionsFromJSON(v_json);
  }
  const optiuni = { ...v_json, challenge: dinBase64url(v_json.challenge) };
  if (v_inregistrare) {
    optiuni.user = { ...v_json.user, id: dinBase64url(v_json.user.id) };
    optiuni.excludeCredentials = (v_json.excludeCredentials ?? []).map(descriptor);
  } else {
    optiuni.allowCredentials = (v_json.allowCredentials ?? []).map(descriptor);
  }
  return optiuni;
}

function pentruServer(v_credential, v_inregistrare) {
  if (typeof v_credential.toJSON === 'function') return v_credential.toJSON();
  const raspuns = v_credential.response;
  const date = { clientDataJSON: laBase64url(raspuns.clientDataJSON) };
  if (v_inregistrare) {
    date.attestationObject = laBase64url(raspuns.attestationObject);
    date.transports = raspuns.getTransports?.() ?? [];
  } else {
    date.authenticatorData = laBase64url(raspuns.authenticatorData);
    date.signature = laBase64url(raspuns.signature);
    date.userHandle = raspuns.userHandle ? laBase64url(raspuns.userHandle) : null;
  }
  return {
    id: v_credential.id,
    rawId: laBase64url(v_credential.rawId),
    type: v_credential.type,
    response: date,
    clientExtensionResults: v_credential.getClientExtensionResults(),
  };
}

export async function folosesteCheie(v_tip, v_cerere) {
  const { cerere, optiuni } = await v_cerere(`passkey/${v_tip}/optiuni`, {});
  const inregistrare = v_tip === 'inregistrare';
  const publicKey = optiuniBrowser(optiuni, inregistrare);
  publicKey.hints = ['client-device'];
  let credential;
  try {
    credential = inregistrare ? await navigator.credentials.create({ publicKey }) : await navigator.credentials.get({ publicKey });
  } catch (v_eroare) {
    if (v_eroare.name === 'NotAllowedError' || v_eroare.name === 'AbortError') {
      const mesaj = inregistrare ? 'Telefonul nu a confirmat activarea cheii de acces.'
        : 'Intrarea cu amprentă nu s-a încheiat. Poți intra cu parola KBOT.';
      throw new Error(mesaj, { cause: v_eroare });
    }
    if (v_eroare.name === 'InvalidStateError') {
      throw new Error('Pe acest telefon există deja o cheie de acces pentru cont.', { cause: v_eroare });
    }
    throw new Error('Cheia de acces nu a putut fi folosită pe acest telefon.', { cause: v_eroare });
  }
  if (!credential) throw new Error('Telefonul nu a returnat o cheie de acces.');
  return v_cerere(`passkey/${v_tip}/verifica`, { cerere, credential: pentruServer(credential, inregistrare) });
}
