'use strict';
const $ = (s) => document.querySelector(s);
const esc = (s) =>
  String(s ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const paths = {
  map: 'M3 5l6-2 6 2 6-2v16l-6 2-6-2-6 2z M9 3v16m6-14v16',
  inbox: 'M3 13l3-9h12l3 9v7H3z M3 13h5l2 3h4l2-3h5',
  box: 'M3 7l9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5M12 12v10M7 5l9 5',
  activity: 'M2 12h5l3-9 4 18 3-9h5',
  reset: 'M4 4v6h6M4 10a8.5 8.5 0 1 1 1.6 7',
  play: 'M6 4l13 8-13 8z',
  stop: 'M5 5h14v14H5z',
  pause: 'M8 4v16m8-16v16',
  chat: 'M6 18l-3 3V6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3zM7 9h10M7 13h6',
  mute: 'M3 9h4l5-4v14l-5-4H3zM17 10l5 5m0-5-5 5',
  voice: 'M3 9h4l5-4v14l-5-4H3zM16 9a5 5 0 0 1 0 6m3-9a9 9 0 0 1 0 12',
  wave: 'M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4',
  send: 'M3 11L21 3l-7 18-3-7zM11 14L21 3',
  sliders: 'M4 7h6m4 0h6M4 17h10m4 0h2M10 4v6m6 4v6',
  timer: 'M9 2h6m-3 0v3m6 2 2-2M12 9v4l3 2M20 13a8 8 0 1 1-16 0 8 8 0 0 1 16 0',
  export: 'M12 3v12M7 10l5 5 5-5M4 16v4h16v-4',
  x: 'M5 5l14 14m0-14L5 19',
  obstacle: 'M3 7h18v8H3zM6 15v5m12-5v5M3 13l6-6m1 8 8-8m-2 8 5-5',
  lost: 'M4 4l16 16M5 10a7 7 0 0 0 1 4l6 8 3-4M9 4a7 7 0 0 1 9 10M10 10a2 2 0 0 0 2 2',
  offline: 'M3 3l18 18M2 8q2-2 4-3m4-1q7-1 12 4M5 12q3-3 6-3m5 1 3 2M8 16q4-4 8 0m-4 4h.1',
  manual:
    'M5 14V9a1.5 1.5 0 0 1 3 0V5a1.5 1.5 0 0 1 3 0v6-9a1.5 1.5 0 0 1 3 0v9-6a1.5 1.5 0 0 1 3 0v7-4a1.5 1.5 0 0 1 3 0v7a7 7 0 0 1-7 7H9l-7-8q0-3 3-1l3 2V9',
  lag: 'M6 8a4 4 0 1 0 8 0 4 4 0 0 0-8 0M3 20v-1q0-4 7-4t7 4v1m-1-9h6',
  low: 'M2 6h17v12H2zM22 10v4m-16-4v4',
  fault: 'M12 3l10 18H2zM12 9v5m0 3v.1',
  edit: 'M4 16L16 4l4 4L8 20H4zM14 6l4 4',
  person: 'M5 8a4 4 0 1 0 8 0 4 4 0 0 0-8 0M2 20q0-5 7-5t7 5M19 6v6m-3-3h6',
};
function icon(k) {
  return (
    '<i><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' +
    paths[k] +
    '"/></svg></i>'
  );
}
document.querySelectorAll('[data-icon]').forEach((n) => (n.outerHTML = icon(n.dataset.icon)));
const labels = {
  idle: '待机',
  chat: '交互中',
  confirm: '等待确认',
  moving: '带路中',
  paused: '已暂停',
  arrived: '已到达',
  handoff: '转交店员',
};
const faultNames = {
  obstacle: '前方障碍',
  lag: '顾客掉队',
  offline: '网络中断',
  lost: '定位丢失',
  low: '低电量',
  fault: '设备故障',
  manual: '人工接管',
  restart: '重启核对',
  stale: '反馈超时',
};
const states = {
  pending: '待接单',
  accepted: '已接单',
  queued: '离线排队',
  declined: '已拒绝',
  timeout: '已超时',
};
const clock = (t) =>
  [Math.floor(t / 3600), Math.floor(t / 60) % 60, t % 60]
    .map((x) => String(x).padStart(2, '0'))
    .join(':');
const chip = (a, b = '') => '<span class="pill ' + b + '">' + esc(a) + '</span>';
const button = (key, label, extra = '', attr = '') =>
  '<button data-action="' + key + '" class="' + extra + '" ' + attr + '>' + label + '</button>';
const suggestion = (text) => button('say', esc(text), '', 'data-say="' + esc(text) + '"');
let snap = null,
  scripts = {},
  auto = true,
  playing = 0,
  busy = 0,
  page = 'home',
  toastTimer,
  editVersion,
  speech = false;
function toast(msg) {
  const n = $('#toast');
  n.textContent = msg;
  n.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (n.hidden = true), 3700);
}
async function api(url, data) {
  const r = await fetch(
    '/api/' + url,
    data
      ? { method: 'POST', body: JSON.stringify(data), headers: { 'Content-Type': 'application/json' } }
      : {},
  );
  const body = await r.json();
  if (!r.ok) throw new Error(body.error || '请求失败');
  return body;
}
function connected(flag) {
  $('.status').classList.toggle('error', !flag);
  $('#conn').textContent = flag ? '本机模拟' : '服务断开';
}
function speak(reply) {
  if (!speech || !reply.text || ['ignored', 'tick', 'reset', 'updated', 'queued'].includes(reply.kind))
    return;
  if (reply.kind === 'receipt' && reply.sid !== snap.state.sid) return;
  const voice = window.speechSynthesis
    .getVoices()
    .find((v) => v.localService && v.lang.toLowerCase().startsWith('zh'));
  if (!voice) {
    speech = false;
    $('#voice').innerHTML = icon('mute');
    toast('未检测到本机中文音色，已保留文字模式');
    return;
  }
  window.speechSynthesis.cancel();
  const phrase = new SpeechSynthesisUtterance(reply.text);
  phrase.voice = voice;
  phrase.lang = voice.lang;
  window.speechSynthesis.speak(phrase);
}
async function post(event) {
  const priority =
    ['cancel', 'pause', 'end', 'reset', 'fault'].includes(event.cmd) ||
    (event.cmd === 'say' && /^(取消|停|暂停|停下|等一下|人工接管|结束服务)[。！!]*$/.test(event.text));
  if (busy && !priority) throw new Error('当前操作尚未完成');
  if (event.cmd === 'say' && !ai) event.language = 'rules';

  const showWait = event.cmd === 'say' && ai && available;
  if (showWait && !priority) $('#thinking').hidden = false;
  busy += 1;
  try {
    const data = await api('event', { event_id: crypto.randomUUID(), ...event });
    show(data);
    speak(data.result);
    if (['locked', 'ignored'].includes(data.result.kind)) toast(data.result.text);
    return data.result;
  } finally {
    if (showWait && !priority) $('#thinking').hidden = true;
    busy -= 1;
  }
}
const robotFace =
  '<circle r="29" fill="#098871" opacity=".10"/><circle r="20" fill="#08796b" stroke="white" stroke-width="3"/><rect x="-10" y="-7" width="20" height="14" rx="5" fill="white"/><path d="M-4-2v4M4-2v4" stroke="#08796b" stroke-width="2.5" stroke-linecap="round"/>';
