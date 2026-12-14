// slice VC02-01/02: VERCON working page. The context (DC -> subunit -> gestiune -> year) is resolved by the server on
// every change; the page keeps only the last ACCEPTED answer. A response is accepted only if it answers the latest
// request (sequence number) and carries the version the server computed for it. The menu comes from the server
// (type + rights + occupation); retired navigation entries are hidden locally. Cleanup: one AbortController tied to `pagehide`.
import { openMenu, Menu } from "../components/menu/menu.js";
import { bindMenuZoom } from "../components/menu/menu-zoom.js";
import "../components/tooltip/tooltip-titles.js";
import { startSessionTimer } from "../adechit/session.js";
import { beginSessionExit } from "../utils/session-exit.js";
import { configureSessionReconnect, sessionLost } from "../utils/session-reconnect.js";
import { Combobox } from "../components/combobox/combobox.js";
import { confirmBox } from "../utils/confirm-box.js";
import { notify, messageHistory } from "./messages.js";
import { installLayouts } from "../portal/layouts.js";
import { createApi, portalToken, toPortal } from "./api.js";
import { createDraft } from "./draft.js";
import { mountEditor } from "./editor.js";
import { mountDocuments } from "./docs.js";
import { mountBu } from "./bu.js";
import { mountLista } from "./lista.js";
import { mountMf } from "./mf.js";
import { mountStock } from "./stock.js";
import { mountReports } from "./reports.js";
import { mountNomenclator, mountSettings } from "./nomenclatoare.js";
import { mountPartners } from "./partners.js";
import { createLock } from "./lock.js";
import { createSaver } from "./save.js";
import { writePreference } from "./documents.js";
import { contextUrl, initialContext, rememberContext } from "./context-link.js";
import { el, preview, scope } from "./ui.js";
import { bindApplicationMenu } from "./application-menu.js";
import { bindReportIdentity } from "./report-identity.js";
import { bindHelp } from "./help.js";
import { efacturaNotice } from "./efactura-notice.js";
import { showSupplierDuplicates } from "./supplier-duplicates.js";

const $ = (k_id) => document.getElementById(k_id);
const lifetime = new AbortController(); // everything below is bound to this signal
const IS_PREVIEW = document.documentElement.dataset.vcPreview === "true";
const state = {
  unit: null,
  email: "",
  ctx: null,
  seq: 0,
  form: null,
  draft: null,
  editor: null,
  columns: null,
  revision: 1,
  saver: null,
};
let lock = null; // created right after api; the headers below read it lazily
const api = createApi({
  getUnit: () => state.unit,
  signal: lifetime.signal,
  extraHeaders: () => ({
    ...(lock?.token ? { "X-Vercon-Lock": lock.token } : {}),
    ...(state.ctx ? { "X-Vercon-Version": state.ctx.version } : {}),
  }),
});
lock = createLock({
  api,
  signal: lifetime.signal,
  getUnit: () => state.unit,
  onLost: (k_message) => {
    notify(`${k_message} Datele dvs. au rămas în formular, dar nu mai pot fi salvate fără o nouă ocupare.`, "error");
  },
  onBlocked: (k_message) => notify(k_message, "error"),
  onRegained: () => notify("Gestiunea a fost ocupată din nou. Puteți salva.", "info"),
});
// slice VC04-08: an expired session opens ONE reconnect dialog over the page; the form and its data stay mounted.
configureSessionReconnect({
  identity: () => ({ email: state.email, unit: state.unit }),
  // the same subunit and gestiune must still be open to this account, or the page stays locked
  verify: async (k_token) => {
    const k_sel = state.ctx?.selection;
    if (!k_sel) return null;
    try {
      const k_response = await fetch(
        `/api/vercon/context?${query({ subunit: k_sel.subunit, gestiune: k_sel.gestiune, year: k_sel.year })}`,
        {
          headers: { Accept: "application/json", "X-Portal-Token": k_token, "X-Vercon-Unit": state.unit },
          cache: "no-store",
        },
      );
      const k_body = await k_response.json().catch(() => ({}));
      if (!k_response.ok) return k_body.error || "Accesul la contextul de lucru nu a putut fi verificat.";
      const k_now = k_body.selection || {};
      if (String(k_now.subunit) !== String(k_sel.subunit) || String(k_now.gestiune) !== String(k_sel.gestiune))
        return "Contul nu mai are acces la subunitatea sau gestiunea în care lucrați.";
      return null;
    } catch (k_error) {
      console.error("[vercon] reconnect check failed", k_error);
      return "Contextul de lucru nu a putut fi verificat. Reîncercați.";
    }
  },
  giveUp: () => logoutNow(),
});
const combos = {};
const pageUi = scope();
let formSequence = 0,
  formLoading = false,
  contextChanging = false,
  efacturaOpening = false,
  suppliersOffered = false;
