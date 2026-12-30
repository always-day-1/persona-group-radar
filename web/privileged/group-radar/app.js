import { act, ago, followTheme, h, icon, notice, onChange, query } from './lib.js';
import { renderCard, renderFold, renderLine } from './cards.js';
import { renderPrompts } from './prompts.js';
import { mountSettings, openSettings, refreshSettings, showTab } from './settings.js';

const app = document.getElementById('app');
const bar = document.getElementById('bar');
const groupsBox = document.getElementById('groups');
const board = document.getElementById('board');
const TABS = [['home', '速览'], ['groups', '群聊']];
const REST_SHOWN = 4; // 速览里每个群先列几个，和右侧栏一致
const HEALTH = { ok: '会话正常', running: '正在整理', queued: '排队中', idle: '等待新消息', warn: '上次没成功', error: '需要处理', paused: '已暂停' };
const busy = g => g.health === 'running' || g.health === 'queued';
// 触屏设备（手机、平板，横竖屏都算）没有右侧栏，打开就是内容；电脑上打开是大按钮加设置，内容点按钮看，或者挂到右侧栏。
// 不能看宽度：右侧栏一打开，电脑上这一页也会变得和手机一样窄。
const touch = matchMedia('(pointer: coarse)').matches;
const wide = matchMedia('(min-width: 761px)');

const state = {
  reading: touch, tab: 'home', overview: null, digest: null, drafts: new Map(),
  chat: '', board: null, stamp: '', since: 0, target: '', marked: '', from: '', manage: false, removing: '',
  tags: new Set(), watchOnly: false, text: '', sort: 'value',
  open: new Set(), sources: new Map(),
};

const group = () => (state.tab === 'groups' ? state.overview?.groups.find(g => g.id === state.chat) : undefined);
const now = () => state.overview?.now ?? Date.now() / 1000;
const show = (...parts) => board.replaceChildren(...parts.flat(3).filter(Boolean));

const ctx = {
  state, now,
  toggle(key) {
    if (!state.open.delete(key)) state.open.add(key);
    draw();
  },
  // 必须在点击里直接调用：宿主一次点击只放行一个动作。
  run(name, params) {
    return act(name, params).then(ok => {
      stale();
      return ok;
    });
  },
  // 从速览跳到某个群里的那张卡片
  openTopic(chat, topic) {
    state.target = topic;
    state.chat = ''; // 重新取一遍：手上的旧列表可能还没有它，也可能被筛选挡住
    openGroup(chat);
  },
  openSource(topic) {
    ctx.toggle(`src:${topic}`);
    if (state.open.has(`src:${topic}`) && !state.sources.has(topic)) ctx.loadSource(topic);
  },
  async loadSource(topic, more = false) {
    const old = state.sources.get(topic);
    try {
      const out = await query('messages', { topic, offset: more ? old.messages.length : 0 });
      state.sources.set(topic, { total: out.total, messages: more ? [...old.messages, ...out.messages] : out.messages });
    } catch {
      state.sources.set(topic, { failed: true });
    }
    draw();
  },
};

// 读取
let loading = null;
let again = false;
async function load() {
  if (loading) {
    again = true;
    return loading;
  }
  loading = (async () => {
    try {
      state.overview = await query('overview');
      if (state.chat && !state.overview.groups.some(g => g.id === state.chat)) {
        reset('');
        app.dataset.screen = 'list';
      }
      // 宽屏左右两栏，右边先放第一个群。只是摆出来，不算看过
      if (state.tab === 'groups' && !state.chat && wide.matches && state.overview.groups.length) {
        reset(state.overview.groups[0].id);
        state.since = state.overview.groups[0].seen_at;
      }
      const g = group();
      if (state.tab === 'home') state.digest = await query('digest');
      else if (g) {
        const stamp = `${g.id}/${g.updated_at}`;
        if (state.board === null || stamp !== state.stamp) {
          const out = await query('topics', { chat: g.id, since: state.since });
          if (out.chat === state.chat) {
            state.board = out;
            state.stamp = stamp;
            state.sources.clear();
            for (const id of state.open) if (id.startsWith('src:')) ctx.loadSource(id.slice(4));
          }
        }
      }
      render();
    } catch {
      if (!state.overview) show(empty('没有加载出来', '请确认插件正在运行，然后重新打开这个页面。'));
    }
  })();
  await loading;
  loading = null;
  if (again) {
    again = false;
    await load();
  }
}

// 改过东西之后重新取数
function stale() {
  state.stamp = '';
  load();
}

function schedule() {
  setTimeout(async () => {
    if (!document.hidden) await load();
    schedule();
  }, state.overview?.groups.some(busy) ? 4000 : 20000);
}

