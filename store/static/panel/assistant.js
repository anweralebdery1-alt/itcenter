/* مساعد القطع — زر طافي في لوحة الإدارة وصفحة البيع المباشر.
 *
 * - يصعد فوق لوحة المفاتيح (visualViewport) فيبقى ظاهراً وأنت تكتب في أي حقل.
 * - اضغط على أي قطعة في النتائج فتُضاف لسلة البيع المباشر:
 *     · داخل صفحة البيع (/pos/) مباشرة للنافذة المفتوحة (window.pawAddToSale)،
 *     · وفي لوحة الإدارة لنفس السلة المحفوظة بالمتصفح (localStorage «pos_carts»)
 *       فتجدها عند فتح البيع، وتتحدّث فوراً إن كانت صفحة البيع مفتوحة بتبويب آخر.
 * - قائمة مواد ← «🛒 تجهيز البيع»: كل المتوفر بنافذة بيع (جديدة إن كانت الحالية فيها مواد) ثم صفحة البيع
 *   والسلة مفتوحة. واختيار قطعة غير الأولى بالنتائج يُعلّم العقل (store/brain.py) لنفس السؤال.
 * - رسالة زبون منسوخة كما هي: التحية والمقدمة تظهر «📝 من الرسالة» ولا تُحسب قطعاً، و«مع التوصيل» ← سطر الأجرة.
 * - ما لم يفهمه العقل: يُعرض الجواب فوراً ثم يسأل النموذج اللغوي المحلي بالخلفية (data-think) فيضيف «🤖» إن وجد أحسن.
 * الإعدادات من وسم السكربت: data-api, data-learn, data-think, data-page, data-ctx (admin|pos), data-pos, data-csrf, data-base.
 */