let supplierDuplicates = 0,
  supplierDuplicatesKnown = false; // groups of duplicate suppliers: the menu entry exists only when there is something to resolve
installLayouts();

const paint = (k_kind, k_text) => {
  const k_host = $("vc-state");
  k_host.hidden = !k_text;
  k_host.dataset.state = k_kind;
  k_host.replaceChildren(...(k_text ? [Object.assign(document.createElement("p"), { textContent: k_text })] : []));
};
const report = (k_error) => {
  if (k_error?.name === "AbortError") return;
  console.error("[vercon]", k_error);
  notify(
    k_error.requestId ? `${k_error.message} (cod ${k_error.requestId})` : k_error.message || "Eroare necunoscută.",
    "error",
  );
};
const invoiceNotice = efacturaNotice({ api, context: () => state.ctx, onError: report, onResolve: openEfactura });
const query = (k_sel) =>
  new URLSearchParams(
    Object.entries(k_sel)
      .filter(([, k_v]) => k_v != null && k_v !== "")
      .map(([k_k, k_v]) => [k_k, String(k_v)]),
  );

function logoutNow() {
  beginSessionExit();
  void fetch("/api/portal/logout", {
    method: "POST",
    keepalive: true,
    headers: { "X-Portal-Token": portalToken() },
  }).catch((k_error) => console.error("[vercon] logout call failed", k_error));
  toPortal(true);
}

// ---- context ----------------------------------------------------------------------------------------------------
async function loadContext(k_wanted) {
  const k_seq = ++state.seq;
  let k_ctx;
  try {
    k_ctx = await api(`/api/vercon/context?${query(k_wanted)}`);
  } catch (k_error) {
    if (k_seq !== state.seq) return false; // a newer request is already running
    if (k_error.reason === "SELECTION_CHANGED") {
      notify(k_error.message, "info");
      return loadContext({});
    }
    throw k_error;
  }
  if (k_seq !== state.seq) return false; // an old answer never enters a newer context
  applyContext(k_ctx);
  if (!IS_PREVIEW) void invoiceNotice.enter(k_ctx);
  return true;
}

function applyContext(k_ctx) {
  state.ctx = k_ctx;
  rememberContext(state.unit, k_ctx.selection);
  const k_sel = k_ctx.selection;
  const k_opt = k_ctx.options;
  const k_set = (k_name, k_items, k_current) => {
    const k_combo = combos[k_name];
    k_combo.options.staticData = k_items;
    const k_found = k_items.find((k_i) => String(k_i.value) === String(k_current));
    if (k_found) k_combo.setValue(k_found.value, k_found.label);
    else k_combo.clear();
  };
  k_set(
    "subunit",
    k_opt.subunits.map((k_s) => ({ value: String(k_s.id), label: k_s.name })),
    k_sel.subunit,
  );
  k_set(
    "gestiune",
    k_opt.gestiuni.map((k_g) => ({ value: String(k_g.id), label: k_g.name })),
    k_sel.gestiune,
  );
  k_set(
    "year",
    k_opt.years.map((k_y) => ({ value: String(k_y), label: String(k_y) })),
    k_sel.year,
  );
  const k_showGestiune = k_sel.subunit != null && k_opt.gestiuni.length > 1;
  const k_showYear = k_sel.gestiune != null && k_opt.years.length > 0 && !["MF", "OI"].includes(k_sel.type);
  $("vc-gestiune-combo").hidden = !k_showGestiune;
  $("vc-year-combo").hidden = !k_showYear;
  combos.gestiune.setEnabled(k_showGestiune);
  combos.year.setEnabled(k_showYear);
  if (!k_ctx.ready) {
    paint("empty", "VERCON este în pregătire pentru această unitate. Nu există încă gestiuni de lucru.");
    mainMenu?.setItems([]);
    $("vc-menu").hidden = true;
    return;
  }
  paint("", "");
  paintMenu(k_ctx);
  if (!supplierDuplicatesKnown) void refreshSupplierDuplicates();
}

