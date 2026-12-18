(() => {
  const init = window.__BINLOG_INIT__ || {};
  const state = {
    category: init.category || "all",
    deal_type: init.deal_type || "",
    device_types: init.device_type ? String(init.device_type).split(",").map((s) => s.trim()).filter(Boolean) : [],
    q: init.q || "",
    max_price: init.max_price || "",
    has_price: false,
    worth_buy: Boolean(init.worth_buy),
    sort: init.sort || "latest",
    offset: init.loaded || 0,
    limit: 45,
    total: init.total || 0,
    showThumbs: localStorage.getItem("binlog-thumbs") === "1",
    cursorIndex: -1,
  };

  const SAVED_KEY = "binlog-saved-v1";
  const FAV_DEV_KEY = "binlog-fav-devices-v1";
  const CAT_LABELS = {
    deals: "好价",
    secondhand: "二手",
    minipc_nas: "矿渣/网",
    diy_parts: "DIY配件",
    tinker: "刷机折腾",
    overseas: "海外",
  };

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const els = {
    searchInput: $("#searchInput"),
    catBar: $("#catBar"),
    priceGroup: $("#priceGroup"),
    btnHasPrice: $("#btnHasPrice"),
    btnWorthBuy: $("#btnWorthBuy"),
    dealTypeSelect: $("#dealTypeSelect"),
    dtypeList: $("#dtypeList"),
    btnFavDevices: $("#btnFavDevices"),
    favDevCount: $("#favDevCount"),
    btnSaveFavDevices: $("#btnSaveFavDevices"),
    btnClearDevices: $("#btnClearDevices"),
    btnToggleDtypes: $("#btnToggleDtypes"),
    dtypeBar: $("#dtypeBar"),
    sortGroup: $("#sortGroup"),
    toggleThumbs: $("#toggleThumbs"),
    feedList: $("#feedList"),
    resultTotal: $("#resultTotal"),
    loadMoreWrap: $("#loadMoreWrap"),
    btnLoadMore: $("#btnLoadMore"),
    btnSaved: $("#btnSaved"),
    savedCount: $("#savedCount"),
    btnTheme: $("#btnTheme"),
    portalLinks: $("#portalLinks"),
    drawer: $("#infoDrawer"),
    drawerBackdrop: $("#drawerBackdrop"),
    drawerTitle: $("#drawerTitle"),
    drawerBody: $("#drawerBody"),
    btnCloseDrawer: $("#btnCloseDrawer"),
    toast: $("#toast"),
  };

  function getSavedMap() {
    try {
      return JSON.parse(localStorage.getItem(SAVED_KEY) || "{}");
    } catch {
      return {};
    }
  }

  function setSavedMap(map) {
    localStorage.setItem(SAVED_KEY, JSON.stringify(map));
    updateSavedUI();
  }

  function updateSavedUI() {
    const saved = getSavedMap();
    const count = Object.keys(saved).length;
    els.savedCount.textContent = String(count);
    $$(".op-star", els.feedList).forEach((btn) => {
      const id = btn.dataset.starId;
      btn.classList.toggle("is-starred", Boolean(saved[id]));
    });
  }

  let toastTimer = null;
  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.hidden = true;
    }, 2400);
  }

  function escHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function updatePortals(queryText) {
    const q = (queryText || "").trim();
    $$(".portal-chip", els.portalLinks).forEach((a) => {
      const tpl = a.dataset.urlTpl || "";
      const fallback = a.dataset.defaultQ || "";
      const finalQ = q || fallback;
      a.href = tpl.replace("{q}", encodeURIComponent(finalQ));
    });
  }

  function renderItemRow(item, savedMap) {
    const isStarred = Boolean(savedMap[String(item.id)]);
    const isBargain = item.price_cny !== null && item.price_cny !== undefined && item.price_cny <= 100;
    const plvlMap = {
      "神价闭眼冲": "plvl-god",
      "好价值得买": "plvl-good",
      "行情平价": "plvl-fair",
      "偏贵不值": "plvl-high",
    };
    const plvlBadge = plvlMap[item.price_level]
      ? `<span class="plvl-tag ${plvlMap[item.price_level]}">${escHtml(item.price_level)}</span>`
      : "";
    const priceHtml = item.price_text
      ? `<span class="price-val ${isBargain ? "is-bargain" : ""}">${escHtml(item.price_text)}</span>${plvlBadge}`
      : `<span class="price-stamp stamp-${escHtml(item.category)}">${escHtml(CAT_LABELS[item.category] || "情报")}</span>`;

    const thumbHtml = item.image_url
      ? `<img src="${escHtml(item.image_url)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" width="44" height="44">`
      : "";

    const dealTypeHtml = item.deal_type ? `<span class="deal-type-badge">${escHtml(item.deal_type)}</span> ` : "";
    const priceNoteHtml = item.price_note ? `<span class="price-note-inline">${escHtml(item.price_note)}</span>` : "";
    const aiLineHtml = item.ai_summary
      ? `<div class="row-ai-line">${item.worth_stars ? `<span class="star-pill" title="AI 推荐星级">★${item.worth_stars}</span>` : ""}<span>${escHtml(item.ai_summary)}</span></div>`
      : "";
    const hwHtml = (item.hardware || []).map((h) => `<span class="hw-chip">${escHtml(h)}</span>`).join("");
    const tagsHtml = (item.tags || [])
      .map((t) => `<span class="hw-tag ${t === "百元白菜" ? "hw-tag-hot" : ""}">${escHtml(t)}</span>`)
      .join("");

    const devPillHtml = item.device_type
      ? `<button type="button" class="dev-pill" data-filter-dev="${escHtml(item.device_type)}" title="点击筛选「${escHtml(item.device_type)}」">${escHtml(item.device_type)}</button>`
      : "";
    const mallHtml =
      item.mall && item.mall !== item.source_name
        ? `<span class="mall-text">${escHtml(item.mall)}</span>`
        : "";
    const voteHtml =
      item.worth_up > 0 || item.worth_down > 0
        ? `<span class="vote-mini ${item.worth_up >= item.worth_down ? "is-up" : "is-dn"}">值 ${item.worth_up}${item.worth_down > 0 ? ` / 不值 ${item.worth_down}` : ""}</span>`
        : "";
    const cmtHtml = item.comment_count > 0 ? `<span class="reply-stat">${item.comment_count} 站内评</span>` : "";
    const replyHtml = item.replies > 0 ? `<span class="reply-stat">${item.replies} 讨论</span>` : "";
    const readerLabel = item.llm_status === "done" ? "研报" : "速览";
    const readerBtn =
      item.has_content || item.ai_summary || item.summary
        ? `<button type="button" class="op-btn ${item.llm_status === "done" ? "op-ai" : ""}" data-open-reader="${item.id}" title="侧栏快速预览正文与研报 (e)">${readerLabel}</button>`
        : "";
    const goofishTerm = (item.goofish_query || "").trim();
    const goofishBtn = goofishTerm
      ? `<a class="op-btn op-goofish" href="https://www.goofish.com/search?q=${encodeURIComponent(goofishTerm)}" target="_blank" rel="noopener noreferrer" title="去闲鱼搜「${escHtml(goofishTerm)}」">闲鱼</a>`
      : "";

    return `
      <li class="feed-row" data-id="${item.id}" data-url="${escHtml(item.url)}" data-title="${escHtml(item.title)}">
        <div class="col-price">${priceHtml}</div>
        <div class="col-thumb" ${state.showThumbs ? "" : "hidden"}>${thumbHtml}</div>
        <div class="col-main">
          <div class="row-title-line">
            ${dealTypeHtml}<a class="row-title" href="/item/${item.id}">${escHtml(item.title)}</a>${priceNoteHtml}
          </div>
          ${aiLineHtml}
          <div class="row-sub-line">
            <span class="src-pill">${escHtml(item.source_name)}</span>
            ${devPillHtml}
            ${mallHtml}
            ${hwHtml}
            ${tagsHtml}
            ${voteHtml}
            ${cmtHtml}
            ${replyHtml}
          </div>
        </div>
        <div class="col-right">
          <time class="rel-time">${escHtml(item.rel_time || "")}</time>
          <div class="row-ops">
            ${readerBtn}
            <button type="button" class="op-btn op-star ${isStarred ? "is-starred" : ""}" data-star-id="${item.id}" title="加入本地收藏夹 (s)" aria-label="收藏">
              <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M5 3.5h10a1 1 0 0 1 1 1v12.2l-6-3.4-6 3.4V4.5a1 1 0 0 1 1-1z"/></svg>
            </button>
            ${goofishBtn}
          </div>
        </div>
      </li>`;
  }

  let fetchController = null;
  async function loadItems(append = false) {
    if (fetchController) fetchController.abort();
    fetchController = new AbortController();
    const offset = append ? state.offset : 0;

    const params = new URLSearchParams();
    params.set("category", state.category);
    if (state.deal_type) params.set("deal_type", state.deal_type);
    if (state.device_types.length) params.set("device_type", state.device_types.join(","));
    if (state.q.trim()) params.set("q", state.q.trim());
    if (state.max_price) params.set("max_price", state.max_price);
    if (state.has_price) params.set("has_price", "true");
    if (state.worth_buy) params.set("worth_buy", "true");
    params.set("sort", state.sort);
    params.set("limit", String(state.limit));
    params.set("offset", String(offset));

    try {
      const res = await fetch(`/api/items?${params.toString()}`, { signal: fetchController.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      const savedMap = getSavedMap();

      state.total = data.total;
      state.offset = offset + data.items.length;
      els.resultTotal.textContent = String(data.total);

      if (!append) {
        state.cursorIndex = -1;
        if (data.items.length === 0) {
          els.feedList.innerHTML = `
            <li class="empty-state">
              <p class="empty-title">当前筛选条件下暂无匹配情报</p>
              <p class="empty-desc">可以清除搜索词、放宽预算上限，或点击下方「一键带词传送门」去闲鱼/图拉丁吧检索。</p>
            </li>`;
        } else {
          els.feedList.innerHTML = data.items.map((it) => renderItemRow(it, savedMap)).join("");
        }
      } else {
        els.feedList.insertAdjacentHTML("beforeend", data.items.map((it) => renderItemRow(it, savedMap)).join(""));
      }

      els.loadMoreWrap.hidden = state.offset >= state.total;
      syncUrl();
    } catch (err) {
      if (err.name !== "AbortError") {
        showToast("加载列表失败，请稍后重试");
      }
    }
  }

  function syncUrl() {
    const p = new URLSearchParams();
    if (state.category && state.category !== "all") p.set("category", state.category);
    if (state.deal_type) p.set("deal_type", state.deal_type);
    if (state.device_types.length) p.set("device_type", state.device_types.join(","));
    if (state.q.trim()) p.set("q", state.q.trim());
    if (state.max_price) p.set("max_price", state.max_price);
    if (state.worth_buy) p.set("worth_buy", "true");
    if (state.sort && state.sort !== "latest") p.set("sort", state.sort);
    const qs = p.toString();
    history.replaceState(null, "", qs ? `/?${qs}` : "/");
  }

  // Drawer helpers
  function openDrawer(title, htmlContent) {
    els.drawerTitle.textContent = title;
    els.drawerBody.innerHTML = htmlContent;
    els.drawerBackdrop.hidden = false;
    els.drawer.setAttribute("aria-hidden", "false");
    requestAnimationFrame(() => els.drawer.classList.add("is-open"));
  }

  function closeDrawer() {
    els.drawer.classList.remove("is-open");
    els.drawer.setAttribute("aria-hidden", "true");
    els.drawerBackdrop.hidden = true;
  }

  async function openReaderDrawer(itemId) {
    openDrawer("正文与 AI 研报", `<p style="color:var(--ink-muted)">正在加载完整正文...</p>`);
    try {
      const res = await fetch(`/api/items/${itemId}`);
      if (!res.ok) throw new Error();
      const it = await res.json();
      const stars = it.worth_stars ? "★".repeat(it.worth_stars) + "☆".repeat(5 - it.worth_stars) : "";
      const hwChips = (it.hardware || []).map((h) => `<span class="hw-chip">${escHtml(h)}</span>`).join("");
      const tagChips = (it.tags || []).map((t) => `<span class="hw-tag">${escHtml(t)}</span>`).join("");
      const aiSection =
        it.llm_status === "done"
          ? `
          <div class="ai-report-box">
            <div class="ai-report-head">
              <span class="ai-report-title">AI 垃圾佬研报 ${it.deal_type ? `· ${escHtml(it.deal_type)}` : ""}</span>
              ${stars ? `<span class="ai-stars" title="推荐星级 ${it.worth_stars}/5">${stars}</span>` : ""}
            </div>
            ${it.ai_summary ? `<p class="ai-oneliner">${escHtml(it.ai_summary)}</p>` : ""}
            ${hwChips ? `<div class="ai-meta-row"><span class="ai-meta-k">主要硬件</span><div class="ai-meta-v">${hwChips}</div></div>` : ""}
            ${
              it.price_text || it.price_note
                ? `<div class="ai-meta-row"><span class="ai-meta-k">价格参考</span><div class="ai-meta-v">${it.price_text ? `<strong style="color:var(--accent-copper);margin-right:6px">${escHtml(it.price_text)}</strong>` : ""}${escHtml(it.price_note || "")}</div></div>`
                : ""
            }
            ${it.ai_verdict ? `<div class="ai-verdict">${escHtml(it.ai_verdict)}</div>` : ""}
            <div class="ai-report-foot">模型：${escHtml(it.llm_model || "LLM")} · 含金量 ${it.junk_score}/100</div>
          </div>`
          : "";

      const bodyRaw = (it.content || it.summary || "").trim();
      const bodyParas = bodyRaw
        ? bodyRaw
            .split(/\n{2,}/)
            .map((p) => `<p>${escHtml(p).replace(/\n/g, "<br>")}</p>`)
            .join("")
        : `<p style="color:var(--ink-muted)">该条目暂未抓取到更多正文内容，可点击下方按钮查看原帖。</p>`;

      const goofishTerm = (it.goofish_query || "").trim();
      const goofishAction = goofishTerm
        ? `<a class="btn" href="https://www.goofish.com/search?q=${encodeURIComponent(goofishTerm)}" target="_blank" rel="noopener noreferrer">闲鱼搜「${escHtml(goofishTerm)}」↗</a>`
        : "";

      const imgs = Array.isArray(it.images) && it.images.length ? it.images : (it.image_url ? [it.image_url] : []);
      const imgsHtml = imgs.length
        ? `<div class="reader-gallery">${imgs
            .map(
              (u, idx) =>
                `<a class="reader-gallery-tile" href="${escHtml(u)}" target="_blank" rel="noopener noreferrer" title="点击查看大图 (${idx + 1}/${imgs.length})"><img src="${escHtml(u)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer"></a>`
            )
            .join("")}</div>`
        : "";

      els.drawerBody.innerHTML = `
        <h3 class="reader-title">${escHtml(it.title)}</h3>
        <div class="reader-meta">
          <span class="src-pill">${escHtml(it.source_name)}</span>
          ${it.mall && it.mall !== it.source_name ? `<span>${escHtml(it.mall)}</span>` : ""}
          ${it.author ? `<span>作者：${escHtml(it.author)}</span>` : ""}
          <span>${escHtml(it.rel_time || "")}</span>
          ${it.price_text ? `<strong style="color:var(--accent-copper)">${escHtml(it.price_text)}</strong>` : ""}
        </div>
        ${tagChips ? `<div class="reader-tags">${tagChips}</div>` : ""}
        ${aiSection}
        ${imgsHtml}
        <div class="reader-body-head">采集正文</div>
        <article class="reader-body">${bodyParas}</article>
        <div class="reader-actions">
          <a class="btn btn-primary" href="${escHtml(it.url)}" target="_blank" rel="noopener noreferrer">访问原始链接 ↗</a>
          <a class="btn" href="/item/${it.id}">完整详情页</a>
          ${goofishAction}
        </div>
      `;
    } catch {
      els.drawerBody.innerHTML = `<p>加载正文详情失败，请稍后重试。</p>`;
    }
  }

  function openSavedDrawer() {
    const saved = getSavedMap();
    const list = Object.values(saved).sort((a, b) => (b.savedAt || 0) - (a.savedAt || 0));
    if (list.length === 0) {
      openDrawer(
        "本地收藏夹",
        `<div class="empty-state"><p class="empty-title">还没有收藏任何情报</p><p class="empty-desc">点击条目右侧书签图标，或在选中条目时按 <kbd>s</kbd> 即可保存在浏览器本地。</p></div>`
      );
      return;
    }
    const html = list
      .map(
        (it) => `
        <div class="saved-item">
          <div>
            <a href="/item/${escHtml(it.id)}">${escHtml(it.title)}</a>
            <div style="font-size:11.5px;color:var(--ink-muted);margin-top:3px">
              ${it.price ? `<strong style="color:var(--accent-copper);margin-right:6px">${escHtml(it.price)}</strong>` : ""}
              ${escHtml(it.source || "")}
              · <a href="${escHtml(it.url)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent-pcb)">原始链接 ↗</a>
            </div>
          </div>
          <button type="button" class="op-btn" data-remove-saved="${escHtml(it.id)}">移除</button>
        </div>`
      )
      .join("");
    openDrawer(`本地收藏夹 (${list.length})`, html);
  }

  // Event bindings
  els.catBar.addEventListener("click", (e) => {
    const btn = e.target.closest(".cat-tab");
    if (!btn) return;
    $$(".cat-tab", els.catBar).forEach((b) => b.classList.remove("is-active"));
    btn.classList.add("is-active");
    state.category = btn.dataset.cat;
    loadItems(false);
  });

  els.priceGroup.addEventListener("click", (e) => {
    const btn = e.target.closest(".chip");
    if (!btn) return;
    if (btn.id === "btnHasPrice") {
      state.has_price = !state.has_price;
      btn.classList.toggle("is-active", state.has_price);
      loadItems(false);
      return;
    }
    if (btn.id === "btnWorthBuy") {
      state.worth_buy = !state.worth_buy;
      btn.classList.toggle("is-active", state.worth_buy);
      loadItems(false);
      return;
    }
    $$(".chip:not(#btnHasPrice):not(#btnWorthBuy)", els.priceGroup).forEach((b) => b.classList.remove("is-active"));
    btn.classList.add("is-active");
    state.max_price = btn.dataset.maxPrice || "";
    loadItems(false);
  });

  els.dealTypeSelect.addEventListener("change", () => {
    state.deal_type = els.dealTypeSelect.value;
    loadItems(false);
  });

  // --- Device Type Multi-Select & Pinned Favorites ---
  function getFavDevices() {
    try {
      const arr = JSON.parse(localStorage.getItem(FAV_DEV_KEY) || "[]");
      return Array.isArray(arr) ? arr.filter(Boolean) : [];
    } catch {
      return [];
    }
  }
  function setFavDevices(arr) {
    localStorage.setItem(FAV_DEV_KEY, JSON.stringify(arr));
    syncDeviceTypeUI();
  }
  function sameSet(a, b) {
    if (a.length !== b.length || a.length === 0) return false;
    const sb = new Set(b);
    return a.every((x) => sb.has(x));
  }
  function syncDeviceTypeUI() {
    if (!els.dtypeList) return;
    const selected = new Set(state.device_types);
    const favs = getFavDevices();
    const allBtn = $("[data-dev-all]", els.dtypeList);
    if (allBtn) allBtn.classList.toggle("is-active", selected.size === 0);
    $$("[data-dev]", els.dtypeList).forEach((btn) => {
      const dt = btn.dataset.dev;
      btn.classList.toggle("is-active", selected.has(dt));
      btn.classList.toggle("is-fav-mark", favs.includes(dt));
    });
    if (els.favDevCount) {
      els.favDevCount.textContent = favs.length ? `(${favs.length})` : "";
    }
    if (els.btnFavDevices) {
      els.btnFavDevices.classList.toggle("is-active", sameSet(state.device_types, favs));
    }
    if (els.btnSaveFavDevices) {
      els.btnSaveFavDevices.hidden = selected.size === 0;
      els.btnSaveFavDevices.textContent = sameSet(state.device_types, favs) ? "已是我的关注" : "存为关注";
    }
    if (els.btnClearDevices) {
      els.btnClearDevices.hidden = selected.size === 0;
    }
  }
  if (els.dtypeList) {
    els.dtypeList.addEventListener("click", (e) => {
      const allBtn = e.target.closest("[data-dev-all]");
      if (allBtn) {
        state.device_types = [];
        syncDeviceTypeUI();
        loadItems(false);
        return;
      }
      const favBtn = e.target.closest("#btnFavDevices");
      if (favBtn) {
        const favs = getFavDevices();
        if (!favs.length) {
          showToast("先点击多选你常关注的品类，再点右侧「存为关注」即可记住");
          return;
        }
        if (sameSet(state.device_types, favs)) {
          state.device_types = [];
        } else {
          state.device_types = [...favs];
        }
        syncDeviceTypeUI();
        loadItems(false);
        return;
      }
      const devBtn = e.target.closest("[data-dev]");
      if (devBtn) {
        const dt = devBtn.dataset.dev;
        const idx = state.device_types.indexOf(dt);
        if (idx >= 0) {
          state.device_types.splice(idx, 1);
        } else {
          state.device_types.push(dt);
        }
        syncDeviceTypeUI();
        loadItems(false);
      }
    });
  }
  if (els.btnSaveFavDevices) {
    els.btnSaveFavDevices.addEventListener("click", () => {
      if (!state.device_types.length) return;
      setFavDevices([...state.device_types]);
      showToast(`已将 ${state.device_types.length} 个品类存为「我的关注」`);
    });
  }
  if (els.btnClearDevices) {
    els.btnClearDevices.addEventListener("click", () => {
      state.device_types = [];
      syncDeviceTypeUI();
      loadItems(false);
    });
  }
  const DTYPE_EXPAND_KEY = "binlog-dtype-expanded";
  function applyDtypeExpanded(expanded) {
    if (!els.dtypeBar || !els.btnToggleDtypes) return;
    els.dtypeBar.classList.toggle("is-expanded", expanded);
    els.btnToggleDtypes.setAttribute("aria-expanded", expanded ? "true" : "false");
    els.btnToggleDtypes.textContent = expanded ? "收起 ▴" : "展开全部 ▾";
  }
  if (els.btnToggleDtypes) {
    const savedExp = localStorage.getItem(DTYPE_EXPAND_KEY) === "1" || state.device_types.length > 0;
    applyDtypeExpanded(savedExp);
    els.btnToggleDtypes.addEventListener("click", () => {
      const next = !els.dtypeBar.classList.contains("is-expanded");
      localStorage.setItem(DTYPE_EXPAND_KEY, next ? "1" : "0");
      applyDtypeExpanded(next);
    });
  }
  syncDeviceTypeUI();

  els.sortGroup.addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    $$(".seg-btn", els.sortGroup).forEach((b) => b.classList.remove("is-active"));
    btn.classList.add("is-active");
    state.sort = btn.dataset.sort;
    loadItems(false);
  });

  let searchTimer = null;
  els.searchInput.addEventListener("input", () => {
    state.q = els.searchInput.value;
    updatePortals(state.q);
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadItems(false), 180);
  });

  els.toggleThumbs.checked = state.showThumbs;
  function applyThumbsVisibility() {
    $$(".col-thumb", els.feedList).forEach((el) => {
      el.hidden = !state.showThumbs;
    });
  }
  applyThumbsVisibility();
  els.toggleThumbs.addEventListener("change", () => {
    state.showThumbs = els.toggleThumbs.checked;
    localStorage.setItem("binlog-thumbs", state.showThumbs ? "1" : "0");
    applyThumbsVisibility();
  });

  els.btnLoadMore.addEventListener("click", () => loadItems(true));

  // Delegate clicks inside feedList (open reader/AI report, device-type quick filter, star)
  els.feedList.addEventListener("click", (e) => {
    const devFilterBtn = e.target.closest("[data-filter-dev]");
    if (devFilterBtn) {
      const dt = devFilterBtn.dataset.filterDev;
      state.device_types = dt ? [dt] : [];
      syncDeviceTypeUI();
      loadItems(false);
      showToast(`已筛选品类：${dt}`);
      return;
    }
    const readerBtn = e.target.closest("[data-open-reader]");
    if (readerBtn) {
      openReaderDrawer(readerBtn.dataset.openReader);
      return;
    }
    const starBtn = e.target.closest(".op-star");
    if (starBtn) {
      toggleStarRow(starBtn.closest(".feed-row"));
    }
  });

  function toggleStarRow(row) {
    if (!row) return;
    const id = row.dataset.id;
    const saved = getSavedMap();
    if (saved[id]) {
      delete saved[id];
      showToast("已移出收藏夹");
    } else {
      const priceEl = $(".price-val", row);
      const srcEl = $(".src-pill", row);
      saved[id] = {
        id,
        title: row.dataset.title,
        url: row.dataset.url,
        price: priceEl ? priceEl.textContent : "",
        source: srcEl ? srcEl.textContent : "",
        savedAt: Date.now(),
      };
      showToast("已加入本地收藏夹");
    }
    setSavedMap(saved);
  }

  // Theme toggle
  els.btnTheme.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("binlog-theme", next);
  });

  // Drawer buttons
  els.btnSaved.addEventListener("click", openSavedDrawer);
  els.btnCloseDrawer.addEventListener("click", closeDrawer);
  els.drawerBackdrop.addEventListener("click", closeDrawer);
  els.drawerBody.addEventListener("click", (e) => {
    const rmBtn = e.target.closest("[data-remove-saved]");
    if (rmBtn) {
      const saved = getSavedMap();
      delete saved[rmBtn.dataset.removeSaved];
      setSavedMap(saved);
      openSavedDrawer();
    }
  });

  // Keyboard navigation (/, j/k, o/Enter, s, e, 1-7, Esc)
  function moveCursor(delta) {
    const rows = $$(".feed-row", els.feedList);
    if (!rows.length) return;
    if (state.cursorIndex >= 0 && rows[state.cursorIndex]) {
      rows[state.cursorIndex].classList.remove("is-cursor");
    }
    state.cursorIndex = Math.max(0, Math.min(rows.length - 1, state.cursorIndex + delta));
    const target = rows[state.cursorIndex];
    target.classList.add("is-cursor");
    target.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  document.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) || "";
    const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
    if (e.key === "Escape") {
      if (els.drawer.classList.contains("is-open")) closeDrawer();
      else if (inInput) e.target.blur();
      return;
    }
    if (inInput) return;

    if (e.key === "/") {
      e.preventDefault();
      els.searchInput.focus();
      els.searchInput.select();
    } else if (e.key === "j") {
      moveCursor(1);
    } else if (e.key === "k") {
      moveCursor(-1);
    } else if (e.key === "o" || e.key === "Enter") {
      const rows = $$(".feed-row", els.feedList);
      const row = rows[state.cursorIndex];
      if (row && row.dataset.id) window.location.href = `/item/${row.dataset.id}`;
    } else if (e.key === "O") {
      const rows = $$(".feed-row", els.feedList);
      const row = rows[state.cursorIndex];
      if (row && row.dataset.url) window.open(row.dataset.url, "_blank", "noopener");
    } else if (e.key === "s") {
      const rows = $$(".feed-row", els.feedList);
      toggleStarRow(rows[state.cursorIndex]);
    } else if (e.key === "e") {
      const rows = $$(".feed-row", els.feedList);
      const row = rows[state.cursorIndex];
      if (row && row.dataset.id) openReaderDrawer(row.dataset.id);
    } else if (e.key >= "1" && e.key <= "7") {
      const tabs = $$(".cat-tab", els.catBar);
      const tab = tabs[Number(e.key) - 1];
      if (tab) tab.click();
    }
  });

  // Initial sync
  updateSavedUI();
  updatePortals(state.q);
})();