function reset(id) {
  Object.assign(state, { chat: id, board: null, stamp: '', text: '', watchOnly: false, removing: '', marked: '' });
  state.tags.clear();
  state.open.clear();
  board.scrollTop = 0;
}

function go(tab) {
  if (tab !== state.tab || !state.reading) {
    Object.assign(state, { tab, reading: true });
    board.scrollTop = 0;
  }
  Object.assign(state, { manage: false, removing: '', from: '', marked: '' });
  app.dataset.screen = 'list';
  render();
  load();
}

function openGroup(id) {
  const g = state.overview.groups.find(x => x.id === id);
  if (state.tab !== 'groups') state.from = state.tab;
  Object.assign(state, { tab: 'groups', manage: false });
  app.dataset.screen = 'board';
  if (id !== state.chat) reset(id);
  if (g) {
    state.since = g.seen_at;
    if (g.fresh) act('mark_seen', { chat: id, before: now() });
  }
  render();
  load();
}

const brand = () => h('div.brand', null, h('h1', null, '认知空间'), h('p.slogan', null, '亲自水群，亲自回复'));

// 只有 Persona 自己的那个图标能打开右侧栏，插件里的按钮打不开，所以用箭头指过去。箭头的位置对着图标，见 styles.css
const dock = () => !touch && !state.overview.panel && h('p.dock', null, h('span', null, '点上面的'), icon('sidebar'), h('span', null, '挂到右边'), h('span.dock-arrow', null, icon('arrow')));

// 顶栏：名字、标语、标签页、设置
function renderBar() {
  const fresh = state.overview.groups.some(g => g.fresh > 0);
  bar.replaceChildren(...[
    brand(), dock(),
    h('div.bar-row', null,
      h('nav.main-tabs.segments', { 'aria-label': '标签页' }, TABS.map(([id, label]) => h('button', {
        'aria-pressed': String(id === state.tab), 'data-dot': id === 'home' && fresh, onclick: () => go(id),
      }, label))),
      h(touch ? 'button.ghost.open-settings' : 'button.quiet.open-settings', { onclick: () => settings('groups'), 'aria-label': '设置', title: '设置' }, icon('settings'), touch ? '' : '设置'))].filter(Boolean));
}

const paceRisk = onclick => (state.overview.fast > 0
  ? h('button.risk', { onclick }, icon('warn'), h('span', null, `${state.overview.fast} 个群刷新间隔低于 5 分钟，账号有被风控甚至封号的风险。点这里改回来`)) : '');

// 群聊：左侧列表
function renderGroups() {
  const { groups } = state.overview;
  const facts = g => h('span.group-facts', null,
    h('span', null, `${g.topics} 个话题`),
    g.hits > 0 && h('span.hits', { title: `关注人出现在 ${g.hits} 个话题里` }, icon('star'), String(g.hits)),
    h('span', null, busy(g) ? HEALTH[g.health] : g.enabled ? ago(g.updated_at, now()) : '已暂停'));
  const row = g => [
    h('button.group-open', { onclick: () => openGroup(g.id), 'aria-current': g.id === state.chat ? 'true' : null },
      h('span.dot', { title: HEALTH[g.health] }),
      h('span.group-name', null, g.name),
      g.fresh > 0 && h('span.count', { title: `${g.fresh} 个话题有新变化` }, String(g.fresh)),
      facts(g)),
    h('button.ghost.group-refresh', { onclick: () => refresh(g.id), disabled: busy(g), 'aria-label': `刷新 ${g.name}`, title: '立即刷新' }, icon('refresh'))];
  const manage = g => h('div.group-manage', null,
    h('p.group-name', null, g.name),
    state.removing === g.id ? renderRemove(g) : h('div.manage-actions', null,
      h('button.quiet', { onclick: () => ctx.run('toggle_group', { chat: g.id }) }, g.enabled ? '暂停' : '恢复'),
      h('button.quiet', { onclick: () => settings('groups', g.id) }, '设置'),
      h('button.quiet.danger-text', { onclick: () => askRemove(g.id), 'aria-label': `删除 ${g.name}` }, icon('trash'), '删除')));
  groupsBox.replaceChildren(
    h('div.list-head', null, h('span', null, `监控 ${groups.length} 个群`),
      h('button.quiet', { 'aria-pressed': String(state.manage), onclick: () => { Object.assign(state, { manage: !state.manage, removing: '' }); render(); } }, state.manage ? '完成' : '管理')),
    state.manage ? '' : paceRisk(() => settings('run')),
    h('ul.group-list', null, groups.map(g => h('li.group', { 'data-current': !state.manage && g.id === state.chat, 'data-health': g.health }, state.manage ? manage(g) : row(g)))),
    h('button.add-group', { onclick: () => settings('groups') }, icon('plus'), '添加群'));
}