// one emoji per operation (the key comes from the server menu)
const MENU_ICONS = {
  nir: "🧾",
  storno: "↩️",
  bc: "📤",
  br: "🔄",
  lista_alimente: "🥗",
  mf_registru: "📒",
  bp: "🤝",
  bt: "🚚",
  bu: "🔁",
  bs: "🗑️",
  rapoarte: "📊",
  produse: "📦",
  baza_date: "🗂️",
  comisii: "👥",
  parteneri: "🏢",
  gestionari: "🧑",
  setari: "🏫",
  inchidere_an: "🔒",
};
let mainMenu = null; // the Menu control (js/components/menu) that draws the operations bar
function paintMenu(k_ctx) {
  mainMenu ||= new Menu($("vc-menu"), { label: "Operații" });
  const k_groups = new Map();
  for (const k_item of k_ctx.menu) {
    if (k_item.key === "stocuri") continue;
    if (!k_groups.has(k_item.group)) k_groups.set(k_item.group, []);
    k_groups.get(k_item.group).push(k_item);
  }
  const k_items = [];
  for (const [k_group, k_list] of k_groups) {
    if (k_group === "Configurari") {
      // nomenclatures and settings: one button with a popup
      k_items.push({
        key: "_config",
        label: "Configurări",
        icon: "⚙️",
        group: k_group,
        dropdownMinWidth: 224,
        children: k_list.map((k_item) => ({
          key: k_item.key,
          label: k_item.label,
          icon: MENU_ICONS[k_item.key] || "▫️",
          enabled: k_item.enabled,
          run: () => openForm(k_item.key).catch(report),
        })),
      });
      continue;
    }
    if (["Intrari", "Iesiri", "Fluxuri"].includes(k_group)) {
      const k_incoming = k_group === "Intrari";
      const k_movements = k_group === "Fluxuri";
      const k_specs = k_incoming
        ? [
            { key: "nir", label: "Factură cumpărare (NIR)" },
            { key: "storno", label: "Factură Stornare" },
          ]
        : k_movements
          ? [
              { key: "bp", label: "Bon Predare" },
              { key: "bt", label: "Bon Transfer" },
              { key: "bu", label: "Transferă între subunități" },
              { key: "bs", label: "Bon Casare" },
              { key: "mf_registru", label: "Registru MF", rule: true },
            ]
          : [
              { key: "bc", label: "Bon Consum" },
              { key: "br", label: "Bon Retur" },
              { key: "lista_alimente", label: "Lista Alimente", rule: true },
            ];
      const k_children = k_specs.flatMap((k_spec) => {
        const k_item = k_list.find((k_candidate) => k_candidate.key === k_spec.key);
        if (!k_item) return [];
        return [
          {
            ...k_spec,
            icon: MENU_ICONS[k_item.key],
            enabled: k_item.enabled,
            reason: k_item.reason || "",
            run: () => openForm(k_item.key).catch(report),
          },
        ];
      });
      const k_nir = k_incoming && !IS_PREVIEW ? k_list.find((k_item) => k_item.key === "nir") : null;
      if (k_nir)
        k_children.push({
          key: "nir_efactura",
          label: "NIR din e-Factura…",
          icon: "📥",
          rule: true,
          enabled: k_nir.enabled,
          reason: k_nir.reason || "",
          run: () => openEfactura().catch(report),
        });
      if (k_incoming && !IS_PREVIEW && k_nir && supplierDuplicates > 0)
        k_children.push({
          key: "parteneri_dublati",
          label: "Parteneri dublați…",
          icon: "👯",
          rule: true,
          enabled: k_nir.enabled,
          reason: k_nir.reason || "",
          run: () => offerSupplierMerge(false).catch(report),
        });
      if (k_children.length)
        k_items.push({
          key: k_incoming ? "_intrari" : k_movements ? "_fluxuri" : "_iesiri",
          label: k_incoming ? "Intrări" : k_movements ? "Fluxuri / Mișcări" : "Ieșiri",
          icon: k_incoming ? "📥" : k_movements ? "🔀" : "📤",
          group: k_group,
          dropdownMinWidth: k_incoming ? 260 : 224,
          enabled: k_children.some((k_child) => k_child.enabled !== false),
          reason: k_children.every((k_child) => k_child.enabled === false) ? k_children[0].reason : "",
          children: k_children,
        });
      continue;
    }
    for (const k_item of k_list) {
      const k_entry = {
        key: k_item.key,
        label: k_item.label,
        icon: MENU_ICONS[k_item.key],
        group: k_group,
        enabled: k_item.enabled,
        reason: k_item.reason || "",
        run: () => openForm(k_item.key).catch(report),
      };
      k_items.push(k_entry);
    }
  }
  mainMenu.active = state.form;
  mainMenu.setItems(k_items);
}

