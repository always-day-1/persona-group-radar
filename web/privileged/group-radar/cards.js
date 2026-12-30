// 话题卡和速览里的一行。ctx 由 app.js 提供：状态、当前时间、重画、取数和动作。
import { ago, clock, copy, h, hostOf, icon } from './lib.js';

const POINTS_SHOWN = 4;
const LINE_MAX = 42; // 速览里一句话最多这么长，和右侧栏一致

function linkRow(l) {
  return h('li.link', null,
    h('button', { onclick: () => copy(l.url), title: `复制 ${l.url}` },
      icon('link'), h('span.link-title', null, l.title || hostOf(l.url)), l.title && h('span.link-host', null, hostOf(l.url)), h('span.link-copy', null, icon('copy'), '复制')));
}

function resource(text) {
  const url = text.match(/https?:\/\/[^\s（）()，。；]+/)?.[0];
  return url ? linkRow({ url, title: text.replace(url, '').replace(/^[\s（）():：，]+|[\s（）():：，]+$/g, '') }) : h('li', null, text);
}

function messageList(messages) {
  return h('ol', null, messages.map(m => h('li', { 'data-gone': m.gone },
    h('time', null, clock(m.at)), h('strong', null, m.name), h('p', null, m.gone ? '消息已撤回或不在本机' : m.text))));
}

function points(ctx, t) {
  const all = ctx.state.open.has(`pts:${t.id}`);
  return [
    t.points.length > 0 && h('ul.points', null, (all ? t.points : t.points.slice(0, POINTS_SHOWN)).map(p => h('li', null, p))),
    t.points.length > POINTS_SHOWN && h('button.quiet.more', { onclick: () => ctx.toggle(`pts:${t.id}`) }, all ? '收起要点' : `还有 ${t.points.length - POINTS_SHOWN} 条要点`),
  ];
}

const links = t => t.links.length > 0 && h('ul.links', null, t.links.map(linkRow));

const watch = t => t.watch.length > 0 && h('aside.card-watch', { 'aria-label': '关注人动态' },
  t.watch.map(w => h('section', null,
    h('h3', null, icon('star'), w.name),
    h('p', null, w.did),
    w.points.length > 0 && h('ul', null, w.points.map(p => h('li', null, p))),
    w.resources.length > 0 && h('div.resources', null, h('h4', null, '给出的资源和结论'), h('ul', null, w.resources.map(resource))))));

function footer(ctx, t) {
  const open = ctx.state.open.has(`src:${t.id}`);
  const names = t.people.slice(0, 5).map(p => p.name).join('、') + (t.people_total > 5 ? ` 等 ${t.people_total} 人` : '');
  return h('footer', null,
    h('span.people', null, names),
    h('button.quiet', { 'aria-expanded': String(open), onclick: () => ctx.openSource(t.id) }, open ? '收起原消息' : '查看原消息', icon(open ? 'up' : 'down')));
}

function source(ctx, t) {
  if (!ctx.state.open.has(`src:${t.id}`)) return null;
  const s = ctx.state.sources.get(t.id);
  let body;
  if (!s) body = h('p.source-note', null, '正在读取原消息…');
  else if (s.failed) body = h('p.source-note', null, '原消息没读出来，请收起后再试一次。');
  else {
    body = h('div.source', null, messageList(s.messages),
      s.messages.length < s.total && h('button.quiet', { onclick: () => ctx.loadSource(t.id, true) }, `再看 ${Math.min(30, s.total - s.messages.length)} 条`));
  }
  return h('div.card-source', null, body);
}

// 必看、新话题这类标记放在标题下面那一行，不跟标题抢位置
const marks = t => (t.level === 'must' || (t.unseen && t.is_new)) && h('span.marks', null, t.level === 'must' && h('span.must', null, '必看'), t.unseen && t.is_new && h('span.fresh', null, '新话题'));
const news = t => !t.is_new && t.news.length > 0 && h('ul.news', { 'aria-label': '新进展' }, t.news.slice(-3).reverse().map(n => h('li', null, h('span', null, '新进展'), n.text)));
const matter = t => t.matter && h('p.matter', null, icon('bolt'), t.matter);

export function renderCard(ctx, t) {
  const tags = ctx.state.overview.tags.filter(x => t.tags.includes(x.id));
  return h('article.card', { 'data-watch': t.watch.length > 0, 'data-topic': t.id },
    h('div.card-main', null,
      h('h2', null, h('span.emoji', null, t.emoji), t.title),
      h('div.meta', null, marks(t),
        tags.map(x => h('span.tag', { 'data-color': x.color }, x.name)),
        h('span.heat', { title: `热度 ${t.heat}，按最近消息量和参与人数计算` }, h('span.heat-bar', { '--heat': `${t.heat}%` }), `热度 ${t.heat}`),
        h('span', null, `${t.messages} 条消息`),
        h('span', null, ago(t.last_at, ctx.now()))),
      news(t),
      h('p.conclusion', null, t.conclusion),
      matter(t), points(ctx, t), links(t)),
    watch(t), footer(ctx, t), source(ctx, t));
}

const badge = t => (t.level === 'must' ? h('span.must', null, '必看') : t.hot && h('span.hot', { title: `热度 ${t.heat}，按最近消息量和参与人数计算` }, `🔥 ${t.people_total} 人`));

// 这条现在怎样，一句话：老话题说新进展，新话题说结论
function oneLine(t) {
  const line = !t.is_new && t.news.length ? t.news.at(-1).text : t.conclusion;
  return line.length <= LINE_MAX ? line : `${line.slice(0, LINE_MAX - 1).replace(/[，。、；：\s]+$/, '')}…`;
}

// 速览里的一条：平时只有一行标题（重要的多一句话和群名），点开才有详情
export function renderLine(ctx, t, where) {
  const open = ctx.state.open.has(`line:${t.id}`);
  return h('li.line', { 'data-open': open },
    h('button.line-head', { 'aria-expanded': String(open), onclick: () => ctx.toggle(`line:${t.id}`) },
      h('span.emoji', null, t.emoji),
      h('span.line-text', null, h('strong', null, t.title), where && h('span.line-sub', null, h('b', null, t.chat_name), oneLine(t))),
      badge(t)),
    open && h('div.line-more', null, news(t), !(where && oneLine(t) === t.conclusion) && h('p.conclusion', null, t.conclusion), matter(t), points(ctx, t), links(t), watch(t),
      h('div.line-actions', null,
        h('button.quiet', { 'aria-expanded': String(ctx.state.open.has(`src:${t.id}`)), onclick: () => ctx.openSource(t.id) }, ctx.state.open.has(`src:${t.id}`) ? '收起原消息' : '查看原消息'),
        h('button.quiet', { onclick: () => ctx.openTopic(t.chat, t.id) }, '去这个群'),
        h('button.quiet', { onclick: () => ctx.run('mark_seen', { topic: t.id, before: ctx.now() }) }, icon('check'), '看过了')),
      source(ctx, t)));
}

export function renderFold(ctx, topics) {
  if (!topics.length) return '';
  const open = ctx.state.open.has('fold');
  return h('section.fold', null,
    h('button.quiet', { 'aria-expanded': String(open), onclick: () => ctx.toggle('fold') }, open ? '收起闲聊' : `还有 ${topics.length} 个闲聊话题，已折叠`, icon(open ? 'up' : 'down')),
    open && h('ul', null, topics.map(t => h('li', null, h('strong', null, `${t.emoji} ${t.title}`), h('p', null, t.conclusion)))));
}