(function () {
  'use strict';
  var me = document.currentScript;
  if (!me || window.__pawLoaded) return;
  window.__pawLoaded = true;
  var CFG = {
    api: me.dataset.api, learn: me.dataset.learn || '', think: me.dataset.think || '', page: me.dataset.page, ctx: me.dataset.ctx || 'admin',
    pos: me.dataset.pos === '1', csrf: me.dataset.csrf || '', base: parseInt(me.dataset.base, 10) || 18
  };
  var CARTS_KEY = 'pos_carts', LOG_KEY = 'paw_log', OPEN_KEY = 'paw_open', PREFILL_KEY = 'pa_prefill';
  var ST = { ok: ['ok', 'متوفر'], partial: ['warn', 'جزئي'], out: ['bad', 'نافد'], missing: ['bad', 'غير موجود'] };
  // الصفحة الكاملة لمساعد القطع: بلا زر طافي، فقط «أضف للبيع» و«تجهيز البيع» لنفس السلة
  window.pawAddItem = function (it, qty) { return addToSale(it, qty); };
  window.pawPrepare = function (rows) { return prepare(rows); };
  if (me.dataset.nofab === '1') return;

  function fmt(n) { return Math.round(Number(n) || 0).toLocaleString('en-US'); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function el(html) { var d = document.createElement('div'); d.innerHTML = html.trim(); return d.firstChild; }
  function csrf() {
    if (CFG.csrf) return CFG.csrf;
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }
  function say(msg, kind) {
    if (window.pnToast) window.pnToast(msg, kind || 'ok');
    else if (typeof window.toast === 'function') window.toast(msg, 1800);
    else {
      var t = root.querySelector('.paw-toast');
      t.textContent = msg; t.classList.add('on');
      clearTimeout(t._h); t._h = setTimeout(function () { t.classList.remove('on'); }, 2200);
    }
  }
  function lineCount(text) { return text.split('\n').filter(function (l) { return l.trim(); }).length; }

  // ------------------------------------------------------------------ التصميم
  var css = '' +
    '.paw{--pb:var(--pn-surface,#fff);--pb2:var(--pn-surface-2,#f4f6f9);--ptx:var(--pn-text,#1b1f24);--pmut:var(--pn-muted,#6b7280);' +
    '--pbd:var(--pn-border,#e1e5ea);--ppri:var(--pn-primary,#0B4EA2);--pok:var(--pn-success,#2e7d32);--pbad:var(--pn-danger,#c62828);' +
    '--pwarn:var(--pn-warning,#ef6c00);--pvio:var(--pn-violet,#6d28d9);font-family:inherit;direction:rtl}' +
    '.paw *{box-sizing:border-box}' +
    '.paw-fab{position:fixed;left:16px;bottom:var(--paw-bottom,18px);z-index:9990;width:56px;height:56px;border-radius:50%;border:0;' +
    'background:var(--ppri);color:#fff;box-shadow:0 6px 20px rgba(0,0,0,.28);display:flex;align-items:center;justify-content:center;' +
    'cursor:pointer;transition:bottom .16s ease,transform .12s;-webkit-tap-highlight-color:transparent;padding:0}' +
    '.paw-fab:active{transform:scale(.94)}.paw-fab svg{width:28px;height:28px}' +
    '.paw-fab .paw-dot{position:absolute;top:-3px;right:-3px;min-width:21px;height:21px;border-radius:11px;background:var(--pok);' +
    'color:#fff;font-size:12px;font-weight:800;line-height:21px;padding:0 5px;border:2px solid #fff;display:none}' +
    '.paw.open .paw-fab,.paw.paw-off .paw-fab{display:none}' +
    '.paw-panel{position:fixed;left:16px;bottom:16px;z-index:9991;width:410px;max-width:calc(100vw - 32px);height:min(640px,calc(100vh - 32px));' +
    'background:var(--pb);color:var(--ptx);border:1px solid var(--pbd);border-radius:16px;box-shadow:0 18px 50px rgba(0,0,0,.3);' +
    'display:none;flex-direction:column;overflow:hidden}' +
    '.paw.open .paw-panel{display:flex}' +
    '.paw-head{display:flex;align-items:center;gap:6px;padding:10px 12px;background:#0B4EA2;color:#fff;flex:none}' +
    '.paw-head b{font-size:15px;white-space:nowrap;color:#fff}.paw-head .sp{flex:1}' +
    '.paw-hb{border:1px solid rgba(255,255,255,.35);background:rgba(255,255,255,.18);color:#fff!important;border-radius:9px;min-width:34px;height:32px;font:inherit;font-size:13px;' +
    'cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:4px;padding:0 8px;text-decoration:none!important;white-space:nowrap}' +
    '.paw-hb:hover{background:rgba(255,255,255,.28)}' +
    '.paw-cart{background:rgba(255,255,255,.95)!important;color:var(--pok)!important;font-weight:800}' +
    '.paw-log{flex:1;overflow-y:auto;overscroll-behavior:contain;padding:12px;display:flex;flex-direction:column;gap:10px;background:var(--pb2)}' +
    '.paw-me{align-self:flex-start;background:var(--ppri);color:#fff;border-radius:13px 13px 13px 4px;padding:7px 12px;max-width:88%;' +
    'white-space:pre-wrap;overflow-wrap:anywhere;font-size:14px;line-height:1.6}' +
    '.paw-bot{align-self:stretch;background:var(--pb);border:1px solid var(--pbd);border-radius:13px 13px 4px 13px;padding:10px;font-size:13.5px;line-height:1.65}' +
    '.paw-note{font-weight:700;margin-bottom:7px;white-space:pre-wrap}.paw-note:last-child{margin-bottom:0}' +
    '.paw-err{color:var(--pbad)}' +
    '.paw-chips{display:flex;flex-wrap:wrap;gap:5px;margin-top:8px}' +
    '.paw-chip{border:1px solid var(--pbd);background:var(--pb2);color:var(--ptx);border-radius:999px;padding:4px 11px;font:inherit;font-size:12.5px;font-weight:700;cursor:pointer}' +
    '.paw-chip:hover{border-color:var(--ppri);color:var(--ppri)}' +
    '.paw-items{display:grid;gap:7px}' +
    '.paw-it{display:flex;gap:8px;align-items:center;border:1px solid var(--pbd);border-radius:11px;padding:8px 9px;background:var(--pb);cursor:pointer;' +
    'transition:border-color .15s,background .15s;-webkit-tap-highlight-color:transparent}' +
    '.paw-it:hover{border-color:var(--ppri)}.paw-it.out{opacity:.62}' +
    '.paw-it.added{border-color:var(--pok);background:rgba(46,125,50,.08)}' +
    '.paw-main{flex:1;min-width:0}' +
    '.paw-nm{font-weight:800;font-size:13.5px;overflow-wrap:anywhere;unicode-bidi:plaintext}' +
    '.paw-ar{color:var(--pmut);font-size:12.5px;font-weight:600;overflow-wrap:anywhere;unicode-bidi:plaintext}' +
    '.paw-meta{display:flex;flex-wrap:wrap;gap:4px;margin-top:4px;align-items:center}' +
    '.paw-b{display:inline-block;border-radius:6px;padding:0 6px;font-size:11.5px;font-weight:700;background:var(--pb2);color:var(--pmut);white-space:nowrap}' +
    '.paw-b.ok{background:rgba(46,125,50,.12);color:var(--pok)}.paw-b.bad{background:rgba(198,40,40,.1);color:var(--pbad)}' +
    '.paw-b.warn{background:rgba(239,108,0,.12);color:var(--pwarn)}.paw-b.sku{background:#fff3e0;color:#e65100;font-weight:800}' +
    '.paw-b.in{background:var(--pok);color:#fff}' +
    '.paw-v{font-weight:900;font-size:13px}.paw-v.y{color:var(--pok)}.paw-v.n{color:var(--pbad)}' +
    '.paw-side{display:flex;flex-direction:column;align-items:flex-end;gap:5px;flex:none}' +
    '.paw-pr{font-weight:800;white-space:nowrap;font-variant-numeric:tabular-nums}' +
    '.paw-acts{display:flex;gap:4px}' +
    '.paw-btn{border:1px solid var(--pbd);background:var(--pb);color:var(--ptx);border-radius:8px;height:30px;min-width:30px;padding:0 8px;font:inherit;' +
    'font-size:12.5px;font-weight:700;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:4px;text-decoration:none!important;white-space:nowrap}' +
    '.paw-btn:hover{border-color:var(--ppri);color:var(--ppri)}' +
    '.paw-btn.add{background:var(--pok);border-color:var(--pok);color:#fff}.paw-btn.add:hover{color:#fff;filter:brightness(1.08)}' +
    '.paw-btn.add[disabled]{opacity:.45;cursor:not-allowed}' +
    '.paw-foot{display:flex;flex-wrap:wrap;gap:6px;margin-top:9px}' +
    '.paw-sum{display:flex;flex-wrap:wrap;gap:4px;align-items:center;margin-bottom:7px}' +
    '.paw-sum .tot{margin-inline-start:auto;font-weight:800}' +
    '.paw-rows{display:grid;gap:5px}' +
    '.paw-row{border:1px solid var(--pbd);border-inline-start:4px solid var(--pbd);border-radius:9px;padding:6px 8px;background:var(--pb)}' +
    '.paw-row.st-ok{border-inline-start-color:var(--pok)}.paw-row.st-partial{border-inline-start-color:var(--pwarn)}' +
    '.paw-row.st-out,.paw-row.st-missing{border-inline-start-color:var(--pbad)}' +
    '.paw-row .top{display:flex;gap:6px;align-items:flex-start}.paw-row .q{font-weight:800;color:var(--pmut);white-space:nowrap}' +
    '.paw-row .n{flex:1;min-width:0;font-weight:700;overflow-wrap:anywhere;unicode-bidi:plaintext}' +
    '.paw-row .req{display:block;font-weight:600;color:var(--pmut);font-size:12px}' +
    '.paw-row .p{white-space:nowrap;font-weight:800;font-variant-numeric:tabular-nums}' +
    '.paw-alt{display:inline-flex;margin-top:5px;border:1px dashed var(--pvio);background:rgba(109,40,217,.07);color:var(--ptx);border-radius:8px;' +
    'padding:3px 8px;font:inherit;font-size:12px;cursor:pointer;text-align:start;overflow-wrap:anywhere}' +
    '.paw-ctx{border:1px dashed var(--pbd);border-radius:9px;padding:5px 9px;margin-bottom:7px;background:var(--pb2);font-size:12.5px}' +
    '.paw-ctx summary{cursor:pointer;font-weight:700;color:var(--pmut)}.paw-ctx div{white-space:pre-wrap;color:var(--pmut);margin-top:4px;unicode-bidi:plaintext}' +
    '.paw-ship{display:block;margin-bottom:7px;font-weight:700;color:var(--ppri)}' +
    '.paw-row.st-ship{border-inline-start-color:var(--ppri)}' +
    '.paw-ai-b{display:inline-block;border-radius:6px;padding:0 6px;font-size:11.5px;font-weight:700;background:rgba(109,40,217,.1);color:var(--pvio);margin-inline-start:4px}' +
    '.paw-think{margin-top:8px;font-size:12.5px;font-weight:700;color:var(--pvio)}' +
    '.paw-think i{display:inline-block;width:5px;height:5px;border-radius:50%;background:currentColor;margin:0 2px;animation:pawb 1s infinite}' +
    '.paw-think i:nth-child(2){animation-delay:.15s}.paw-think i:nth-child(3){animation-delay:.3s}' +
    '.paw-aibox{margin-top:10px;padding-top:9px;border-top:1px dashed var(--pvio)}' +
    '.paw-typing i{display:inline-block;width:6px;height:6px;border-radius:50%;background:currentColor;margin:0 2px;animation:pawb 1s infinite}' +
    '.paw-typing i:nth-child(2){animation-delay:.15s}.paw-typing i:nth-child(3){animation-delay:.3s}' +
    '@keyframes pawb{0%,80%,100%{opacity:.25}40%{opacity:1}}' +
    '.paw-form{display:flex;gap:7px;align-items:flex-end;padding:9px 10px;border-top:1px solid var(--pbd);background:var(--pb);flex:none}' +
    '.paw-form textarea{flex:1;resize:none;min-height:42px;max-height:30vh;border:1px solid var(--pbd);border-radius:11px;padding:9px 11px;' +
    'font:inherit;font-size:16px;line-height:1.45;background:var(--pb);color:var(--ptx);outline:none}' +
    '.paw-form textarea:focus{border-color:var(--ppri);box-shadow:0 0 0 2px rgba(11,78,162,.18)}' +
    '.paw-send{width:44px;height:42px;border-radius:11px;border:0;background:var(--ppri);color:#fff;font-size:18px;cursor:pointer;flex:none}' +
    '.paw-send[disabled]{opacity:.5}' +
    '.paw-hint{font-size:11.5px;color:var(--pmut);padding:0 12px 6px;background:var(--pb)}' +
    '.paw-toast{position:fixed;left:50%;top:70px;transform:translateX(-50%);z-index:9995;background:#111;color:#fff;padding:9px 15px;' +
    'border-radius:10px;font-size:14px;display:none;max-width:90vw}.paw-toast.on{display:block}' +
    // صفحة البيع: أزرار ＋ والتعديل على اليسار، فالزر الطافي على اليمين (فوق صور المواد فقط)
    '.paw.side-r .paw-fab{left:auto;right:16px}.paw.side-r .paw-fab .paw-dot{right:auto;left:-3px}' +
    '.paw.side-r .paw-panel{left:auto;right:16px}' +
    '@media (max-width:700px){' +
    '.paw-fab{left:12px}.paw.side-r .paw-fab{left:auto;right:12px}.paw.side-r .paw-panel{left:0;right:0}' +
    '.paw-panel{left:0;right:0;width:auto;max-width:none;top:var(--paw-top,0);bottom:auto;height:var(--paw-h,100vh);border-radius:0;border:0}' +
    '}' +
    '@media print{.paw{display:none!important}}';

  var BOT_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 4v4M9 13h.01M15 13h.01M9.5 16.5h5"/><path d="M2 13v3M22 13v3"/></svg>';

  var root = document.createElement('div');
  root.className = 'paw' + (CFG.ctx === 'pos' ? ' side-r' : '');
  root.innerHTML =
    '<style>' + css + '</style>' +
    '<button type="button" class="paw-fab" aria-label="مساعد القطع" title="مساعد القطع — اسأل عن قطعة">' + BOT_SVG + '<span class="paw-dot"></span></button>' +
    '<div class="paw-panel" role="dialog" aria-label="مساعد القطع">' +
      '<div class="paw-head"><b>🤖 مساعد القطع</b><span class="sp"></span>' +
        (CFG.pos ? '<a class="paw-hb paw-cart" data-cart href="/pos/" title="سلة البيع المباشر">🧾 <span data-cc>0</span></a>' : '') +
        (CFG.ctx === 'admin' && CFG.page ? '<a class="paw-hb" data-full href="' + esc(CFG.page) + '" title="الصفحة الكاملة (جدول القائمة، الطباعة، واتساب)">⤢</a>' : '') +
        '<button type="button" class="paw-hb" data-new title="محادثة جديدة">⟲</button>' +
        '<button type="button" class="paw-hb" data-close title="إغلاق (Esc)">✕</button></div>' +
      '<div class="paw-log" aria-live="polite"></div>' +
      '<form class="paw-form" autocomplete="off"><textarea rows="1" placeholder="اسم القطعة أو وصفها، أو الصق قائمة مواد…" aria-label="سؤالك"></textarea>' +
        '<button type="submit" class="paw-send" aria-label="إرسال">➤</button></form>' +
      '<div class="paw-hint">' + (CFG.pos ? 'اضغط على القطعة لتُضاف لسلة البيع · ' : '') + 'Enter للإرسال</div>' +
    '</div><div class="paw-toast"></div>';

  var fab, panel, log, form, input, sendBtn, busy = false, history = [];

  function mount() {
    document.body.appendChild(root);
    fab = root.querySelector('.paw-fab');
    panel = root.querySelector('.paw-panel');
    log = root.querySelector('.paw-log');
    form = root.querySelector('.paw-form');
    input = form.querySelector('textarea');
    sendBtn = form.querySelector('.paw-send');

    fab.addEventListener('click', function () { open(); });
    root.querySelector('[data-close]').addEventListener('click', close);
    root.querySelector('[data-new]').addEventListener('click', function () { history = []; saveLog(); drawIntro(); input.focus(); });
    var full = root.querySelector('[data-full]');
    if (full) full.addEventListener('click', function () {
      var t = input.value.trim();
      if (t) { try { localStorage.setItem(PREFILL_KEY, JSON.stringify({ text: t, t: Date.now() })); } catch (e) {} }
    });
    var cartLink = root.querySelector('[data-cart]');
    if (cartLink && CFG.ctx === 'pos') cartLink.addEventListener('click', function (e) {
      e.preventDefault(); close();
      if (typeof window.openCart === 'function') window.openCart();
    });
    form.addEventListener('submit', function (e) { e.preventDefault(); send(); });
    input.addEventListener('input', grow);
    input.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter' || e.isComposing) return;
      var multi = lineCount(input.value) >= 2;
      if ((multi && (e.ctrlKey || e.metaKey)) || (!multi && !e.shiftKey)) { e.preventDefault(); send(); }
    });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && root.classList.contains('open')) close(); });
    log.addEventListener('click', function (e) {
      var chip = e.target.closest('[data-ask]');
      if (chip) { input.value = chip.dataset.ask; send(); }
    });

    // فوق لوحة المفاتيح
    var vv = window.visualViewport;
    if (vv) { vv.addEventListener('resize', place); vv.addEventListener('scroll', place); }
    window.addEventListener('resize', place);
    document.addEventListener('focusin', function () { setTimeout(place, 60); setTimeout(place, 350); });
    document.addEventListener('focusout', function () { setTimeout(place, 60); setTimeout(place, 350); });
    window.addEventListener('storage', function (e) { if (e.key === CARTS_KEY) cartCount(); });
    place(); cartCount();

    loadLog();
    if (history.length) replay(); else drawIntro();
    try {
      if (sessionStorage.getItem(OPEN_KEY) === '1' && window.innerWidth > 700) open(true);
    } catch (e) {}
  }

  function place() {
    var vv = window.visualViewport, kb = 0;
    if (vv && !(vv.scale > 1.05)) kb = Math.max(0, window.innerHeight - vv.height - vv.offsetTop);
    var base = typeof window.pawBase === 'function' ? window.pawBase() : CFG.base;
    // الصفحة تخفي الزر مؤقتاً (مثل سلة البيع مفتوحة فوق الشاشة)
    root.classList.toggle('paw-off', typeof window.pawHidden === 'function' && !!window.pawHidden());
    root.style.setProperty('--paw-bottom', (kb > 60 ? kb + 10 : base) + 'px');
    if (vv) {
      root.style.setProperty('--paw-top', Math.max(0, vv.offsetTop) + 'px');
      root.style.setProperty('--paw-h', vv.height + 'px');
    } else {
      root.style.removeProperty('--paw-top'); root.style.removeProperty('--paw-h');
    }
  }
  window.pawPlace = place;

  function grow() { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, window.innerHeight * 0.3) + 'px'; }

  function open(silent) {
    root.classList.add('open');
    try { sessionStorage.setItem(OPEN_KEY, '1'); } catch (e) {}
    if (!input.value && typeof window.pawPrefill === 'function') {
      var t = (window.pawPrefill() || '').trim();
      if (t) { input.value = t; grow(); }
    }
    place(); cartCount();
    log.scrollTop = log.scrollHeight;
    if (!silent) setTimeout(function () { input.focus(); }, 30);
  }
  function close() {
    root.classList.remove('open');
    try { sessionStorage.setItem(OPEN_KEY, '0'); } catch (e) {}
    input.blur();
  }
  // للصفحات: افتح المساعد واسأله مباشرة (مثلاً «لا توجد نتائج» في بحث البيع)
  window.pawAsk = function (text) { open(true); input.value = text || ''; grow(); if (input.value.trim()) send(); else input.focus(); };

  // ------------------------------------------------------------------ سلة البيع
  function readCarts() {
    try {
      var s = JSON.parse(localStorage.getItem(CARTS_KEY) || 'null');
      if (s && Array.isArray(s.carts) && s.carts.length) return s;
    } catch (e) {}
    return { carts: [{ id: Date.now() + Math.random(), lines: {}, buyer: '', phone: '', disc: '0', date: '', dateEdited: false,
                       quote: false, edit: null, undo: [] }], cur: 0 };
  }
  function cartCount() {
    if (!CFG.pos) return;
    var n = 0;
    if (typeof window.pawCartCount === 'function') n = window.pawCartCount();
    else {
      var s = readCarts(), c = s.carts[Math.min(s.cur || 0, s.carts.length - 1)] || {};
      Object.keys(c.lines || {}).forEach(function (k) { n += Number(c.lines[k].q) || 0; });
    }
    var cc = root.querySelector('[data-cc]');
    if (cc) cc.textContent = n;
    var dot = root.querySelector('.paw-dot');
    dot.textContent = n; dot.style.display = n ? 'block' : 'none';
  }
  // ← {ok, added, inCart, msg}
  function addToSale(it, qty) {
    qty = Math.max(1, parseInt(qty, 10) || 1);
    if (!it.uuid) return { ok: false, msg: 'تعذّر تحديد القطعة' };
    if (typeof window.pawAddToSale === 'function') return window.pawAddToSale(it, qty);
    var s = readCarts(), cur = Math.min(s.cur || 0, s.carts.length - 1), c = s.carts[cur];
    c.lines = c.lines || {}; c.undo = c.undo || [];
    var line = c.lines[it.uuid], have = line ? (Number(line.q) || 0) : 0;
    var held = (c.edit && !c.edit.quote0 && c.edit.orig) ? (c.edit.orig[it.uuid] || 0) : 0;
    var room = c.quote ? qty : Math.min(qty, it.stock + held - have);
    if (room <= 0) return { ok: false, msg: have ? 'بالسلة ' + have + ' — لا توجد كمية أكثر (المتوفر ' + (it.stock + held) + ')' : 'غير متوفرة بالمخزن' };
    c.undo.push(JSON.stringify({ lines: c.lines, quote: !!c.quote }));
    if (c.undo.length > 15) c.undo = c.undo.slice(-15);
    if (!line) line = c.lines[it.uuid] = { u: it.uuid, n: it.full || it.name, s: it.sku || '', p: it.price || 0, q: 0 };
    line.q = have + room;
    s.cur = cur;
    try { localStorage.setItem(CARTS_KEY, JSON.stringify(s)); } catch (e) { return { ok: false, msg: 'تعذّر الحفظ بالمتصفح' }; }
    return { ok: true, added: room, inCart: line.q };
  }
  // «🛒 تجهيز البيع»: rows = [{it, qty, price}] ← نافذة بيع فيها كل المتوفر، ثم صفحة البيع والسلة مفتوحة
  function prepare(rows) {
    rows = (rows || []).filter(function (r) { return r && r.it && r.it.uuid && r.qty > 0; });
    if (!rows.length) return { ok: false, msg: 'لا يوجد متوفر للتجهيز' };
    if (typeof window.pawPrepareSale === 'function') {          // داخل صفحة البيع: نافذة جديدة والسلة تُفتح
      var done = window.pawPrepareSale(rows);
      if (done && done.ok && root.classList.contains('open')) close();
      return done;
    }
    var s = readCarts(), cur = Math.min(s.cur || 0, s.carts.length - 1), c = s.carts[cur];
    var busy = c && (Object.keys(c.lines || {}).length || c.edit || (c.buyer || '').trim());
    if (busy) {
      c = { id: Date.now() + Math.random(), lines: {}, buyer: '', phone: '', disc: '0', date: '', dateEdited: false,
            quote: false, edit: null, undo: [] };
      s.carts.push(c); cur = s.carts.length - 1;
    }
    c.lines = c.lines || {};
    var n = 0, pieces = 0;
    rows.forEach(function (r) {
      var q = Math.min(r.qty, Math.max(0, r.it.stock || 0));
      if (q <= 0) return;
      var line = c.lines[r.it.uuid] || (c.lines[r.it.uuid] = { u: r.it.uuid, n: r.it.full || r.it.name, s: r.it.sku || '', p: r.price || r.it.price || 0, q: 0 });
      line.q += q; n++; pieces += q;
    });
    if (!n) return { ok: false, msg: 'لا يوجد متوفر للتجهيز' };
    s.cur = cur;
    try { localStorage.setItem(CARTS_KEY, JSON.stringify(s)); } catch (e) { return { ok: false, msg: 'تعذّر الحفظ بالمتصفح' }; }
    location.href = '/pos/?open=cart';
    return { ok: true, items: n, pieces: pieces, fresh: !!busy };
  }
  function post(url, body) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest' },
      body: JSON.stringify(body)
    }).then(function (r) { return r.json(); });
  }
  // النموذج اللغوي المحلي بالخلفية: الجواب ظاهر، ثم يُعاد رسمه بما فهمه النموذج (إن وجد أحسن)
  function thinkLater(res, q, node) {
    if (!CFG.think || !node) return;
    var isList = res.type === 'list', idx = isList ? (res.rethink || []) : null;
    if (isList ? !idx.length : !res.think) return;
    res.rethink = []; res.think = false;            // مرة واحدة (لا تُعاد عند استرجاع المحادثة)
    var tip = el('<div class="paw-think">🤖 ' + (isList ? 'أفكّر بالأسطر الناقصة والتقريبية (' + idx.length + ')' : 'أفكّر بطلبك أكثر') +
      '… <i></i><i></i><i></i></div>');
    node.appendChild(tip);
    var body = isList ? { lines: idx.map(function (i) { var l = res.lines[i]; return { raw: l.raw, name: l.name, qty: l.qty, had: l.match ? l.match.id : null }; }) } : { q: q };
    var tries = 0;
    (function attempt() {
    post(CFG.think, body).then(function (d) {
      if (d && d.busy && ++tries <= 4) {       // مشغول بطلبات زبائن: نعيد بعد ثوانٍ
        tip.firstChild.nodeValue = '🤖 النموذج مشغول بطلب آخر — أعيد المحاولة… ';
        setTimeout(attempt, 5000);
        return;
      }
      if (!d || !d.ok) throw new Error('');
      if (isList) {
        var found = 0;
        (d.lines || []).forEach(function (nl, k) {
          var i = idx[k];
          if (!nl || nl.ai_none) return;
          if (nl.match) found++;
          res.lines[i] = nl;
        });
        res.ai_note = found ? '🤖 راجعت الأسطر الناقصة والتقريبية: لگيت/صحّحت ' + found + ' منها — معلّمة 🤖، تأكد منها.'
                            : '🤖 راجعت الأسطر الناقصة والتقريبية — ما لگيت أحسن من الموجود.';
      } else if (d.note) {
        res.ai = { note: d.note, items: d.items || [] };
      }
      var fresh = isList ? renderList(res, q) : renderSearch(res, q);
      if (node.parentNode) node.parentNode.replaceChild(fresh, node);
      saveLog();
    }).catch(function () { if (tip.parentNode) tip.parentNode.removeChild(tip); });
    })();
  }
  // اختيار الموظف لقطعة غير المقترحة أولاً ← درس للعقل (يفيد بوت الزبائن أيضاً)
  function learn(q, id) {
    if (!CFG.learn || !q || !id) return;
    try {
      fetch(CFG.learn, { method: 'POST', credentials: 'same-origin', keepalive: true,
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest' },
        body: JSON.stringify({ q: q, id: id }) });
    } catch (e) {}
  }
  function added(card, it, res) {
    if (!res.ok) { say(res.msg || 'تعذّرت الإضافة', 'bad'); return; }
    cartCount();
    var short = (it.name || '').slice(0, 38);
    say('أُضيف للبيع' + (res.added > 1 ? ' ×' + res.added : '') + ': ' + short + ' (بالسلة ' + res.inCart + ')', 'ok');
    if (card) {
      card.classList.add('added');
      var b = card.querySelector('.paw-b.in');
      if (!b) { b = el('<span class="paw-b in"></span>'); card.querySelector('.paw-meta').appendChild(b); }
      b.textContent = '✓ بالسلة ' + res.inCart;
    }
  }

  // ------------------------------------------------------------------ المحادثة
  function saveLog() {
    try { sessionStorage.setItem(LOG_KEY, JSON.stringify(history.slice(-6))); } catch (e) {}
  }
  function loadLog() {
    try { history = JSON.parse(sessionStorage.getItem(LOG_KEY) || '[]') || []; } catch (e) { history = []; }
  }
  function drawIntro() {
    log.innerHTML = '';
    var box = el('<div class="paw-bot"><div class="paw-note">هلا! شنو تحتاج؟</div>' +
      '<div>اكتب اسم القطعة أو وصفها أو فائدتها، أو رقم الحافظة، أو الصق قائمة مواد بأعدادها.' +
      (CFG.pos ? ' <b>اضغط على أي قطعة فتُضاف لسلة البيع المباشر.</b>' : '') + '</div>' +
      '<div class="paw-chips">' +
        '<button type="button" class="paw-chip" data-ask="حساس حرارة ورطوبة">حساس حرارة ورطوبة</button>' +
        '<button type="button" class="paw-chip" data-ask="شي يقيس المسافة">شي يقيس المسافة</button>' +
        '<button type="button" class="paw-chip" data-ask="قطعة تشغل جهاز 220 من الاردوينو">يشغّل جهاز 220</button>' +
        '<button type="button" class="paw-chip" data-ask="ماطور سيرفو">ماطور سيرفو</button>' +
      '</div></div>');
    log.appendChild(box);
  }
  function replay() {
    log.innerHTML = '';
    history.forEach(function (h) { log.appendChild(meBubble(h.q)); log.appendChild(h.r.type === 'list' ? renderList(h.r, h.q) : renderSearch(h.r, h.q)); });
    log.scrollTop = log.scrollHeight;
  }
  function meBubble(text) {
    var n = lineCount(text), b = el('<div class="paw-me"></div>');
    b.textContent = n > 6 ? text.split('\n').filter(function (l) { return l.trim(); }).slice(0, 4).join('\n') + '\n… (' + n + ' سطر)' : text;
    return b;
  }

  function send() {
    var text = input.value.trim();
    if (!text || busy) return;
    busy = true; sendBtn.disabled = true;
    if (!history.length) log.innerHTML = '';
    var mine = meBubble(text);
    log.appendChild(mine);
    var wait = el('<div class="paw-bot paw-typing">أدوّر <i></i><i></i><i></i></div>');
    log.appendChild(wait);
    log.scrollTop = log.scrollHeight;
    input.value = ''; grow();
    fetch(CFG.api, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest' },
      body: JSON.stringify({ text: text, mode: 'auto' })
    }).then(function (r) {
      return r.json().catch(function () { throw new Error(r.status === 403 ? 'غير مسموح — سجّل الدخول من جديد' : 'خطأ في الاتصال بالسيرفر'); });
    }).then(function (res) {
      if (!res.ok) throw new Error(res.error || 'صار خطأ');
      var node = res.type === 'list' ? renderList(res, text) : renderSearch(res, text);
      log.replaceChild(node, wait);
      history.push({ q: text, r: res }); saveLog();
      log.scrollTop = mine.offsetTop - 8;
      thinkLater(res, text, node);
    }).catch(function (err) {
      log.replaceChild(el('<div class="paw-bot"><div class="paw-note paw-err">' + esc(err.message || 'صار خطأ') + '</div></div>'), wait);
      log.scrollTop = log.scrollHeight;
    }).then(function () { busy = false; sendBtn.disabled = false; });
  }

  function badges(it) {
    var h = (it.sku ? '<span class="paw-b sku">#' + esc(it.sku) + '</span>' : '') +
      (it.stock > 0 ? '<span class="paw-b ok">متوفر ' + fmt(it.stock) + '</span>' : '<span class="paw-b bad">نافد</span>') +
      (it.checked ? '<span class="paw-v y" title="مؤكَّد يدوياً ببطاقات التدقيق">✓</span>'
                  : '<span class="paw-v n" title="لم يُؤكَّد بالبطاقات بعد">✗</span>');
    if (it.hidden) h += '<span class="paw-b warn" title="غير ظاهر للزبائن بالموقع">مخفي</span>';
    if (!it.price) h += '<span class="paw-b bad">بلا سعر</span>';
    if (it.confidence === 'low') h += '<span class="paw-b" title="تطابق جزئي">تقريبي</span>';
    return h;
  }

  function itemCard(it, q, idx) {
    var card = el('<div class="paw-it' + (it.stock > 0 ? '' : ' out') + '" title="' + (CFG.pos ? 'اضغط لإضافتها لسلة البيع' : '') + '">' +
      '<div class="paw-main"><div class="paw-nm" dir="auto"></div>' + (it.ar ? '<div class="paw-ar" dir="auto"></div>' : '') +
        '<div class="paw-meta">' + badges(it) + '</div></div>' +
      '<div class="paw-side"><div class="paw-pr">' + (it.price ? fmt(it.price) + ' <small>د.ع</small>' : '—') + '</div>' +
        '<div class="paw-acts">' +
          (it.admin ? '<a class="paw-btn" data-edit href="' + esc(it.admin) + '" target="_blank" rel="noopener" title="تعديل القطعة">✏️</a>' : '') +
          (CFG.pos ? '<button type="button" class="paw-btn add" data-add title="أضف لسلة البيع"' + (it.stock > 0 ? '' : ' disabled') + '>＋</button>' : '') +
        '</div></div></div>');
    card.querySelector('.paw-nm').textContent = it.name;
    if (it.ar) card.querySelector('.paw-ar').textContent = it.ar;
    card.addEventListener('click', function (e) {
      if (e.target.closest('[data-edit]')) return;
      if (!CFG.pos) {
        var t = it.name + (it.sku ? ' (#' + it.sku + ')' : '') + (it.price ? ' — ' + fmt(it.price) + ' د.ع' : '');
        if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(t).then(function () { say('نُسخ الاسم والسعر ✓'); });
        return;
      }
      if (it.stock <= 0) { say('هذه القطعة نافدة — اختر بديلاً', 'bad'); return; }
      var r = addToSale(it, 1);
      added(card, it, r);
      if (r.ok && idx > 0) learn(q, it.id);
    });
    return card;
  }

  function renderSearch(res, q) {
    var box = el('<div class="paw-bot"></div>');
    if (res.note) box.appendChild(el('<div class="paw-note"></div>')).textContent = res.note;
    if (res.items && res.items.length) {
      var list = el('<div class="paw-items"></div>');
      res.items.forEach(function (it, i) { list.appendChild(itemCard(it, q, i)); });
      box.appendChild(list);
    }
    if (res.ai) {
      // ما فهمه النموذج اللغوي — اختيار قطعة منه يُعلّم العقل لنفس السؤال
      var ai = el('<div class="paw-aibox"><div class="paw-note"></div></div>');
      ai.firstChild.textContent = res.ai.note;
      if (res.ai.items && res.ai.items.length) {
        var al = el('<div class="paw-items"></div>');
        res.ai.items.forEach(function (it, i) { al.appendChild(itemCard(it, q, 100 + i)); });
        ai.appendChild(al);
      }
      box.appendChild(ai);
    }
    return box;
  }

  function renderList(res, text) {
    var box = el('<div class="paw-bot"></div>');
    if (res.context && res.context.length) {
      var ctx = el('<details class="paw-ctx"><summary></summary><div dir="auto"></div></details>');
      ctx.firstChild.textContent = '📝 من الرسالة (' + res.context.length + ' سطر ليس قطعاً)';
      ctx.lastChild.textContent = res.context.join('\n');
      box.appendChild(ctx);
    }
    if (res.delivery) {
      box.appendChild(el('<div class="paw-ship"></div>')).textContent = '🚚 طلبوا التوصيل' +
        (res.delivery.province ? ' إلى ' + res.delivery.province + ' — الأجرة ' + fmt(res.delivery.fee) + ' د.ع (مضافة كسطر)' : ' — المحافظة غير مذكورة');
    }
    var lines = (res.lines || []).map(function (l) {
      var it = l.match, st = !it ? 'missing' : it.stock <= 0 ? 'out' : it.stock < l.qty ? 'partial' : 'ok';
      var alt = (l.alternatives || []).filter(function (a) { return a.stock > 0 && (!it || a.id !== it.id); })[0] || null;
      return { l: l, it: it, st: st, alt: alt, q: st === 'ok' ? l.qty : st === 'partial' ? it.stock : 0 };
    });
    if (!lines.length) { box.appendChild(el('<div class="paw-note">ما لگيت أسطر قطع بالقائمة.</div>')); return box; }
    var cnt = { ok: 0, partial: 0, out: 0, missing: 0 }, total = 0;
    lines.forEach(function (x) { if (!x.l.extra) cnt[x.st]++; if (x.q && x.it.price) total += x.q * x.it.price; });
    box.appendChild(el('<div class="paw-sum">' +
      '<span class="paw-b ok">متوفر ' + cnt.ok + '</span>' +
      (cnt.partial ? '<span class="paw-b warn">جزئي ' + cnt.partial + '</span>' : '') +
      (cnt.out + cnt.missing ? '<span class="paw-b bad">غير متوفر ' + (cnt.out + cnt.missing) + '</span>' : '') +
      '<span class="tot">' + fmt(total) + ' د.ع</span></div>'));
    var rows = el('<div class="paw-rows"></div>');
    lines.forEach(function (x) {
      var row = el('<div class="paw-row st-' + (x.l.extra ? 'ship' : x.st) + '"><div class="top"><span class="q">' + fmt(x.l.qty) + '×</span>' +
        '<span class="n" dir="auto"></span><span class="p"></span></div></div>');
      var n = row.querySelector('.n');
      if (x.it) {
        n.textContent = x.it.name;
        var req = el('<span class="req" dir="auto"></span>');
        req.textContent = x.l.extra ? '🚚 ' + x.l.name : '«' + x.l.name + '» · ' + ST[x.st][1] + (x.it.sku ? ' · #' + x.it.sku : '') + (x.st === 'partial' ? ' (المتوفر ' + x.it.stock + ')' : '');
        n.appendChild(req);
        if (x.l.ai) req.appendChild(el('<span class="paw-ai-b" title="فهمه النموذج اللغوي — تأكد أنها المطلوبة"></span>')).textContent = '🤖 ' + x.l.ai;
        row.querySelector('.p').textContent = x.q && x.it.price ? fmt(x.q * x.it.price) : (x.q ? 'بلا سعر' : '');
      } else {
        n.textContent = x.l.name;
        var miss = n.appendChild(el('<span class="req">غير موجود بالمحل</span>'));
        if (x.l.ai) miss.appendChild(el('<span class="paw-ai-b" title="ما فهمه النموذج اللغوي"></span>')).textContent = '🤖 ' + x.l.ai;
      }
      if (x.alt && x.st !== 'ok') {
        var a = el('<button type="button" class="paw-alt" title="' + (CFG.pos ? 'أضف البديل لسلة البيع' : 'بديل متوفر') + '"></button>');
        a.textContent = '💡 بديل: ' + x.alt.name + (x.alt.price ? ' — ' + fmt(x.alt.price) : '') + ' (' + x.alt.stock + ')' + (CFG.pos ? ' ＋' : '');
        if (CFG.pos) a.addEventListener('click', function () {
          var r = addToSale(x.alt, Math.min(x.l.qty - x.q, x.alt.stock));
          if (r.ok) {
            cartCount(); say('أُضيف البديل ×' + r.added + ': ' + x.alt.name.slice(0, 34)); a.disabled = true;
            a.textContent = '✓ ' + a.textContent.replace(/ ＋$/, '');
            learn(x.l.name, x.alt.id);
          } else say(r.msg, 'bad');
        });
        row.appendChild(a);
      }
      rows.appendChild(row);
    });
    box.appendChild(rows);
    if (res.ai_note) box.appendChild(el('<div class="paw-think"></div>')).textContent = res.ai_note;
    var foot = el('<div class="paw-foot"></div>');
    var avail = lines.filter(function (x) { return x.q > 0; });
    if (CFG.pos && avail.length) {
      // تجهيز: كل المتوفر بنافذة بيع ثم صفحة البيع والسلة مفتوحة
      var prep = el('<button type="button" class="paw-btn add" title="كل المتوفر بنافذة بيع ثم فتح البيع المباشر">🛒 تجهيز البيع (' + avail.length + ')</button>');
      prep.addEventListener('click', function () {
        var r = prepare(avail.map(function (x) { return { it: x.it, qty: x.q, price: x.it.price }; }));
        if (r.ok) { say('جُهّز ' + r.items + ' مادة (' + r.pieces + ' قطعة)' + (r.fresh ? ' بنافذة بيع جديدة' : '')); prep.disabled = true; }
        else say(r.msg || 'تعذّر التجهيز', 'bad');
      });
      foot.appendChild(prep);
      var addAll = el('<button type="button" class="paw-btn" title="إضافة المتوفر لنافذة البيع الحالية بدون الانتقال">＋ للسلة الحالية</button>');
      addAll.addEventListener('click', function () {
        var ok = 0, pieces = 0, fail = [];
        avail.forEach(function (x) {
          var r = addToSale(x.it, x.q);
          if (r.ok) { ok++; pieces += r.added; } else fail.push(x.it.name.slice(0, 24));
        });
        cartCount();
        if (ok) say('أُضيف ' + ok + ' مادة (' + pieces + ' قطعة) لسلة البيع' + (fail.length ? ' — تعذّر: ' + fail.length : ''));
        else say(fail.length ? 'لم يُضف شيء — الكميات بالسلة مسبقاً أو نفدت' : 'لا شيء للإضافة', 'bad');
        if (ok) { addAll.disabled = true; addAll.textContent = '✓ أُضيف للسلة'; }
      });
      foot.appendChild(addAll);
    }
    if (CFG.page) {
      var full = el('<a class="paw-btn" href="' + esc(CFG.page) + '" target="_blank" rel="noopener" title="جدول كامل: تغيير القطع، نسخ للزبون، واتساب، طباعة">📋 الجدول الكامل</a>');
      full.addEventListener('click', function () {
        try { localStorage.setItem(PREFILL_KEY, JSON.stringify({ text: text || '', t: Date.now() })); } catch (e) {}
      });
      foot.appendChild(full);
    }
    box.appendChild(foot);
    return box;
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
  else mount();
})();
