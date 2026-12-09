/* Courtside: small helpers, the wipes, the rolling ball, the ticket and the live roster. Every page works without this file. */
(function () {
  "use strict";
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  var esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]; }); };
  var calm = matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* Sign lettering is painted on one letter at a time. */
  $$("[data-paint]").forEach(function (el, row) {
    var text = el.textContent; el.textContent = "";
    var n = row * 9;
    text.split(" ").forEach(function (word, w) {
      if (w) el.append(" ");
      var box = document.createElement("span"); box.style.whiteSpace = "nowrap";
      Array.prototype.forEach.call(word, function (ch) { var s = document.createElement("i"); s.textContent = ch; s.style.setProperty("--i", n++); box.append(s); });
      el.append(box);
    });
  });

  /* Razor wipes: content is uncovered as it scrolls into view. */
  (function () {
    var els = $$("[data-wipe]:not(.in)"); if (!els.length) return;
    if (!("IntersectionObserver" in window)) { els.forEach(function (e) { e.classList.add("in"); }); return; }
    var io = new IntersectionObserver(function (es) { es.forEach(function (e) { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } }); }, { rootMargin: "0px 0px -12% 0px" });
    /* anything already on screen is uncovered straight away; the observer handles the rest as it scrolls in */
    els.forEach(function (el) { if (el.getBoundingClientRect().top < innerHeight * 0.88) el.classList.add("in"); else io.observe(el); });
  })();

  /* The ball rolls along each chalk line as the page scrolls past it. */
  (function () {
    var cuts = $$("[data-cut]"); if (!cuts.length) return;
    var queued = false;
    var run = function () {
      queued = false;
      var vh = innerHeight;
      cuts.forEach(function (c) {
        var p = Math.min(1, Math.max(0, (vh * 0.92 - c.getBoundingClientRect().top) / (vh * 0.62)));
        c.style.setProperty("--cut", p.toFixed(4));
      });
    };
    addEventListener("scroll", function () { if (!queued) { queued = true; requestAnimationFrame(run); } }, { passive: true });
    addEventListener("resize", run); run();
  })();

  /* Copy-to-clipboard buttons: <button data-copy="text"> */
  $$("[data-copy]").forEach(function (btn) {
    var original = btn.textContent;
    btn.addEventListener("click", function () {
      navigator.clipboard.writeText(btn.dataset.copy).then(function () {
        btn.textContent = "Copied";
        setTimeout(function () { btn.textContent = original; }, 1400);
      });
    });
  });

  /* Single-submit forms: mark busy so a slow network can't double-register. */
  $$("form[data-once]").forEach(function (form) {
    form.addEventListener("submit", function () {
      var b = form.querySelector("button[type=submit]");
      if (b) { b.setAttribute("aria-busy", "true"); b.textContent = b.dataset.busy || b.textContent; }
    });
  });

  /* <dialog> openers / closers */
  $$("[data-open-dialog]").forEach(function (btn) {
    btn.addEventListener("click", function () { var d = document.getElementById(btn.dataset.openDialog); if (d && d.showModal) d.showModal(); });
  });
  $$("[data-close-dialog]").forEach(function (btn) { btn.addEventListener("click", function () { btn.closest("dialog").close(); }); });

  /* The ticket beside the sign-in form fills in as the player types. */
  (function () {
    var form = $(".join-form"), ticket = $("#ticket"); if (!form || !ticket) return;
    var set = function (key, val) {
      var dd = ticket.querySelector('[data-t="' + key + '"]'); if (!dd) return;
      var txt = val || " ";
      if (dd.textContent !== txt) { dd.textContent = txt; dd.classList.remove("is-new"); void dd.offsetWidth; dd.classList.add("is-new"); }
    };
    var levelOf = function () {
      var src = form.querySelector("input[name=source]:checked"); if (!src) return "";
      if (src.value === "playtomic") { var v = (form.elements.playtomic_level.value || "").replace(",", "."); return v ? "Playtomic " + v : ""; }
      var pick = form.querySelector("input[name=self_level]:checked"); if (!pick) return "";
      return pick.closest(".pick").querySelector("span").textContent;
    };
    var update = function () {
      set("name", form.elements.namedItem("name").value.trim());
      set("level", levelOf());
      var m = form.querySelector("input[name=membership]:checked"); if (m) set("member", m.value === "member" ? "Member" : "Guest");
    };
    form.addEventListener("input", update); form.addEventListener("change", update); update();
  })();

  /* The stamp comes down once the confirmation ticket is on screen. */
  (function () { var t = $(".ticket[data-stamp]"); if (t) setTimeout(function () { t.classList.add("is-stamped"); }, calm ? 0 : 500); })();

  /* The code page: scan the QR. Over https the live camera runs in the page
     (BarcodeDetector where the browser has it, jsQR on a canvas elsewhere). Over
     plain http, where phones refuse the live camera, the button opens the phone's
     own camera to take a photo of the code and jsQR reads the photo. */
  (function () {
    var btn = $("[data-scan]"), dlg = $("#scan"), file = $("[data-scan-file]"); if (!btn || !dlg) return;
    var note = $("[data-scan-note]"), video = $(".scan__video", dlg), stream = null, raf = 0, done = false;
    var secure = location.protocol === "https:" || /^(localhost|127\.0\.0\.1)$/.test(location.hostname);
    var live = secure && navigator.mediaDevices && navigator.mediaDevices.getUserMedia;
    var say = function (t) { note.hidden = !t; note.textContent = t || ""; };
    var found = function (text) {
      if (done) return; done = true; stop();
      var m = /\/join\/([A-Z0-9]{5})/i.exec(text) || /^([A-Z0-9]{5})$/i.exec(text.trim());
      if (m) { location.href = "/join/" + m[1].toUpperCase(); return; }
      done = false; say("That code isn't one of ours. Try the sheet at the desk.");
    };
    var canvas = document.createElement("canvas"), ctx = canvas.getContext("2d", { willReadFrequently: true });
    var decodeImage = function (img, w, h) {
      /* try a few sizes: phone photos are big and the code may be small in frame */
      var sizes = [640, 960, 1280];
      for (var i = 0; i < sizes.length; i++) {
        var scale = Math.min(1, sizes[i] / Math.max(w, h)), cw = Math.round(w * scale), ch = Math.round(h * scale);
        canvas.width = cw; canvas.height = ch; ctx.drawImage(img, 0, 0, cw, ch);
        var q = window.jsQR && jsQR(ctx.getImageData(0, 0, cw, ch).data, cw, ch);
        if (q && q.data) return q.data;
      }
      return null;
    };
    /* photo route */
    if (file) file.addEventListener("change", function () {
      var f = file.files && file.files[0]; if (!f) return;
      say("Reading the photo…");
      var url = URL.createObjectURL(f), img = new Image();
      img.onload = function () {
        var text = decodeImage(img, img.naturalWidth, img.naturalHeight); URL.revokeObjectURL(url); file.value = "";
        if (text) found(text); else say("Couldn't find a QR code in that photo. Get closer, keep it flat, and try again.");
      };
      img.onerror = function () { say("Couldn't read that photo. Try again."); };
      img.src = url;
    });
    /* live route */
    var detector = ("BarcodeDetector" in window) ? new BarcodeDetector({ formats: ["qr_code"] }) : null;
    var tick = function () {
      if (!stream) return;
      if (video.readyState >= 2) {
        if (detector) detector.detect(video).then(function (codes) { if (codes.length) found(codes[0].rawValue); }).catch(function () {});
        else { var t = decodeImage(video, video.videoWidth, video.videoHeight); if (t) found(t); }
      }
      raf = setTimeout(tick, detector ? 150 : 300);
    };
    var stop = function () {
      clearTimeout(raf);
      if (stream) { stream.getTracks().forEach(function (t) { t.stop(); }); stream = null; }
      video.srcObject = null;
      if (dlg.open) dlg.close();
    };
    btn.addEventListener("click", function () {
      done = false; say("");
      if (!live) { if (file) file.click(); else say("Use your phone's camera app on the QR code instead."); return; }
      navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: false }).then(function (s) {
        stream = s; video.srcObject = s; dlg.showModal(); tick();
      }).catch(function () { if (file) file.click(); else say("Couldn't open the camera. Use your phone's camera app on the QR code."); });
    });
    $("[data-scan-stop]", dlg).addEventListener("click", stop);
    dlg.addEventListener("close", stop);
  })();

  /* Round clocks: count down from when the round started. At zero they say so. */
  (function () {
    var clocks = $$("[data-clock]"); if (!clocks.length) return;
    var pad = function (n) { return (n < 10 ? "0" : "") + n; };
    var tick = function () {
      var now = Date.now();
      clocks.forEach(function (el) {
        var end = Date.parse(el.dataset.start) + Number(el.dataset.minutes) * 60000, left = Math.round((end - now) / 1000);
        if (left <= 0) { el.textContent = "Time"; el.classList.add("is-up"); return; }
        el.textContent = pad(Math.floor(left / 60)) + ":" + pad(left % 60);
        el.classList.toggle("is-last", left <= 60);
      });
    };
    tick(); setInterval(tick, 1000);
  })();

  /* Ending a round with courts still unscored gets a nudge, not a block. */
  $$("form[data-end-round]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      var n = Number(form.dataset.missing || 0);
      if (n && !confirm(n + (n === 1 ? " court has" : " courts have") + " no score yet. End the round anyway? You can still add scores afterwards.")) e.preventDefault();
    });
  });

  /* Score forms save in place so staff never lose their scroll position. */
  $$("form[data-score]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (!window.fetch) return;
      e.preventDefault();
      var btn = form.querySelector("button");
      fetch(form.action, { method: "POST", body: new FormData(form), headers: { Accept: "application/json" } })
        .then(function (r) { if (!r.ok) throw 0; btn.textContent = "Saved"; form.closest(".court").classList.add("scored"); setTimeout(function () { btn.textContent = "Update"; }, 1200); })
        .catch(function () { form.submit(); });
    });
  });

  /* Draw page: round tabs show one round at a time; "All" shows every round. Finding a name switches to All. */
  (function () {
    var tabs = $("[data-roundtabs]"); if (!tabs) return;
    var views = $$("[data-round]"), picks = $$("[data-round-pick]", tabs);
    var show = function (which) {
      views.forEach(function (v) { v.hidden = which !== "all" && v.dataset.round !== String(which); });
      picks.forEach(function (b) { if (b.dataset.roundPick === String(which)) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current"); });
    };
    picks.forEach(function (b) { b.addEventListener("click", function () { show(b.dataset.roundPick); }); });
    var find = $("[data-find]");
    if (find) find.addEventListener("input", function () { if (find.value.trim()) show("all"); });
    if (location.hash && /^#r\d+$/.test(location.hash)) show(location.hash.slice(2));
  })();

  /* Draw page: "find me". Type a name, courts without it fade back. */
  (function () {
    var find = $("[data-find]"); if (!find) return;
    var courts = $$(".court");
    find.addEventListener("input", function () {
      var q = find.value.trim().toLowerCase();
      courts.forEach(function (c) {
        $$("mark", c).forEach(function (m) { m.replaceWith(m.textContent); });
        if (!q) { c.classList.remove("dim"); return; }
        var hit = false;
        $$(".names span", c).forEach(function (s) {
          var t = s.textContent, i = t.toLowerCase().indexOf(q);
          if (i >= 0) { hit = true; s.innerHTML = esc(t.slice(0, i)) + "<mark>" + esc(t.slice(i, i + q.length)) + "</mark>" + esc(t.slice(i + q.length)); }
        });
        c.classList.toggle("dim", !hit);
      });
    });
  })();

  /* Live roster on the staff page. Polls the same JSON the tournament software can use. */
  var roster = $("[data-roster]");
  if (!roster) return;
  var url = roster.dataset.roster, tbody = roster.querySelector("tbody");
  var countEls = $$("[data-player-count]"), emptyEl = $("[data-roster-empty]"), wrap = roster.closest(".tablewrap") || roster;
  var known = new Set($$("tr[data-id]", tbody).map(function (tr) { return tr.dataset.id; }));
  var conf = JSON.parse(roster.dataset.confidence), divisions = JSON.parse(roster.dataset.divisions || "[]"), code = roster.dataset.code;

  function divisionCell(p) {
    if (!divisions.length) return "";
    var opts = '<option value="">' + esc(p.division) + " · auto</option>" + divisions.map(function (d) {
      return '<option value="' + esc(d) + '"' + (p.division_fixed && p.division === d ? " selected" : "") + ">" + esc(d) + "</option>";
    }).join("");
    return '<td><form method="post" action="/host/' + code + "/players/" + p.id + '/division"><select name="division" onchange="this.form.submit()" aria-label="Division">' + opts + "</select></form></td>";
  }
  function row(p, i) {
    var state = p.sync_state;
    var source = p.source === "playtomic" ? "Playtomic" : p.source === "import" ? "Imported" : p.source === "staff" ? "Added at desk" : "Self · " + ((conf[p.confidence] || [p.confidence])[0]).toLowerCase();
    var status = p.status === "absent" ? '<span class="tag tag--off">Absent</span>' : state === "local" ? "" : '<span class="tag ' + (state === "synced" ? "tag--ok" : state === "failed" ? "tag--off" : "tag--muted") + '" title="' + esc(p.sync_note) + '">' + state + "</span>";
    var sub = [p.membership ? p.membership.charAt(0).toUpperCase() + p.membership.slice(1) : "", p.phone].filter(Boolean).join(" · ");
    var retry = state === "failed" ? '<form method="post" action="/host/' + code + "/players/" + p.id + '/retry" style="display:inline"><button class="linkish" type="submit">Retry</button></form>' : "";
    return '<tr data-id="' + p.id + '" class="' + (p.status === "absent" ? "absent" : "") + '">' +
      '<td class="idx">' + (i + 1) + "</td>" +
      '<td class="name">' + esc(p.name) + (sub ? "<small>" + esc(sub) + "</small>" : "") + "</td>" +
      '<td class="num">' + Number(p.level).toFixed(2) + "</td>" + divisionCell(p) +
      "<td>" + esc(source) + "</td><td>" + status + "</td>" +
      '<td class="r">' + retry +
      '<form method="post" action="/host/' + code + "/players/" + p.id + '/absent" style="display:inline"><button class="linkish" type="submit">' + (p.status === "absent" ? "Back in" : "Absent") + "</button></form>" +
      '<form method="post" action="/host/' + code + "/players/" + p.id + '/remove" style="display:inline" onsubmit="return confirm(\'Remove ' + esc(p.name).replace(/'/g, "\\'") + '?\')"><button class="linkish linkish--off" type="submit">Remove</button></form></td></tr>';
  }
  function render(players) {
    var fresh = players.filter(function (p) { return !known.has(String(p.id)); });
    tbody.innerHTML = players.map(row).join("");
    fresh.forEach(function (p) { var tr = tbody.querySelector('tr[data-id="' + p.id + '"]'); if (tr) { tr.classList.add("new"); setTimeout(function () { tr.classList.remove("new"); }, 1800); } known.add(String(p.id)); });
    var active = players.filter(function (p) { return p.status !== "absent"; }).length;
    countEls.forEach(function (el) { el.textContent = active; });
    if (emptyEl) emptyEl.hidden = players.length > 0;
    wrap.hidden = players.length === 0;
  }
  function tick() {
    if (document.hidden || (document.activeElement && document.activeElement.tagName === "SELECT")) return;
    fetch(url, { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (d) { render(d.players); }).catch(function () {});
  }
  setInterval(tick, 4000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) tick(); });
})();
