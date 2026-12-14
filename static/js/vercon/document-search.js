// SLICE-VC08-27: the search box above a saved-document tree (supplier / receiver name or product name).
// The server does the matching; this module keeps the typed text, the last answer and the box itself.
import { el, TextBox } from './ui.js';
import { searchDelay, effectiveSearchText } from './search-settings.js';

export const SEARCH_FAMILIES = ['nir', 'bc', 'bp', 'bt'];
const PLACEHOLDER = { nir: 'Caută furnizor sau produs', bc: 'Caută primitor sau produs',
  bp: 'Caută primitor sau produs', bt: 'Caută predător, primitor sau produs' };

export function documentSearch({ family, fetch, changed, failed }) {
  // `result`: null = no search; { ids } = the found documents of a tree already loaded; { documents } = the found documents.
  let text = '', applied = '', result = null, sequence = 0, timer = 0, box = null;

  async function run(query) {
    const version = ++sequence;
    const answer = query ? await fetch(query) : null;
    if (version !== sequence) return false;
    applied = query; result = answer;
    return true;
  }

  function typed(value) {
    text = value;
    clearTimeout(timer);
    const query = effectiveSearchText(value);   // too short = no search, the whole tree
    if (query === applied) { ++sequence; return; }   // drops an answer still on the way for another text
    const go = () => run(query).then(done => { if (done) changed(); }).catch(failed);
    if (query) timer = setTimeout(go, searchDelay()); else void go();
  }

  return {
    active: () => result !== null,
    filter(documents) {
      if (!result) return documents;
      if (result.documents) return result.documents;
      const ids = new Set(result.ids.map(String));
      return documents.filter(doc => ids.has(String(doc.id)));
    },
    find: id => result?.documents?.find(doc => String(doc.id) === String(id)) || null,
    // After a save or a reload the answer is asked again, for the text already applied.
    async rerun() {
      if (!applied) return;
      await run(applied);
      if (effectiveSearchText(text) !== applied) typed(text);   // the box was changed meanwhile
    },
    // Puts the box between the tree title and the tree; the tree is redrawn under it without touching it.
    mount(host, owner) {
      const heading = host.querySelector(':scope > h4');
      if (!heading || box && host.contains(box.element)) return;
      const holder = el('div', { className: 'vc-document-search' });
      heading.after(holder);
      const created = box = new TextBox(holder, { type: 'search', value: text, placeholder: PLACEHOLDER[family],
        ariaLabel: PLACEHOLDER[family], maxLength: 100, allowCopyPaste: true, onInput: typed });
      owner.own(() => { created.destroy(); holder.remove(); if (box === created) box = null; });
    },
    destroy() { clearTimeout(timer); ++sequence; },
  };
}
