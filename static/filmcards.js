/* GlassArchive · temporary protective-film removal card workbench (GS-202). */
"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const esc = (value) => String(value === null || value === undefined ? "—" : value)
    .replace(/[&<>"']/g, (ch) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch]));
  const num = (value, digits = 3) => (value === null || value === undefined || Number.isNaN(Number(value))
    ? "—" : Number(value).toFixed(digits));
  const STATUS_TEXT = {
    draft: "草稿", collected: "已签发·已领取", recheck_pending: "新照复核待核",
    recheck_confirmed: "新照复核确认", completion_pending: "完工缺像待核",
    completed: "完工核验通过", returned: "退回·多揭膜", completion_mismatch: "完工读数不符",
  };
  const VERDICT_TEXT = {
    confirmed: "顺序确认", blocked: "罩挡缺证·待核", conflict: "读数矛盾·待核",
    verified: "两点核验通过", returned: "另膜被拿·退回", pending: "缺像·待核", mismatch: "读数不符",
  };

  let currentId = null;
  let currentCard = null;

  async function api(url, options) {
    const response = await fetch(url, options);
    let data = null;
    try { data = await response.json(); } catch (_) { /* non-JSON error */ }
    if (!response.ok) throw new Error((data && data.error) || ("Request failed (" + response.status + ")"));
    return data;
  }
  const postJSON = (body) => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  function badge(text, cls) { return '<span class="fc-badge ' + (cls || "") + '">' + esc(text) + "</span>"; }
  function notice(message, error) {
    const box = $("fc-notice");
    if (!box) return;
    box.textContent = message;
    box.className = "fc-notice" + (error ? " error" : " ok");
    box.hidden = false;
    window.setTimeout(() => { box.hidden = true; }, 6000);
  }
  const fail = (error) => { console.error(error); notice(error.message || String(error), true); };

  function statusBadge(status) {
    return badge(STATUS_TEXT[status] || status, "fc-status fc-status-" + esc(status));
  }

  async function refreshList() {
    const data = await api("/api/film-cards");
    cards = data.cards || [];
    $("filmcard-count").textContent = cards.length ? String(cards.length) : "";
    const list = $("fc-card-list");
    if (!cards.length) {
      list.innerHTML = '<p class="fc-muted">No removal card yet. Run scripts/film_round202.py seed or POST /api/film-cards.</p>';
      return cards;
    }
    list.innerHTML = cards.map((c) => `
      <button type="button" class="fc-card-item ${c.id === currentId ? "active" : ""}" data-id="${esc(c.id)}">
        <strong>${esc(c.id)}</strong>
        <span>${esc(c.title)}</span>
        <span class="fc-card-meta">${badge(STATUS_TEXT[c.status] || c.status, "fc-status fc-status-" + esc(c.status))}
          ${c.signed_film ? badge("签 " + c.signed_film, "fc-ok") : ""}
          ${c.collected_film ? badge("领 " + c.collected_film, "fc-collect") : ""}</span>
        <small>${esc(c.updated_at || "")}</small>
      </button>`).join("");
    list.querySelectorAll(".fc-card-item").forEach((btn) =>
      btn.addEventListener("click", () => openCard(btn.dataset.id).catch(fail)));
    return cards;
  }

  function evidenceLinks(card) {
    const links = (card.links || []).slice();
    return links;
  }

  function renderFilmsTable(card) {
    const a = card.analysis;
    const rows = card.spec.films.map((film) => {
      const q = a.qualification[film.id] || {};
      const windowText = film.window ? "(" + film.window.join(",") + ")" : "留位无底窗";
      const signState = film.retained ? "底膜·永久留位"
        : q.qualified ? "整片最外·具备资格" : "被压·不可本轮签";
      return "<tr>"
        + "<td><strong>" + esc(film.id) + "</strong><br><small>" + esc(film.name) + "</small></td>"
        + "<td class='fc-mono'>(" + film.box.join(",") + ")</td>"
        + "<td class='fc-num'>" + Number(film.transmission).toFixed(2) + "</td>"
        + "<td class='fc-num'>" + Number(film.scatter).toFixed(2) + "</td>"
        + "<td>" + esc(film.role) + "</td>"
        + "<td class='fc-mono'>" + esc(windowText) + "<br><small>" + num(q.window_area_mm2, 2) + " mm² / " + (q.window_area_px || 0) + " px</small></td>"
        + "<td>" + badge(signState, film.retained ? "fc-base" : q.qualified ? "fc-ok" : "fc-warn") + "</td>"
        + "</tr>";
    }).join("");
    return '<div class="table-scroll"><table class="fc-table"><thead><tr>'
      + "<th>膜</th><th>框 L,T,R不含,B不含</th><th>t</th><th>s</th><th>角色</th><th>检查窗</th><th>资格</th>"
      + "</tr></thead><tbody>" + rows + "</tbody></table></div>";
  }

  function renderSamples(card) {
    return card.analysis.sample_reports.map((report) => {
      const obs = report.observations.map((o) => {
        if (o.state === "read" && o.value !== null && o.value !== undefined) {
          return "<li><code>" + esc(o.slot) + "</code> " + esc(o.label || "") + "：<strong>" + num(o.value, 3) + "</strong></li>";
        }
        return "<li class='fc-missing'><code>" + esc(o.slot) + "</code> " + esc(o.label || "") + "：<strong>" + esc(o.state) +
          "</strong>（" + esc(o.reason || "原像遮住，标出缺证") + "）</li>";
      }).join("");
      const fitRows = report.order_fits.map((fit) => {
        const details = fit.observations.map((item) =>
          esc(item.slot) + " Δ=" + num(item.residual, 4) + (item.within_tolerance ? "✓" : "✗")).join("；")
          || "无有效读数";
        return "<tr class='" + (fit.fits ? "fc-fit" : "fc-reject") + "'>"
          + "<td class='fc-mono'>" + fit.order.map(esc).join(" &lt; ") + "</td>"
          + "<td class='fc-num'>" + num(fit.predicted, 4) + "</td>"
          + "<td class='fc-num'>" + num(fit.max_residual, 4) + "</td>"
          + "<td>" + (fit.fits ? badge("相容", "fc-ok") : badge("排除", "fc-bad")) + "</td>"
          + "<td class='fc-small'>" + details + "</td></tr>";
      }).join("");
      return '<details class="fc-block" open><summary><strong>' + esc(report.key) + "</strong> · "
        + esc(report.name) + " · (" + report.x + "," + report.y + ") · 裸底 " + num(report.bare, 3)
        + " · 覆盖 " + report.covering.map(esc).join("+")
        + (report.disputed ? " " + badge("争议叠位", "fc-warn") : "") + "</summary>"
        + '<ul class="fc-obs">' + obs + "</ul>"
        + '<div class="table-scroll"><table class="fc-table"><thead><tr><th>候选叠序（板→外）</th><th>预测</th><th>最大残差</th><th>判定</th><th>逐读数</th></tr></thead>'
        + "<tbody>" + fitRows + "</tbody></table></div></details>";
    }).join("");
  }

  function renderOrders(card) {
    const a = card.analysis;
    const orders = a.global_orders.map((o) => "<li><code>" + o.map(esc).join(" &lt; ") + "</code></li>").join("");
    const pairs = a.pair_constraints.map((c) => c.unanimous
      ? "<li>" + esc(c.pair.join("/")) + "（取样 " + esc(c.sample) + "）：<strong>" + esc(c.inner) + " 在内 → "
        + "<strong>" + esc(c.outer) + " 在外</strong>，最大残差 " + num(c.max_residual, 4) + " ≤ " + num(card.spec.tolerance, 3) + "</li>"
      : "<li>" + esc(c.pair.join("/")) + "：相容顺序不唯一</li>").join("");
    const rec = a.recommendation;
    const recText = rec ? '<p class="fc-rec">本轮选片建议：<strong>' + esc(rec.film) + "</strong>。"
      + rec.reasons.map((r) => "<br>· " + esc(r)).join("") + "</p>" : "";
    return '<div class="fc-grid2"><div><h4>尚相容全局叠序（' + a.compatible_order_count + "）</h4><ul class='fc-orders'>"
      + (a.contradiction ? "<li class='fc-missing'><strong>没有任何叠序能同时解释全部读数 → 卡留待核。</strong></li>" : orders)
      + "</ul></div><div><h4>同对膜上下一致约束</h4><ul class='fc-orders'>" + pairs + "</ul>" + recText + "</div></div>";
  }

  function renderDecision(card) {
    if (!card.decision) {
      const options = card.spec.films.map((f) => {
        const q = card.analysis.qualification[f.id] || {};
        const usable = q.qualified && !f.retained && !card.analysis.contradiction;
        return '<option value="' + f.id + '"' + (usable ? "" : " disabled") + ">"
          + esc(f.id + " · " + f.name + " — " + (f.retained ? "底膜留位" : q.qualified ? "整片最外" : "非整片最外")) + "</option>";
      }).join("");
      return '<section class="fc-block fc-sign"><h3>签发本轮揭取卡</h3>'
        + '<p class="fc-muted">硬规则：所有尚相容实际叠序都让该片整片在最外侧；C 为必须留位底膜。签发即登记本轮唯一领取的一片原状保护膜。</p>'
        + '<form id="fc-sign-form" class="fc-form">'
        + '<label>签发片<select id="fc-sign-film">' + options + "</select></label>"
        + '<label>签发人<input id="fc-sign-reviewer" maxlength="60" value="GA-202 值班修复师"></label>'
        + '<label>签发说明<textarea id="fc-sign-note" maxlength="700" rows="2">按全部取样点容差核合后的唯一交叠链 C&lt;A&lt;B，B 在所有相容顺序中整片最外；B 检查窗最大且位于争议叠链顶部。</textarea></label>'
        + '<button type="submit" class="primary">签发并登记本轮领取</button></form></section>';
    }
    const d = card.decision, c = card.collection || {};
    return '<section class="fc-block fc-decision">'
      + "<h3>已签发：" + esc(d.film) + "（" + esc(d.film_name) + "）</h3>"
      + '<div class="fc-decision-grid">'
      + "<div><small>签发人 / 时间</small><strong>" + esc(d.reviewer) + " · " + esc(d.signed_at) + "</strong></div>"
      + "<div><small>相容叠序</small><strong>" + d.compatible_orders + " 个，均使 " + esc(d.film) + " 整片最外</strong></div>"
      + "<div><small>本轮唯一领取</small><strong>" + esc(c.film) + " 一片原状保护膜 · intact=" + esc(c.intact) + "</strong></div>"
      + "<div><small>领取时间 / 人</small><strong>" + esc(c.collected_at) + " · " + esc(c.actor) + "</strong></div>"
      + "</div>"
      + (d.note ? '<p class="fc-note">说明：' + esc(d.note) + "</p>" : "")
      + '<p class="fc-lock">🔒 领取片已锁定为 ' + esc(c.film) + "；用本卡重开时保留该领取记录与前后实证，不能改签第二片。</p>"
      + "</section>";
  }

  function renderBrief(card) {
    const brief = card.brief || null;
    if (!brief) return "";
    const list = (items, cls) => "<ul class='" + cls + "'>" + items.map((i) => "<li>" + esc(i) + "</li>").join("") + "</ul>";
    return '<section class="fc-block"><h3>本轮安排：可做 / 欠证 / 代价</h3>'
      + '<div class="fc-grid3"><div><h4 class="fc-ok-text">眼下有证可做</h4>' + list(brief.now, "fc-orders")
      + '<h4 class="fc-warn-text">还欠的实证</h4>' + list(brief.owed, "fc-orders")
      + "</div><div><h4>这么安排的代价</h4>" + list(brief.cost, "fc-orders fc-cost") + "</div></div></section>";
  }

  function renderLinks(card) {
    const links = evidenceLinks(card);
    if (!links.length) return '<p class="fc-muted">证据原照绑定后在此列出可点回的原像。</p>';
    return '<ul class="fc-links">' + links.map((l) => "<li>" + badge(esc(l.label), "fc-link-badge")
      + "<span>" + esc(l.name) + " <small>(" + esc(l.capture_id.slice(0, 8)) + ")</small></span>"
      + '<a href="' + esc(l.viewer_url) + '" target="_blank" rel="noreferrer">看原像</a>'
      + '<a href="' + esc(l.supplied_url) + '" target="_blank" rel="noreferrer">原文件</a>'
      + (card.workspace_id && window.loadSurvey ? '<button type="button" class="fc-open-viewer" data-ws="' + esc(card.workspace_id) + '" data-cap="' + esc(l.capture_id) + '">在工作台打开</button>' : "")
      + "</li>").join("") + "</ul>";
  }

  function renderAttempts(card) {
    const rechecks = (card.rechecks || []).map((a) => {
      const reads = Object.entries(a.reads || {}).map(([key, r]) => {
        const point = (card.spec.samples.find((s) => s.key === key) || {});
        return "<li><code>" + esc(key) + "</code> (" + (point.x || "?") + "," + (point.y || "?") + ")："
          + (r.blocked ? badge("罩挡/缺像", "fc-bad") : "<strong>" + num(r.value, 4) + "</strong>") + "</li>";
      }).join("");
      return '<details class="fc-block fc-attempt" open><summary>' + esc(a.at) + " · " + esc(a.capture_name)
        + " · " + badge(VERDICT_TEXT[a.verdict] || a.verdict, "fc-verdict fc-v-" + esc(a.verdict)) + "</summary>"
        + '<ul class="fc-orders">' + (a.reasons || []).map((r) => "<li>" + esc(r) + "</li>").join("") + "</ul>"
        + '<ul class="fc-obs">' + reads + "</ul></details>";
    }).join("");
    const completions = (card.completions || []).map((a) => {
      const checks = (a.checks || []).map((c) => {
        const r = c.read || {};
        return "<tr><td>" + esc(c.key) + "<br><small>" + esc(c.name || "") + "</small></td>"
          + "<td class='fc-mono'>(" + c.x + "," + c.y + ")</td>"
          + "<td class='fc-num'>" + (r.blocked ? "缺像" : num(r.value, 4)) + "</td>"
          + "<td class='fc-num'>" + num(c.expectation && c.expectation.expected_after, 4) + "</td>"
          + "<td class='fc-num'>" + (c.residual_after === undefined ? "—" : num(c.residual_after, 4)) + "</td>"
          + "<td>" + badge(c.state || "", c.state === "as_expected" ? "fc-ok" : c.state === "missing_image" ? "fc-warn" : "fc-bad") + "</td></tr>";
      }).join("");
      return '<details class="fc-block fc-attempt" open><summary>' + esc(a.at) + " · " + esc(a.capture_name)
        + " · " + badge(VERDICT_TEXT[a.verdict] || a.verdict, "fc-verdict fc-v-" + esc(a.verdict))
        + (a.same_capture ? badge("同一完工原像", "fc-ok") : "") + "</summary>"
        + '<ul class="fc-orders">' + (a.reasons || []).map((r) => "<li>" + esc(r) + "</li>").join("") + "</ul>"
        + '<div class="table-scroll"><table class="fc-table"><thead><tr><th>验收点</th><th>坐标</th><th>完工读数</th><th>只去'
        + esc(a.signed_film) + '预期</th><th>残差</th><th>状态</th></tr></thead><tbody>' + checks + "</tbody></table></div></details>";
    }).join("");
    return '<section class="fc-block"><h3>新原照复核记录</h3>' + (rechecks || '<p class="fc-muted">新原照到达后在此复核争议叠位。</p>') + "</section>"
      + '<section class="fc-block"><h3>完工反射照核验记录</h3>' + (completions || '<p class="fc-muted">揭取完成后用同一张完工反射照核验两点。</p>') + "</section>";
  }

  function renderReviewForms(card) {
    const capOptions = (workspaceCaptures || []).map((c) =>
      '<option value="' + esc(c.id) + '">' + esc(c.measurement.name) + " (" + c.width + "×" + c.height + ")</option>").join("");
    return '<section class="fc-block fc-forms"><h3>复核入口（从原读数选回本卡与原片）</h3>'
      + '<div class="fc-form-grid">'
      + '<form id="fc-recheck-form" class="fc-form"><h4>新原照 · 上传本次原片（可带独立罩）</h4>'
      + '<label>原照文件<input type="file" name="photo" accept=".png,.tif,.tiff,.jpg,.jpeg,.webp" required></label>'
      + '<label>独立支持罩（可选）<input type="file" name="support" accept=".png,.tif,.tiff"></label>'
      + '<label>原照名称<input name="name" value="今晚补照 · 争议叠位复核"></label>'
      + '<div class="fc-form-row"><label>复核人<input name="reviewer" value="GA-202 值班修复师"></label>'
      + '<label>采样半径 px<input name="radius" type="number" min="0" max="30" value="0"></label></div>'
      + '<label>备注<textarea name="note" rows="2" maxlength="700" placeholder="读取 AB(35,24) 并带回原有约束重核"></textarea></label>'
      + '<button type="submit">提交新原照复核</button></form>'
      + '<form id="fc-recheck-existing" class="fc-form"><h4>或选已归档原照</h4>'
      + '<label>调查档内原照<select id="fc-recheck-capture">' + capOptions + "</select></label>"
      + '<label>复核人<input id="fc-recheck-reviewer" value="GA-202 值班修复师"></label>'
      + '<button type="submit">用已归档原照重核顺序</button></form>'
      + '<form id="fc-complete-form" class="fc-form"><h4>完工反射照 · 上传同一张完工照</h4>'
      + '<p class="fc-muted">自动读取开窗点 (45,25) 与留 C 点 (29,34)，两点必须由本张原像支持。</p>'
      + '<label>完工反射照<input type="file" name="photo" accept=".png,.tif,.tiff,.jpg,.jpeg,.webp" required></label>'
      + '<label>支持罩（可选）<input type="file" name="support" accept=".png,.tif,.tiff"></label>'
      + '<label>名称<input name="name" value="完工反射照 · B 揭取后"></label>'
      + '<div class="fc-form-row"><label>核验人<input name="reviewer" value="GA-202 值班修复师"></label>'
      + '<label>半径 px<input name="radius" type="number" min="0" max="30" value="0"></label></div>'
      + '<label>备注<textarea name="note" rows="2" maxlength="700"></textarea></label>'
      + '<button type="submit" class="primary">收完工照并核验两点</button></form>'
      + '<form id="fc-complete-existing" class="fc-form"><h4>或选已归档完工照</h4>'
      + '<label>调查档内原照<select id="fc-complete-capture">' + capOptions + "</select></label>"
      + '<label>核验人<input id="fc-complete-reviewer" value="GA-202 值班修复师"></label>'
      + '<button type="submit" class="primary">按同卡核验完工两点</button></form>'
      + "</div></section>";
  }

  function renderEvents(card) {
    const events = (card.events || []).slice().reverse().map((e) =>
      "<li><code>" + esc(e.at) + "</code> [" + esc(e.type) + "] " + esc(e.actor) + "：" + esc(e.detail) + "</li>").join("");
    return '<details class="fc-block"><summary><h3 style="display:inline">事件日志与留痕（' + (card.events || []).length + "）</h3></summary>"
      + '<ul class="fc-events">' + events + "</ul></details>";
  }

  async function openCard(id) {
    currentId = id;
    const card = await api("/api/film-cards/" + encodeURIComponent(id));
    currentCard = card;
    const detail = $("fc-detail");
    $("fc-download-md").hidden = false;
    $("fc-download-md").href = "/api/film-cards/" + encodeURIComponent(id) + "/card.md";
    if (card.workspace_id) {
      try {
        const ws = await api("/api/workspaces/" + encodeURIComponent(card.workspace_id));
        workspaceCaptures = ws.captures || [];
      } catch (_) { workspaceCaptures = []; }
    } else { workspaceCaptures = []; }
    const brief = buildBriefFromCard(card);
    card.brief = brief;
    detail.innerHTML =
      '<div id="fc-notice" class="fc-notice" hidden></div>'
      + '<div class="fc-card-head"><div><h3>' + esc(card.title) + "</h3>"
      + '<p class="fc-muted">' + esc(card.id) + " · r" + card.revision + " · " + esc(card.created_at) + "</p></div>"
      + '<div>' + statusBadge(card.status) + "</div></div>"
      + renderDecision(card)
      + renderBrief(card)
      + '<section class="fc-block"><h3>膜片框、系数与检查窗</h3>' + renderFilmsTable(card) + "</section>"
      + '<section class="fc-block"><h3>取样点 × 叠序核合（容许误差 ±' + num(card.spec.tolerance, 3) + "）</h3>" + renderSamples(card) + "</section>"
      + '<section class="fc-block"><h3>整组相容叠序与签发资格</h3>' + renderOrders(card) + "</section>"
      + renderReviewForms(card)
      + renderAttempts(card)
      + '<section class="fc-block"><h3>相关原照（可点回）</h3>' + renderLinks(card) + "</section>"
      + renderEvents(card);
    wireCard(card);
    refreshList().catch(fail);
  }

  // Mirror of the server brief wording for immediate rendering.
  function buildBriefFromCard(card) {
    const s = card.spec;
    const signed = card.decision ? card.decision.film : card.analysis.recommended_film;
    const byId = Object.fromEntries(s.films.map((f) => [f.id, f]));
    const f = byId[signed] || {};
    const area = (film) => film.window ? (film.window[2] - film.window[0]) * (film.window[3] - film.window[1]) : 0;
    const mm2 = (px) => (px * s.grid.mm_per_pixel ** 2).toFixed(2);
    return {
      now: [
        "按本卡签发并领取 " + signed + "（" + (f.name || "") + "）一片原状保护膜，本轮配额即用。",
        "开放 " + signed + " 检查窗 " + JSON.stringify(f.window || []) + "：" + area(f) + " px ≈ " + mm2(area(f)) + " mm²，窗内无其他膜框交叠。",
        "现场可在今晚补照到达前安排 " + signed + " 整片揭取；全部相容叠序中无膜压住 " + signed + " 的任何一段。",
      ],
      owed: [
        "今晚唯一新原照到达后，从复核入口选回本卡与原片，读取争议叠位 AB (35,24) 并带回 AC/BC/D 原约束重核。",
        "揭取完成后收一张完工反射照，同像支持 (45,25) 开窗点与 (29,34) 留 C 点核验。",
      ],
      cost: [
        "本轮配额给了 " + signed + "；A 窗 " + area(byId.A) + " px ≈ " + mm2(area(byId.A)) + " mm² 同样有价值，但 AB 段被 B 压住，B 核验前 A 不能本轮签。",
        "D 孤立可签但窗仅 " + area(byId.D) + " px ≈ " + mm2(area(byId.D)) + " mm²，且不解锁争议叠链；本轮不选。",
        "若新原照在 AB 被独立罩挡住或读数与已核实证据冲突，卡转回待核并可点回原照；已领取膜与前后实证随卡保留。",
        "B 揭去后叠链变为 C<A，A 成为 AB 段最外层，下一轮才可签 A；C 永久留位。",
      ],
    };
  }

  function wireCard(card) {
    const signForm = $("fc-sign-form");
    if (signForm) signForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        const body = {
          film: $("fc-sign-film").value, reviewer: $("fc-sign-reviewer").value || "workbench",
          note: $("fc-sign-note").value, revision: card.revision,
        };
        await api("/api/film-cards/" + encodeURIComponent(card.id) + "/sign", postJSON(body));
        notice("卡片已签发，本轮领取片已登记。");
        await openCard(card.id);
      } catch (error) { fail(error); }
    });

    const recheckForm = $("fc-recheck-form");
    if (recheckForm) recheckForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        const formData = new FormData(recheckForm);
        const result = await api("/api/film-cards/" + encodeURIComponent(card.id) + "/recheck", { method: "POST", body: formData });
        notice("新原照复核结论：" + (VERDICT_TEXT[result.recheck.verdict] || result.recheck.verdict));
        await openCard(card.id);
      } catch (error) { fail(error); }
    });

    const recheckExisting = $("fc-recheck-existing");
    if (recheckExisting) recheckExisting.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        const result = await api("/api/film-cards/" + encodeURIComponent(card.id) + "/recheck", postJSON({
          capture_id: $("fc-recheck-capture").value, reviewer: $("fc-recheck-reviewer").value,
        }));
        notice("复核结论：" + (VERDICT_TEXT[result.recheck.verdict] || result.recheck.verdict));
        await openCard(card.id);
      } catch (error) { fail(error); }
    });

    const completeForm = $("fc-complete-form");
    if (completeForm) completeForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        const formData = new FormData(completeForm);
        const result = await api("/api/film-cards/" + encodeURIComponent(card.id) + "/completion", { method: "POST", body: formData });
        notice("完工核验结论：" + (VERDICT_TEXT[result.completion.verdict] || result.completion.verdict));
        await openCard(card.id);
      } catch (error) { fail(error); }
    });

    const completeExisting = $("fc-complete-existing");
    if (completeExisting) completeExisting.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        const result = await api("/api/film-cards/" + encodeURIComponent(card.id) + "/completion", postJSON({
          capture_id: $("fc-complete-capture").value, reviewer: $("fc-complete-reviewer").value,
        }));
        notice("完工核验结论：" + (VERDICT_TEXT[result.completion.verdict] || result.completion.verdict));
        await openCard(card.id);
      } catch (error) { fail(error); }
    });

    document.querySelectorAll(".fc-open-viewer").forEach((btn) => btn.addEventListener("click", () => {
      if (typeof window.loadSurvey === "function") {
        window.loadSurvey(btn.dataset.ws, btn.dataset.cap).catch(fail);
      }
    }));
  }

  $("fc-refresh").addEventListener("click", () => {
    if (currentId) openCard(currentId).catch(fail);
    else refreshList().catch(fail);
  });

  async function init() {
    try {
      const list = await refreshList();
      if (list.length) await openCard(list[0].id);
    } catch (error) { fail(error); }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
