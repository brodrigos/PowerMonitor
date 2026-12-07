#!/usr/bin/env node
/**
 * Guarda de regressão do layout do dashboard.
 *
 * Abre o `index.html` real no Chromium (Playwright), servindo o arquivo do disco
 * e respostas determinísticas para `/api/*` via `page.route` — sem servidor
 * Python, sem rede externa. Em cada largura (desktop, tablet, celular) verifica:
 *
 *  1. nenhum `.card-value` ou `.card-sub` cortado (scrollWidth > clientWidth);
 *  2. todos os cartões com a mesma altura na mesma largura;
 *  3. página sem rolagem horizontal;
 *  4. subtítulo do cartão de custo com o preço do kWh (`Hoje · EUR · € 0,28/kWh`);
 *  5. valores longos (`€ 123.456,78`, `12.345,68 kWh`) encolhem a fonte
 *     (`.long`/`.xlong`) em vez de vazar.
 *
 * Sai com código 1 e imprime uma linha por falha (largura, cartão, esperado ×
 * medido). O Chart.js é servido de `vendor/chart.umd.min.js` quando existe; se
 * não existir, um stub mínimo mantém o resto do script do dashboard rodando
 * (o alvo aqui é o layout, não os gráficos).
 *
 * Uso local:  cd tests/dashboard && npm install && npx playwright install chromium && npm test
 * Depuração:  LAYOUT_EXTRA_CSS='.card-sub{white-space:nowrap}' node check_layout.mjs
 *             (injeta CSS depois do carregamento, para provar que a guarda pega
 *             uma regressão de verdade sem alterar o index.html)
 */

import { existsSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { chromium } from 'playwright';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..');
const INDEX_HTML = path.join(ROOT, 'index.html');
const CHART_JS = path.join(ROOT, 'vendor', 'chart.umd.min.js');
const ORIGIN = 'https://powermonitor.local';
const BASE_FONT_PX = 36;

const WIDTHS = [
  { name: 'desktop', width: 1280, height: 800 },
  { name: 'tablet', width: 768, height: 1024 },
  { name: 'celular', width: 390, height: 844 },
  { name: 'celular-estreito', width: 360, height: 740 },
];

// Dois cenários de dados: o normal (€ 0,28/kWh) e valores longos, que obrigam o
// `setCardValue` a trocar a fonte para `.long`/`.xlong`.
const SCENARIOS = [
  { name: 'normal', currency: 'EUR', pricePerKwh: 0.28, energyKwh: 90.032027, todayCost: 0.485321 },
  { name: 'valores-longos', currency: 'EUR', pricePerKwh: 1234.56, energyKwh: 12345.6789, todayCost: 123456.78 },
];

const CHART_STUB = `
window.Chart = class {
  constructor(_context, config) {
    this.config = config || {};
    this.data = config && config.data ? config.data : { labels: [], datasets: [] };
    this.options = (config && config.options) || {};
  }
  update() {}
  destroy() {}
};
`;

function pad(value) {
  return String(value).padStart(2, '0');
}

function isoLocal(date) {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

function buildFixtures(scenario) {
  const now = new Date();
  const history = [];
  for (let i = 29; i >= 0; i -= 1) {
    const stamp = new Date(now.getTime() - i * 60 * 1000);
    history.push({
      timestamp: isoLocal(stamp),
      total_power_watts: 80 + (i % 7) * 5,
      dc_watts: 70 + (i % 7) * 4,
      cpu_percent: 10 + (i % 5),
      gpu_percent: 0,
      ram_percent: 35 + (i % 3),
      cpu_temp: 55,
      accuracy: 'média',
    });
  }
  const months = [];
  for (let i = 2; i >= 0; i -= 1) {
    const date = new Date(now.getFullYear(), now.getMonth() - i, 1);
    months.push({
      month: `${date.getFullYear()}-${pad(date.getMonth() + 1)}`,
      energy_kwh: 30 + i,
      cost: scenario.pricePerKwh > 0 ? (30 + i) * scenario.pricePerKwh : null,
      avg_power_watts: 105,
      max_power_watts: 180,
      min_power_watts: 70,
      avg_cpu_temp: 55,
      samples: 200,
      hours: 12,
    });
  }
  const daily = [];
  for (let i = 9; i >= 0; i -= 1) {
    const date = new Date(now.getFullYear(), now.getMonth(), now.getDate() - i);
    daily.push({
      date: `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`,
      energy_kwh: 2 + (i % 3),
      cost: scenario.pricePerKwh > 0 ? (2 + (i % 3)) * scenario.pricePerKwh : null,
      samples: 40,
      hours: 6,
    });
  }
  const stats = {
    version: '0.0.0-teste',
    total_samples: history.length,
    session_start: isoLocal(now),
    avg_power_watts: 105.5,
    max_power_watts: 180.2,
    min_power_watts: 70.1,
    current_power_watts: 84.3,
    current_cpu_percent: 10.4,
    current_gpu_percent: 0.0,
    current_ram_percent: 14.5,
    cpu_temp: null,
    avg_cpu_percent: 46.7,
    avg_gpu_percent: 15.9,
    avg_ram_percent: 36.8,
    total_energy_kwh: scenario.energyKwh,
    currency: { code: scenario.currency, symbol: '€' },
    price_per_kwh: scenario.pricePerKwh,
    total_cost: scenario.pricePerKwh > 0 ? scenario.energyKwh * scenario.pricePerKwh : null,
    today: {
      date: isoLocal(now).slice(0, 10),
      energy_kwh: 1.733289,
      cost: scenario.pricePerKwh > 0 ? scenario.todayCost : null,
      hours: 14.96,
      samples: 6,
    },
    accuracy: 'média',
    sources: { cpu: 'modelo', gpu: 'modelo', temp: 'nenhuma' },
    last_timestamp: history[history.length - 1].timestamp,
    sample_interval: 3,
  };
  return {
    '/api/stats': stats,
    '/api/history': history,
    '/api/monthly': months,
    '/api/daily': daily,
    '/api/alerts': [
      { timestamp: isoLocal(now), type: 'power_high', severity: 'warning', message: 'Consumo acima de 250 W' },
    ],
    '/api/info': { version: '0.0.0-teste', alerts: { webhook: { configured: false } } },
  };
}

const NBSP = /\u00a0/g;

function normalize(text) {
  return String(text || '').replace(NBSP, ' ').replace(/\s+/g, ' ').trim();
}

function money(value, currency, digits = 2) {
  return normalize(new Intl.NumberFormat('pt-BR', {
    style: 'currency',
    currency,
    minimumFractionDigits: 2,
    maximumFractionDigits: digits,
  }).format(value));
}

function expectedSubtitle(scenario) {
  if (!(scenario.pricePerKwh > 0)) return 'Preço do kWh não configurado';
  return normalize(`Hoje · ${scenario.currency} · ${money(scenario.pricePerKwh, scenario.currency, 4)}/kWh`);
}

async function openDashboard(page) {
  await page.goto(`${ORIGIN}/`, { waitUntil: 'load' });
  await page.waitForFunction(
    () => document.getElementById('cardCostSub').textContent.trim() !== 'Preço do kWh não configurado'
      || document.getElementById('cardTemp').textContent.trim() !== '--°C',
    undefined,
    { timeout: 15000 },
  );
}

async function measure(page) {
  return page.evaluate(() => {
    const cards = [...document.querySelectorAll('.card')];
    const describe = (card) => {
      const value = card.querySelector('.card-value');
      const sub = card.querySelector('.card-sub');
      return {
        id: value ? value.id : '(sem valor)',
        height: Math.round(card.getBoundingClientRect().height),
        contentClipped: card.scrollHeight > card.clientHeight + 1,
        value: value ? value.textContent : '',
        valueFont: value ? parseFloat(getComputedStyle(value).fontSize) : 0,
        valueClass: value ? value.className : '',
        valueClipped: value ? value.scrollWidth > value.clientWidth + 1 : false,
        sub: sub ? sub.textContent : '',
        subClipped: sub ? sub.scrollWidth > sub.clientWidth + 1 : false,
      };
    };
    return {
      innerWidth: window.innerWidth,
      documentScrollWidth: document.documentElement.scrollWidth,
      cards: cards.map(describe),
      costSubtitle: document.getElementById('cardCostSub').textContent,
      costValue: document.getElementById('cardCost').textContent,
    };
  });
}

function audit(fixtures, scenario, size, result, failures) {
  const where = `${size.name} ${String(size.width)}x${String(size.height)} [${scenario.name}]`;
  const fail = (card, message) => failures.push(`${where} · ${card}: ${message}`);

  if (result.documentScrollWidth > result.innerWidth + 1) {
    fail('página', `rolagem horizontal: scrollWidth=${String(result.documentScrollWidth)} > innerWidth=${String(result.innerWidth)}`);
  }

  const heights = result.cards.map((card) => card.height);
  const tallest = Math.max(...heights);
  const shortest = Math.min(...heights);
  if (tallest - shortest > 1) {
    fail('cartões', `alturas diferentes: ${heights.join(', ')} px`);
  }

  for (const card of result.cards) {
    if (card.valueClipped) {
      fail(card.id, `valor cortado ("${card.value}", fonte ${String(card.valueFont)}px)`);
    }
    if (card.subClipped) {
      fail(`${card.id}-sub`, `subtítulo cortado ("${card.sub}"${card.sub ? '' : ' vazio'})`);
    }
    if (card.contentClipped) {
      fail(card.id, `conteúdo maior que o cartão (overflow: hidden corta o texto; ` +
        `altura ${String(card.height)}px)`);
    }
  }

  const subtitle = normalize(result.costSubtitle);
  const expected = expectedSubtitle(scenario);
  if (subtitle !== expected) {
    fail('cardCost-sub', `esperado "${expected}", medido "${subtitle}"`);
  }

  const costCard = result.cards.find((card) => card.id === 'cardCost');
  if (scenario.pricePerKwh > 0) {
    const expectedCost = money(scenario.todayCost, scenario.currency);
    if (normalize(costCard ? costCard.value : '') !== expectedCost) {
      fail('cardCost', `esperado "${expectedCost}", medido "${normalize(costCard ? costCard.value : '')}"`);
    }
  }

  return { where, fixture: fixtures['/api/stats'].currency.code };
}

// Valores longos só precisam encolher quando não cabem: num cartão de largura
// total (celular) `€ 123.456,78` cabe em 36px, e forçar a redução ali seria
// errado. A regra verificada é: se o valor recebeu `.long`/`.xlong`, a fonte
// precisa ter diminuído de verdade — e, no conjunto da execução, algum cartão
// tem de ter encolhido (prova de que o mecanismo é exercitado).
function auditLongValues(scenario, size, result, failures, notes, shrinks) {
  if (scenario.name !== 'valores-longos') return;
  const where = `${size.name} ${String(size.width)}x${String(size.height)} [${scenario.name}]`;
  const shrunk = result.cards.filter((card) => /long/.test(card.valueClass));
  for (const card of shrunk) {
    if (card.valueFont >= BASE_FONT_PX) {
      failures.push(`${where} · ${card.id}: classe "${card.valueClass}" mas fonte ainda em ${String(card.valueFont)}px`);
    }
  }
  if (shrunk.length) {
    shrinks.push(...shrunk.map((card) => `${where}: ${card.id} (${card.valueClass}, ${String(card.valueFont)}px)`));
    notes.push(`${where}: encolheram ${shrunk.map((card) => `${card.id} (${card.valueClass}, ${String(card.valueFont)}px)`).join(', ')}`);
  }
}

async function runScenario(browser, scenario, failures, notes, shrinks) {
  const fixtures = buildFixtures(scenario);
  const context = await browser.newContext();
  const page = await context.newPage();
  const browserErrors = [];
  page.on('pageerror', (error) => browserErrors.push(`pageerror: ${error.message}`));
  page.on('console', (message) => {
    if (message.type() === 'error') browserErrors.push(`console: ${message.text()}`);
  });

  const html = readFileSync(INDEX_HTML, 'utf8');
  const chartBody = existsSync(CHART_JS) ? readFileSync(CHART_JS, 'utf8') : CHART_STUB;
  const chartType = existsSync(CHART_JS) ? 'application/javascript; charset=utf-8' : 'text/javascript; charset=utf-8';
  if (!existsSync(CHART_JS)) {
    notes.push('vendor/chart.umd.min.js ausente: usando stub de Chart.js (layout não depende dele)');
  }

  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    const isLocal = url.origin === ORIGIN;
    if (isLocal && (url.pathname === '/' || url.pathname === '/index.html')) {
      await route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: html });
      return;
    }
    if (isLocal && Object.prototype.hasOwnProperty.call(fixtures, url.pathname)) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json; charset=utf-8',
        body: JSON.stringify(fixtures[url.pathname]),
      });
      return;
    }
    if (url.pathname.endsWith('chart.umd.min.js')) {
      await route.fulfill({ status: 200, contentType: chartType, body: chartBody });
      return;
    }
    // Nada de rede externa: o teste tem de rodar offline e de forma determinística.
    await route.abort();
  });

  try {
    for (const size of WIDTHS) {
      browserErrors.length = 0;
      await page.setViewportSize({ width: size.width, height: size.height });
      await openDashboard(page);
      if (process.env.LAYOUT_EXTRA_CSS) {
        await page.addStyleTag({ content: process.env.LAYOUT_EXTRA_CSS });
      }
      await page.waitForTimeout(150);
      const result = await measure(page);
      const rows = audit(fixtures, scenario, size, result, failures);
      auditLongValues(scenario, size, result, failures, notes, shrinks);
      const fonts = [...new Set(result.cards.map((card) => `${String(card.valueFont)}px`))].join('/');
      console.log(
        `  ${rows.where.padEnd(46)} altura ${result.cards[0].height}px` +
        ` · fonte ${fonts}` +
        ` · custo ${normalize(result.costValue)}` +
        ` · sub "${normalize(result.costSubtitle)}"` +
        ` · scroll ${String(result.documentScrollWidth)}/${String(result.innerWidth)}` +
        (browserErrors.length ? ` · erros: ${browserErrors.length}` : ''),
      );
      if (browserErrors.length) {
        for (const message of [...new Set(browserErrors)].slice(0, 3)) {
          notes.push(`${rows.where}: ${message}`);
        }
      }
    }
  } finally {
    await context.close();
  }
}

async function main() {
  console.log(`PowerMonitor · layout do dashboard (${WIDTHS.length} larguras × ${SCENARIOS.length} cenários)`);
  const browser = await chromium.launch();
  const failures = [];
  const notes = [];
  const shrinks = [];
  try {
    for (const scenario of SCENARIOS) {
      await runScenario(browser, scenario, failures, notes, shrinks);
    }
  } finally {
    await browser.close();
  }

  if (!shrinks.length) {
    failures.push('cartões: nenhum valor long chegou a receber .long/.xlong em nenhuma largura ' +
      '(o mecanismo de fonte adaptativa não foi exercitado)');
  }

  if (notes.length) {
    console.log('\nObservações:');
    for (const note of notes) console.log(`  - ${note}`);
  }
  if (failures.length) {
    console.error(`\n${failures.length} falha(s):`);
    for (const failure of failures) console.error(`  ✗ ${failure}`);
    process.exitCode = 1;
    return;
  }
  console.log(`\nOK: ${WIDTHS.length * SCENARIOS.length} verificações de layout passaram.`);
}

main().catch((error) => {
  console.error('Falha ao executar a guarda de layout:', error);
  process.exitCode = 1;
});