// 删群：先在页面里写清楚删的是哪个、会没掉什么，点了之后 Persona 还会再问一次
function askRemove(id) {
  state.removing = id;
  render();
}

function renderRemove(g) {
  return h('section.remove', { 'aria-label': `删除 ${g.name}` },
    h('p', null, h('strong', null, `删除「${g.name}」？`), '它的话题记录会清掉，不能恢复。飞书里的群不受影响。'),
    h('div.remove-actions', null,
      h('button.primary.danger-fill', { onclick: () => ctx.run('remove_group', { chat: g.id }).then(ok => { if (ok) state.removing = ''; }) }, '删除'),
      h('button.quiet', { onclick: () => askRemove('') }, '取消'),
      g.enabled && h('button.quiet', { onclick: () => { state.removing = ''; ctx.run('toggle_group', { chat: g.id }); } }, '先暂停，不删')));
}

function refresh(id) {
  act('refresh', { chat: id }).then(ok => ok && setTimeout(load, 300));
}

function empty(title, text, ...actions) {
  return h('section.empty', null, h('h2', null, title), h('p', null, text), actions);
}

const latest = () => Math.max(0, ...state.overview.groups.map(g => g.updated_at));
const failed = () => state.overview.groups.filter(g => g.health === 'error' || g.health === 'warn').length;

// 速览：上面是重要的，下面按群列其他话题，一行一个
function renderHome() {
  const d = state.digest;
  if (!d) return [h('p.source-note', null, '正在读取…')];
  const bad = failed();
  const trouble = bad > 0 && h('p.sub.bad', null, `${bad} 个群上次没整理成功，点进群里看原因`);
  if (!d.changes.length) return [trouble, empty('没有新的要看', latest() ? `上次整理是${ago(latest(), now())}，有新的会自动出现。` : '第一次整理完就会出现，通常要一两分钟。')];
  const rest = new Map();
  for (const t of d.changes) if (!t.top) rest.set(t.chat, [...(rest.get(t.chat) || []), t]);
  const part = ([chat, list]) => {
    const all = state.open.has(`grp:${chat}`);
    return h('section.part', null,
      h('h2', null, list[0].chat_name),
      h('ul.lines', null, (all ? list : list.slice(0, REST_SHOWN)).map(t => renderLine(ctx, t, false)),
        list.length > REST_SHOWN && h('li.line', null, h('button.line-head.line-all', { 'aria-expanded': String(all), onclick: () => ctx.toggle(`grp:${chat}`) }, all ? '收起' : `还有 ${list.length - REST_SHOWN} 个`, icon(all ? 'up' : 'down')))));
  };
  return [h('div.home', null,
    trouble,
    h('section.part.top', null, h('h2', null, '🔥 重要'), h('ul.lines', null, d.changes.filter(t => t.top).map(t => renderLine(ctx, t, true)))),
    [...rest].map(part),
    h('div.home-foot', null,
      h('button.primary', { onclick: () => ctx.run('mark_seen', { before: d.now }) }, icon('check'), '都看完了'),
      d.folded > 0 && h('span.hint', null, `另有 ${d.folded} 个闲聊，收在各群最下面`)))];
}

// 单个群
function renderHead(g) {
  const s = g.session;
  const facts = s ? `第 ${s.turns}/${s.roll_turns} 轮` : '有新消息时自动新建';
  const took = s && g.last_ms ? `上次用时 ${Math.max(1, Math.round(g.last_ms / 1000))} 秒` : '';
  const back = () => { if (state.from) go(state.from); else app.dataset.screen = 'list'; };
  return h('header.board-head', null,
    h('button.ghost.back', { onclick: back, 'aria-label': '返回' }, icon('back')),
    h('div.board-title', null,
      h('h2', null, g.name),
      h('button.session', { 'data-health': g.health, onclick: () => settings('groups', g.id), title: '查看会话详情' },
        h('span.dot'), h('span', null, HEALTH[g.health]), h('span.session-facts', null, facts), took && h('span.session-facts.took', null, took))),
    h('button.ghost.remove-group', { onclick: () => askRemove(state.removing ? '' : g.id), 'aria-label': `删除 ${g.name}`, title: '删除这个群' }, icon('trash')),
    h('button.primary', { onclick: () => refresh(g.id), disabled: busy(g) }, icon('refresh'), h('span', null, g.health === 'running' ? '整理中' : g.health === 'queued' ? '排队中' : '刷新')));
}

