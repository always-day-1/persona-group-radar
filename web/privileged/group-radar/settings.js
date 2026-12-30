import { act, ago, clock, h, icon, notice, query } from './lib.js';

let dialog = document.getElementById('settings'); // 触屏上是抽屉；电脑上换成主页面里的一块
const inline = () => dialog.tagName !== 'DIALOG';
const STATE = { running: '正在整理', queued: '排队中', paused: '已暂停', warn: '上次没成功', error: '需要处理' };
const TABS = [['groups', '群聊'], ['prompts', '提示词'], ['watch', '关注人'], ['tags', '标签'], ['run', '运行']];
const whoLine = w => [w.launcher, w.model || '启动器默认模型', w.effort].filter(Boolean).join(' · ');
const COLORS = { violet: '紫', blue: '蓝', green: '绿', orange: '橙', red: '红', teal: '青', pink: '粉', gray: '灰' };

let tab = 'groups';
let openChat = null;
let removing = '';
let host = {};

// on.changed：保存之后让页面重新取数；on.toPrompt：跳到「提示词」里的某一条；on.prompts：画「提示词」
export async function openSettings(which, chat, on) {
  tab = which;
  openChat = chat ?? null;
  host = on;
  await render();
  if (!dialog.open) dialog.showModal();
  dialog.querySelector('.group-edit')?.scrollIntoView({ block: 'nearest' });
}

dialog.addEventListener('click', e => { if (e.target === dialog) dialog.close(); });

// 电脑上：设置直接铺在主页面里
export async function mountSettings(box, which, chat, on) {
  dialog = box;
  tab = which;
  openChat = chat ?? null;
  host = on;
  await render();
}

export function showTab(which) {
  tab = which;
  openChat = null;
  return render().catch(failed);
}

// 后台取到新数据时更新群的状态；正在填、正在确认删除时不动
export function refreshSettings() {
  const typing = dialog.contains(document.activeElement) || [...dialog.querySelectorAll('input[type=search]')].some(i => i.value);
  if (tab === 'groups' && !openChat && !removing && !typing) render().catch(() => {});
}

function saved(ok) {
  if (ok) {
    host.changed();
    return render();
  }
  return undefined;
}

async function render() {
  const body = await { groups: groupsTab, prompts: () => host.prompts(render), watch: watchTab, tags: tagsTab, run: runTab }[tab]();
  const top = dialog.querySelector('.settings-body')?.scrollTop ?? 0;
  dialog.replaceChildren(
    inline() ? '' : h('header.settings-head', null, h('h2', null, '设置'), h('button.ghost', { onclick: () => dialog.close(), 'aria-label': '关闭设置' }, icon('close'))),
    h('div.tabs', { role: 'tablist' }, TABS.map(([k, label]) => h('button', {
      role: 'tab', 'aria-selected': String(k === tab),
      onclick: () => { removing = ''; showTab(k); },
    }, label))),
    h('div.settings-body', null, body));
  dialog.querySelector('.settings-body').scrollTop = top;
}

const failed = () => notice('没有加载出来，请稍后再试', true);

const promptLink = (key, label) => h('button.quiet.prompt-link', { onclick: () => host.toPrompt(key) }, label, icon('go'));

function field(label, hint, control) {
  return h('label.field', null, h('span.field-label', null, label), control, hint && h('span.hint', null, hint));
}

function segments(options, value, pick) {
  const box = h('div.segments', { role: 'group' });
  const draw = () => box.replaceChildren(...options.map(([k, label]) => h('button', { 'aria-pressed': String(k === value), onclick: () => { value = k; pick(k); draw(); } }, label)));
  draw();
  return box;
}

// 刷新间隔：低于安全红线就亮红条，保存按钮跟着变红，点下去才算知道风险。输入框留空表示跟随全局
function paced(input, safe, label, save) {
  const strip = h('p.risk', { role: 'alert' }, icon('warn'), h('span', null, h('strong', null, '刷新过快或并发过高，可能导致账号被风控甚至封号。'), `建议保持 ${safe / 60} 分钟以上，低并发运行。`));
  const button = h('button.primary', { onclick: () => save(risky()) }, label);
  const risky = () => input.value !== '' && Math.round(Number(input.value) * 60) < safe;
  const update = () => {
    strip.hidden = !risky();
    button.classList.toggle('danger-fill', risky());
    button.textContent = risky() ? '知道风险，仍然保存' : label;
  };
  input.addEventListener('input', update);
  update();
  return [strip, button];
}

function toggle(on, label, onclick) {
  return h('button.switch', { role: 'switch', 'aria-checked': String(on), 'aria-label': label, onclick }, h('span'));
}

