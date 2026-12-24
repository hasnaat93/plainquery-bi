// Door-bank mark and guard verdict indicator (plan section 5 "Visual identity"). Stub by the lead.
// doorBankMark(): returns an SVG element (header mark).
// verdictDoor({ ok, doorNumber, reasonCodes }): returns an SVG/HTML element: one door swung open
//   with the door number when accepted, latched with a tag listing the reason code when rejected.
export function doorBankMark() { return document.createElementNS('http://www.w3.org/2000/svg', 'svg'); }
export function verdictDoor(state) { return document.createElement('div'); }