// A change of context with unsaved work asks first: keep it (stay where you are) or discard it (and move).
async function allowLeave() {
  if (state.editor?.canChangeContext?.() === false) return false;
  if (!state.draft?.dirty && !state.editor?.isDirty?.()) return true;
  return confirmBox("Aveți modificări nesalvate. Dacă schimbați contextul, ele se pierd.", {
    title: "Modificări nesalvate",
    yes: "Renunț la modificări",
    no: "Rămân aici",
    warning: true,
  });
}

function closeForm() {
  ++formSequence;
  pageUi.clear();
  state.editor?.destroy();
  state.editor = null;
  state.draft = null;
  state.form = null;
  state.columns = null;
  state.saver = null;
  $("vc-work").hidden = true;
  $("vc-work").replaceChildren();
}

async function change(k_wanted) {
  if (formLoading || contextChanging) {
    applyContext(state.ctx);
    return;
  }
  if (!(await allowLeave())) {
    applyContext(state.ctx);
    return;
  } // paint the accepted context back
  if (formLoading || contextChanging) {
    applyContext(state.ctx);
    return;
  }
  const previousForm = state.form;
  contextChanging = true;
  $("vc-work").inert = true;
  mainMenu?.setBusy(true);
  state.editor?.pauseContext?.();
  try {
    await lock.release();
    if (!(await loadContext(k_wanted))) return;
    if (!state.ctx.ready || !previousForm) {
      closeForm();
      return;
    }
    const available = (key) => state.ctx.menu.some((item) => item.key === key && item.enabled !== false);
    const next = available(previousForm) ? previousForm : available("nir") ? "nir" : null;
    if (next) await openForm(next, { reload: true });
    else closeForm();
  } catch (error) {
    closeForm();
    throw error;
  } finally {
    contextChanging = false;
    $("vc-work").inert = false;
    mainMenu?.setBusy(false);
  }
}

// How many groups of duplicate suppliers wait to be resolved (the same list the window shows); repaints the menu when it changes.
async function refreshSupplierDuplicates() {
  // No gestiune chosen yet is a normal state, not a failure: the server would answer 409, so do not ask; the next paint asks again.
  if (IS_PREVIEW || !state.ctx?.ready || state.ctx.selection?.gestiune == null) return;
  let k_count = 0;
  try {
    const k_answer = await api(`/api/vercon/suppliers/duplicates?${query(state.ctx.selection)}`);
    k_count = k_answer.can_merge ? k_answer.groups.length : 0;
    supplierDuplicatesKnown = true;
  } catch (k_error) {
    if (k_error?.name !== "AbortError") console.error("[vercon] supplier duplicates", k_error);
    return;
  }
  if (k_count !== supplierDuplicates) {
    supplierDuplicates = k_count;
    if (state.ctx) paintMenu(state.ctx);
  }
}