// 输入时即搜；查询是只读的，不需要点击。
function finder(placeholder, search, row) {
  const results = h('ul.results');
  let round = 0;
  let timer;
  const run = async text => {
    const mine = ++round;
    try {
      const items = await search(text);
      if (mine !== round) return;
      results.replaceChildren(...(items.length ? items.map(row) : [h('li.hint', null, '没有找到，换个词试试')]));
    } catch {
      if (mine === round) results.replaceChildren(h('li.hint', null, '暂时搜不了，请确认本机飞书消息库可以读取'));
    }
  };
  const input = h('input', {
    type: 'search', placeholder, 'aria-label': placeholder,
    oninput: e => { clearTimeout(timer); timer = setTimeout(() => run(e.target.value.trim()), 200); },
    onfocus: e => { if (!results.childElementCount) run(e.target.value.trim()); },
  });
  return h('div.finder', null, h('label.search', null, icon('search'), input), results);
}

// 关注人编辑器：先在本地改，点保存才提交。
function peopleEditor(people, chat, label, save) {
  const list = people.map(p => ({ ...p, aliases: p.aliases || [] }));
  const rows = h('ul.people-list');
  const draw = () => rows.replaceChildren(...(list.length ? list.map((p, i) => h('li', null,
    h('strong', null, p.name),
    h('input', { placeholder: '别名，用逗号隔开', 'aria-label': `${p.name} 的别名`, value: p.aliases.join('，'), oninput: e => { p.aliases = e.target.value.split(/[,，]/).map(s => s.trim()).filter(Boolean); } }),
    h('button.ghost', { 'aria-label': `移除 ${p.name}`, onclick: () => { list.splice(i, 1); draw(); } }, icon('close')))) : [h('li.hint', null, '还没有关注人')]));
  draw();
  const add = p => {
    if (!list.some(x => (p.id && x.id === p.id) || (!p.id && x.name === p.name))) list.push({ id: p.id || '', name: p.name, aliases: [] });
    draw();
  };
  return h('div.people-editor', null, rows,
    finder('搜索人名添加', async text => {
      const { people: found } = await query('search_people', { text, chat: chat || '' });
      return text && !found.some(p => p.name === text) ? [...found, { id: '', name: text, count: 0, typed: true }] : found;
    }, p => h('li', null, h('span', null, p.name, h('span.hint', null, p.typed ? ' 按名字匹配' : p.count ? ` 最近发言 ${p.count} 条` : '')), h('button.quiet', { onclick: () => add(p) }, '添加'))),
    h('div.form-actions', null, h('button.primary', { onclick: () => save(list) }, label)));
}

// 删群：先写清楚删的是哪个、会丢什么；点下去 Persona 还会再问一次
function removeBox(g) {
  const close = () => { removing = ''; };
  return h('section.remove', { 'aria-label': `删除 ${g.name}` },
    h('p', null, h('strong', null, `删除「${g.name}」？`), '它的话题记录会清掉，不能恢复。飞书里的群不受影响。'),
    h('div.remove-actions', null,
      h('button.primary.danger-fill', { onclick: () => act('remove_group', { chat: g.id }).then(ok => { if (ok) close(); return saved(ok); }) }, '删除'),
      h('button.quiet', { onclick: () => { close(); render().catch(failed); } }, '取消'),
      g.enabled && h('button.quiet', { onclick: () => { close(); act('toggle_group', { chat: g.id }).then(saved); } }, '先暂停，不删')));
}

// 群聊
async function groupsTab() {
  const { groups, now } = await query('overview');
  const detail = openChat && groups.some(g => g.id === openChat) ? await groupEditor(openChat, now) : null;
  return [
    h('section', null, h('h3', null, '添加群'), h('p.hint', null, '在本机已同步的飞书群里搜，只读取，不会标已读。'),
      finder('搜索群名', async text => (await query('search_chats', { text })).chats, c => h('li', null, h('span', null, c.name),
        c.added ? h('span.hint', null, '已添加') : h('button.quiet', { onclick: () => act('add_group', { chat: c.id }).then(saved) }, '添加')))),
    h('section', null, h('h3', null, `正在监控的群（${groups.length}）`),
      groups.length ? h('ul.rows', null, groups.map(g => h('li.row-group', null,
        h('div.row', null,
          toggle(g.enabled, `监控 ${g.name}`, () => act('toggle_group', { chat: g.id }).then(saved)),
          h('span.row-name', null, g.name, inline() && h('span.hint.row-state', { 'data-bad': Boolean(g.error) }, STATE[g.health] || (g.updated_at ? `${ago(g.updated_at, now)}整理过` : '等待新消息'))),
          h('button.quiet', { 'aria-expanded': String(g.id === openChat), onclick: () => { openChat = openChat === g.id ? null : g.id; render().catch(failed); } }, g.id === openChat ? '收起' : '设置'),
          inline() && h('button.quiet.danger-text', { onclick: () => { removing = g.id; render().catch(failed); }, 'aria-label': `删除 ${g.name}` }, icon('trash'), '删除')),
        inline() && g.error && h('p.hint.row-error', null, g.error),
        removing === g.id && removeBox(g),
        g.id === openChat && detail))) : h('p.hint', null, '还没有群。')),
  ];
}