let room = null,
  layoutSerial = 0,
  planar = false,
  currentLayout,
  available = false,
  ai = true;
const canvas = $('#scene');
function view(flat) {
  planar = flat;
  $('#diagram').hidden = !flat;
  canvas.hidden = flat;
  $('#plan').textContent = flat ? '三维图' : '平面图';
  $('#gestures').textContent = flat ? '实线可通行 · 虚线未开放 · 斜纹禁入' : '拖动旋转 · 滚轮缩放';
}
function handleCamera() {
  view(false);
  room?.preset($('#camera').value);
}
$('#camera').addEventListener('change', handleCamera);
async function loadRoom(m) {
  const serial = ++layoutSerial;
  try {
    const { mount } = await import('/showroom.js');
    if (serial !== layoutSerial) return;
    room?.dispose();
    room = null;
    if (!canvas.getContext('webgl2', { antialias: true, preserveDrawingBuffer: true }))
      throw Error('需要 WebGL 2');
    room = mount(canvas, m);
    room.preset($('#camera').value);
    room.update(snap.state);
    view(planar);
  } catch (e) {
    view(true);
    $('#camera').disabled = true;
    $('#plan').disabled = true;
    $('#resetcamera').disabled = true;
    $('#annotation').textContent = '三维不可用 · 平面图';
    toast('已使用二维图。' + e.message);
  }
}
function drawFloor(m) {
  const key = JSON.stringify(m);
  if (currentLayout !== key) {
    currentLayout = key;
    loadRoom(m);
  }
  const rects = m.forbidden
    .map(({ rect: [x, y, w, h], label }) => {
      const vertical = w < 56 && h >= 65;
      const font = Math.min(14, Math.max(9, Math.floor((vertical ? h - 4 : w - 3) / label.length)));
      return (
        '<g transform="translate(' +
        x +
        ' ' +
        y +
        ')"><rect width="' +
        w +
        '" height="' +
        h +
        '" fill="url(#hatch)" stroke="#d7bca3" rx="4"/><text transform="translate(' +
        w / 2 +
        ' ' +
        h / 2 +
        ') rotate(' +
        (vertical ? 90 : 0) +
        ')" font-size="' +
        font +
        '" text-anchor="middle" dominant-baseline="central" fill="#765438">' +
        esc(label) +
        '</text></g>'
      );
    })
    .join('');
  const edges = m.edges
    .map((e) => {
      const a = m.points[e.a].xy,
        b = m.points[e.b].xy;
      return (
        '<path d="M' +
        a.join(' ') +
        'L' +
        b.join(' ') +
        '" fill="none" stroke="' +
        (e.enabled ? '#0ba489' : '#bcc9c7') +
        '" stroke-width="3" ' +
        (e.enabled ? '' : 'stroke-dasharray="7 8"') +
        '/>'
      );
    })
    .join('');
  const stations = Object.entries(m.points)
    .map(([id, p]) => {
      const x = p.xy[0],
        y = p.xy[1],
        active = m.edges.some((e) => e.enabled && (e.a === id || e.b === id)),
        color = active ? '#087868' : '#788d8b';
      const dx = 0;
      return (
        '<g transform="translate(' +
        x +
        ' ' +
        y +
        ')"><circle r="9" stroke="white" stroke-width="3" fill="' +
        color +
        '"/><g transform="translate(' +
        dx +
        ' ' +
        (id === 'S0' ? 33 : 40) +
        ')"><rect x="-61" y="-15" width="122" height="30" rx="7" fill="#fff" stroke="#ccdad5"/><text y="5" text-anchor="middle" fill="' +
        color +
        '" font-weight="600" font-size="14">' +
        id +
        '　' +
        esc(p.name) +
        '</text></g></g>'
      );
    })
    .join('');
  $('#diagram').innerHTML =
    '<svg viewBox="0 0 680 458" role="img" aria-label="模拟路线 S0 迎宾点 S1 服饰区 S2 鞋包区"><defs><pattern id="hatch" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(35)"><rect width="8" height="8" fill="#fcf7f2"/><path d="M0 0V8" stroke="#f0ded1" stroke-width="1.8"/></pattern></defs>' +
    '<path d="M95 438H20V20H660V438H271" stroke="#7e9590" fill="white" fill-opacity=".69" stroke-width="5" stroke-linejoin="round"/>' +
    '<path d="M95 437h176" stroke="#a4bfb9" stroke-width="2" stroke-dasharray="4 4"/>' +
    rects +
    edges +
    stations +
    '<text x="357" y="315" text-anchor="middle" font-size="13" letter-spacing="3" fill="#91a8a1">ANNA ABIGAL</text>' +
    '<g id="barrier" visibility="hidden"><circle r="17" fill="#ce6338" stroke="white" stroke-width="3"/><path stroke="#fff" stroke-width="4" d="M-8 0H8"/></g><g id="robot">' +
    robotFace +
    '</g></svg>';
}
function drawControls(s, m) {
  room?.update(s);
  const xy = s.pose.xy,
    target = s.nav?.target || s.pending;
  $('#robot').style.transform = 'translate(' + xy[0] + 'px,' + xy[1] + 'px)';
  const barrier = $('#barrier'),
    obstacle = s.locks.includes('obstacle');
  barrier.setAttribute('visibility', obstacle ? 'visible' : 'hidden');
  if (obstacle) {
    const [x, y] = m.points[s.nav?.path[0] || (s.pose.node === 'S1' ? 'S0' : 'S1')].xy;
    const fraction = Math.min(1, 55 / (Math.hypot(x - xy[0], y - xy[1]) || 1));
    barrier.setAttribute(
      'transform',
      'translate(' + (xy[0] + (x - xy[0]) * fraction) + ' ' + (xy[1] + (y - xy[1]) * fraction) + ')',
    );
  }
  const desc = target
    ? '前往 ' + m.points[target].name
    : s.pose.edge
      ? '通道中途'
      : s.pose.node + ' ' + m.points[s.pose.node].name;
  $('#position').innerHTML =
    chip(s.locks.length ? '移动锁定' : labels[s.phase], s.locks.length ? 'caution' : '') +
    '<b>' +
    esc(desc) +
    '</b>';
  let controls = s.nav
    ? (s.phase === 'moving'
        ? button('pause', icon('pause') + '暂停')
        : button('resume', icon('play') + '继续', 'primary', s.locks.length ? 'disabled' : '')) +
      button('cancel', '取消')
    : s.pending
      ? button('confirm', '确认带路', 'primary') + button('cancel', '取消')
      : button(
          'say',
          icon('map') + (s.pose.node === 'S1' ? '回迎宾点' : '去服饰区'),
          '',
          'data-say="' + (s.pose.node === 'S1' ? '带我回入口' : '带我去服饰区') + '"',
        );
  $('#transport').innerHTML = controls;
  $('#faults').innerHTML = Object.entries(faultNames)
    .filter(([k]) => !['restart', 'stale'].includes(k) || s.locks.includes(k))
    .map(([k, name]) => {
      let on = s.locks.includes(k);
      return button(
        'fault',
        icon(paths[k] ? k : 'reset') + (on ? '解除' : '') + name,
        on ? 'on' : '',
        'aria-pressed="' + on + '" data-key="' + k + '"',
      );
    })
    .join('');
}
function explain(ev) {
  const i = ev.llm;
  if (!i) return '';
  if (i.status === 'bypass') return ' · 本地规则';
  if (i.status === 'fallback') return ' · 模型异常，已用规则';
  return (
    ' · Qwen3 · ' + esc(ev.semantic || i.plan.intent) + ' ' + (i.elapsed_ms / 1000).toFixed(2) + ' s'
  );
}
async function language() {
  try {
    available = (await api('model')).ready;
  } catch {
    available = false;
  }
  $('#language').textContent = ai ? (available ? 'Qwen3 · 本地' : '规则回退') : '规则模式';
  $('#language').classList.toggle('enabled', available && ai);
}
function drawChat(s, events) {
  $('#session').textContent = s.sid ? '#' + String(s.sid).padStart(3, '0') : '';
  $('#queue').hidden = !s.sid;
  $('#queue').textContent = s.waiting.length ? '等候 ' + s.waiting.length + ' 人 +' : '排队 +1';
  const messages = $('#messages');
  const last = events.at(-1);
  let html = '';
  if (s.sid) {
    for (const ev of events.filter((e) => e.sid === s.sid)) {
      if (ev.cmd === 'say' && ev.kind !== 'queued')
        html += '<div class="bubble user"><div>' + esc(ev.input.text) + '</div></div>';
      if (ev.text) {
        html += ['lock', 'clear', 'pause', 'resume', 'cancel', 'updated', 'timeout', 'queued'].includes(
          ev.kind,
        )
          ? '<p class="system">' + esc(ev.text) + '</p>'
          : '<div class="bubble"><img src="/icon.svg" alt="X2"><div>' +
            esc(ev.text) +
            '<small>' +
            clock(ev.sim_s) +
            '　·　样例 V' +
            ev.revision +
            explain(ev) +
            '</small></div></div>';
      }
    }
  }
  if (!html && s.sid) html = '<p class="system">已切换到下一位顾客，请重新确认需求。</p>';
  if (!html) {
    html =
      '<div class="intro"><img src="/icon.svg" alt=""><b>等待顾客到店</b><p>模拟驻足触发迎宾，或直接输入问题</p>' +
      button('presence', icon('person') + '模拟顾客驻足') +
      '</div>';
  }
  const scroll = messages.scrollHeight - messages.scrollTop - messages.clientHeight < 60;
  if (messages.innerHTML !== html) {
    messages.innerHTML = html;
    if (scroll || last?.cmd === 'say' || playing) messages.scrollTop = messages.scrollHeight;
  }
  let questions = ['面试穿的深色外套，一千以内', '洗手间在哪？', '找店员'];
  if (s.phase === 'confirm') questions = ['确认', '取消', '带我去鞋包区'];
  else if (s.phase === 'moving') questions = ['等一下', '改去鞋包区', '取消'];
  else if (s.phase === 'paused') questions = ['继续', '取消', '找店员'];
  else if (s.unknown) questions = ['好的', '结束服务'];
  else if (s.choosing)
    questions = snap.config.faq.items.find((q) => q.id === s.choosing).options.map((o) => o.name);
  else if (s.clarifying) questions = ['M 码', '宽松一点', '不挑'];
  else if (s.supplement) questions = ['一千以内', '两千以内'];
  else if (s.selected) questions = ['再配个包，总价也不能超', '想试穿外套', '谢谢'];
  else if (s.offers.length)
    questions = [
      '带我看看第一件',
      ...(s.offers.length > 1 ? ['带我看看第二件'] : []),
      '换个预算，600 以内',
    ];
  if (
    available &&
    ai &&
    s.offers.length === 2 &&
    !s.selected &&
    !s.pending &&
    s.phase === 'chat' &&
    !s.unknown
  ) {
    questions = ['带我看看第一件', '带我看看第二件', '这两件差在哪儿？'];
  }
  if (!s.sid && available && ai)
    questions = ['去见招聘经理，暗色外套八百以内', '哪儿能解个手？', '找店员'];
  if (s.phase === 'handoff') questions = ['谢谢', '再见'];
  $('#prompt').innerHTML =
    (s.phase === 'handoff' ? '<button class="hot" data-tab="inbox">查看工单</button>' : '') +
    questions.map(suggestion).join('');
}
function table(headers, rows, empty) {
  if (!rows.length) return '<p class="empty">' + esc(empty) + '</p>';
  return (
    '<table><thead><tr>' +
    headers.map((x) => '<th>' + x + '</th>').join('') +
    '</tr></thead><tbody>' +
    rows
      .map(
        (row) =>
          '<tr>' +
          row
            .map(
              (t) =>
                '<td' + (t.length > 18 && !t.startsWith('<') ? ' class="wide"' : '') + '>' + t + '</td>',
            )
            .join('') +
          '</tr>',
      )
      .join('') +
    '</tbody></table>'
  );
}
function drawOther(data) {
  const { state: s, summary, config: c, tickets, events, versions } = data;
  const count = (summary.tickets.pending || 0) + (summary.tickets.queued || 0);
  $('#badge').hidden = !count;
  $('#badge').textContent = count;
  if (page === 'inbox') {
    $('#tickets').innerHTML = table(
      ['工单', '会话', '分类', '款号 / 位置', '问题描述', '状态', '回执'],
      tickets.map((t) => {
        const action = (status, label) =>
          button(
            'receipt',
            label,
            status === 'accepted' ? 'primary' : '',
            'data-attempt="' + t.attempt + '" data-id="' + t.id + '" data-key="' + status + '"',
          );
        const opts =
          t.status === 'pending'
            ? action('accepted', '接单') + action('declined', '拒绝')
            : ['timeout', 'declined'].includes(t.status)
              ? action('retry', '重发')
              : esc(t.receipt || '等待连线');
        return [
          '#' + t.id,
          '#' + t.sid,
          esc(t.category),
          esc((t.sku || '未选款') + ' / ' + t.location),
          esc(t.detail),
          chip(
            states[t.status],
            t.status === 'accepted' ? '' : t.status === 'pending' ? 'subtle' : 'caution',
          ),
          opts,
        ];
      }),
      '暂无工单。在对话中输入“我想试穿”即可创建。',
    );
  }
  if (page === 'database') {
    $('#version').textContent =
      '样例 V' + data.revision + '　/　' + c.catalog.items.length + ' 条　/　非实时库存';
    if ($('#versions').options.length !== versions.length) {
      $('#versions').innerHTML = versions
        .map(
          (v) =>
            '<option value="' +
            v.id +
            '">V' +
            v.id +
            (v.id === data.revision ? ' 当前' : '') +
            '</option>',
        )
        .join('');
    }
    $('#goods').innerHTML = table(
      ['款号', '名称', '色系', '尺码', '样例价格', '货区', '快照状态', '有效期'],
      c.catalog.items.map((g) => [
        esc(g.sku),
        esc(g.name),
        esc(g.color),
        esc(g.sizes.join(' / ') || '均码'),
        '¥ ' + esc(g.price),
        esc(g.point),
        chip(
          { unknown: '待核实', sample: '样例', sold_out: '缺货' }[g.stock],
          g.stock === 'sample' ? 'subtle' : 'caution',
        ),
        esc(g.valid_until),
      ]),
    );
    $('#faq').innerHTML = table(
      ['条目', '示例问法', '样例内容'],
      c.faq.items.map((q) => [
        esc(q.id),
        esc(q.keys.slice(0, 3).join('、')),
        esc(q.answer + (q.route || '')),
      ]),
    );
  }
  if (page === 'logs') {
    const metrics = {
      会话: s.session_counter,
      问答: summary.events.faq || 0,
      推荐: (summary.events.offer || 0) + (summary.events.bundle || 0),
      模拟到达: summary.events.arrived || 0,
      已接单: summary.tickets.accepted || 0,
    };
    $('#stats').innerHTML = Object.entries(metrics)
      .map(([k, v]) => '<div>' + k + '<b>' + v + '</b></div>')
      .join('');
    const topics = Object.fromEntries(c.faq.items.map((item) => [item.id, item.keys[0]]));
    const group = (title, counts, labels = {}) => {
      const rows = Object.entries(counts)
        .sort((a, b) => b[1] - a[1])
        .slice(0, 5);
      return (
        '<div><strong>' +
        title +
        '</strong>' +
        (rows.length
          ? rows
              .map(([k, v]) => chip((Object.hasOwn(labels, k) ? labels[k] : k) + ' · ' + v, 'subtle'))
              .join('')
          : '<small>暂无记录</small>') +
        '</div>'
      );
    };
    $('#trends').innerHTML =
      group('问答主题', summary.topics, topics) +
      group('推荐款号', summary.recommendations) +
      group('工单分类', summary.categories) +
      group('工单状态', summary.tickets, states);
    $('#events').innerHTML = table(
      ['序号', '模拟时间', '会话', '事件', '顾客输入', '结果', '关联编号', '版本'],
      [...events]
        .reverse()
        .map((e) => [
          String(e.seq),
          clock(e.sim_s),
          e.sid ? '#' + e.sid : '—',
          esc(e.kind),
          esc(e.input.text || '—'),
          esc(e.text),
          esc(e.task || e.stopped || (e.ticket ? '#' + e.ticket : '—')),
          'V' + e.revision,
        ]),
      '暂无交互事件',
    );
  }
}
function show(data, force = false) {
  connected(true);
  if (!force && snap && data.state.serial <= snap.state.serial) return;
  const prev = snap;
  snap = data;
  const { state: s, config } = data;
  $('#clock').textContent = clock(s.t);
  if (!prev || prev.revision !== data.revision) drawFloor(config.layout);
  if (page === 'home') {
    drawControls(s, config.layout);
    if (force || prev?.events.at(-1)?.seq !== data.events.at(-1)?.seq || !prev) drawChat(s, data.events);
  }
  drawOther(data);
}
async function refresh() {
  try {
    const data = await api('state');
    if (!busy) show(data);
  } catch {
    connected(false);
  }
}
function finish() {
  playing = 0;
  $('#play').innerHTML = icon('play') + '运行演示';
  $('#scenario').disabled = false;
}
let demoNo = 0;
async function demo() {
  if (playing) {
    finish();
    if (snap.state.phase === 'moving') await post({ cmd: 'pause' });
    toast('脚本已停止，当前模拟状态保留');
    return;
  }
  if ($('#scenario').value === 'stylist' && (!available || !ai)) {
    toast('该脚本需要本机模型，请开启 Qwen3 或改选基础演示');
    return;
  }
  const spec = scripts[$('#scenario').value];
  if (!spec) return;
  const n = ++demoNo;
  playing = n;
  $('#scenario').disabled = true;
  let ticket;
  try {
    await post({ cmd: 'reset' });
    for (const [i, step] of spec.steps.entries()) {
      if (n !== playing) return;
      $('#play').innerHTML = icon('stop') + '停止 ' + (i + 1) + '/' + spec.steps.length;
      const ev = { ...step.event };
      if (ev.cmd === 'receipt') ev.id = ticket;
      let r;
      if (ev.cmd === 'tick' && step.expect !== 'timeout' && ev.seconds < 10) {
        for (let t = 0; t < ev.seconds; t++) {
          if (n !== playing) return;
          r = await post({ cmd: 'tick', seconds: 1 });
          if (r.kind !== 'tick') break;
          await new Promise((f) => setTimeout(f, 420));
        }
      } else {
        r = await post(ev);
      }
      if (r.ticket) ticket = r.ticket;
      if (
        r.kind !== step.expect ||
        Object.entries(step.check || {}).some(([k, v]) => JSON.stringify(r[k]) !== JSON.stringify(v))
      )
        throw new Error('第 ' + (i + 1) + ' 步与样例不同，已暂停。请核对当前资料。');
      await new Promise((f) => setTimeout(f, 1100));
    }
    if (playing === n) toast('演示完成，可在运行记录中复查。');
  } finally {
    if (playing === n) finish();
  }
}
function tab(id) {
  page = id;
  document.querySelectorAll('main>section').forEach((e) => (e.hidden = e.id !== page));
  document
    .querySelectorAll('nav button')
    .forEach((e) => e.classList.toggle('active', e.dataset.tab === page));
  if (snap) show(snap, true);
}
async function action(el) {
  if (el.dataset.tab) {
    tab(el.dataset.tab);
    return;
  }
  if (!snap) return;
  if (el.id === 'plan') {
    view(!planar);
    return;
  }
  if (el.id === 'resetcamera') {
    handleCamera();
    return;
  }
  if (el.id === 'language') {
    if (playing) return toast('请先停止演示再切换模型');
    ai = !ai;
    await language();
    if (!ai && $('#scenario').value === 'stylist') $('#scenario').value = 'shopping';
    drawChat(snap.state, snap.events);
    return;
  }
  if (el.id === 'play') {
    await demo();
    return;
  }
  if (el.id === 'voice') {
    if (!window.speechSynthesis) {
      toast('此浏览器未提供本机朗读');
      return;
    }
    window.speechSynthesis.getVoices();
    speech = !speech;
    if (!speech) window.speechSynthesis.cancel();
    $('#voice').innerHTML = icon(speech ? 'voice' : 'mute');
    toast(speech ? '已开启本机中文朗读' : '已关闭朗读');
    return;
  }
  if (el.id === 'clockmode') {
    auto = !auto;
    el.innerHTML = icon('timer') + (auto ? '自动推进' : '手动单步');
    return;
  }
  if (el.id === 'dismiss') {
    $('#editor').close();
    return;
  }
  if (playing) finish();
  if (el.id === 'edit') {
    $('#editor p').textContent = '修改下方 JSON 后校验保存。切换地图需先结束会话，修改后仍为模拟数据。';
    editVersion = snap.revision;
    $('#raw').value = JSON.stringify(snap.config, null, 2);
    $('#editor').showModal();
    return;
  }
  if (el.id === 'save') {
    const result = await post({
      cmd: 'publish',
      base: editVersion,
      bundle: JSON.parse($('#raw').value),
    });
    $('#editor').close();
    toast(result.text);
    return;
  }
  if (el.id === 'factory') {
    $('#raw').value = JSON.stringify(await api('demo'), null, 2);
    return;
  }
  if (el.id === 'back') {
    const version = Number($('#versions').value);
    if (version === snap.revision) {
      toast('已是当前版本');
      return;
    }
    const result = await post({ cmd: 'rollback', base: snap.revision, version });
    toast(result.text);
    return;
  }
  const { action: cmd, key, id, seconds, say } = el.dataset;
  if (!cmd) return;
  if (cmd === 'queue') {
    const r = await post({
      cmd: 'say',
      visitor: 'guest-' + (snap.state.serial + 1),
      session: snap.state.sid,
      text: '下一位，等候服务',
    });
    toast(r.text);
    return;
  }
  const event = { cmd };
  if (cmd === 'say') event.text = say;
  if (cmd === 'fault') Object.assign(event, { name: key, active: !snap.state.locks.includes(key) });
  if (cmd === 'presence') event.dwell_ms = 2500;
  if (cmd === 'tick') event.seconds = Number(seconds);
  if (cmd === 'receipt')
    Object.assign(event, { id: Number(id), status: key, attempt: Number(el.dataset.attempt) });
  if (['confirm', 'pause', 'resume', 'cancel', 'end', 'say'].includes(cmd))
    event.session = snap.state.sid;
  const r = await post(event);
  if (['reset', 'end', 'receipt', 'timeout'].includes(cmd) || r.kind === 'timeout') toast(r.text);
}
document.addEventListener('click', (evt) => {
  const el = evt.target.closest('button');
  if (!el || el.closest('form')) return;
  action(el).catch((err) => {
    if ($('#editor').open) $('#editor p').textContent = err.message;
    else toast(err.message);
  });
});
$('#messageForm').addEventListener('submit', async (evt) => {
  evt.preventDefault();
  const text = $('#text').value.trim();
  if (!text || !snap) return;
  if (playing) finish();
  try {
    await post({ cmd: 'say', text, session: snap.state.sid });
    if ($('#text').value.trim() === text) $('#text').value = '';
  } catch (err) {
    toast(err.message);
  }
});
// Transcription is an editable draft, never a command or an automatic send.
const pickAudio = $('#audioFile'),
  audioButton = $('#importAudio');
