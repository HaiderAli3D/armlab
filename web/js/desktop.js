// desktop.js - the page's side of the desktop app (desktop/window.py). Does nothing in a browser.
//
// The window calls window.armlabDesktop.*; the page calls window.pywebview.api.* (ready, answer,
// action). Dialogs opened here answer with answer(id, value).

if (new URLSearchParams(location.search).get('desktop') === '1') start();

function start() {
  const api = () => window.pywebview?.api;
  const ctx = () => window.armlab;
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };

  let openId = null;       // the question on screen
  let box = null;
  let boxEsc = null;       // what Esc answers
  let focusBefore = null;
  const dropped = new Set();   // questions the window gave up on (it asked natively instead)

  function stopJogs() {
    ctx()?.keys?.stopAllJog?.();
    ctx()?.gamepad?.waitNeutral?.();
    return true;
  }

  function closeBox() {
    if (!box) return;
    box.remove();
    box = null;
    if (document.getElementById('updateDialog')?.hidden !== false) document.querySelector('.app')?.removeAttribute('inert');
    focusBefore?.focus?.();
    focusBefore = null;
  }

  // buttons: [value or function, label, class]; the first one has the focus. Enter presses only
  // the focused button; Esc answers `esc` (keys.js also freezes), Space only freezes.
  function showBox({ id = null, title, body = [], buttons = [], esc = null, busy = false }) {
    if (dropped.has(id)) return false;
    stopJogs();
    closeBox();
    openId = id;
    boxEsc = esc;
    focusBefore = document.activeElement;
    box = el('div', 'modal-backdrop desktop-box');
    const card = el('div', 'modal');
    card.setAttribute('role', 'alertdialog');
    card.setAttribute('aria-modal', 'true');
    card.setAttribute('aria-labelledby', 'desktopBoxTitle');
    card.tabIndex = -1;
    const heading = el('h2', '', title);
    heading.id = 'desktopBoxTitle';
    const text = el('div', 'modal-body');
    text.append(...body);
    card.append(heading, text);
    if (busy) card.append(el('span', 'spinner'));
    const actions = el('div', 'modal-actions');
    for (const [value, label, cls] of buttons) {
      const btn = el('button', `btn ${cls || ''}`, label);
      btn.type = 'button';
      btn.addEventListener('click', () => reply(typeof value === 'function' ? value() : value));
      actions.append(btn);
    }
    if (buttons.length) card.append(actions);
    box.append(card);
    document.body.append(box);
    document.querySelector('.app')?.setAttribute('inert', '');
    (actions.querySelector('button') || card).focus();
    return true;
  }

  function reply(value) {
    const id = openId;
    openId = null;
    closeBox();
    if (id != null) api()?.answer(id, value);
  }

  window.addEventListener('keydown', (e) => {
    if (!box) return;
    if (e.key === 'Escape' && openId != null && boxEsc != null) reply(boxEsc);
    else if (e.key === 'Tab') {              // keep the focus inside the dialog
      const f = [...box.querySelectorAll('select, button')];
      e.preventDefault();
      if (f.length) f[(f.indexOf(document.activeElement) + (e.shiftKey ? -1 : 1) + f.length) % f.length].focus();
    }
  });

  window.armlabDesktop = {
    ping: () => !!ctx()?.store?.connected,
    isOpen: (id) => openId === id,
    dismiss(id) {
      dropped.add(id);
      if (openId === id) { openId = null; closeBox(); }
      return true;
    },
    stopJogs,
    get dialogOpen() { return !!box; },
    toast(text, kind) { if (!ctx()?.ui) return false; ctx().ui.toast(text, kind); return true; },
    help() { ctx()?.ui?.toggleHelp?.(true); return true; },
    twinError: () => ctx()?.twinError || null,
    selectedTrick: () => ctx()?.tricksApi?.selected || null,
    checkUpdate() { window.dispatchEvent(new Event('armlab-check-update')); return true; },

    busy(text) {
      if (text) return showBox({ title: text, busy: true });
      if (openId == null) closeBox();
      return true;
    },

    askClose(id, arms, purpose) {
      const update = purpose === 'update';
      const holding = arms.filter((a) => a.status === 'holding');
      const unknown = arms.filter((a) => a.status !== 'holding');
      const names = (list) => list.map((a) => `Arm ${a.pair}`).join(' and ');
      const body = [];
      if (holding.length) {
        body.push(el('p', '', `${names(holding)} ${holding.length > 1 ? 'are' : 'is'} stopped and holding position. The motors stay on after ArmLab closes.`));
        body.push(el('p', '', 'Before you relax, support the arm with your hand. It may drop.'));
      }
      if (unknown.length) {
        body.push(el('p', '', `ArmLab cannot reach ${names(unknown)}. The motors may still be on: support the arm and unplug its power.`));
      }
      const verb = update ? 'update' : 'quit';
      const buttons = [['cancel', 'Cancel', 'btn-ghost'],
        ['keep', holding.length ? `Keep holding and ${verb}` : `${update ? 'Update' : 'Quit'} anyway`, '']];
      if (holding.length) buttons.push(['relax', `Relax and ${verb}`, 'btn-danger']);
      return showBox({ id, body, buttons, esc: 'cancel',
        title: holding.length ? 'An arm is still holding' : 'An arm may still be powered' });
    },

    // options: [[value, label], ...]; empty = a plain question (answers 'ok'). Cancel answers ''.
    choose(id, title, text, options, ok) {
      const body = [el('p', '', text)];
      let sel = null;
      if (options.length) {
        sel = el('select', 'm-input');
        sel.setAttribute('aria-label', title);
        for (const [value, label] of options) {
          const o = el('option', '', label);
          o.value = value;
          sel.append(o);
        }
        body.push(sel);
      }
      return showBox({ id, title, body, esc: '',
        buttons: [['', 'Cancel', 'btn-ghost'], [() => (sel ? sel.value : 'ok'), ok, 'btn-primary']] });
    },
  };

  // Shortcuts shown in the menus (the native menu bar does not handle them itself).
  const MAC = /^Mac/.test(navigator.platform);
  const CTRL = { o: 'import_trick', e: 'export_trick', q: 'quit', r: 'reload' };
  window.addEventListener('keydown', (e) => {
    let name = null;
    if (e.key === 'F11' && !MAC) name = 'fullscreen';
    else if (e.key === 'F5') name = 'reload';
    else if ((MAC ? e.metaKey : e.ctrlKey) && !e.altKey && !e.shiftKey) name = CTRL[e.key.toLowerCase()];
    if (!name) return;
    e.preventDefault();
    if (!e.repeat && !box) api()?.action(name);
  }, true);

  (async () => {
    for (let i = 0; i < 300 && !(window.armlab && api()?.ready); i++) await new Promise((r) => setTimeout(r, 100));
    api()?.ready();
  })();
}