async function groupEditor(id, now) {
  const g = await query('group', { chat: id });
  const interval = h('input', { type: 'number', min: 1, inputmode: 'numeric', placeholder: '跟随全局', value: g.interval_s ? g.interval_s / 60 : '' });
  const turns = h('input', { type: 'number', inputmode: 'numeric', placeholder: '跟随全局', value: g.roll_turns ?? '' });
  let mode = g.watch_mode;
  const [risk, submit] = paced(interval, g.safe_interval_s, '保存群设置', risk_ok =>
    act('save_group', { chat: id, interval_s: interval.value ? Math.round(Number(interval.value) * 60) : '', roll_turns: turns.value, risk_ok }).then(saved));
  const s = g.session;
  const bindId = h('input', { placeholder: '会话 ID', 'aria-label': '会话 ID', autocomplete: 'off', spellcheck: 'false' });
  const { machines } = await query('machines').catch(() => ({ machines: [] }));
  const machine = h('select', { 'aria-label': '会话所在电脑' }, machines.map(m => h('option', { value: m.id }, m.name)));
  const meter = (label, value, max) => h('div.meter', { '--fill': `${Math.min(100, (value / max) * 100)}%` }, h('span', null, label), h('span', null, `${value.toLocaleString()} / ${max.toLocaleString()}`));
  return h('div.group-edit', null,
    h('div.pair', null, field('刷新间隔（分钟）', '', interval), field('换新会话的轮数', '', turns)),
    risk,
    h('div.form-actions', null, submit),
    promptLink(`extra:${id}`, g.prompt_extra ? '看这个群的补充提示词' : '给这个群写补充提示词'),
    h('h4', null, '关注人'),
    segments([['inherit', '用全局名单'], ['extend', '全局加本群'], ['override', '只用本群']], mode, k => { mode = k; }),
    peopleEditor(g.watch, id, '保存本群关注人', watch => act('save_group', { chat: id, watch_mode: mode, watch }).then(saved)),
    h('p.hint', null, g.effective_watch.length ? `当前生效：${g.effective_watch.join('、')}` : '当前没有生效的关注人'),
    h('h4', null, '绑定的会话'),
    s ? h('div.session-card', null,
      h('code', null, s.id), h('p.hint', null, `${whoLine(s)} · ${s.bound_by === 'manual' ? '手动绑定' : '自动创建'} · ${s.used_at ? `${ago(s.used_at, now)}用过` : '还没用过'}`),
      meter('轮数', s.turns, s.roll_turns), meter('累计字数', s.chars, s.roll_chars))
      : h('p.hint', null, '还没有会话，有新消息时自动新建。'),
    h('div.form-actions', null, h('button.quiet', { onclick: () => act('reset_session', { chat: id }).then(saved) }, '重置会话')),
    h('details', null, h('summary', null, '改绑到已有会话'),
      h('p.hint', null, '想让这个群单独用别的模型，就在 Persona 里开一个会话绑到这里。一个会话只能给一个群用。只收 Antigravity 官方 ACP 的会话，或者别家的「计划」（只读）模式会话。'),
      h('div.bind', null, machine, bindId, h('button.quiet', { onclick: () => act('bind_session', { chat: id, machine: machine.value, session: bindId.value.trim() }).then(saved) }, '绑定'))),
    g.history.length > 1 && h('details', null, h('summary', null, `历史会话（${g.history.length - 1}）`),
      h('ul.log', null, g.history.filter(x => !x.active).map(x => h('li', null, h('span', null, clock(x.created_at)), h('span', null, `${x.turns} 轮`), h('span', null, x.retired_why))))),
    g.runs.length > 0 && h('details', null, h('summary', null, '最近运行'),
      h('ul.log', null, g.runs.map(r => h('li', { 'data-bad': r.status !== 'ok' }, h('span', null, clock(r.at)), h('span', null, `${r.messages} 条消息，${Math.round(r.ms / 1000)} 秒`), h('span', null, r.note || (r.status === 'ok' ? `更新 ${r.topics} 个话题` : '失败')))))));
}

// 关注人
async function watchTab() {
  const { settings } = await query('settings');
  return h('section', null, h('h3', null, '全局关注人'),
    h('p.hint', null, '他们在哪个话题里发了言，或者被重点讨论，卡片上就会单独总结他们做了什么。单个群可以在群设置里另外指定。'),
    peopleEditor(settings.watch, '', '保存关注人', watch => act('save_watch', { watch }).then(saved)));
}