audioButton.addEventListener('click', () => {
  if (playing || busy) return toast('请先结束演示或等待当前回复');
  if ($('#text').value.trim()) return toast('请先处理当前输入，再导入语音');
  pickAudio.click();
});
pickAudio.addEventListener('change', async () => {
  const file = pickAudio.files[0];
  pickAudio.value = '';
  if (!file || !snap || busy || playing || audioButton.disabled) return;
  if (!file.size || file.size > 4194304) return toast('请选择 4 MiB 以内的语音文件');
  const sid = snap.state.sid,
    serial = snap.state.serial,
    field = $('#text');
  audioButton.disabled = true;
  audioButton.setAttribute('aria-busy', 'true');
  toast('正在本机转写语音…');
  try {
    const res = await fetch('/api/asr', {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file,
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || '转写失败');
    if (playing || busy || field.value || snap.state.sid !== sid || snap.state.serial !== serial)
      return toast('会话或输入有变化，已丢弃这次转写');
    field.value = data.text;
    field.focus();
    toast('已填入识别结果，核对后按回车发送');
  } catch (err) {
    toast(err.message);
  } finally {
    audioButton.disabled = false;
    audioButton.removeAttribute('aria-busy');
  }
});
async function init() {
  await language();
  await refresh();
  setInterval(() => {
    if (!document.hidden) language();
  }, 15000);
  audioButton.hidden = !(await api('asr')).installed;
  scripts = await api('scenarios');
  $('#scenario').innerHTML = [
    ...(scripts.stylist && available ? ['stylist'] : []),
    'shopping',
    'offline',
    'recover',
    'redirect',
  ]
    .map((id) => '<option value="' + id + '">' + esc(scripts[id].title) + '</option>')
    .join('');
  setInterval(async () => {
    if (busy || playing) return;
    const s = snap?.state;
    if (auto && s && (s.phase === 'moving' || snap.summary.tickets.pending) && !document.hidden) {
      try {
        await post({ cmd: 'tick', seconds: 1, at: s.t });
      } catch {
        await refresh();
      }
    } else if (!document.hidden) await refresh();
  }, 1000);
}
init().catch((e) => toast(e.message));