function renderError(g) {
  const wait = Math.max(0, Math.ceil((g.next_at - now()) / 60));
  return h('section.alert', null,
    h('p', null, h('strong', null, '上次刷新没成功。'), `${g.error.replace(/。?$/, '。')}现有话题没有受影响，${wait ? `约 ${wait} 分钟后自动重试。` : '马上会自动重试。'}`),
    h('div.alert-actions', null,
      h('button.quiet', { onclick: () => refresh(g.id) }, '现在重试'),
      h('button.quiet', { onclick: () => ctx.run('reset_session', { chat: g.id }) }, '重置会话')));
}

function renderFilters() {
  const topics = state.board?.topics || [];
  const count = id => topics.filter(t => t.tags.includes(id)).length;
  const watched = topics.filter(t => t.watch.length).length;
  const search = h('input', {
    type: 'search', placeholder: '搜索话题、要点、人名', 'aria-label': '搜索话题', value: state.text,
    oninput: e => { state.text = e.target.value; renderTopics(); },
  });
  const chip = (label, n, on, onclick, color) => h('button.chip', { 'aria-pressed': String(on), 'data-color': color, onclick }, label, h('span.n', null, String(n)));
  const rerender = () => { filters.replaceWith(filters = renderFilters()); renderTopics(); };
  let filters = h('div.filters', null,
    h('div.filter-row', null,
      h('label.search', null, icon('search'), search),
      h('button.chip.watch-toggle', { 'aria-pressed': String(state.watchOnly), onclick: () => { state.watchOnly = !state.watchOnly; rerender(); } }, icon('star'), '只看关注人', h('span.n', null, String(watched))),
      h('div.segments', { role: 'group', 'aria-label': '排序' },
        [['value', '重要'], ['recent', '最新'], ['heat', '最热']].map(([k, label]) => h('button', { 'aria-pressed': String(state.sort === k), onclick: () => { state.sort = k; rerender(); } }, label)))),
    h('div.filter-tags', { role: 'group', 'aria-label': '按标签筛选' },
      chip('全部', topics.length, state.tags.size === 0, () => { state.tags.clear(); rerender(); }),
      state.overview.tags.map(t => chip(t.name, count(t.id), state.tags.has(t.id), () => {
        if (!state.tags.delete(t.id)) state.tags.add(t.id);
        rerender();
      }, t.color))));
  return filters;
}

const filtering = () => state.tags.size > 0 || state.watchOnly || state.text.trim() !== '';

function visible() {
  const text = state.text.trim().toLowerCase();
  const hay = t => [t.title, t.conclusion, t.matter, ...t.points, ...t.people.map(p => p.name), ...t.links.map(l => l.title + l.url),
    ...t.watch.flatMap(w => [w.name, w.did, ...w.points])].join('\n').toLowerCase();
  const rank = { value: t => (t.level === 'must' ? 0 : 1), recent: () => 0, heat: t => -t.heat }[state.sort];
  return state.board.topics
    .filter(t => !state.tags.size || t.tags.some(x => state.tags.has(x)))
    .filter(t => !state.watchOnly || t.watch.length)
    .filter(t => !text || hay(t).includes(text))
    .sort((a, b) => rank(a) - rank(b) || b.last_at - a.last_at);
}

const cardOf = topic => [...board.querySelectorAll('.card')].find(c => c.dataset.topic === topic);

function renderTopics() {
  const list = board.querySelector('.topics');
  if (!list) return;
  if (state.board === null) {
    list.replaceChildren(h('p.source-note', null, '正在读取话题…'));
    return;
  }
  const { topics } = state.board;
  const picked = filtering();
  const shown = visible();
  const main = picked ? shown : shown.filter(t => t.level !== 'noise');
  let body = main.map(t => renderCard(ctx, t));
  if (!main.length) {
    if (picked) body = [empty('没有符合条件的话题', '换个标签或关键词试试。', h('button.primary', { onclick: clearFilters }, '清除筛选'))];
    else if (topics.length) body = [empty('最近只有闲聊', '没有对你有用的新信息。')];
    else if (busy(group())) body = [empty('正在整理第一批消息', '通常要半分钟左右，整理完会自动出现在这里。')];
    else body = [empty('最近还没有话题', `只显示 ${state.overview.active_hours} 小时内活跃的话题。群里有新消息后会自动整理。`)];
  }
  list.replaceChildren(...body, picked ? '' : renderFold(ctx, shown.filter(t => t.level === 'noise')));
  if (state.target) {
    const card = cardOf(state.target);
    if (card) requestAnimationFrame(() => cardOf(card.dataset.topic)?.scrollIntoView({ block: 'center' }));
    else notice('这个话题已经不在列表里了');
    Object.assign(state, { marked: card ? state.target : '', target: '' });
  }
  // 自动刷新会重画卡片，高亮要跟着补上，直到离开这个群
  const marked = state.marked && cardOf(state.marked);
  if (marked) marked.dataset.target = '';
}