// 标签
async function tagsTab() {
  const { tags, rule_max: max } = await query('settings');
  const editor = (t, i) => {
    let color = t.color;
    const name = h('input', { value: t.name, maxlength: 20, placeholder: '标签名', 'aria-label': '标签名' });
    const rule = h('textarea', { rows: 2, maxlength: max, placeholder: '分类依据：什么样的话题该打这个标签', 'aria-label': '分类依据', value: t.rule });
    const swatches = h('div.swatches', { role: 'group', 'aria-label': '颜色' });
    const draw = () => swatches.replaceChildren(...Object.entries(COLORS).map(([c, label]) => h('button', { 'data-color': c, 'aria-pressed': String(c === color), 'aria-label': `${label}色`, title: `${label}色`, onclick: () => { color = c; draw(); } })));
    draw();
    return h('li.tag-edit', null,
      h('div.tag-line', null, name, swatches,
        t.id && h('span.move', null,
          h('button.ghost', { 'aria-label': '上移', disabled: i === 0, onclick: () => act('move_tag', { id: t.id, step: -1 }).then(saved) }, icon('up')),
          h('button.ghost', { 'aria-label': '下移', disabled: i === tags.length - 1, onclick: () => act('move_tag', { id: t.id, step: 1 }).then(saved) }, icon('down')))),
      rule,
      h('div.form-actions', null,
        h('button.primary', { onclick: () => act('save_tag', { id: t.id || '', name: name.value, color, rule: rule.value }).then(saved) }, t.id ? '保存' : '添加标签'),
        t.id && h('button.quiet', { onclick: () => act('delete_tag', { id: t.id }).then(saved) }, '删除')));
  };
  return [
    h('section', null, h('h3', null, '话题标签'), h('p.hint', null, 'AI 只按你写的分类依据打标签，都不符合就不打。'), h('ul.rows', null, tags.map(editor))),
    h('section', null, h('h3', null, '新标签'), h('ul.rows', null, editor({ id: '', name: '', color: 'teal', rule: '' }, -1))),
  ];
}

// 运行
async function runTab() {
  const { settings: s, who, limits, safe_interval_s: safe } = await query('settings');
  const number = (value, [min, max]) => h('input', { type: 'number', inputmode: 'numeric', min, max, value });
  const interval = number(s.interval_s / 60, limits.interval_s.map(x => x / 60));
  const hours = number(s.active_hours, limits.active_hours);
  const turns = number(s.roll_turns, limits.roll_turns);
  const chars = number(s.roll_chars, limits.roll_chars);
  const [risk, submit] = paced(interval, safe, '保存运行设置', risk_ok =>
    act('save_settings', { interval_s: Math.round(Number(interval.value) * 60), active_hours: hours.value, roll_turns: turns.value, roll_chars: chars.value, risk_ok }).then(saved));
  const route = who.acp ? h('p.hint', null, '走 Persona 的官方 ACP 通道，用 Antigravity 自己的账号登录。')
    : h('div.risk.route', { role: 'alert' }, icon('warn'), h('div', null,
      h('p', null, h('strong', null, `「${who.launcher}」不是默认的官方 ACP 通道。`), '它走哪里由这台电脑上的配置决定，可能是中转或 API。只有确定是公司允许的官方订阅，才可以用。'),
      who.confirmed ? h('p', null, '你已经确认过，正在使用。') : [h('p', null, '确认之前不会发送任何群消息。'),
        h('button.primary.danger-fill', { onclick: () => act('confirm_route', { launcher: who.launcher }).then(saved) }, '我确认是公司允许的，开始使用')]));
  return h('section', null, h('h3', null, '运行设置'),
    h('div.field', null, h('span.field-label', null, '谁来处理'),
      h('div.session-card.who', null, h('code', null, whoLine(who)), h('p.hint', null, who.is_default ? '现在用的是默认' : '你在 Persona 里选的')),
      route,
      h('span.hint', null, `想换启动器、模型、思考强度或电脑，去 ${who.where}，和 Persona 自己的选择框是同一个。右侧栏的「群聊」最下面可以直接跳过去。`)),
    h('div.pair', null, field('刷新间隔（分钟）', `安全线是 ${safe / 60} 分钟。群里没有新消息时不会调用模型。`, interval), field('话题保留（小时）', '超过这个时间没人聊就不再显示。', hours)),
    risk,
    h('div.pair', null, field('换新会话的轮数', '到了就带着现有话题换新会话。', turns), field('换新会话的累计字数', '', chars)),
    h('p.hint', null, '并发固定为 1：各群和手动刷新排一条队，一次只跑一个，中间至少隔 10 秒。额度用完或被限流时，全部停一小时。这里不提供调高的选项。'),
    h('div.form-actions', null, submit));
}
