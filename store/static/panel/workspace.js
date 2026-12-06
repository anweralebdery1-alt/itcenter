/* مساحة «المنتجات والأسعار»: تعديل في المكان وحفظ فوري لكل منتج */
(function () {
  'use strict';

  var rowsEl = document.getElementById('ws-rows');
  var cfgEl = document.getElementById('ws-cfg');
  var list = document.getElementById('ws-list');
  if (!rowsEl || !cfgEl || !list) return;
  var rows = JSON.parse(rowsEl.textContent);
  var cfg = JSON.parse(cfgEl.textContent);
  var WS = window.WS || {};
  var state = {};      // id → {row, dirty:{}, auto:null|{buy,sell}, picked}
  var bar = document.getElementById('ws-bar');
  var order = [];

  var ICONS = {
    image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-5-9 9"/>',
    ext: '<path d="M14 4h6v6M20 4l-9 9"/><path d="M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>',
    lock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="m13.5 6.5 4 4"/>',
    save: '<path d="M5 3h11l3 3v15H5z"/><path d="M8 3v5h7V3M8 21v-7h8v7"/>'
  };
  function icon(n, s) {
    s = s || 16;
    return '<svg class="pn-ico" width="' + s + '" height="' + s + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (ICONS[n] || '') + '</svg>';
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function fmt(n) {
    if (n === null || n === undefined || n === '' || !isFinite(n)) return '';
    var x = Number(n);
    return Number.isInteger(x) ? x.toLocaleString('en-US') : x.toLocaleString('en-US', { maximumFractionDigits: 4 });
  }
  // يقبل الأرقام العربية والفواصل: «٧٦٬٥٠٠» → 76500
  function parseNum(v) {
    v = String(v == null ? '' : v).replace(/[٠-٩]/g, function (d) { return '٠١٢٣٤٥٦٧٨٩'.indexOf(d); })
      .replace(/[۰-۹]/g, function (d) { return '۰۱۲۳۴۵۶۷۸۹'.indexOf(d); })
      .replace(/[,\s٬]/g, '').replace('٫', '.');
    if (v === '') return null;
    var x = Number(v);
    return isFinite(x) ? x : NaN;
  }
  function same(a, b) {
    if ((a === null || a === undefined) && (b === null || b === undefined)) return true;
    if (a === null || b === null || a === undefined || b === undefined) return false;
    return Math.abs(Number(a) - Number(b)) < 1e-9;
  }

  // ---- نفس معادلة الخادم (compute_prices) للمعاينة فقط؛ الخادم هو المرجع عند الحفظ ----
  function tierFor(usd) {
    for (var i = 0; i < cfg.tiers.length; i++) {
      var t = cfg.tiers[i];
      if (t[1] === null || usd < t[1]) return [t[2], t[3]];
    }
    var last = cfg.tiers[cfg.tiers.length - 1];
    return [last[2], last[3]];
  }
  function roundSell(x) {
    x = Math.round(x * 1e6) / 1e6;
    if (x <= 0) return 0;
    var step = x > cfg.round_threshold ? cfg.step_high : cfg.step_low;
    return Math.ceil(x / step) * step;
  }
  function compute(row, usd) {
    if (!usd || usd <= 0 || row.locked) return null;
    var t = tierFor(usd);
    var ship = row.ship_override !== null ? row.ship_override : t[0];
    var buy = usd * cfg.rate * (1 + ship / 100);
    var sell = Math.max(buy * (1 + t[1] / 100), row.floor || 0);
    return { buy: Math.round(buy / 50) * 50, sell: roundSell(sell), ship: ship, profit: t[1] };
  }

  var FIELDS = { price_usd: 'usd', buy_price: 'buy', sell_price: 'sell', competitor_price: 'comp', name: 'name' };
  function orig(row, f) { return row[FIELDS[f]]; }

  function linksHtml(r) {
    var q = encodeURIComponent(r.eng || r.name || '');
    var out = ['<a href="/product/' + r.id + '/" target="_blank" rel="noopener">' + icon('ext', 13) + 'كيف يبدو في الموقع</a>'];
    function a(url, t) { return '<a href="' + esc(url) + '" target="_blank" rel="noopener">' + icon('ext', 13) + t + '</a>'; }
    function find(url, t) { return '<a class="find" href="' + esc(url) + '" target="_blank" rel="noopener">' + icon('search', 13) + t + '</a>'; }
    out.push(r.alibaba ? a(r.alibaba, 'علي بابا') : find('https://www.alibaba.com/trade/search?SearchText=' + q, 'ابحث في علي بابا'));
    if (r.aliexpress) out.push(a(r.aliexpress, 'علي إكسبريس'));
    out.push(r.competitor_url ? a(r.competitor_url, 'المنافس') : find('https://ardunic.com/products?search=' + q, 'ابحث في أردونك'));
    return out.join('');
  }

  function field(f, label, val, cls) {
    return '<label class="ws-f ' + (cls || '') + '"><span>' + label + '</span>' +
      '<input type="text" inputmode="decimal" data-f="' + f + '" value="' + esc(fmt(val)) + '"' + (WS.canChange ? '' : ' disabled') + ' autocomplete="off"></label>';
  }

  function rowHtml(id) {
    var s = state[id], r = s.row;
    var qtyTone = r.qty <= 0 ? 'bad' : (r.qty <= 2 ? 'warn' : '');
    return '<article class="ws-row' + (r.reviewed ? '' : ' is-hidden') + (s.picked ? ' is-picked' : '') + '" data-id="' + r.id + '">' +
      '<label class="ws-chk"><input type="checkbox" class="ws-sel"' + (s.picked ? ' checked' : '') + ' aria-label="تحديد"></label>' +
      '<a class="ws-img" href="' + esc(r.change_url) + '" title="فتح صفحة المنتج">' + (r.img ? '<img src="' + esc(r.img) + '" alt="" loading="lazy">' : icon('image', 22)) + '</a>' +
      '<div class="ws-main">' +
        '<textarea class="ws-name" rows="1" data-f="name" dir="auto" spellcheck="false"' + (WS.canChange ? '' : ' disabled') + '>' + esc(r.name) + '</textarea>' +
        '<div class="ws-meta">' +
          (r.sku ? '<span class="pn-sku" title="رقم الحافظة">حافظة ' + esc(r.sku) + '</span>' : '<span class="pn-badge bad">بلا حافظة</span>') +
          '<span class="pn-badge ' + qtyTone + '">الكمية ' + r.qty + '</span>' +
          (r.featured ? '<span class="pn-badge acc">★ مميّز</span>' : '') +
          (r.needs_review ? '<span class="pn-badge bad">يحتاج انتباهاً</span>' : '') +
          (r.by ? '<span class="pn-badge ok" title="من دقّق المنتج وأكّده">✓ دقّقه ' + esc(r.by) + '</span>' : '<span class="pn-badge">لم يُدقَّق</span>') +
          (r.cat ? '<span class="cat" title="' + esc(r.cat) + '">' + esc(r.cat) + '</span>' : '') +
        '</div>' +
        (r.legacy && r.legacy !== r.name ? '<div class="ws-legacy" title="' + esc(r.legacy) + '">الاسم القديم: ' + esc(r.legacy) + '</div>' : '') +
        '<div class="ws-links">' + linksHtml(r) + '</div>' +
      '</div>' +
      '<div class="ws-prices">' +
        field('price_usd', 'الدولار $', r.usd) + field('buy_price', 'الشراء', r.buy) +
        field('sell_price', 'البيع', r.sell, 'sell') + field('competitor_price', 'المنافس', r.comp) +
        '<div class="ws-info"></div>' +
      '</div>' +
      '<div class="ws-side">' +
        '<label class="pn-switch"><span class="lb">' + (r.reviewed ? 'ظاهر في الموقع' : 'مخفي') + '</span>' +
          '<input type="checkbox" class="ws-vis"' + (r.reviewed ? ' checked' : '') + (WS.canChange ? '' : ' disabled') + '><span class="tr"></span></label>' +
        '<div class="ws-acts">' +
          '<button type="button" class="pn-btn pn-btn-primary pn-btn-sm ws-save" hidden>' + icon('save', 15) + 'حفظ</button>' +
          '<button type="button" class="pn-btn pn-btn-ghost pn-btn-sm ws-lock"' + (WS.canChange ? '' : ' disabled') +
            ' title="' + (r.locked ? 'إلغاء قفل السعر اليدوي' : 'اعتماد السعر الحالي كسعر يدوي لا تغيّره إعادة التسعير') + '">' + icon('lock', 15) + (r.locked ? 'مقفل' : 'قفل') + '</button>' +
          '<a class="pn-btn pn-btn-ghost pn-btn-sm" href="' + esc(r.change_url) + '">' + icon('edit', 15) + 'تعديل</a>' +
        '</div>' +
      '</div>' +
    '</article>';
  }

  function art(id) { return list.querySelector('.ws-row[data-id="' + id + '"]'); }
  function input(a, f) { return a.querySelector('[data-f="' + f + '"]'); }

  function current(id) {
    // القيم الظاهرة الآن (مع المعاينة التلقائية)
    var s = state[id], r = s.row, out = {};
    ['usd', 'buy', 'sell', 'comp'].forEach(function (k) { out[k] = r[k]; });
    Object.keys(s.dirty).forEach(function (f) { if (FIELDS[f] && f !== 'name') out[FIELDS[f]] = s.dirty[f]; });
    if (s.auto) {
      if (!('buy_price' in s.dirty)) out.buy = s.auto.buy;
      if (!('sell_price' in s.dirty)) out.sell = s.auto.sell;
    }
    return out;
  }

  function badge(tone, text, title) {
    return '<span class="pn-badge ' + tone + '"' + (title ? ' title="' + esc(title) + '"' : '') + '>' + text + '</span>';
  }

  function updateInfo(id) {
    var a = art(id); if (!a) return;
    var s = state[id], r = s.row, v = current(id), h = [];
    var verified = (v.usd && v.usd > 0) || r.locked;
    if (r.locked) h.push(badge('pri', '🔒 سعر يدوي مقفل', 'لا تغيّره إعادة التسعير'));
    else if (!verified) h.push(badge('warn', 'سعر غير مؤكَّد', 'اكتب سعر الدولار من علي بابا أو اقفل السعر الحالي'));
    if (v.usd && v.usd > 0 && !r.locked) {
      var c = compute(r, v.usd);
      if (c) h.push(badge('', 'نقل ' + c.ship + '٪ · ربح ' + c.profit + '٪' + (r.ship_override !== null ? ' (نقل خاص)' : '')));
    }
    if (!v.sell || v.sell <= 0) h.push(badge('bad', 'بلا سعر بيع'));
    else if (v.buy && v.buy > 0) {
      var m = Math.round((v.sell - v.buy) / v.buy * 100);
      h.push(badge(m < 0 ? 'bad' : (m < 10 ? 'warn' : 'ok'), 'الهامش ' + m + '٪', 'نسبة الفرق بين البيع والشراء'));
    }
    if (v.comp && v.comp > 0 && v.sell > 0) {
      var d = (v.sell - v.comp) / v.comp, p = Math.round(d * 100);
      var tone = d >= 0.30 ? 'bad' : d >= 0.10 ? 'warn' : d <= -0.30 ? 'pri' : d <= -0.10 ? 'info' : 'ok';
      h.push(badge(tone, 'مقابل المنافس ' + (p > 0 ? '+' : '') + p + '٪'));
    }
    if (r.floor) h.push(badge('', 'لا يقل عن ' + fmt(r.floor), 'أدنى سعر بيع (سعر أردونك)'));
    a.querySelector('.ws-info').innerHTML = h.join('');
  }

  function autosize(t) { t.style.height = 'auto'; t.style.height = (t.scrollHeight + 2) + 'px'; }

  function refreshRowState(id) {
    var a = art(id); if (!a) return;
    var s = state[id];
    var dirty = Object.keys(s.dirty).length > 0;
    a.classList.toggle('is-dirty', dirty);
    a.querySelector('.ws-save').hidden = !dirty;
    updateBar();
  }

  function mount(id, replace) {
    var html = rowHtml(id);
    var tpl = document.createElement('template');
    tpl.innerHTML = html;
    var node = tpl.content.firstChild;
    var old = replace ? art(id) : null;
    if (old) old.replaceWith(node); else list.appendChild(node);
    autosize(node.querySelector('.ws-name'));
    updateInfo(id);
    refreshRowState(id);
  }

  rows.forEach(function (r) { state[r.id] = { row: r, dirty: {}, auto: null, picked: false }; order.push(r.id); });
  order.forEach(function (id) { mount(id, false); });
  requestAnimationFrame(function () { list.querySelectorAll('.ws-name').forEach(autosize); });

  // ---- التعديل ----
  list.addEventListener('input', function (e) {
    var t = e.target, f = t.dataset && t.dataset.f;
    if (!f) return;
    var a = t.closest('.ws-row'), id = +a.dataset.id, s = state[id];
    if (f === 'name') {
      autosize(t);
      if (t.value.trim() === (s.row.name || '').trim()) delete s.dirty.name; else s.dirty.name = t.value;
      t.classList.toggle('chg', 'name' in s.dirty);
      refreshRowState(id);
      return;
    }
    var v = parseNum(t.value);
    if (same(v, orig(s.row, f))) delete s.dirty[f]; else s.dirty[f] = v;
    t.classList.toggle('chg', f in s.dirty);
    t.classList.remove('auto');
    t.style.borderColor = (v !== null && isNaN(v)) ? 'var(--pn-danger)' : '';

    if (f === 'price_usd') {
      var c = ('price_usd' in s.dirty && v && v > 0) ? compute(s.row, v) : null;
      s.auto = c ? { buy: c.buy, sell: c.sell } : null;
      ['buy_price', 'sell_price'].forEach(function (k) {
        if (k in s.dirty) return;          // كتبه يدوياً: لا نلمسه
        var inp = input(a, k), key = FIELDS[k];
        inp.value = fmt(c ? c[key] : s.row[key]);
        inp.classList.toggle('auto', !!c && !same(c[key], s.row[key]));
      });
    }
    updateInfo(id);
    refreshRowState(id);
  });

  function payloadFor(id) {
    var s = state[id], p = {};
    Object.keys(s.dirty).forEach(function (f) { p[f] = s.dirty[f]; });
    // دولار جديد + بيع يدوي: نرسل الشراء المحسوب أيضاً حتى لا يبقى قديماً
    if ('price_usd' in p && ('sell_price' in p) && !('buy_price' in p) && s.auto) p.buy_price = s.auto.buy;
    return p;
  }

  function save(id, extra) {
    var s = state[id], a = art(id);
    var p = Object.assign(payloadFor(id), extra || {});
    var keys = Object.keys(p);
    if (!keys.length) return Promise.resolve(true);
    for (var i = 0; i < keys.length; i++) {
      if (typeof p[keys[i]] === 'number' && isNaN(p[keys[i]])) { pnToast('رقم غير صحيح في «' + keys[i] + '»', 'bad'); return Promise.resolve(false); }
    }
    if ('name' in p && !String(p.name).trim()) { pnToast('الاسم لا يكون فارغاً', 'bad'); return Promise.resolve(false); }
    if (a) a.classList.add('is-saving');
    return pnPost(WS.saveUrl.replace('{id}', id), p).then(function (res) {
      s.row = res.row; s.dirty = {}; s.auto = null;
      mount(id, true);
      pnToast(res.changed && res.changed.length ? 'تم الحفظ ✓' : 'لا تغيير', 'ok');
      return true;
    }).catch(function (err) {
      var b = art(id); if (b) b.classList.remove('is-saving');
      pnToast(err.message || 'تعذّر الحفظ', 'bad');
      return false;
    });
  }

  list.addEventListener('keydown', function (e) {
    var t = e.target;
    if (!t.dataset || !t.dataset.f) return;
    var id = +t.closest('.ws-row').dataset.id;
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); save(id); }
    if (e.key === 'Escape') { state[id].dirty = {}; state[id].auto = null; mount(id, true); }
  });

  list.addEventListener('click', function (e) {
    var a = e.target.closest('.ws-row'); if (!a) return;
    var id = +a.dataset.id, s = state[id];
    if (e.target.closest('.ws-save')) { save(id); return; }
    if (e.target.closest('.ws-lock')) {
      if (s.row.locked) {
        var msg = s.row.usd ? 'إلغاء القفل سيعيد حساب الشراء والبيع من السعر الدولاري (' + fmt(s.row.usd) + '$). متابعة؟' : 'إلغاء قفل السعر اليدوي؟';
        if (!confirm(msg)) return;
      }
      save(id, { price_locked: !s.row.locked });
    }
  });

  list.addEventListener('change', function (e) {
    var t = e.target, a = t.closest('.ws-row'); if (!a) return;
    var id = +a.dataset.id, s = state[id];
    if (t.classList.contains('ws-vis')) {
      var v = current(id);
      if (t.checked && (!v.sell || v.sell <= 0) && !confirm('سعر البيع صفر — إظهاره في الموقع هكذا؟')) { t.checked = false; return; }
      save(id, { reviewed: t.checked }).then(function (ok) { if (!ok) t.checked = !t.checked; });
    }
    if (t.classList.contains('ws-sel')) {
      s.picked = t.checked;
      a.classList.toggle('is-picked', t.checked);
      updateBar();
    }
  });

  // ---- التحديد والشريط السفلي ----
  function picked() { return order.filter(function (id) { return state[id].picked; }); }
  function dirtyIds() { return order.filter(function (id) { return Object.keys(state[id].dirty).length; }); }
  function updateBar() {
    var p = picked().length, d = dirtyIds().length;
    document.getElementById('ws-nsel').textContent = p;
    document.getElementById('ws-ndirty').textContent = d;
    ['ws-bar-sel', 'ws-show', 'ws-hide'].forEach(function (x) { document.getElementById(x).hidden = !p; });
    ['ws-bar-dirty', 'ws-saveall'].forEach(function (x) { document.getElementById(x).hidden = !d; });
    bar.hidden = !(p || d);
  }
  var all = document.getElementById('ws-all');
  if (all) all.addEventListener('change', function () {
    order.forEach(function (id) {
      state[id].picked = all.checked;
      var a = art(id);
      a.classList.toggle('is-picked', all.checked);
      a.querySelector('.ws-sel').checked = all.checked;
    });
    updateBar();
  });
  function bulk(action) {
    var ids = picked(); if (!ids.length) return;
    pnPost(WS.bulkUrl, { ids: ids, action: action }).then(function (res) {
      ids.forEach(function (id) {
        state[id].row.reviewed = action === 'show';
        if (action === 'show') state[id].row.needs_review = false;
        state[id].picked = false;
        mount(id, true);
      });
      if (all) all.checked = false;
      updateBar();
      pnToast((action === 'show' ? 'أُظهر ' : 'أُخفي ') + res.updated + ' منتج', 'ok');
    }).catch(function (err) { pnToast(err.message, 'bad'); });
  }
  document.getElementById('ws-show').addEventListener('click', function () { bulk('show'); });
  document.getElementById('ws-hide').addEventListener('click', function () { bulk('hide'); });
  function saveAll() {
    var ids = dirtyIds(), done = 0;
    return ids.reduce(function (pr, id) {
      return pr.then(function () { return save(id).then(function (ok) { if (ok) done++; }); });
    }, Promise.resolve()).then(function () { if (ids.length > 1) pnToast('حُفظ ' + done + ' من ' + ids.length, done === ids.length ? 'ok' : 'bad'); });
  }
  document.getElementById('ws-saveall').addEventListener('click', saveAll);
  document.addEventListener('keydown', function (e) {
    if ((e.ctrlKey || e.metaKey) && (e.key === 's' || e.key === 'S')) { e.preventDefault(); saveAll(); }
  });
  window.addEventListener('beforeunload', function (e) {
    if (dirtyIds().length) { e.preventDefault(); e.returnValue = ''; }
  });
})();
