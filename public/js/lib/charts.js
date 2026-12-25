/**
 * charts.js: hand-built SVG bar and line charts. No library. Plan section 5.
 *
 * Exports
 *   barChart(container, { title, categories, series, unit })   horizontal grouped bars -> { destroy }
 *   lineChart(container, { title, x, series, unit })           lines with markers      -> { destroy }
 *   chartTable({ caption, categories | x, series, unit, categoryLabel }) -> HTMLElement
 *                                                              the same numbers as a visible table
 *   chartFigure(kind, spec)                                    chart with its table beneath -> HTMLElement
 *
 * `series` is [{ name, values: (number|null)[] }]; at most three series (the three series colours,
 * used in a fixed order). `unit` is 'ratio' | 'count' | 'hours' | null and drives every label.
 * Every bar and every selected line point carries a direct value label; ink text is used for
 * labels, the series colour only for marks. Line series also differ by dash and marker shape so
 * colour is never the only cue. The SVG is drawn 1:1 at the container width (viewBox equal to the
 * measured width, redrawn when the width changes) so text keeps its size on a 360 px phone.
 */
import { clear, h, s } from './dom.js';
import { formatPercent, formatValue } from './format.js';
import { dataTable } from './datatable.js';

const CHAR_W = 6.6; // average width of a 12 px system-ui character, used to size margins
const MAX_SERIES = 3;
let chartCounter = 0;

function checkSpec(spec) {
  if (!spec || !Array.isArray(spec.series) || spec.series.length === 0) throw new Error('chart needs at least one series');
  if (spec.series.length > MAX_SERIES) throw new Error(`chart supports at most ${MAX_SERIES} series`);
}

function fits(text, maxChars) {
  const t = String(text);
  return t.length <= maxChars ? t : `${t.slice(0, Math.max(1, maxChars - 1))}\u2026`;
}

function describe(kind, labels, series, unit) {
  const parts = series.map((sr) => `${sr.name}: ${labels.map((l, i) => `${l} ${formatValue(sr.values[i], unit)}`).join(', ')}`);
  return `${kind}. ${parts.join('. ')}.`;
}

function legend(series) {
  if (series.length < 2) return null;
  return h(
    'ul',
    { class: 'chart-legend' },
    series.map((sr, i) =>
      h('li', {}, s('svg', { class: 'chart-legend__swatch', viewBox: '0 0 14 14', width: 14, height: 14, 'aria-hidden': 'true' }, marker(i + 1, 7, 7, 5)), h('span', {}, sr.name)),
    ),
  );
}

/** Marker shapes per series so colour is not the only cue: circle, square, triangle. */
function marker(n, cx, cy, r) {
  const cls = `mark-${n}`;
  if (n === 2) return s('rect', { class: cls, x: cx - r, y: cy - r, width: r * 2, height: r * 2 });
  if (n === 3) return s('polygon', { class: cls, points: `${cx},${cy - r - 1} ${cx + r + 1},${cy + r} ${cx - r - 1},${cy + r}` });
  return s('circle', { class: cls, cx, cy, r });
}

function mountChart(container, spec, kind, draw) {
  checkSpec(spec);
  let lastWidth = -1;
  const render = () => {
    const outer = Math.round(container.clientWidth);
    if (outer === lastWidth) return;
    lastWidth = outer;
    const id = `chart-${++chartCounter}`;
    const figure = h('figure', { class: 'chart' }, spec.title ? h('figcaption', { class: 'label chart__title' }, spec.title) : null, legend(spec.series));
    clear(container).append(figure);
    // draw 1:1 into the figure's content box (container width minus its padding and border)
    const cs = getComputedStyle(figure);
    const chrome = ['paddingLeft', 'paddingRight', 'borderLeftWidth', 'borderRightWidth'].reduce((sum, k) => sum + (parseFloat(cs[k]) || 0), 0);
    const width = Math.max(280, outer > 0 ? Math.round(outer - chrome) : 640);
    figure.append(draw(width, id));
  };
  render();
  let observer = null;
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(() => render());
    observer.observe(container);
  }
  return { destroy: () => observer?.disconnect() };
}

function svgRoot(width, height, id, title, descText) {
  return s(
    'svg',
    { class: 'chart__svg', viewBox: `0 0 ${width} ${height}`, width, height, role: 'img', 'aria-label': title || 'chart', 'aria-describedby': `${id}-desc` },
    s('title', {}, title || 'chart'),
    s('desc', { id: `${id}-desc` }, descText),
  );
}

/**
 * Horizontal grouped bar chart with a value label at the end of every bar.
 * @param {HTMLElement} container element to draw into (its content is replaced)
 * @param {{title?: string, categories: string[], series: {name: string, values: (number|null)[]}[], unit?: string|null}} spec
 * @returns {{destroy: () => void}} stops the resize observer
 */
