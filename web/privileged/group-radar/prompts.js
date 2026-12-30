// 设置里的「提示词」：所有提示词都在这里看、在这里改。ctx 由 app.js 提供。
import { act, h, icon } from './lib.js';

const SHARED = [
  ['focus_prompt', '我在意什么', '决定哪些标「必看」，哪些当闲聊收起来。写得越具体越准。整理每个群时都会用。', 10],
  ['main_prompt', '聚类和总结', '怎么把消息分成话题，怎么写标题和结论。整理每个群时用。', 16],
];
const EXTRA_MAX = 1000;

// 一张提示词卡：平时露几行，点编辑展开。没保存的草稿记在 ctx.state.drafts，切走再回来还在。
function card(ctx, key, title, hint, value, { max, rows, mark, placeholder = '', save, reset }) {
  const { drafts, open } = ctx.state;
  const editing = open.has(`pr:${key}`) || drafts.has(key);
  const flip = () => { drafts.delete(key); open[editing ? 'delete' : 'add'](`pr:${key}`); ctx.redraw(); };
  const head = h('header', null, h('div.prompt-title', null, h('h3', null, title), h('span.prompt-mark', null, mark)),
    h('button.quiet', { onclick: flip, 'aria-expanded': String(editing), 'aria-label': `${editing ? '收起' : '编辑'} ${title}` }, editing ? '取消' : '编辑'));
  if (!editing) return h('article.prompt-card', { 'data-key': key }, head, hint && h('p.hint', null, hint), h('p.prompt-peek', { 'data-empty': !value }, value || '没写，只用上面的通用提示词。'));
  const count = h('span.hint');
  const submit = h('button.primary', { onclick: () => save(text.value).then(ok => { if (ok) { drafts.delete(key); open.delete(`pr:${key}`); ctx.stale(); } }) }, '保存');
  const update = () => {
    const dirty = text.value !== value;
    if (dirty) drafts.set(key, text.value); else drafts.delete(key);
    count.textContent = `${text.value.length} / ${max}${dirty ? '，还没保存' : ''}`;
    submit.disabled = !dirty;
  };
  const text = h('textarea', { rows, maxlength: max, placeholder, 'aria-label': title, value: drafts.get(key) ?? value, oninput: update });
  update();
  return h('article.prompt-card', { 'data-key': key }, head, hint && h('p.hint', null, hint), text,
    h('div.form-actions', null, count, reset && h('button.quiet', { onclick: () => reset().then(ok => { if (ok) { drafts.delete(key); ctx.stale(); } }) }, '恢复默认'), submit));
}

export function renderPrompts(ctx, config) {
  const { prompts, groups } = config;
  return h('div.prompts', null,
    h('section', null, h('h2', null, '所有群都用', h('span.hint', null, '保存后，下次整理就用新的')),
      SHARED.map(([name, title, hint, rows]) => card(ctx, name, title, hint, prompts[name].text, {
        max: prompts[name].max, rows, mark: prompts[name].is_default ? '默认' : '改过',
        save: text => act('save_prompt', { name, text }), reset: prompts[name].is_default ? null : () => act('reset_prompt', { name }),
      }))),
    groups.length > 0 && h('section', null, h('h2', null, '只给某个群的补充', h('span.hint', null, '接在「聚类和总结」后面')),
      groups.map(g => card(ctx, `extra:${g.id}`, g.name, '', g.prompt_extra, {
        max: EXTRA_MAX, rows: 4, mark: g.prompt_extra ? '写过' : '', placeholder: '例如：这个群主要聊发布，请特别留意上线时间和负责人',
        save: text => act('save_group', { chat: g.id, prompt_extra: text }),
      }))),
    h('p.prompt-note', null, '标签的分类依据跟着标签走，', h('button.quiet', { onclick: () => ctx.settings('tags') }, '去改标签', icon('go'))));
}
