/**
 * doorbank.js: the signature element. A bank of locker doors in three sizes (S, M, L) is the
 * header mark and the guard verdict indicator (plan section 5).
 *
 * Exports
 *   doorNumber(statementHash)                       'a3f9c1d2' -> 'A-07' (stable, derived from the hash)
 *   doorBankMark()                                  header mark, an SVG element (aria-hidden)
 *   verdictDoor({ ok, statementHash, reasonCodes }) accepted: one door swung open with its door number;
 *                                                   rejected: the door latched and a tape-yellow tag per reason code
 *
 * The swing is a 150 ms CSS transform (animation `door-swing` in components.css) and is
 * switched off by prefers-reduced-motion. The open end state is the static style, so with
 * motion off the door is simply drawn open.
 */
import { h, s } from './dom.js';

const MAX_TAGS = 3;

/**
 * A door number such as "A-07" built from the guard's statement hash (hex prefix).
 * Letter: first hex digit mod 8 -> A..H. Number: next two hex digits mod 24, plus one, two digits.
 * @param {string|null|undefined} statementHash
 * @returns {string} '--' when there is no hash
 */
export function doorNumber(statementHash) {
  const hex = String(statementHash ?? '').toLowerCase();
  if (!/^[0-9a-f]{3,}/.test(hex)) return '--';
  const letter = String.fromCharCode(65 + (parseInt(hex[0], 16) % 8));
  const n = (parseInt(hex.slice(1, 3), 16) % 24) + 1;
  return `${letter}-${String(n).padStart(2, '0')}`;
}

function door(x, y, w, hgt, cls, handleSide = 'right') {
  const hx = handleSide === 'right' ? x + w - 5 : x + 3;
  return s(
    'g',
    { class: cls },
    s('rect', { class: 'door-frame', x, y, width: w, height: hgt }),
    s('rect', { class: 'door-handle', x: hx, y: y + hgt / 2 - 2, width: 2, height: 4 }),
  );
}

/**
 * The header mark: five doors (S, M, L), one of them swung open.
 * @returns {SVGSVGElement}
 */
export function doorBankMark() {
  return s(
    'svg',
    { class: 'door-mark', viewBox: '0 0 64 40', width: 48, height: 30, 'aria-hidden': 'true', focusable: 'false' },
    door(2, 2, 18, 36, 'door door--l'),
    door(22, 2, 18, 20, 'door door--m'),
    door(22, 24, 18, 14, 'door door--s'),
    door(42, 2, 18, 14, 'door door--s'),
    // open door: dark inside and a leaf swung out from the left hinge
    s('g', { class: 'door door--m door--open' },
      s('rect', { class: 'door-frame door-inside', x: 42, y: 18, width: 18, height: 20 }),
      s('polygon', { class: 'door-leaf-static', points: '42,18 49,20 49,36 42,38' }),
    ),
  );
}

function verdictSvg(ok) {
  const leaf = ok
    ? s('rect', { class: 'door-leaf is-open', x: 30, y: 2, width: 24, height: 30 })
    : s('rect', { class: 'door-leaf', x: 30, y: 2, width: 24, height: 30 });
  const verdictDoorGroup = s(
    'g',
    { class: ok ? 'door door--verdict door--accepted' : 'door door--verdict door--rejected' },
    s('rect', { class: 'door-frame door-inside', x: 30, y: 2, width: 24, height: 30 }),
    leaf,
    ok ? null : s('rect', { class: 'door-latch', x: 46, y: 15, width: 6, height: 4 }),
  );
  return s(
    'svg',
    { class: 'verdict-door__svg', viewBox: '0 0 84 56', width: 84, height: 56, 'aria-hidden': 'true', focusable: 'false' },
    door(2, 2, 24, 52, 'door door--l'),
    verdictDoorGroup,
    door(30, 34, 24, 20, 'door door--s'),
    door(58, 2, 24, 18, 'door door--s'),
    door(58, 22, 24, 32, 'door door--m'),
  );
}

/**
 * Verdict indicator for one guard decision.
 * @param {{ok: boolean, statementHash?: string|null, reasonCodes?: string[]}} state
 *   ok true: shows the door number built from statementHash. ok false: shows a tag per reason
 *   code (first three, then "+N more"); with no codes the tag reads "rejected".
 * @returns {HTMLElement}
 */
export function verdictDoor({ ok, statementHash = null, reasonCodes = [] }) {
  const label = h('div', { class: 'verdict-door__label' });
  if (ok) {
    label.append(
      h('span', { class: 'door-number' }, doorNumber(statementHash)),
      h('span', { class: 'door-caption' }, 'Accepted', statementHash ? h('span', { class: 'door-hash mono' }, ` hash ${statementHash}`) : null),
    );
  } else {
    const codes = reasonCodes.length ? reasonCodes : ['rejected'];
    const shown = codes.slice(0, MAX_TAGS);
    const tags = h('div', { class: 'door-tags' }, shown.map((c) => h('span', { class: 'door-tag mono' }, c)));
    if (codes.length > MAX_TAGS) tags.append(h('span', { class: 'door-more' }, `+${codes.length - MAX_TAGS} more`));
    label.append(h('span', { class: 'door-caption door-caption--rejected' }, 'Rejected, door latched'), tags);
  }
  return h('div', { class: 'verdict-door', dataset: { state: ok ? 'accepted' : 'rejected' } }, verdictSvg(ok), label);
}
