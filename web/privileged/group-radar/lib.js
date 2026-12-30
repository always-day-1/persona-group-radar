// 与 Persona 页面桥的唯一接口，以及少量 DOM 工具。所有文本都走 textContent，群消息不会被当成 HTML。
const host = () => {
  if (!window.persona) throw new Error('请从 Persona 里打开认知空间');
  return window.persona;
};

export async function query(name, params = {}) {
  return host().data.query(name, params);
}

// 必须在点击处理函数里同步调用：宿主一次点击只放行一个动作。
export function act(name, params = {}) {
  let sent;
  try {
    sent = host().actions.invoke(name, params);
  } catch (e) {
    sent = Promise.reject(e);
  }
  return sent.then(
    out => {
      const data = out?.data ?? out ?? {};
      if (data.message) notice(data.message, data.ok === false);
      return data.ok !== false;
    },
    () => {
      notice('操作没有成功，请稍后再试', true);
      return false;
    });
}

export function copy(text) {
  let sent;
  try {
    sent = host().clipboard.copy(text);
  } catch (e) {
    sent = Promise.reject(e);
  }
  sent.then(() => notice('已复制'), () => notice('没有复制成功，请长按手动复制', true));
}

export function onChange(callback) {
  window.persona?.events?.subscribe('ui.invalidate', callback);
}

export function followTheme() {
  const theme = window.persona?.theme;
  const root = document.documentElement;
  const apply = t => {
    root.dataset.scheme = t?.dark ? 'dark' : 'light';
    const hex = getComputedStyle(root).getPropertyValue('--p-accent').trim().match(/^#([0-9a-f]{6})/i);
    if (!hex) return root.style.removeProperty('--on-accent');
    const [r, g, b] = [0, 2, 4].map(i => parseInt(hex[1].slice(i, i + 2), 16) / 255).map(v => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
    root.style.setProperty('--on-accent', 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.27 ? '#08152b' : '#ffffff'); // 底色偏亮就用深色字，标准蓝和更深的底色用白字
  };
  apply(theme);
  theme?.subscribe?.(apply);
}

let noticeTimer;
export function notice(text, bad = false) {
  const box = document.getElementById('notice');
  box.textContent = text;
  box.dataset.bad = String(bad);
  // 设置抽屉在浏览器顶层，提示要用 popover 才能盖在它上面；重新弹出才会排到最前。旧系统没有 popover，就挂到抽屉里。
  const pop = 'showPopover' in box;
  const hide = () => (pop ? box.matches(':popover-open') && box.hidePopover() : box.removeAttribute('data-on'));
  hide();
  if (pop) box.showPopover();
  else {
    (document.querySelector('dialog[open]') || document.body).append(box);
    box.setAttribute('data-on', '');
  }
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(hide, bad ? 5000 : 2600);
}

// h('button.primary', {onclick, 'aria-label': '…'}, 子节点…)
export function h(spec, props, ...children) {
  const [tag, ...classes] = spec.split('.');
  const node = document.createElement(tag || 'div');
  if (classes.length) node.className = classes.join(' ');
  if (tag === 'button') node.type = 'button';
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (k === 'value') node.value = v;
    else if (k.startsWith('--')) node.style.setProperty(k, v);
    else node.setAttribute(k, v === true ? '' : v);
  }
  node.append(...children.flat(3).filter(c => c !== null && c !== undefined && c !== false && c !== ''));
  return node;
}

const PATHS = {
  refresh: 'M20 11a8 8 0 1 0-2.3 6.3M20 5v6h-6',
  settings: 'M4 7h10M18 7h2M4 17h2M10 17h10M14 7a2 2 0 1 0 4 0a2 2 0 1 0-4 0M6 17a2 2 0 1 0 4 0a2 2 0 1 0-4 0',
  search: 'M11 4a7 7 0 1 0 0 14a7 7 0 0 0 0-14M20 20l-4-4',
  plus: 'M12 5v14M5 12h14',
  star: 'M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1 5.9L12 16.9l-5.2 2.8 1-5.9L3.500 9.700l5.900-.8z',
  link: 'M10 14a4 4 0 0 0 5.700 0l3-3a4 4 0 0 0-5.700-5.700l-1 1M14 10a4 4 0 0 0-5.700 0l-3 3a4 4 0 0 0 5.700 5.700l1-1',
  copy: 'M9 9h10v11H9zM15 9V4H5v11h4',
  down: 'M6 9l6 6 6-6',
  go: 'M9 6l6 6-6 6',
  up: 'M6 15l6-6 6 6',
  back: 'M15 5l-7 7 7 7',
  close: 'M6 6l12 12M18 6L6 18',
  check: 'M5 12.500l4.500 4.500L19 7.500',
  bolt: 'M13 3L5 14h6l-1 7 8-11h-6z',
  trash: 'M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13M10.500 11v5M13.500 11v5',
  warn: 'M12 4L2.500 20h19zM12 10v4.500M12 17v.5',
  sidebar: 'M5 5h14a1.500 1.500 0 0 1 1.500 1.500v11a1.500 1.500 0 0 1-1.500 1.500H5a1.500 1.500 0 0 1-1.500-1.500v-11A1.500 1.500 0 0 1 5 5M9.500 5v14',
  arrow: 'M12 20V5M6 11l6-6 6 6',
};

export function icon(name) {
  const ns = document.getElementById('ns').namespaceURI; // 宿主不允许页面里出现外部地址，命名空间也不行
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', PATHS[name]);
  svg.append(path);
  return svg;
}

export function ago(at, now) {
  if (!at) return '还没更新';
  const s = Math.max(0, now - at);
  if (s < 60) return '刚刚';
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  return clock(at);
}

export function clock(at) {
  const d = new Date(at * 1000);
  const two = n => String(n).padStart(2, '0');
  return `${d.getMonth() + 1}月${d.getDate()}日 ${two(d.getHours())}:${two(d.getMinutes())}`;
}

export function hostOf(url) {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}