// Duplicate suppliers: offered once per page when Intrari opens, and always from the Intrari menu. A merge reloads the open form.
async function offerSupplierMerge(k_auto) {
  if (IS_PREVIEW || contextChanging || formLoading) return;
  if (k_auto) {
    if (suppliersOffered) return;
    suppliersOffered = true;
  }
  const k_form = state.form;
  const k_version = state.ctx.version;
  const k_merged = await showSupplierDuplicates({ api, sel: () => state.ctx.selection, auto: k_auto });
  if (k_merged) await refreshSupplierDuplicates();
  if (k_merged && k_form && state.form === k_form && state.ctx.version === k_version)
    await openForm(k_form, { reload: true });
}

// ---- forms ------------------------------------------------------------------------------------------------------
async function openEfactura() {
  if (IS_PREVIEW || efacturaOpening || formLoading || contextChanging) return;
  const version = state.ctx.version;
  efacturaOpening = true;
  try {
    await openForm("nir");
    if (state.form !== "nir" || state.ctx.version !== version || contextChanging || formLoading) return;
    mainMenu?.setBusy(true);
    await state.editor?.startEfactura?.();
  } finally {
    efacturaOpening = false;
    mainMenu?.setBusy(formLoading || contextChanging);
  }
}

async function openForm(k_key, { reload = false } = {}) {
  if (contextChanging && !reload) return;
  if (formLoading) return;
  if (state.form === k_key && !reload) return;
  if (!reload && !(await allowLeave())) return;
  if (formLoading) return;
  formLoading = true;
  mainMenu?.setBusy(true);
  let k_offerSuppliers = false;
  try {
    const opening = ++formSequence;
    const k_version = state.ctx.version;
    const k_sel = state.ctx.selection;
    const k_open = await api(`/api/vercon/forms/${encodeURIComponent(k_key)}/open?${query(k_sel)}`);
    if (opening !== formSequence || k_open.version !== state.ctx.version || k_version !== state.ctx.version) {
      if (reload) closeForm();
      return;
    }
    if (k_open.write && !lock.holds(k_sel)) {
      try {
        await lock.acquire(k_sel);
      } catch (k_error) {
        if (k_error.reason !== "GESTIUNE_OCCUPIED") throw k_error;
        // another tab of the same user may be the holder: the server allows a takeover only for the same user
        if (
          !(await confirmBox(
            `${k_error.message} Dacă este o altă filă a dvs., o puteți prelua (cealaltă filă pierde accesul).`,
            { title: "Gestiune ocupată", yes: "Preiau", no: "Renunț" },
          ))
        ) {
          if (reload) closeForm();
          return;
        }
        await lock.acquire(k_sel, true);
      }
      if (opening !== formSequence || state.ctx.version !== k_version) {
        await lock.release();
        if (reload) closeForm();
        return;
      }
    }
    if (reload && state.form === k_key && state.editor?.reloadContext) {
      state.columns = k_open.columns;
      state.revision = 1;
      writePreference(`form.${k_sel.type}`, k_key);
      paintMenu(state.ctx);
      await state.editor.reloadContext();
      return;
    }
    const k_previousForm = state.form; // the gestiune settings are a window: closing it brings this form back
    closeForm();
    state.form = k_key;
    state.columns = k_open.columns;
    state.revision = 1;
    writePreference(`form.${k_sel.type}`, k_key); // per type: an MF choice is never applied to Alimente
    paintMenu(state.ctx);
    const k_work = $("vc-work");
    k_work.hidden = false;
    if (k_key === "parteneri") {
      state.editor = mountPartners(k_work, {
        api,
        sel: () => state.ctx.selection,
        ensureWrite: async () => {
          if (!lock.holds(k_sel)) await lock.acquire(k_sel);
        },
      });
      await state.editor.ready;
      return;
    }
    if (k_key === "rapoarte") {
      state.editor = mountReports(k_work, { api, sel: () => state.ctx.selection });
      return;
    }
    if (k_key === "stocuri") {
      state.editor = mountStock(k_work, {
        api,
        sel: () => state.ctx.selection,
        signal: lifetime.signal,
        openForm: (key) => openForm(key).catch(report),
        canOpen: (key) => state.ctx.menu.some((item) => item.key === key && item.enabled),
      });
      return;
    }
    if (k_open.nom?.length || k_key === "setari") {
      // nomenclatures and gestiune settings (VC06-01)
      const k_args = { api, sel: () => state.ctx.selection, signal: lifetime.signal };
      state.editor = k_open.nom?.length
        ? mountNomenclator(k_work, { ...k_args, kinds: k_open.nom })
        : mountSettings(k_work, {
            ...k_args,
            onClose: () => {
              closeForm();
              if (k_previousForm && k_previousForm !== "setari") openForm(k_previousForm).catch(report);
            },
          });
      await state.editor.ready;
      return;
    }
    if (!IS_PREVIEW && k_key === "lista_alimente") {
      // the food list (VC07-01)
      state.editor = mountLista(k_work, { api, sel: () => state.ctx.selection, signal: lifetime.signal });
      return;
    }
    if (!IS_PREVIEW && k_key === "mf_registru") {
      // the fixed-asset register (VC07-04)
      state.editor = mountMf(k_work, { api, sel: () => state.ctx.selection, signal: lifetime.signal });
      return;
    }
    if (!IS_PREVIEW && k_key === "bu") {
      state.editor = mountBu(k_work, { api, sel: () => state.ctx.selection });
      await state.editor.ready;
      return;
    }
    if (!IS_PREVIEW && ["nir", "storno", "bc", "br", "bp", "bt", "bs"].includes(k_key)) {
      // documents (VC06-02..05); the preview keeps the stand-in editor
      state.editor = mountDocuments(k_work, {
        api,
        sel: () => state.ctx.selection,
        family: k_key,
        signal: lifetime.signal,
      });
      k_offerSuppliers = ["nir", "storno"].includes(k_key);
      return;
    }
    if (!k_open.columns.lines.length) {
      k_work.replaceChildren(
        el(
          "section",
          { className: "vc-empty-page" },
          el("h3", { textContent: state.ctx.menu.find((item) => item.key === k_key)?.label || "VERCON" }),
          el("p", { textContent: "Această secțiune este în pregătire." }),
        ),
      );
      return;
    }
    state.draft = createDraft({
      unit: state.unit,
      subunit: k_sel.subunit,
      gestiune: k_sel.gestiune,
      year: k_sel.year,
      form: k_key,
    });
    state.saver = createSaver({
      endpoint: "/api/vercon/preview/save",
      getUnit: () => state.unit,
      getVersion: () => state.ctx.version,
      getLock: () => lock.token,
      signal: lifetime.signal,
    });
    state.editor = mountEditor(k_work, {
      draft: state.draft,
      columns: k_open.columns,
      saver: state.saver,
      form: k_key,
      saveUrl: IS_PREVIEW ? "/api/vercon/preview/save" : null, // real save endpoints arrive with VC06
      getRevision: () => state.revision,
      onSaved: (k_revision) => {
        if (k_revision != null) state.revision = k_revision;
      },
      simulate: () => new URLSearchParams(location.search).get("simulate") || "",
    });
  } finally {
    formLoading = false;
    mainMenu?.setBusy(false);
    if (k_offerSuppliers) queueMicrotask(() => offerSupplierMerge(true).catch(report));
  }
}