function clearFilters() {
  Object.assign(state, { text: '', watchOnly: false });
  state.tags.clear();
  render();
}

function draw() {
  if (group()) renderTopics();
  else render();
}

// 电脑上的主页面：超大按钮，下面是设置。右侧栏开着时内容已经在旁边了，按钮收成一条概况
let head = null;
let wanted = ['groups', undefined];
function renderSetup() {
  const { groups, panel } = state.overview;
  const changes = state.digest?.changes ?? [];
  const must = changes.filter(t => t.level === 'must').length;
  const bad = failed();
  if (!head) {
    head = h('section.hero', { 'aria-label': '概况' });
    const box = h('div.settings.inline');
    show(head, box);
    mountSettings(box, ...wanted, settingsHost).catch(() => notice('设置没有加载出来，请稍后再试', true));
  } else refreshSettings();
  bar.replaceChildren(...[brand(), dock()].filter(Boolean));
  const fact = (n, label, hot) => h('div.fact', { 'data-hot': Boolean(hot && n) }, h('strong', null, String(n)), h('span', null, label));
  head.replaceChildren(
    panel ? h('div.fact-row', null, fact(groups.length, '个群'), fact(changes.length, '个新变化'), fact(must, '个必看', true))
      : h('button.big', { onclick: () => go('home') },
        h('span.big-emoji', null, '👀'),
        h('span.big-text', null, h('strong', null, '看群里在聊什么'),
          h('span', null, groups.length ? [`${groups.length} 个群`, changes.length ? `${changes.length} 个新变化` : '没有新的要看', must > 0 && `${must} 个必看`].filter(Boolean).join('，') : '先在下面加几个群')),
        icon('go')),
    h('p.sub', null, `${latest() ? `${ago(latest(), now())}整理过` : '还没整理过'}${panel ? '，内容已经挂在右边' : ''}`, bad > 0 && h('span.bad', null, `${bad} 个群上次没整理成功`)),
    paceRisk(() => showTab('run')));
}

function render() {
  app.dataset.tab = state.reading ? state.tab : 'setup';
  if (!state.reading) {
    renderSetup();
    return;
  }
  head = null;
  renderBar();
  renderGroups();
  const top = board.scrollTop;
  const g = group();
  if (!state.overview.groups.length) {
    show(empty('先选几个群', '从本机飞书消息里搜群名就能添加。每个群会有自己的 AI 会话，每 5 分钟整理一次新消息。',
      h('button.primary', { onclick: () => settings('groups') }, icon('plus'), '添加群')));
  } else if (state.tab === 'home') show(renderHome());
  else if (!g) show(empty('选一个群', '从左边的列表里点开。'));
  else {
    const typing = document.activeElement?.type === 'search' && board.contains(document.activeElement);
    const caret = typing ? document.activeElement.selectionStart : 0;
    show(renderHead(g), state.removing === g.id && !state.manage && renderRemove(g), g.error && renderError(g), renderFilters(), h('div.topics'));
    renderTopics();
    if (typing) {
      const input = board.querySelector('input[type=search]');
      input.focus();
      input.setSelectionRange(caret, caret);
    }
  }
  board.scrollTop = top;
}

const settingsHost = {
  changed: stale,
  toPrompt: key => { state.open.add(`pr:${key}`); state.target = key; showTab('prompts'); },
  // 正在写、还没保存的草稿记在 state.drafts，切走再回来还在
  async prompts(redraw) {
    const page = renderPrompts({ state, redraw, stale: redraw, settings: showTab }, await query('settings'));
    const card = [...page.querySelectorAll('.prompt-card')].find(c => c.dataset.key === state.target);
    state.target = '';
    if (card) requestAnimationFrame(() => card.scrollIntoView({ block: 'nearest' }));
    return page;
  },
};

// 触屏上是抽屉；电脑上回到主页面，设置就铺在那里
function settings(tab, chat) {
  if (touch) {
    openSettings(tab, chat, settingsHost).catch(() => notice('设置没有加载出来，请稍后再试', true));
    return;
  }
  wanted = [tab, chat];
  Object.assign(state, { reading: false, tab: 'home', from: '', manage: false, removing: '' });
  board.scrollTop = 0;
  render();
  load();
}

followTheme();
onChange(load);
document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
load().then(schedule);
