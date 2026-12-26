/* لوحة الإدارة — سلوك مشترك لكل الصفحات */
(function () {
  'use strict';

  function ready(fn) {
    if (document.readyState !== 'loading') fn(); else document.addEventListener('DOMContentLoaded', fn);
  }

  // تنبيه صغير أسفل الشاشة
  var toastTimer;
  window.pnToast = function (msg, kind) {
    var t = document.getElementById('pn-toast');
    if (!t) {
      t = document.createElement('div');
      t.id = 'pn-toast';
      t.className = 'pn-toast';
      t.setAttribute('role', 'status');
      document.body.appendChild(t);
    }
    t.textContent = msg;
    t.className = 'pn-toast show' + (kind ? ' ' + kind : '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.className = 'pn-toast' + (kind ? ' ' + kind : ''); }, 2600);
  };

  function csrf() {
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (m) return decodeURIComponent(m[1]);
    var i = document.querySelector('input[name=csrfmiddlewaretoken]');
    return i ? i.value : '';
  }
  window.pnCsrf = csrf;

  // طلب POST بصيغة JSON مع رمز الحماية
  window.pnPost = function (url, data) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf(), 'X-Requested-With': 'XMLHttpRequest' },
      body: JSON.stringify(data || {})
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok || j.ok === false) {
          var e = new Error(j.error || ('خطأ ' + r.status));
          e.data = j;
          throw e;
        }
        return j;
      });
    });
  };

  // نسخ نص للحافظة (مع بديل للمتصفحات القديمة / الصفحات غير الآمنة)
  window.pnCopy = function (text, msg) {
    function ok() { window.pnToast(msg || 'تم النسخ ✓', 'ok'); }
    function fallback() {
      var t = document.createElement('textarea');
      t.value = text; t.setAttribute('readonly', ''); t.style.position = 'fixed'; t.style.opacity = '0';
      document.body.appendChild(t); t.select();
      try { document.execCommand('copy'); ok(); } catch (e) { window.prompt('انسخ:', text); }
      document.body.removeChild(t);
    }
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(ok, fallback);
    else fallback();
  };

  ready(function () {
    var body = document.body;

    // أي زر عليه data-pn-copy ينسخ نصّه (مثل معلومات الزبون في الطلبات)
    document.addEventListener('click', function (e) {
      var b = e.target.closest('[data-pn-copy]');
      if (!b) return;
      e.preventDefault(); e.stopPropagation();
      window.pnCopy(b.getAttribute('data-pn-copy'), b.getAttribute('data-pn-copy-msg') || 'نُسخ ✓');
    });

    // القائمة الجانبية على الهاتف
    var burger = document.getElementById('pn-burger');
    var scrim = document.getElementById('pn-scrim');
    function closeNav() { body.classList.remove('pn-nav-open'); }
    if (burger) burger.addEventListener('click', function () { body.classList.toggle('pn-nav-open'); });
    if (scrim) scrim.addEventListener('click', closeNav);
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closeNav(); });

    // تمييز الصفحة الحالية في القائمة
    var path = location.pathname, best = null, bestLen = 0;
    document.querySelectorAll('.pn-nav-item[href]').forEach(function (a) {
      var href = a.getAttribute('href');
      if (!href || href.charAt(0) !== '/') return;
      if (a.dataset.exact) { if (path === href && href.length > bestLen) { best = a; bestLen = href.length; } return; }
      if (path.indexOf(href) === 0 && href.length > bestLen) { best = a; bestLen = href.length; }
    });
    if (best) {
      best.classList.add('active');
      var side = document.getElementById('pn-side');
      if (side && best.offsetTop > side.clientHeight - 80) side.scrollTop = best.offsetTop - 120;
    }

    // البحث داخل القائمة
    var filter = document.getElementById('pn-nav-filter');
    if (filter) {
      filter.addEventListener('input', function () {
        var q = filter.value.trim();
        document.querySelectorAll('.pn-nav-group').forEach(function (g) {
          var any = false;
          g.querySelectorAll('.pn-nav-item').forEach(function (a) {
            var hit = !q || a.textContent.indexOf(q) !== -1;
            a.hidden = !hit;
            if (hit) any = true;
          });
          g.hidden = !any;
        });
      });
    }

    // قائمة الحساب: تُغلق عند الضغط خارجها
    document.addEventListener('click', function (e) {
      document.querySelectorAll('details.pn-user[open]').forEach(function (d) {
        if (!d.contains(e.target)) d.removeAttribute('open');
      });
    });

    // الفلاتر على الشاشات الصغيرة تُطوى وتُفتح بالضغط على العنوان
    var cf = document.getElementById('changelist-filter');
    if (cf) {
      var h = cf.querySelector('h2');
      var small = window.matchMedia('(max-width: 1100px)');
      var hasActive = !!cf.querySelector('#changelist-filter-clear');
      if (small.matches && !hasActive) cf.classList.add('pn-collapsed');
      if (h) h.addEventListener('click', function () { if (small.matches) cf.classList.toggle('pn-collapsed'); });
    }
  });
})();