// ---- start ------------------------------------------------------------------------------------------------------
function makeCombo(k_name, k_holder, k_placeholder, k_onPick) {
  const k_combo = new Combobox($(k_holder), {
    readonly: true,
    placeholder: k_placeholder,
    staticData: [],
    onSelect: k_onPick,
  });
  k_combo.input.id = `vc-${k_name}-combo-input`;
  k_combo.input.setAttribute("aria-label", k_placeholder);
  combos[k_name] = k_combo;
}

async function start() {
  paint("loading", "Se încarcă…");
  try {
    const k_me = await fetch("/api/portal/me", {
      headers: { "X-Portal-Token": portalToken() },
      signal: lifetime.signal,
      cache: "no-store",
    });
    if (k_me.status === 401) {
      toPortal(true);
      return;
    }
    const k_who = await k_me.json().catch(() => ({}));
    if (!k_who.db_name) {
      toPortal(false);
      return;
    }
    state.unit = k_who.db_name;
    state.email = k_who.email || "";
    $("vc-subunit-combo").title = `Unitate: ${k_who.db_name}`;
    $("vc-context").textContent = k_who.email || "";
    await loadContext(initialContext(state.unit));
  } catch (k_error) {
    paint("error", k_error.message || "Eroare necunoscută.");
    report(k_error);
  }
}