export function barChart(container, spec) {
  const { categories = [], series, unit = null, title = '' } = spec;
  return mountChart(container, spec, 'Bar chart', (width, id) => {
    const k = series.length;
    const barH = k === 1 ? 20 : 14;
    const innerGap = 3;
    const groupGap = 12;
    const groupH = k * barH + (k - 1) * innerGap;
    const height = Math.max(40, categories.length * (groupH + groupGap) + groupGap);
    const maxChars = Math.max(6, Math.floor((width * 0.36) / CHAR_W));
    const labels = categories.map((c) => fits(c, maxChars));
    const left = Math.min(width * 0.4, Math.max(...labels.map((l) => l.length), 1) * CHAR_W + 12);
    const valueLabels = series.map((sr) => sr.values.map((v) => formatValue(v, unit)));
    const right = Math.max(...valueLabels.flat().map((t) => t.length), 1) * 7 + 10;
    const plotW = Math.max(40, width - left - right);
    const allValues = series.flatMap((sr) => sr.values).filter((v) => Number.isFinite(v));
    const maxV = Math.max(0, ...allValues);
    const minV = Math.min(0, ...allValues);
    const span = maxV - minV || 1;
    const zeroX = left + ((0 - minV) / span) * plotW;
    const xOf = (v) => left + ((v - minV) / span) * plotW;
    const svg = svgRoot(width, height, id, title, describe('Bar chart', categories, series, unit));
    categories.forEach((cat, ci) => {
      const gy = groupGap + ci * (groupH + groupGap);
      const label = s('text', { class: 'chart-text', x: left - 8, y: gy + groupH / 2, 'text-anchor': 'end', 'dominant-baseline': 'central' }, labels[ci]);
      if (labels[ci] !== cat) label.append(s('title', {}, cat));
      svg.append(label);
      series.forEach((sr, si) => {
        const v = sr.values[ci];
        const y = gy + si * (barH + innerGap);
        const finite = Number.isFinite(v);
        const x1 = finite ? xOf(v) : zeroX;
        const x = Math.min(zeroX, x1);
        const w = Math.max(finite && v !== 0 ? 1 : 0, Math.abs(x1 - zeroX));
        if (finite) svg.append(s('rect', { class: `bar bar-${si + 1}`, x, y, width: w, height: barH }));
        const negative = finite && v < 0;
        svg.append(
          s('text', { class: 'chart-text chart-value', x: negative ? x - 6 : x + w + 6, y: y + barH / 2, 'text-anchor': negative ? 'end' : 'start', 'dominant-baseline': 'central' }, valueLabels[si][ci]),
        );
      });
    });
    svg.append(s('line', { class: 'chart-axis', x1: zeroX, x2: zeroX, y1: 0, y2: height }));
    return svg;
  });
}

/** Round tick step: 1, 2 or 5 times a power of ten, giving about `count` intervals. */
function niceStep(range, count) {
  const raw = range / count;
  const pow = 10 ** Math.floor(Math.log10(raw));
  const f = raw / pow;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * pow;
}

function tickText(v, unit, step) {
  if (unit === 'ratio') return formatPercent(v, step < 0.01 ? 1 : 0);
  return formatValue(Math.round(v * 1e6) / 1e6, unit);
}

/**
 * Line chart with markers; value labels on the last point of each series (and on every point of
 * a single short series, and on the high and low of a single longer one).
 * @param {HTMLElement} container element to draw into (its content is replaced)
 * @param {{title?: string, x: string[], series: {name: string, values: (number|null)[]}[], unit?: string|null}} spec
 * @returns {{destroy: () => void}}
 */
