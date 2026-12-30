// Minimal DOM double: deterministic UI logic tests, not a browser/layout substitute.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const zlib = require('node:zlib');
function reportText(relative) {
  const file=path.join(__dirname,'..',relative);
  return fs.existsSync(file) ? fs.readFileSync(file,'utf8') : zlib.gunzipSync(fs.readFileSync(file+'.gz')).toString('utf8');
}

function releaseDecisions(input) {
  const runs=[input.run,...(input.assessment_sources?.revisions ?? []).map(revision=>revision.source.run)];
  const decisions=new Map();
  for (const run of runs) {
    const events=reportText(`${run}/screening-log.jsonl`).trim().split('\n').map(JSON.parse);
    for (const event of events) {
      if (['assessment','assessment_corrected'].includes(event.kind)) decisions.set(event.data.doi,event.data);
    }
  }
  return decisions;
}

class Node {
  constructor(tag = 'div') {
    this.tagName = tag; this.children = []; this.attrs = {}; this.events = {};
    this.textContent = ''; this.value = ''; this.hidden = false;
    this.classList = { add() {} };
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(key, value) { this.attrs[key] = value; }
  getAttribute(key) { return this.attrs[key]; }
  addEventListener(event, listener) { this.events[event] = listener; }
  scrollIntoView() {}
}
const collectionConfig = JSON.parse(fs.readFileSync(path.join(__dirname, '../config/sources.json'), 'utf8'));
const selection = JSON.parse(reportText('config/collection-selection.json'));
const laterRemovals = new Set();
const readerInclusions = new Map();
for (const rev of selection.reader_revisions) {
  for (const doi of Object.keys(rev.removed)) laterRemovals.add(doi);
  for (const doi of Object.keys(rev.restored ?? {})) assert.ok(laterRemovals.delete(doi));
  for (const [doi,pin] of Object.entries(rev.inclusions ?? {})) {
    const raw = reportText(pin.file);
    assert.equal(require('node:crypto').createHash('sha256').update(raw).digest('hex'),pin.sha256);
    readerInclusions.set(doi,JSON.parse(raw));
  }
}
function historicalAssessments(data) {
  const audit = JSON.parse(reportText('site/data/screening-report.json'));
  assert.deepEqual(audit.collection_selection, data.collection_selection);
  const records = data.papers.concat(audit.archived_assessments);
  assert.equal(new Set(records.map(p=>p.doi)).size, records.length);
  return records;
}
// The published September fixture remains bound to its frozen nine-journal inputs.
const config = JSON.parse(fs.readFileSync(path.join(__dirname, '../reports/runs/2026-09/inputs/sources.json'), 'utf8'));
const topics = JSON.parse(fs.readFileSync(path.join(__dirname, '../config/publication-notes.json'), 'utf8'));
const localeSource = fs.readFileSync(path.join(__dirname, '../site/i18n.js'), 'utf8');
const source = fs.readFileSync(path.join(__dirname, '../site/app.js'), 'utf8');
function setup(version = 'newflow-1', fixtureConfig = config) {
  const nodes = new Map();
  const node = (id) => {
    if (!nodes.has(id)) nodes.set(id, new Node());
    return nodes.get(id);
  };
  const base = { url: 'https://doi.org/10.1234/test', authors: [], note_en:'A factual network reading note.', note_zh:'一条有证据的网络阅读说明。', publication_status:'published', journal: 'Nature Machine Intelligence', journal_short: 'NMI', featured: null, categories: ['network_structure'], screening_basis: 'network', evidence: ['complex networks'], date_source: 'published-online', retrieved_by: ['journal: PRE'], metadata_url: 'https://api.crossref.org/works/10.1234/test' };
  const papers = Array.from({ length: 35 }, (_, i) => ({ ...base, doi: `10.1234/${i}`, title: `Synthetic test ${i}`, date: i < 10 ? '2026-09-30' : '2026-09-01' }));
  for (let i = 0; i < 8; i++) papers[i] = { ...papers[i], categories: ['network_collective'], journal_short: 'PNAS', journal: 'Proceedings of the National Academy of Sciences', featured: 'PNAS' };
  papers[8].categories = ['other'];
  const data = { papers, generated_at: new Date().toISOString(), window_start: '2026-09-01', window_end: '2026-09-30', screening_version: version, coverage: [], candidate_count: 35, published_count:35, accepted_count:0, screening_counts:{included:35, excluded:0, review:0, deferred_unassessed:0}, categories: topics.categories, featured_journals: fixtureConfig.featured_journals, featured_order_year: fixtureConfig.featured_order_year, journals: fixtureConfig.journals };
  const context = vm.createContext({ URL, Date, console, document: { documentElement: {}, querySelector: node, createElement: (tag) => new Node(tag), querySelectorAll: (selector) => selector === 'select' ? ['#period', '#scope', '#journal'].map(node) : [] }, fetch: async (url) => ({ ok: true, json: async () => url.includes('status') ? { ok: true } : data }) });
  vm.runInContext(localeSource, context);
  vm.runInContext(source, context);
  return { node, context, data };
}
const ready = () => new Promise(setImmediate);

test('the full collection finds both historical additions, separate from the latest update', async () => {
  const snapshot = JSON.parse(reportText('site/data/papers.json'));
  const {node,data} = setup('newflow-1',collectionConfig);
  Object.assign(data,snapshot);
  await ready();
  node('#period').events.change({target:{value:'0'}});
  assert.equal(node('#result-count').textContent, snapshot.papers.length+' papers');
  for (const doi of ['10.1038/s41467-026-78228-y','10.1073/pnas.2626763123']) {
    node('#search').events.input({target:{value:doi}});
    assert.equal(node('#result-count').textContent,'1 paper');
    assert.equal(node('#paper-list').children[0].children[1].children[0].textContent,
      snapshot.papers.find(p=>p.doi===doi).title);
    assert.ok(!snapshot.latest_update.newly_included_dois.includes(doi));
  }
  node('#search').events.input({target:{value:'10.1073/pnas.2612026123'}});
  assert.equal(node('#result-count').textContent,'0 papers');
});

function setupReviews({ unavailable = false } = {}) {
  const nodes = new Map();
  const node = id => { if (!nodes.has(id)) nodes.set(id, new Node()); return nodes.get(id); };
  const data = JSON.parse(fs.readFileSync(path.join(__dirname, '../site/data/papers.json'), 'utf8'));
  const reviews = JSON.parse(fs.readFileSync(path.join(__dirname, '../site/data/reviews.json'), 'utf8'));
  const errors = [];
  const context = vm.createContext({ URL, Date, console: { error: e => errors.push(e) },
    document: { documentElement: { dataset: { page: 'reviews' } }, querySelector: node,
      createElement: tag => new Node(tag), querySelectorAll: () => [] },
    fetch: async url => ({ ok: !unavailable, status: 503, json: async () => url.includes('reviews.json') ? reviews : data }) });
  vm.runInContext(localeSource, context);
  vm.runInContext(source, context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../site/reviews.js'), 'utf8'), context);
  return { node, context, data, reviews, errors };
}

test('historical reviews include all years and reuse current review DOI records once', async () => {
  const { node, context, data, reviews, errors } = setupReviews(); await ready();
  assert.equal(errors.length, 0);
  assert.equal(vm.runInContext('state.papers.length', context), reviews.total_count);
  assert.equal(reviews.papers.length, reviews.total_count);
  assert.equal(new Set(vm.runInContext('state.papers.map(p=>p.doi)', context)).size, reviews.total_count);
  assert.equal(node('#result-count').textContent, `${reviews.total_count} reviews`);
  assert.ok(node('#review-summary').textContent.includes('Nature Reviews Physics'));
  assert.ok(node('#review-cutoff').textContent.includes(`NRP: ${reviews.journal_cutoffs.NRP}`));
  assert.ok(vm.runInContext('state.papers.filter(p=>p.journal_short==="NRP").length', context) >= 12);
  assert.equal(node('#paper-list').children.length, 10);
  assert.equal(vm.runInContext('state.days', context), 0);
  assert.equal(vm.runInContext('state.papers.some(p=>p.date<state.data.window_start)', context), true);
  assert.deepEqual(reviews.current_collection_dois, []);
  assert.equal(vm.runInContext('state.papers.some(p=>p.journal_short==="Chaos")', context), false);
  assert.equal(data.latest_update.newly_included_count, data.latest_update.newly_included_dois.length);
});

test('review year journal and search intersect, reset pagination, and survive language changes', async () => {
  const { node, context, reviews } = setupReviews(); await ready();
  const paper = reviews.papers.find(p => p.journal_short === 'RMP');
  node('#pagination').children.find(n=>n.textContent==='Next →').events.click();
  assert.equal(vm.runInContext('state.page', context), 2);
  node('#journal').events.change({target:{value:'RMP'}});
  assert.equal(node('#result-count').textContent, '12 reviews');
  assert.equal(vm.runInContext('state.page', context), 1);
  node('#year').events.change({target:{value:paper.date.slice(0,4)}});
  node('#search').events.input({target:{value:paper.doi}});
  assert.equal(node('#result-count').textContent, '1 review');
  node('#language-toggle').events.click();
  assert.equal(node('#result-count').textContent, '1 篇综述');
  assert.equal(vm.runInContext('state.year', context), paper.date.slice(0,4));
  node('#search').events.input({target:{value:'no matching review at all'}});
  assert.equal(node('#result-count').textContent, '0 篇综述');
  node('#clear').events.click();
  assert.equal(node('#result-count').textContent, `${reviews.total_count} 篇综述`);
  node('#order').events.change({target:{value:'oldest'}});
  const texts=n=>[n.textContent,...n.children.flatMap(texts)].join(' ');
  const oldest=vm.runInContext('state.papers.map(p=>p.date).sort()[0]',context);
  assert.ok(texts(node('#paper-list').children[0]).includes(oldest));
});

test('review load failure is explicit and bilingual', async () => {
  const { node, errors } = setupReviews({ unavailable: true }); await ready();
  assert.equal(errors.length, 1);
  assert.equal(node('#status').hidden, false);
  assert.match(node('#status').textContent, /unavailable/);
  node('#language-toggle').events.click();
  assert.match(node('#status').textContent, /暂不可用/);
});

test('English is the first-visit default while explicit language choices persist', () => {
  for (const stored of [null, 'en', 'zh', 'invalid', 'storage-unavailable']) {
    const toggle = new Node('button');
    const root = {};
    const writes = [];
    const context = vm.createContext({
      localStorage: {
        getItem(key) { assert.equal(key, 'language'); if (stored === 'storage-unavailable') throw new Error('Storage denied'); return stored; },
        setItem(key, value) { writes.push([key, value]); }
      },
      document: { documentElement: root, querySelector: selector => selector === '#language-toggle' ? toggle : null, querySelectorAll: () => [] }
    });
    vm.runInContext(localeSource, context);
    const expected = stored === 'zh' ? 'zh' : 'en';
    assert.equal(vm.runInContext('language', context), expected);
    assert.equal(root.lang, expected === 'zh' ? 'zh-CN' : 'en');
    assert.equal(toggle.textContent, expected === 'zh' ? 'English' : '中文');
    toggle.events.click();
    assert.deepEqual(writes, [['language', expected === 'zh' ? 'en' : 'zh']]);
  }
});

test('public README defaults to English and offers a reciprocal Chinese version', () => {
  const english = fs.readFileSync(path.join(__dirname, '../README.md'), 'utf8');
  const chinese = fs.readFileSync(path.join(__dirname, '../README.zh-CN.md'), 'utf8');
  assert.match(english, /^# NetSci Observatory\s+English \| \[中文\]\(README\.zh-CN\.md\)/);
  assert.match(chinese, /^# NetSci Observatory\s+\[English\]\(README\.md\) \| 中文/);
  for (const text of [english, chinese]) {
    assert.ok(text.includes('https://netsciobs.com/'));
    assert.ok(text.includes('(docs/screening-protocol.md)'));
    assert.ok(text.includes('(docs/publication.md)'));
  }
});

test('public pages share a local scalable favicon', () => {
  for (const page of ['index.html', 'rules.html', 'changelog.html']) {
    const html = fs.readFileSync(path.join(__dirname, '../site', page), 'utf8');
    assert.match(html.split('</head>')[0], /<link rel="icon" type="image\/svg\+xml" sizes="any" href="favicon\.svg\?v=1">/);
  }
  const icon = fs.readFileSync(path.join(__dirname, '../site/favicon.svg'), 'utf8');
  assert.match(icon, /<svg xmlns="http:\/\/www\.w3\.org\/2000\/svg" viewBox="0 0 64 64">/);
  assert.match(icon, /fill="#1c243c"/);
  assert.match(icon, /fill="#88d8df"/);
  assert.doesNotMatch(icon, /<(?:script|foreignObject|image)\b|\bhref=/i);
});

test('public pages load one module analytics beacon and disclose it bilingually', () => {
  for (const page of ['index.html', 'rules.html', 'changelog.html']) {
    const html = fs.readFileSync(path.join(__dirname, '../site', page), 'utf8');
    const beacons = [...html.matchAll(/<script\b[^>]*data-cf-beacon='([^']+)'[^>]*><\/script>/g)];
    assert.equal(beacons.length, 1);
    assert.deepEqual(JSON.parse(beacons[0][1]), { token: '4948fb6be20f4793b65fcc1278d98a40' });
    assert.match(beacons[0][0], /type="module"/);
    assert.match(beacons[0][0], /src="https:\/\/static\.cloudflareinsights\.com\/beacon\.min\.js"/);
    assert.ok(html.indexOf(beacons[0][0]) < html.indexOf('</body>'));
    assert.equal((html.match(/static\.cloudflareinsights\.com/g) || []).length, 1);
  }
  const rules = fs.readFileSync(path.join(__dirname, '../site/rules.html'), 'utf8');
  const english = rules.match(/<article data-language="en">([\s\S]*?)<\/article>/)[1];
  const chinese = rules.match(/<article data-language="zh" hidden>([\s\S]*?)<\/article>/)[1];
  assert.match(english, /<h2>Visit statistics<\/h2>/);
  assert.match(chinese, /<h2>访问统计<\/h2>/);
  for (const text of [english, chinese]) assert.ok(text.includes('https://developers.cloudflare.com/web-analytics/about/'));
});

test('spotlight action counts its whole cohort, not visible cards or filtered results', async () => {
  const { node, context } = setup(); await ready();
  assert.equal(node('#featured-all').textContent, 'View all 8 Spotlight papers →');
  assert.equal(node('#featured-list').children.length, 6);
  assert.match(node('#edition').textContent, /35 papers$/);
  node('#search').events.input({ target: { value: 'no matching title' } });
  node('#language-toggle').events.click();
  assert.equal(node('#featured-all').textContent, '查看全部 8 篇 Spotlight 文献 →');
  assert.match(node('#result-count').textContent, /^0 篇文献/);
  node('#featured-all').events.click();
  assert.equal(node('#latest-title').textContent, 'Spotlight 文献');
  assert.match(node('#result-count').textContent, /^8 篇文献/);
  vm.runInContext('state.papers.forEach((p, i) => p.featured = i === 0 ? "PNAS" : null); renderSnapshot()', context);
  node('#language-toggle').events.click();
  assert.equal(node('#featured-all').textContent, 'View all 1 Spotlight paper →');
});

test('view all Spotlight includes older papers and ordinary reset keeps 30 days', async () => {
  const { node, context } = setup(); await ready();
  vm.runInContext('state.data.window_end = "2026-10-05"; state.papers[0].date = "2026-09-01"; renderSnapshot()', context);
  node('#period').events.change({ target: { value: '7' } });
  node('#search').events.input({ target: { value: 'no match' } });
  node('#featured-all').events.click();
  assert.equal(node('#period').value, '0');
  assert.equal(vm.runInContext('state.days', context), 0);
  assert.equal(node('#search').value, '');
  assert.match(node('#result-count').textContent, /^8 papers/);
  node('#language-toggle').events.click();
  assert.match(node('#result-count').textContent, /^8 篇文献/);
  assert.equal(node('#period').value, '0');
  node('#clear').events.click();
  assert.equal(node('#period').value, '30');
  assert.equal(vm.runInContext('state.days', context), 30);
});

test('relative date labels disclose the snapshot cutoff and retain inclusive seven-day bounds', async () => {
  const home = fs.readFileSync(path.join(__dirname, '../site/index.html'), 'utf8');
  assert.match(home, /aria-describedby="date-cutoff"/);
  assert.match(home, /data-en="Last 30 days" data-zh="最近 30 天"/);
  assert.match(home, /data-en="Last 7 days" data-zh="最近 7 天"/);
  const { node, data, context } = setup();
  ['2026-09-23', '2026-09-24', '2026-09-30'].forEach((date, i) => data.papers[i].date = date);
  await ready();
  assert.equal(node('#date-cutoff').textContent, 'Data through 2026-09-30');
  node('#period').events.change({ target: { value: '7' } });
  assert.match(node('#result-count').textContent, /^9 papers/);
  node('#language-toggle').events.click();
  assert.equal(node('#date-cutoff').textContent, '数据截至 2026-09-30');
  assert.equal(vm.runInContext('state.days', context), 7);
  assert.match(node('#result-count').textContent, /^9 篇文献/);
  data.window_end = '2026-10-01';
  vm.runInContext('renderSnapshot()', context);
  assert.equal(node('#date-cutoff').textContent, '数据截至 2026-10-01');
  assert.match(node('#result-count').textContent, /^8 篇文献/);
});

test('reader-facing journal groups match the configured spotlight scope', () => {
  const rules = fs.readFileSync(path.join(__dirname, '../site/rules.html'), 'utf8');
  const groups = [...rules.matchAll(/<h3>(.*?)<\/h3>\s*<ul class="rules-journals">(.*?)<\/ul>/g)];
  assert.deepEqual(groups.map(g => g[1]), ['Spotlight journals', 'Spotlight 期刊']);
  const names = group => [...group[2].matchAll(/<li>(.*?)<\/li>/g)].map(m => m[1].replaceAll('&amp;', '&'));
  const featured = collectionConfig.journals.filter(j => collectionConfig.featured_journals.includes(j.short)).map(j => j.name).sort();
  assert.equal(featured.length, collectionConfig.journals.length);
  assert.deepEqual(names(groups[0]).sort(), featured);
  assert.deepEqual(names(groups[1]).sort(), featured);
  assert.doesNotMatch(rules, /original nine|additional four|原九刊|新增四刊|尚未开始|have not yet begun/);
  assert.match(rules, /not a quality ranking/);
  assert.match(rules, /不代表质量排名/);
  assert.match(rules, /Date filters are relative to the data cutoff/);
});

test('spotlight can exit through scope, journal, return and reset', async () => {
  const { node, context } = setup(); await ready();
  assert.equal(node('#paper-list').children.length, 10);
  node('#pagination').children.at(-1).events.click();
  assert.equal(node('#paper-list').children.length, 10);
  assert.equal(vm.runInContext('state.page', context), 2);
  node('#featured-all').events.click();
  assert.match(node('#result-count').textContent, /^8 papers/);
  assert.equal(node('#scope').value, 'featured');
  assert.equal(node('#back-all').hidden, false);
  node('#scope').events.change({target:{value:'other'}});
  assert.match(node('#result-count').textContent, /^27 papers/);
  node('#scope').events.change({target:{value:'all'}});
  assert.match(node('#result-count').textContent, /^35 papers/);
  node('#featured-all').events.click();
  node('#journal').events.change({target:{value:'NMI'}});
  assert.match(node('#result-count').textContent, /^27 papers/);
  assert.equal(vm.runInContext('state.scope', context), 'all');
  node('#featured-all').events.click();
  node('#back-all').events.click();
  assert.match(node('#result-count').textContent, /^35 papers/);
  node('#featured-all').events.click();
  node('#clear').events.click();
  assert.equal(node('#clear').hidden, true);
});

test('search, dates, theme intersection and other', async () => {
  const { node } = setup(); await ready();
  node('#search').events.input({ target: { value: 'PNAS' } });
  assert.match(node('#result-count').textContent, /^8 papers/);
  node('#clear').events.click();
  node('#period').events.change({ target: { value: '7' } });
  assert.match(node('#result-count').textContent, /^10 papers/);
  node('#categories').children.at(-1).events.click();
  assert.match(node('#result-count').textContent, /^1 paper/);
  node('#journal').events.change({target:{value:'PNAS'}});
  assert.match(node('#result-count').textContent, /^0 papers/);
  assert.equal(node('#paper-list').children[0].className,'empty');
});

test('six newest cards, PNAS abbreviation and other last', async () => {
  const {node, context, data} = setup();
  data.papers[7].authors = ['Author One','Author Two','Author Three','Author Four','Author Five'];
  await ready();
  const cards = node('#featured-list').children;
  assert.equal(cards.length,6);
  assert.equal(cards[0].children[0].children[0].textContent,'PNAS');
  assert.equal(vm.runInContext('journalLabel(state.papers.find(p => p.journal_short === "NMI"))', context),'Nature Machine Intelligence');
  assert.equal(cards[0].children[1].children[0].textContent,'Synthetic test 7');
  const paper = vm.runInContext('state.papers.find(p => p.title === "Synthetic test 7")',context);
  assert.equal(cards[0].children[2].className,'authors');
  assert.equal(cards[0].children[2].textContent,paper.authors.slice(0,4).join(' · ') + (paper.authors.length > 4 ? ' · et al.' : ''));
  assert.equal(node('#categories').children[0].children[0].textContent,'All topics');
  assert.equal(node('#categories').children.at(-1).children[0].textContent,'Other');
});

test('recommendation switches language and disappears if its DOI is unavailable', async () => {
  const {node, context, data} = setup(); await ready();
  assert.equal(node('#suggestion').hidden, true);
  const entry = JSON.parse(fs.readFileSync(path.join(__dirname,'../config/daily-suggestions.json'),'utf8')).entries[0];
  data.daily_suggestions = [{...entry, doi:data.papers[0].doi}];
  vm.runInContext('renderSnapshot()', context);
  const texts = n => [n.textContent, ...n.children.flatMap(texts)].join(' ');
  assert.equal(node('#suggestion').hidden, false);
  assert.match(texts(node('#suggestion-content')), /Separate observed behavior/);
  assert.match(node('#suggestion-date').textContent, /2026-10-06/);
  node('#language-toggle').events.click();
  assert.match(texts(node('#suggestion-content')), /区分行为表现/);
  assert.match(texts(node('#suggestion-content')), /未审读全文/);
  data.daily_suggestions[0].doi = '10.1234/unavailable';
  vm.runInContext('renderSnapshot()', context);
  assert.equal(node('#suggestion').hidden, true);
  assert.equal(node('#suggestion-content').children.length, 0);
});

test('old snapshot is blocked, not mislabeled as whitelist results', async () => {
  const { node } = setup(2); await ready();
  assert.match(node('#status').textContent, /incompatible/);
  assert.equal(node('#search').disabled, true);
  assert.equal(node('#scope').disabled, true);
});

test('titles are text and non-HTTPS links are rejected', async () => {
  const { context } = setup(); await ready();
  assert.throws(() => vm.runInContext('link("test", "javascript:alert(1)")', context), /不安全/);
  const n = vm.runInContext('element("h3", "", "<img src=x onerror=alert(1)>")', context);
  assert.equal(n.textContent, '<img src=x onerror=alert(1)>');
  assert.equal(n.children.length, 0);
});

test('language switch preserves filters, paper titles and authors', async () => {
  const {node, context} = setup(); await ready();
  assert.equal(vm.runInContext('language',context),'en');
  node('#journal').events.change({target:{value:'NMI'}});
  node('#period').events.change({target:{value:'7'}});
  const title = node('#paper-list').children[0].children[1].children[0].textContent;
  node('#language-toggle').events.click();
  assert.match(node('#result-count').textContent,/^2 篇文献/);
  assert.equal(node('#paper-list').children[0].children[1].children[0].textContent,title);
  assert.equal(vm.runInContext('state.journal', context),'NMI');
  assert.equal(vm.runInContext('state.days', context),7);
  assert.match(node('#paper-list').children[0].children[2].textContent,/作者信息待核验/);
  node('#language-toggle').events.click();
  assert.match(node('#result-count').textContent,/^2 papers/);
  assert.match(node('#paper-list').children[0].children[2].textContent,/Author information awaiting verification/);
  const card = vm.runInContext('paperCard({...state.papers[0], authors:["Ada Example"], author_metadata_status:"partial"})', context);
  assert.equal(card.children[2].textContent,'Ada Example');
  assert.match(card.children[2].children[0].textContent,/incomplete/);
});

test('journal display uses PNAS and Chaos and otherwise full names', async () => {
  const {node} = setup(); await ready();
  assert.deepEqual(node('#journal').children.map((n)=>n.textContent).sort(),config.journals.map((j)=>['PNAS','Chaos'].includes(j.short)?j.short:j.name).sort());
  const {context,node:expandedNode} = setup('newflow-1', collectionConfig); await ready();
  assert.equal(vm.runInContext('journalLabel({journal_short:"Chaos",journal:"Chaos: An Interdisciplinary Journal of Nonlinear Science"})',context),'Chaos');
  expandedNode('#journal').events.change({target:{value:'NEE'}});
  assert.match(expandedNode('#result-count').textContent,/ · Nature Ecology & Evolution$/);
});

test('archived full-text commentary retains its bilingual reading basis outside the public selection', async () => {
  const {node,context,data} = setup(); await ready();
  const snapshot = JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  const history = JSON.parse(reportText('config/daily-suggestions.json'));
  const entry = [...history.entries, ...history.revisions].find(e => e.recommended_on === '2026-10-30' && e.review_evidence_kind === 'fulltext');
  assert.ok(Object.hasOwn(selection.reader_selection.removed, entry.doi));
  assert.ok(![...snapshot.daily_suggestions,...snapshot.daily_suggestions_history].some(e => e.doi===entry.doi));
  assert.equal(entry.review_evidence_kind,'fulltext');
  assert.equal(entry.reasons.length,3);
  data.daily_suggestions = [{...entry,doi:data.papers[0].doi}];
  vm.runInContext('renderSnapshot()',context);
  const texts = n => [n.textContent,...n.children.flatMap(texts)].join(' ');
  assert.equal(entry.recommended_on,'2026-10-30');
  assert.equal(entry.doi,'10.1073/pnas.2602186123');
  assert.equal(entry.selection,'new_in_update');
  assert.match(texts(node('#suggestion-content')),/Choose the network object/);
  node('#language-toggle').events.click();
  assert.match(texts(node('#suggestion-content')),/选对网络对象/);
  assert.match(texts(node('#suggestion-content')),/正式出版版 7 页/);
  assert.doesNotMatch(texts(node('#suggestion-content')),/补充材料.*已读/);
});

test('journal filter order is independent of spotlight membership', async () => {
  const data = JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  assert.deepEqual(data.journals.map(j=>j.short).sort(),collectionConfig.journals.map(j=>j.short).sort());
  for (const short of ['CP','PRResearch','PRE','Chaos']) {
    assert.ok(!collectionConfig.journals.some(j=>j.short===short));
    assert.ok(!collectionConfig.featured_journals.includes(short));
    assert.ok(!data.journals.some(j=>j.short===short));
    assert.ok(!data.papers.some(p=>p.journal_short===short));
    assert.ok(historicalAssessments(data).some(p=>p.journal_short===short && p.reason_code==='retired'));
  }
  const expanded = setup('newflow-1',collectionConfig); await ready();
  const options = expanded.node('#journal').children;
  assert.deepEqual(options.map(n=>n.value), ['Nature','Science','NMI','NCS','NC','NP','PRX','SA','PNAS','PRL','NHB','NCities','NEE']);
  assert.equal(options[5].textContent, 'Nature Physics');
  assert.equal(options[7].textContent, 'Science Advances');
  assert.equal(options[8].textContent, 'PNAS');
  assert.equal(options[10].textContent, 'Nature Human Behaviour');
  assert.ok(data.papers.every(p=>p.featured===p.journal_short));
});

test('failure UI also switches language', async () => {
  const {node} = setup(4); await ready();
  node('#language-toggle').events.click();
  assert.match(node('#status').textContent,/旧版快照/);
  assert.equal(node('#scope').disabled,true);
});

test('public rules article is linked and bilingual', () => {
  const home = fs.readFileSync(path.join(__dirname,'../site/index.html'),'utf8');
  const rules = fs.readFileSync(path.join(__dirname,'../site/rules.html'),'utf8');
  assert.match(home, /href="rules.html"/);
  assert.match(home, /<html lang="en">/);
  assert.match(rules, /data-language="en"/);
  assert.match(rules, /data-language="zh" hidden/);
  assert.equal((rules.match(/<h2>/g) || []).length,14);
  assert.match(rules, /<h2>Review collection<\/h2>/);
  assert.match(rules, /<h2>综述馆藏<\/h2>/);
  assert.match(rules, /Preprints are excluded/);
  assert.match(rules, /预印本不收录/);
  assert.match(rules, /AI assistance/);
  assert.match(rules, /AI 辅助/);
  for (const journal of config.journals) assert.ok(rules.includes(journal.name));
  assert.match(rules, /docs\/screening-protocol\.md/);
  assert.match(rules, /href="data\/papers\.json">文献数据/);
  assert.match(rules, /href="data\/screening-report\.json">审核汇总/);
  assert.match(rules, /reports\/README\.md">逐篇审核日志/);
  assert.match(rules, /Paper-by-paper review log/);
  assert.equal((rules.match(/blob\/main\//g) || []).length, 12);
  assert.equal((rules.match(/reports\/reviews\/2026-10-05-editorial-revision-01\/README\.md/g) || []).length,2);
  for (const run of ['runs/2026-09-expansion-01','reviews/2026-09-expansion-adjudication-01','runs/2026-10-01-to-05-01']) {
    assert.equal((rules.match(new RegExp(`reports/${run}/README\\.md`, 'g')) || []).length,2);
  }
  assert.doesNotMatch(rules, /codex\/new-workflow/);
});

test('main publishes reviewed snapshots without scheduled collection', () => {
  const workflow = fs.readFileSync(path.join(__dirname, '../.github/workflows/publish-reviewed.yml'), 'utf8');
  assert.match(workflow, /branches: \[main\]/);
  assert.doesNotMatch(workflow, /codex\/new-workflow|schedule:|rescreen_existing\.py|collect\.py/);
  assert.match(workflow, /publish_snapshot\.py --check/);
  assert.match(workflow, /path: site/);
  assert.equal(fs.existsSync(path.join(__dirname, '../.github/workflows/update-site.yml')), false);
});

test('pending candidates are disclosed separately in both languages', async () => {
  const { node, data } = setup();
  data.screening_counts = { included:35, excluded:0, review:4, deferred_unassessed:5 };
  await ready();
  assert.match(node('#status').textContent, /9 candidates awaiting evidence/);
  assert.match(node('#result-count').textContent, /^35 papers/);
  node('#language-toggle').events.click();
  assert.match(node('#status').textContent, /9 篇候选待补证/);
});

test('published artifact has consistent rules, date bounds, counts and unique DOIs', () => {
  const data = JSON.parse(fs.readFileSync(path.join(__dirname, '../site/data/papers.json'), 'utf8'));
  const audit = JSON.parse(fs.readFileSync(path.join(__dirname, '../site/data/screening-report.json'), 'utf8'));
  // A frozen inclusion snapshot may predate the method-only annotations.
  assert.equal(data.screening_version, 'newflow-1');
  assert.equal(data.screening_version, audit.screening_version);
  assert.equal(audit.config_sha256, data.config_sha256);
  assert.equal(audit.window_end, data.window_end);
  assert.equal(audit.window_start, data.window_start);
  assert.equal(audit.candidate_inventory_complete, false);
  assert.equal(audit.metadata_reconciliation_complete, false);
  assert.equal(data.papers.length, data.screening_counts.included);
  assert.equal(data.candidate_count, audit.candidate_count);
  assert.deepEqual(audit.included_assessments.map(row=>row.doi),data.papers.map(paper=>paper.doi));
  assert.equal(new Set(data.papers.map(p => p.doi)).size, data.papers.length);
  assert.ok(data.papers.every(p => p.date >= data.window_start && p.date <= data.window_end && !('abstract' in p)));
  assert.equal((Date.parse(data.window_end) - Date.parse(data.window_start)) / 86400000 + 1,data.window_days);
  assert.deepEqual(data.coverage.map(c=>c.journal).sort(), collectionConfig.journals.map(j=>j.short).sort());
  assert.equal(data.coverage.find(q => q.journal === 'NC').candidate_inventory_complete,false);
  const waitingForPublication = data.screening_counts.aps_accepted_awaiting_publication ?? 0;
  assert.equal(waitingForPublication, (data.latest_update.aps_accepted_awaiting_publication_dois ?? []).length);
  assert.equal(data.screening_counts.excluded + data.papers.length + data.screening_counts.review
    + data.screening_counts.deferred_unassessed + waitingForPublication + audit.archived_assessments.length, data.candidate_count);
  assert.equal(data.screening_counts.outside_selection, audit.archived_assessments.length);
  assert.equal(data.published_count,data.papers.filter(paper=>paper.publication_status==='published').length);
  assert.equal(data.accepted_count,data.papers.filter(paper=>paper.publication_status==='accepted').length);
});

test('pagination has ten papers, last page, language persistence and filter reset', async () => {
  const {node, context} = setup('newflow-1'); await ready();
  const firstTitle = node('#paper-list').children[0].children[1].children[0].textContent;
  node('#pagination').children[2].events.click();
  assert.notEqual(node('#paper-list').children[0].children[1].children[0].textContent, firstTitle);
  node('#language-toggle').events.click();
  assert.equal(vm.runInContext('state.page',context),2);
  node('#pagination').children[4].events.click();
  assert.equal(node('#paper-list').children.length,5);
  assert.equal(node('#pagination').children.at(-1).disabled,true);
  node('#search').events.input({target:{value:'PNAS'}});
  assert.equal(vm.runInContext('state.page',context),1);
  assert.equal(node('#pagination').children.length,0);
});

test('research method controls and annotations are absent', () => {
  const home = fs.readFileSync(path.join(__dirname, '../site/index.html'), 'utf8');
  const data = JSON.parse(fs.readFileSync(path.join(__dirname, '../site/data/papers.json'), 'utf8'));
  assert.doesNotMatch(home, /id="method"|Research method \(optional\)/);
  assert.doesNotMatch(source, /state\.method|renderMethods|methodLabel/);
  assert.equal(data.screening_version, 'newflow-1');
  assert.ok(data.papers.every(p => !('methods' in p) && !('method_evidence' in p)));
  assert.equal(data.papers.filter(p => p.scope_class === 'core').length, data.screening_counts.core);
  assert.equal(data.papers.filter(p => p.scope_class === 'transferable_application').length, data.screening_counts.transferable_application);
});

test('fixed September snapshot keeps date bounds without a journal-specific coverage notice', async () => {
  const {node} = setup(); await ready();
  assert.match(node('#edition').textContent,/September 2026/);
  assert.equal(node('#status').hidden,true);
  assert.match(node('#coverage-summary').textContent,/2026-09-01 – 2026-09-30:/);
  assert.doesNotMatch(node('#coverage-summary').textContent,/Nature Communications|coverage remains uncertain/);
  assert.doesNotMatch(node('#edition').textContent,/90-day feed/);
  node('#language-toggle').events.click();
  assert.match(node('#coverage-summary').textContent,/2026-09-01 至 2026-09-30/);
  assert.doesNotMatch(node('#coverage-summary').textContent,/Nature Communications|目录覆盖仍存在不确定性/);
  assert.match(node('#edition').textContent,/2026年9月/);
});

test('accepted date and reading notes are visible and bilingual without changing paper identity', async () => {
  const {context,node} = setup(); await ready();
  vm.runInContext('state.papers[0].publication_status = "accepted"; state.papers[0].date_source = "publisher.accepted"; renderResults()',context);
  const title=node('#paper-list').children[0].children[1].children[0].textContent;
  const card=node('#paper-list').children[0];
  assert.match(card.children[0].children[1].textContent,/Accepted/);
  assert.equal(card.children[3].textContent,'A factual network reading note.');
  const feature=vm.runInContext('featureCard(state.papers[0])',context);
  assert.equal(feature.children[3].textContent,'A factual network reading note.');
  node('#language-toggle').events.click();
  assert.equal(node('#paper-list').children[0].children[3].textContent,'一条有证据的网络阅读说明。');
  assert.equal(node('#paper-list').children[0].children[1].children[0].textContent,title);
});

test('cross-month summary and all-collected-dates filter retain the older papers', async () => {
  const {node,context,data}=setup(); await ready();
  data.window_end='2026-10-05';
  vm.runInContext('renderSnapshot()',context);
  assert.match(node('#edition').textContent,/September 2026 – October 2026/);
  assert.match(node('#coverage-summary').textContent,/2026-09-01 – 2026-10-05/);
  assert.match(node('#result-count').textContent,/^10 papers/);
  node('#period').events.change({target:{value:'0'}});
  assert.match(node('#result-count').textContent,/^35 papers/);
  node('#language-toggle').events.click();
  assert.match(node('#coverage-summary').textContent,/2026-09-01 至 2026-10-05/);
  assert.equal(vm.runInContext('state.days',context),0);
  assert.match(node('#result-count').textContent,/^35 篇文献/);
  node('#period').events.change({target:{value:'7'}});
  assert.match(node('#result-count').textContent,/^10 篇文献/);
});

test('editor-selected related readings are not advertised as core transferable methods', async () => {
  const {node,context}=setup(); await ready();
  const details=vm.runInContext('paperCard({...state.papers[0],scope_class:"transferable_application",entry_kind:"editorial_related_reading"})',context).children.at(-1);
  assert.ok(details.children.some(n=>/Related reading selected by the editor/.test(n.textContent)));
  assert.ok(!details.children.some(n=>/Included for its transferable network-science/.test(n.textContent)));
  node('#language-toggle').events.click();
  const translated=vm.runInContext('paperCard({...state.papers[0],scope_class:"transferable_application",entry_kind:"editorial_related_reading"})',context).children.at(-1);
  assert.ok(translated.children.some(n=>/编辑选入的延伸阅读/.test(n.textContent)));
  const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  const related=historicalAssessments(data).filter(p=>p.scope_exception);
  assert.deepEqual(related.map(p=>p.doi).sort(),['10.1073/pnas.2611888123','10.1103/kwr4-pzn2','10.1103/qnhv-yp69','10.1103/vxkg-41kp'].sort());
  assert.ok(related.every(p=>p.scope_authority==='human user in current conversation' && p.editorial_support_sha256 && p.entry_kind==='editorial_related_reading'));
});

test('release audit retains all windows and separately pinned October coverage evidence', () => {
  const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  const release=JSON.parse(reportText('config/release.json'));
  assert.deepEqual(data.run_inputs.map(input=>input.run),release.runs);
  const repairedNature=data.coverage.find(c=>c.journal==='Nature').windows.find(w=>w.window_start==='2026-11-11');
  assert.equal(repairedNature.window_end,'2026-11-12');
  assert.equal(repairedNature.candidate_count,63);
  assert.deepEqual(repairedNature.observations.map(o=>o.candidate_count),[52,63]);
  const october=data.run_inputs.find(i=>i.run==='reports/runs/2026-10-01-to-05-01');
  assert.equal(october.window_start,'2026-10-01');
  assert.equal(october.window_end,'2026-10-05');
  assert.equal(october.publication_evidence.summary.supplemental_candidate_inventory_complete,true);
  assert.equal(october.publication_evidence.summary.supplemental_metadata_reconciliation_complete,false);
  assert.equal(october.publication_evidence.summary.original_coverage_flags_unchanged,true);
  assert.equal(october.publication_evidence.unidentified_candidate_dispositions[0].category,'excluded');
  const october6=data.run_inputs.find(i=>i.run==='reports/runs/2026-10-06-01');
  assert.equal(october6.window_start,'2026-10-06');
  assert.equal(october6.window_end,'2026-10-06');
  assert.deepEqual(october6.publication_evidence.summary.journals,['Science','SA','PNAS','Chaos']);
  assert.equal(october6.publication_evidence.summary.supplemental_candidate_inventory_complete,true);
  assert.equal(october6.publication_evidence.summary.original_coverage_flags_unchanged,true);
  assert.equal(october6.publication_evidence.summary.not_complete_calendar_day_coverage,true);
  assert.deepEqual(october6.publication_evidence.summary.new_in_window_dois,[]);
  const publishedInputs=data.run_inputs.map(input=>({
    input, journals:JSON.parse(reportText(`${input.run}/coverage.json`)).journals
  }));
  for (const coverage of data.coverage) {
    const windows=new Set(publishedInputs.filter(({journals})=>coverage.journal in journals)
      .map(({input})=>`${input.window_start}/${input.window_end}`));
    assert.deepEqual(coverage.windows.map(w=>`${w.window_start}/${w.window_end}`),[...windows].sort());
  }
  assert.equal(data.coverage.find(c=>c.journal==='NP').candidate_inventory_complete,true);
});

test('public export has notes for exactly the current included DOIs and preserves accepted provenance', () => {
  const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  const latest=new Map();
  for (const input of data.run_inputs) {
    for (const [doi,decision] of releaseDecisions(input)) latest.set(doi,decision);
  }
  for (const [doi,review] of readerInclusions) {
    assert.equal(latest.get(doi).category,'excluded');
    assert.equal(review.assessment.input_sha256,latest.get(doi).input_sha256);
    assert.equal(review.verdict.verdict,'include');
    assert.equal(review.verdict.doi,doi);
    latest.set(doi,review.assessment);
  }
  const included=[...latest.values()].filter(d => ['core','transferable_application'].includes(d.category));
  assert.deepEqual(historicalAssessments(data).map(p => p.doi).sort(),included.map(d => d.doi).sort());
  const decisions = Object.entries(selection.decisions);
  const retained = decisions.filter(([,r])=>['A','B'].includes(r.code)).map(([doi])=>doi);
  const expansion = data.run_inputs.find(i=>i.run===selection.backfill_run);
  const additions = [...releaseDecisions(expansion).values()].filter(d=>d.category==='core').map(d=>d.doi);
  assert.equal(retained.length,89);
  assert.equal(additions.length,9);
  const removed = new Set(Object.keys(selection.reader_selection.removed));
  const selected = [...retained,...additions].filter(doi=>!removed.has(doi));
  assert.equal(removed.size,27);
  assert.equal(selected.length,71);
  assert.equal(additions.filter(doi=>!removed.has(doi)).length,7);
  assert.ok(data.papers.every(p=>!removed.has(p.doi)));
  for (const doi of ['10.1038/s41559-026-03195-y','10.1038/s41559-026-03188-x','10.1103/3wr7-t9hm']) {
    assert.ok(selected.includes(doi));
  }
  const later = new Set(data.run_inputs.slice(data.run_inputs.indexOf(expansion)+1).flatMap(i=>[...releaseDecisions(i).keys()]));
  assert.deepEqual(data.papers.filter(p=>!later.has(p.doi)).map(p=>p.doi).sort(),
    [...selected,...readerInclusions.keys()].filter(doi=>!later.has(doi) && !laterRemovals.has(doi)).sort());
  assert.ok([...data.papers,...data.daily_suggestions,...data.daily_suggestions_history]
    .every(p=>!laterRemovals.has(p.doi)));
  const auditRows = JSON.parse(reportText('site/data/screening-report.json')).archived_assessments;
  for (const rev of selection.reader_revisions) {
    for (const doi of Object.keys(rev.removed)) {
      const row = auditRows.find(p=>p.doi===doi);
      if (!laterRemovals.has(doi)) {
        assert.equal(row,undefined);
        const restored = selection.reader_revisions.find(r=>r.restored?.[doi]);
        assert.equal(data.papers.find(p=>p.doi===doi).assessment_sha256,restored.restored[doi]);
        continue;
      }
      assert.equal(row.reason_code, 'E');
      assert.equal(row.selection_cutoff, rev.cutoff);
    }
  }
  assert.ok(data.daily_suggestions.every(s=>data.papers.some(p=>p.doi===s.doi)));
  assert.ok(data.papers.every(p=>!['E','X','M'].includes(selection.decisions[p.doi]?.code)));
  for (const paper of data.papers) {
    assert.ok(paper.note_en && paper.note_zh);
    assert.equal(paper.scope_class,latest.get(paper.doi).category);
    assert.ok(!JSON.stringify(paper).includes('.private/'));
  }
  const accepted=data.papers.filter(p => p.publication_status === 'accepted');
  assert.equal(accepted.length,data.accepted_count);
  for (const p of accepted) { assert.equal(p.published_date,null); assert.equal(p.accepted_date,p.date); assert.match(p.url,/journals.aps.org.*accepted/); }
  for (const doi of ['10.1126/sciadv.aeg4913','10.1103/21c5-cvnn','10.1038/s41467-026-77405-3','10.1103/7pzd-gtdv']) assert.ok(!data.papers.some(p => p.doi===doi));
});


test('all thirteen journals have traced author records and enter Spotlight', () => {
  const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  const authorRows=new Map();
  for (const {author} of readerInclusions.values()) authorRows.set(author.metadata_sha256,author);
  for (const input of data.run_inputs) {
    const metadata=JSON.parse(reportText(`${input.run}/author-metadata.json`));
    for (const row of Object.values(metadata.records)) authorRows.set(row.metadata_sha256,row);
  }
  assert.equal(data.featured_journals.length,13);
  assert.deepEqual([...data.featured_journals].sort(),[...collectionConfig.featured_journals].sort());
  assert.equal(data.author_available_count,data.papers.length);
  assert.equal(data.journals.length,13);
  assert.deepEqual(data.journals.map(j=>j.short).sort(),collectionConfig.journals.map(j=>j.short).sort());
  for(const p of data.papers) {
    const row=authorRows.get(p.author_metadata_sha256);
    assert.equal(row?.doi,p.doi);
    assert.equal(p.featured,data.featured_journals.includes(p.journal_short) ? p.journal_short : null);
    assert.deepEqual(p.authors,row.authors);
    assert.ok(p.authors.length);
    assert.equal(p.author_metadata_status,'available');
    assert.equal(p.author_metadata_sha256,row.metadata_sha256);
    assert.equal(p.author_source_url,row.source_url);
    assert.ok(!p.authors.some(a=>/^(anonymous|unknown|et al\.?)$/i.test(a)));
  }
});

test('carryover preserves earlier transitions and binds the latest update', () => {
  const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  const historical=historicalAssessments(data);
  const audit=JSON.parse(reportText('reports/runs/2026-10-05-to-06-carryover-01/evidence/cross-run-audit.json'));
  assert.equal(audit.blockers.length,0);
  assert.equal(audit.counts.in_window,135);
  assert.equal(audit.counts.newly_reviewed,107);
  assert.equal(audit.records.filter(r=>r.window_membership==='out_of_window' && r.history_status==='assessed').length,93);
  for(const doi of ['10.1103/bg2r-m6g5','10.1103/8p2h-fzt8','10.1103/ppm1-mxhz']) {
    const rows=historical.filter(p=>p.doi===doi);
    assert.equal(rows.length,1);
    assert.equal(rows[0].publication_status,'published');
    assert.equal(rows[0].published_date,'2026-10-05');
    assert.equal(rows[0].publication_transition.kind,'accepted_to_published');
    assert.ok(rows[0].accepted_date <= rows[0].published_date);
    assert.equal(rows[0].publication_transition.accepted_date,rows[0].accepted_date);
    assert.ok(audit.records.find(r=>r.doi===doi && r.previous_publication_status==='accepted' && r.previous_assessment_sha256));
  }
  assert.equal(data.carryover_audits[0].candidate_sha256,audit.candidate_sha256);
  const current=JSON.parse(reportText('reports/runs/2026-10-07-to-08-02/evidence/cross-run-audit.json'));
  assert.equal(current.blockers.length,0);
  assert.equal(current.counts.in_window,207);
  assert.equal(current.counts.state_updates,17);
  const latest=data.run_inputs.at(-1);
  assert.equal(data.latest_update.run,latest.run);
  const seen=new Set();
  for (const input of data.run_inputs.slice(0,-1)) {
    for (const [doi,row] of releaseDecisions(input)) {
      if (['core','transferable_application'].includes(row.category)) seen.add(doi);
    }
  }
  const newDois=[...releaseDecisions(latest)]
    .filter(([doi,row])=>!seen.has(doi) && ['core','transferable_application'].includes(row.category))
    .filter(([doi])=>!Object.hasOwn(selection.reader_selection.removed,doi) && !laterRemovals.has(doi))
    .map(([doi])=>doi).sort();
  assert.deepEqual(data.latest_update.newly_included_dois,newDois);
  assert.equal(data.latest_update.newly_included_count,newDois.length);
  const stateChanges=data.papers.filter(p=>p.publication_transition?.source_run===latest.run).map(p=>p.doi).sort();
  assert.deepEqual(data.latest_update.accepted_to_published_dois,stateChanges);
  assert.equal(data.latest_update.accepted_to_published_count,stateChanges.length);
  // Earlier November7 additions remain alongside the November12 increment.
  const additions=historical.filter(p=>["10.1038/s41467-026-78777-2","10.1038/s41467-026-78879-x","10.1103/5h59-b6xz","10.1103/8dj9-xp98"].includes(p.doi));
  assert.equal(additions.length,4);
  for (const paper of additions) {
    if (paper.doi.startsWith('10.1038/')) {
      assert.equal(paper.publication_status,'published');
      assert.equal(paper.published_date,'2026-11-06');
      continue;
    }
    assert.equal(paper.accepted_date,'2026-11-06');
    if (paper.publication_status==='accepted') {
      assert.equal(paper.published_date,null);
      assert.equal(paper.publication_transition,undefined);
    } else {
      assert.equal(paper.publication_status,'published');
      assert.ok(paper.published_date>=paper.accepted_date);
      const transition=paper.publication_transition;
      assert.equal(transition.kind,'accepted_to_published');
      assert.equal(transition.accepted_date,paper.accepted_date);
      assert.equal(transition.published_date,paper.published_date);
      assert.equal(transition.previous_run,'reports/runs/2026-11-06-to-07-01');
      const sourceAudit=JSON.parse(reportText(`${transition.source_run}/evidence/cross-run-audit.json`));
      const source=sourceAudit.records.find(row=>row.doi===paper.doi);
      assert.equal(source.previous_assessment_sha256,transition.previous_assessment_sha256);
      assert.equal(source.assessment_sha256,transition.assessment_sha256);
    }
  }
  const comment=additions.find(p=>p.doi==='10.1038/s41467-026-78879-x');
  assert.equal(comment.article_type,'Comment');
  assert.equal(comment.review_evidence_kind,'online_short_comment');
  assert.equal(comment.scope_authority,'assistant_online_short_comment_screening');
  assert.ok(comment.review_evidence_sha256);
  assert.equal(comment.published_date,'2026-11-06');
  const deferred = new Set();
  const assessed = new Set();
  for (const input of data.run_inputs) {
    const events = reportText(`${input.run}/screening-log.jsonl`).trim().split('\n').map(JSON.parse);
    for (const { kind, data: record } of events) {
      if (kind === 'aps_accepted_awaiting_publication') deferred.add(record.doi);
    }
    for (const doi of releaseDecisions(input).keys()) assessed.add(doi);
  }
  const awaitingPublication = [...deferred].filter(doi => !assessed.has(doi)).sort();
  assert.deepEqual(data.latest_update.aps_accepted_awaiting_publication_dois ?? [], awaitingPublication);
  for (const doi of awaitingPublication) assert.ok(!data.papers.some(p => p.doi === doi));
  const relatedTransition=historical.find(p=>p.doi==='10.1103/qnhv-yp69');
  assert.equal(relatedTransition.publication_status,'published');
  assert.equal(relatedTransition.published_date,'2026-11-05');
  assert.equal(relatedTransition.scope_class,'transferable_application');
  assert.equal(relatedTransition.scope_exception,true);
  assert.equal(relatedTransition.entry_kind,'editorial_related_reading');
  assert.equal(relatedTransition.editorial_support_sha256,'c1dec22fd3e2d236d115634dff9e4e07b4add214b35f27349df57ba6d27d774c');
  for (const [doi, acceptedDate] of [['10.1103/2bvb-fnrb','2026-10-30'],['10.1103/lv5x-mvvh','2026-11-02']]) {
    const paper=historical.find(p=>p.doi===doi);
    assert.equal(paper.publication_status,'published');
    assert.equal(paper.accepted_date,acceptedDate);
    assert.equal(paper.published_date,'2026-11-18');
    assert.equal(paper.publication_transition.source_run,'reports/runs/2026-11-18-to-19-01');
  }
  const newTransition=historical.find(p=>p.doi==='10.1103/y353-z8sb');
  assert.equal(newTransition.publication_status,'published');
  assert.equal(newTransition.publication_transition.source_run,'reports/runs/2026-10-30-to-31-02');
  assert.equal(newTransition.published_date,'2026-10-30');
  // Earlier transitions remain part of collection history alongside today's update.
  for (const doi of ['10.1103/996v-4djr','10.1103/9y9m-q7qj','10.1103/c9vq-tclt','10.1103/nl4b-7sfq']) {
    const paper=historical.find(p=>p.doi===doi);
    assert.equal(paper.publication_status,'published');
    assert.equal(paper.published_date,'2026-10-16');
    assert.equal(paper.publication_transition.kind,'accepted_to_published');
    assert.ok(paper.accepted_date<=paper.published_date);
  }
});

test('publication transitions show bilingual history and count separately from additions', async () => {
  const {context,node,data}=setup();
  const snapshot=JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  const transitioned=snapshot.papers.find(p=>p.publication_transition);
  data.papers[0]={...data.papers[0],...transitioned};
  data.latest_update={newly_included_count:2,accepted_to_published_count:1};
  await ready();
  const texts=n=>[n.textContent,...n.children.flatMap(texts)].join(' ');
  assert.match(texts(node('#paper-list')),/Previously listed here as an accepted manuscript/);
  assert.match(texts(node('#paper-list')),new RegExp(transitioned.accepted_date));
  assert.match(texts(node('#paper-list')),/Published · previously accepted/);
  const featured=vm.runInContext('featureCard(state.papers.find(p=>p.publication_transition))',context);
  assert.match(texts(featured),/Published · previously accepted/);
  assert.match(node('#update-summary').textContent,/2 newly added · 1 accepted manuscripts now published/);
  node('#language-toggle').events.click();
  assert.match(texts(node('#paper-list')),/此前以接收稿收录/);
  assert.match(texts(node('#paper-list')),/接收稿已正式发表/);
  assert.match(node('#update-summary').textContent,/新增 2 篇 · 接收转正式发表 1 篇/);
});

test('a same-day daily pick stays current alongside a separate historical backfill', async () => {
  const {node,data}=setup();
  data.latest_update={kind:'historical_backfill',reviewed_at:'2026-09-30T04:00:00Z',
    newly_included_count:1,newly_included_dois:[data.papers[12].doi],
    accepted_to_published_count:0,accepted_to_published_dois:[]};
  const pick=JSON.parse(reportText('site/data/papers.json')).daily_suggestions[0];
  data.daily_suggestions=[{...pick,doi:data.papers[0].doi,selection:'new_in_update',recommended_on:data.window_end}];
  await ready();
  const text = n => [n.textContent,...n.children.map(text)].join(' ');
  assert.equal(node('#suggestion-title').textContent,'Today’s reading pick');
  assert.match(text(node('#suggestion-content')),/Added in today’s daily update/);
  node('#language-toggle').events.click();
  assert.equal(node('#suggestion-title').textContent,'今日荐读');
  assert.match(text(node('#suggestion-content')),/今日常规更新收录/);
  assert.equal(node('#collection-update-counts').textContent,'历史补收 1 篇');
});

test('historical additions use the full date range and retain the last eligible recommendation date', async () => {
  const {context,node,data}=setup();
  data.latest_update={kind:'historical_backfill', reviewed_at:'2026-09-29T17:00:00Z',
    newly_included_count:1,newly_included_dois:[data.papers[12].doi],
    accepted_to_published_count:0,accepted_to_published_dois:[]};
  const picks=JSON.parse(reportText('site/data/papers.json')).daily_suggestions;
  data.daily_suggestions=[{...picks[0],selection:'new_in_update',recommended_on:'2026-09-29',
    audience:{en:'For researchers',zh:'适合网络研究者'},doi:data.papers[0].doi}];
  await ready();
  assert.equal(node('#suggestion-title').textContent,'Latest reading pick');
  const text = n => [n.textContent,...n.children.map(text)].join(' ');
  assert.match(text(node('#suggestion-content')),/Previous reading pick/);
  assert.doesNotMatch(text(node('#suggestion-content')),/For: For|Newly added in this update/);
  assert.match(node('#suggestion-date').textContent,/2026-09-29/);
  assert.match(node('#collection-update-counts').textContent,/earlier dates/);
  node('#language-toggle').events.click();
  assert.equal(node('#collection-update-counts').textContent,'历史补收 1 篇');
  assert.equal(node('#suggestion-title').textContent,'最近荐读');
  assert.match(text(node('#suggestion-content')),/往期荐读/);
  assert.doesNotMatch(text(node('#suggestion-content')),/适合读者：适合|本轮新收录/);
  node('#read-update').events.click();
  assert.equal(node('#result-count').textContent,'1 篇文献');
  assert.equal(vm.runInContext('state.days',context),0);
});

test('this update filters by audited DOI membership, includes older papers and preserves intersections', async () => {
  const {context,node,data}=setup();
  data.latest_update={reviewed_at:'2026-10-06T17:30:00+00:00',newly_included_count:2,
    newly_included_dois:[data.papers[0].doi,data.papers[12].doi],accepted_to_published_count:1,
    accepted_to_published_dois:[data.papers[11].doi]};
  await ready();
  assert.match(node('#collection-update-title').textContent,/2026-10-07/);
  assert.equal(node('#collection-update').hidden,false);
  node('#period').events.change({target:{value:'7'}});
  node('#search').events.input({target:{value:'no match'}});
  node('#read-update').events.click();
  assert.equal(node('#period').value,'update');
  assert.equal(node('#search').value,'');
  assert.equal(node('#result-count').textContent,'3 papers');
  assert.equal(node('#latest-title').textContent,'This update’s papers');
  const texts=n=>[n.textContent,...n.children.flatMap(texts)].join(' ');
  const results=texts(node('#paper-list'));
  assert.match(results,/Synthetic test 12/);
  assert.match(results,/Synthetic test 11/);
  assert.doesNotMatch(results,/Synthetic test 1\b/);
  assert.equal(node('#back-all').hidden,false);
  assert.match(node('#period-update').textContent,/10-07/);
  assert.equal(node('#paper-list').children.filter(n=>texts(n).includes('SPOTLIGHT')).length,1);
  node('#journal').events.change({target:{value:'PNAS'}});
  assert.match(node('#result-count').textContent,/^1 paper/);
  node('#language-toggle').events.click();
  assert.equal(node('#latest-title').textContent,'本次更新文献');
  assert.match(node('#collection-update-counts').textContent,/新增收录 2 篇 · 接收转正式发表 1 篇/);
  assert.match(node('#period-update').textContent,/本次更新 · 10-07/);
  assert.match(node('#date-cutoff').textContent,/本轮收录 · 2026-10-07/);
  node('#back-all').events.click();
  assert.equal(node('#result-count').textContent,'35 篇文献');
  assert.equal(node('#period').value,'0');
  node('#period').events.change({target:{value:'update'}});
  assert.equal(node('#result-count').textContent,'3 篇文献');
  node('#period').events.change({target:{value:'0'}});
  assert.equal(node('#result-count').textContent,'35 篇文献');
  node('#read-update').events.click();
  node('#featured-all').events.click();
  assert.equal(vm.runInContext('state.updatesOnly',context),false);
  assert.match(node('#result-count').textContent,/^8 篇文献/);
});

test('empty updates display the actual review date; incomplete or inconsistent membership has no entry button', async () => {
  const {context,node,data}=setup();
  data.latest_update={reviewed_at:'2026-10-07T01:00:00Z',newly_included_count:0,
    newly_included_dois:[],accepted_to_published_count:0,accepted_to_published_dois:[]};
  await ready();
  assert.equal(node('#collection-update').hidden,false);
  assert.equal(node('#read-update').disabled,true);
  assert.match(node('#read-update').textContent,/No new papers/);
  assert.equal(node('#period-update').disabled,false);
  node('#period').events.change({target:{value:'update'}});
  assert.equal(node('#result-count').textContent,'0 papers');
  data.latest_update.newly_included_count=1;
  vm.runInContext('renderSnapshot()',context);
  assert.equal(node('#collection-update').hidden,true);
  assert.equal(node('#period-update').disabled,true);
  data.latest_update.newly_included_dois=['10.1234/not-in-collection'];
  vm.runInContext('renderSnapshot()',context);
  assert.equal(node('#collection-update').hidden,true);
});

test('explicit editorial revision adds six and preserves three exclusions with bound source views', () => {
  const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  const historical=historicalAssessments(data);
  const included=['10.1073/pnas.2620995123','10.1103/mnvf-tq6g','10.1103/m6s5-r1cq','10.1073/pnas.2601203123','10.1038/s41467-026-77850-0','10.1103/vxkg-41kp'];
  for(const doi of included) {
    const p=historical.find(p=>p.doi===doi);
    assert.ok(p);
    if (doi==='10.1103/m6s5-r1cq') {
      assert.equal(p.scope_authority,'assistant_abstract_screening');
      assert.equal(p.publication_status,'published');
      assert.equal(p.publication_transition.source_run,'reports/runs/2026-10-15-to-16-01');
    } else assert.ok(p.scope_authority==='human user in current conversation' && p.editorial_support_sha256);
  }
  for(const doi of ['10.1103/xsg5-cb6l','10.1103/g76v-wxz7','10.1103/twww-yj1y']) assert.ok(!data.papers.some(p=>p.doi===doi));
  const updatedRelated=historical.find(p=>p.doi==='10.1103/vxkg-41kp');
  assert.equal(updatedRelated.publication_status,'published');
  assert.equal(updatedRelated.published_date,'2026-11-02');
  assert.equal(updatedRelated.publication_transition.source_run,'reports/runs/2026-11-02-to-03-01');
  const revisions=data.run_inputs.flatMap(i=>i.assessment_sources?.revisions || [])
    .filter(r=>r.mode==='explicit_revision' && r.source.run==='reports/reviews/2026-10-05-editorial-revision-01');
  assert.equal(revisions.length,2);
  assert.equal(revisions.flatMap(i=>i.targets).length,9);
  assert.equal(updatedRelated.entry_kind,'editorial_related_reading');
});

test('December 24 withdrawals leave the original selection and its reading evidence intact', () => {
  const data=JSON.parse(reportText('site/data/papers.json'));
  const input=data.run_inputs.find(i=>i.run==='reports/runs/2026-12-23-to-24-01');
  const stage=input.assessment_sources.revisions.find(r=>r.source.run==='reports/reviews/2026-12-24-editorial-revision-01');
  assert.equal(stage.mode,'explicit_revision');
  const removed=['10.1038/s41467-026-79766-1','10.1073/pnas.2619915123'];
  assert.deepEqual(stage.targets.map(t=>t.doi).sort(),removed);
  const decisions=releaseDecisions(input);
  for (const doi of removed) assert.equal(decisions.get(doi).category,'excluded');
  const pick=JSON.parse(reportText('config/daily-suggestions.json')).entries.find(s=>s.recommended_on==='2026-12-24');
  assert.equal(pick.doi,'10.1073/pnas.2612026123');
  assert.ok(laterRemovals.has(pick.doi));
  assert.ok(!data.daily_suggestions.some(s=>s.doi===pick.doi));
  assert.equal(pick.publication_sha256,stage.previous_publication_sha256);
  assert.equal(pick.input_sha256,decisions.get(pick.doi).input_sha256);
  if (data.latest_update.run===input.run) {
    assert.deepEqual(data.latest_update.newly_included_dois,[pick.doi]);
    assert.ok(data.papers.every(p=>!removed.includes(p.doi)));
  }
});

test('details preserve all authors and use the paper link instead of evidence APIs', async () => {
  const {context}=setup(); await ready();
  const card=vm.runInContext('paperCard({...state.papers[0], authors:["One", "Two", "Three", "Four", "Five"], author_metadata_status:"available", author_source_url:"https://example.org/authors"})',context);
  assert.equal(card.children[2].textContent,'One · Two · Three · Four · et al.');
  const details=card.children.at(-1);
  assert.ok(details.children.some(n=>n.textContent==='All authors: One · Two · Three · Four · Five'));
  const links=details.children.filter(n=>n.tagName==='a');
  assert.deepEqual(links.map(n=>n.href), ['https://doi.org/10.1234/test']);
  assert.equal(links[0].textContent,'Publisher page ↗');
  const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  for (const paper of data.papers) {
    const rendered=vm.runInContext(`paperCard(${JSON.stringify(paper)})`,context);
    const detailLinks=rendered.children.at(-1).children.filter(n=>n.tagName==='a');
    assert.deepEqual(detailLinks.map(n=>n.href),[paper.url]);
    assert.ok(paper.metadata_url && paper.evidence_url && paper.author_source_url);
  }
});

test('commentary review and abstract excerpt are distinguished in both languages', async () => {
  const {context,node}=setup(); await ready();
  for (const [kind,pattern] of [['online_short_comment',/no-abstract scientific commentary/],['abstract_excerpt',/Abstract excerpt; the full article was not reviewed/]]) {
    const card=vm.runInContext(`paperCard({...state.papers[0],review_evidence_kind:${JSON.stringify(kind)},article_type:"Commentary"})`,context);
    assert.ok(card.children.at(-1).children.some(n=>pattern.test(n.textContent)));
  }
  node('#language-toggle').events.click();
  const card=vm.runInContext('paperCard({...state.papers[0],review_evidence_kind:"online_short_comment",article_type:"Commentary"})',context);
  assert.ok(card.children.at(-1).children.some(n=>/在线审读的无摘要科学评论正文/.test(n.textContent)));
  const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  const comment=historicalAssessments(data).find(p=>p.doi==='10.1073/pnas.2622915123');
  assert.equal(comment.material_sha256,null);
  assert.equal(comment.review_evidence_kind,'online_short_comment');
  assert.ok(comment.review_evidence_sha256 && comment.assessment_sha256);
  assert.equal(data.screening_counts.review,0);
  assert.equal(data.screening_counts.deferred_unassessed,0);
});


test('identical spotlight scope is hidden and all-papers action does not create a redundant filter', async () => {
  const {node,data,context}=setup();
  data.papers.forEach(p=>p.featured=p.journal_short);
  await ready();
  assert.equal(node('#scope-control').hidden,true);
  node('#featured-all').events.click();
  assert.equal(vm.runInContext('state.scope',context),'all');
  assert.equal(node('#back-all').hidden,true);
  assert.match(node('#result-count').textContent,/^35 papers$/);
  node('#language-toggle').events.click();
  assert.equal(node('#scope-control').hidden,true);
  assert.match(node('#result-count').textContent,/^35 篇文献$/);
  const mixed=setup(); await ready();
  assert.equal(mixed.node('#scope-control').hidden,false);
});

test('zero pending notice is hidden but failures and real pending records remain visible', async () => {
  const valid=setup(); await ready(); assert.equal(valid.node('#status').hidden,true);
  const pending=setup(); pending.data.screening_counts.review=2; await ready();
  assert.equal(pending.node('#status').hidden,false);
  assert.match(pending.node('#status').textContent,/2 candidates/);
  const failed=setup(2); await ready(); assert.equal(failed.node('#status').hidden,false);
});

test('ordinary inferred research has no subtype badge while verified reviews are marked', async () => {
  const {context,node}=setup(); await ready();
  assert.equal(vm.runInContext('articleBadge({article_type:null})',context),null);
  assert.equal(vm.runInContext('articleBadge({article_type:"Article"})',context),null);
  assert.equal(vm.runInContext('articleBadge({article_type:"Review Article"}).textContent',context),'Review');
  node('#language-toggle').events.click();
  assert.equal(vm.runInContext('articleBadge({article_type:"Review Article"}).textContent',context),'综述');
  const data=JSON.parse(fs.readFileSync(path.join(__dirname,'../site/data/papers.json'),'utf8'));
  const review=historicalAssessments(data).find(p=>p.doi==='10.1063/5.0348359');
  assert.equal(review.article_type,'Review Article');
  assert.match(topics.papers[review.doi].note_en,/scoping review/);
  const matrixDoi='10.1038/s41559-026-03188-x';
  assert.ok(!data.papers.some(p=>p.doi===matrixDoi));
  const matrixReview=JSON.parse(reportText('site/data/screening-report.json'))
    .archived_assessments.find(p=>p.doi===matrixDoi);
  assert.equal(matrixReview.article_type,'Review Article');
  assert.equal(matrixReview.selection_cutoff,'2026-12-24');
});