function bind() {
  const k_sel = () => state.ctx.selection;
  // an upstream change clears everything below it; the server then auto-selects a single remaining option
  makeCombo("subunit", "vc-subunit-combo", "Subunitate", (k_v) => {
    if (String(k_v) !== String(k_sel().subunit)) change({ subunit: k_v }).catch(report);
  });
  makeCombo("gestiune", "vc-gestiune-combo", "Gestiune", (k_v) => {
    if (String(k_v) !== String(k_sel().gestiune)) change({ subunit: k_sel().subunit, gestiune: k_v }).catch(report);
  });
  makeCombo("year", "vc-year-combo", "An", (k_v) => {
    if (String(k_v) !== String(k_sel().year))
      change({ subunit: k_sel().subunit, gestiune: k_sel().gestiune, year: k_v }).catch(report);
  });
  $("vc-theme").addEventListener(
    "click",
    () => {
      const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = theme;
      try {
        localStorage.setItem("kbot-portal-theme", theme);
      } catch (_) {
        /* The theme still applies to this visit. */
      }
      document.querySelectorAll(".vc-dgv > .dgv").forEach((node) => {
        node.dataset.theme = theme === "dark" ? "dark" : "modern";
      });
    },
    { signal: lifetime.signal },
  );
  const help = bindHelp({ api, report, signal: lifetime.signal });
  $("vc-help").addEventListener(
    "click",
    () =>
      openMenu($("vc-help"), [
        { icon: "ⓘ", label: "Cum lucrez cu VERCON", run: help },
        {
          icon: "◷",
          label: "Mesaje din sesiune",
          run: () =>
            preview(
              "Mesaje VERCON",
              [
                {
                  title: "Mesaje",
                  columns: [
                    { key: "at", title: "Data", width: 210 },
                    { key: "level", title: "Tip", width: 90 },
                    { key: "message", title: "Mesaj", width: 600 },
                  ],
                  rows: messageHistory(),
                },
              ],
              pageUi,
            ),
        },
      ]),
    { signal: lifetime.signal },
  );
  bindApplicationMenu($("vc-apps"), {
    context: () => $("vc-context").textContent,
    navigate: (path) =>
      (async () => {
        if (await allowLeave()) {
          await lock.release();
          window.location.href = contextUrl(path, state.unit, state.ctx?.selection);
        }
      })().catch(report),
    signal: lifetime.signal,
  });
  const stopTimer = portalToken()
    ? startSessionTimer({
        token: portalToken,
        host: $("vc-session-timer"),
        onExpired: logoutNow,
        recover: sessionLost,
      })
    : null;
  // Native tab-exit prompts are intentionally absent; in-app navigation uses confirmBox.
  addEventListener(
    "app:session-expired",
    () => {
      lifetime.abort();
      lock.release(true);
    },
    { once: true },
  );
  addEventListener(
    "pagehide",
    () => {
      stopTimer?.();
      invoiceNotice.destroy();
      pageUi.clear();
      lock.release(true);
      state.editor?.destroy();
      Object.values(combos).forEach((k_c) => k_c.destroy?.());
      lifetime.abort();
    },
    { once: true },
  );
}

bindReportIdentity(api, () => state.ctx?.selection);
bindMenuZoom($("vc-help"));
bind();
start();