export function lineChart(container, spec) {
  const { x: xs = [], series, unit = null, title = '' } = spec;
  return mountChart(container, spec, 'Line chart', (width, id) => {
    const height = width < 480 ? 220 : 260;
    const all = series.flatMap((sr) => sr.values).filter((v) => Number.isFinite(v));
    const maxV = Math.max(0, ...all);
    const minV = Math.min(0, ...all);
    const step = niceStep(maxV - minV || 1, 4);
    const yMax = Math.ceil(maxV / step) * step || step;
    const yMin = Math.floor(minV / step) * step;
    const ticks = [];
    for (let v = yMin; v <= yMax + step / 1e6; v += step) ticks.push(v);
    const tickLabels = ticks.map((v) => tickText(v, unit, step));
    const endLabels = series.map((sr) => formatValue(sr.values.findLast((v) => Number.isFinite(v)), unit));
    const left = Math.max(...tickLabels.map((t) => t.length)) * 6.6 + 14;
    const right = Math.min(width * 0.25, Math.max(...endLabels.map((t) => t.length)) * 7 + 14);
    const top = 14;
    const bottom = 30;
    const plotW = Math.max(40, width - left - right);
    const plotH = height - top - bottom;
    const n = xs.length;
    const inset = 16; // keeps the first point and its label off the y-axis labels
    const px = (i) => (n <= 1 ? left + plotW / 2 : left + inset + (i / (n - 1)) * (plotW - 2 * inset));
    const py = (v) => top + (1 - (v - yMin) / (yMax - yMin)) * plotH;
    const svg = svgRoot(width, height, id, title, describe('Line chart', xs, series, unit));
    ticks.forEach((t, i) => {
      svg.append(s('line', { class: t === 0 ? 'chart-axis' : 'chart-grid', x1: left, x2: left + plotW, y1: py(t), y2: py(t) }));
      svg.append(s('text', { class: 'chart-text chart-tick', x: left - 8, y: py(t), 'text-anchor': 'end', 'dominant-baseline': 'central' }, tickLabels[i]));
    });
    // x labels, thinned so they never overlap, always starting with the first
    const labelChars = Math.max(...xs.map((t) => String(t).length), 1);
    const every = Math.max(1, Math.ceil(n / Math.max(1, Math.floor((plotW - 2 * inset) / (labelChars * CHAR_W + 14)))));
    xs.forEach((label, i) => {
      if (i % every !== 0) return;
      svg.append(s('text', { class: 'chart-text chart-tick', x: px(i), y: top + plotH + 18, 'text-anchor': 'middle' }, String(label)));
    });
    series.forEach((sr, si) => {
      const cls = si + 1;
      let d = '';
      let pen = false;
      sr.values.forEach((v, i) => {
        if (!Number.isFinite(v)) {
          pen = false;
          return;
        }
        d += `${pen ? 'L' : 'M'}${px(i).toFixed(1)} ${py(v).toFixed(1)} `;
        pen = true;
      });
      if (d) svg.append(s('path', { class: `line line-${cls}`, d: d.trim() }));
    });
    // markers and labels on top of the lines
    const endLabelSlots = [];
    series.forEach((sr, si) => {
      const finiteIdx = sr.values.map((v, i) => (Number.isFinite(v) ? i : -1)).filter((i) => i >= 0);
      const last = finiteIdx.at(-1);
      const labelAll = series.length === 1 && n <= 8;
      const hi = finiteIdx.reduce((a, i) => (sr.values[i] > sr.values[a] ? i : a), finiteIdx[0]);
      const lo = finiteIdx.reduce((a, i) => (sr.values[i] < sr.values[a] ? i : a), finiteIdx[0]);
      finiteIdx.forEach((i) => {
        svg.append(marker(si + 1, px(i), py(sr.values[i]), 4));
        const isLast = i === last;
        if (isLast) {
          endLabelSlots.push({ y: py(sr.values[i]), x: px(i) + 9, text: formatValue(sr.values[i], unit) });
        } else if (labelAll || (series.length === 1 && (i === hi || i === lo))) {
          const above = i !== lo || i === hi;
          svg.append(
            s('text', { class: 'chart-text chart-value', x: px(i), y: py(sr.values[i]) + (above ? -10 : 16), 'text-anchor': 'middle' }, formatValue(sr.values[i], unit)),
          );
        }
      });
    });
    // end labels: keep at least 14 px between neighbours
    endLabelSlots.sort((a, b) => a.y - b.y);
    for (let i = 1; i < endLabelSlots.length; i++) if (endLabelSlots[i].y - endLabelSlots[i - 1].y < 14) endLabelSlots[i].y = endLabelSlots[i - 1].y + 14;
    endLabelSlots.forEach((slot) => svg.append(s('text', { class: 'chart-text chart-value', x: slot.x, y: slot.y, 'dominant-baseline': 'central' }, slot.text)));
    return svg;
  });
}

/**
 * The same numbers as the chart, as a visible table (first column the category or x value).
 * @param {{caption?: string, categories?: string[], x?: string[], series: {name: string, values: (number|null)[]}[], unit?: string|null, categoryLabel?: string}} spec
 * @returns {HTMLElement}
 */
export function chartTable(spec) {
  const labels = spec.categories ?? spec.x ?? [];
  const columns = [{ name: 'category', label: spec.categoryLabel ?? 'Category', wrap: true }, ...spec.series.map((sr, i) => ({ name: `s${i}`, label: sr.name, unit: spec.unit ?? null }))];
  const rows = labels.map((label, i) => [label, ...spec.series.map((sr) => sr.values[i] ?? null)]);
  return dataTable({ columns, rows, caption: spec.caption ?? spec.title ?? 'Chart data', doorGutter: false });
}

/**
 * A chart with its data table beneath it.
 * @param {'bar'|'line'} kind
 * @param {object} spec the barChart or lineChart spec, plus optional categoryLabel
 * @returns {HTMLElement} wrapper with a destroy() method
 */
export function chartFigure(kind, spec) {
  const holder = h('div', { class: 'chart-holder' });
  const wrapper = h('div', { class: 'chart-figure' }, holder, chartTable({ ...spec, caption: `${spec.title ?? 'Chart'}: data` }));
  // draw after the wrapper is in the page so the width can be measured
  let handle = null;
  const draw = () => {
    handle = (kind === 'line' ? lineChart : barChart)(holder, spec);
  };
  if (typeof queueMicrotask === 'function') queueMicrotask(draw);
  else draw();
  wrapper.destroy = () => handle?.destroy();
  return wrapper;
}
