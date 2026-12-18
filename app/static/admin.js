(() => {
  const $ = (sel, root = document) => root.querySelector(sel);

  const els = {
    adminSummary: $("#adminSummary"),
    llmStatsLine: $("#llmStatsLine"),
    llmLiveBanner: $("#llmLiveBanner"),
    llmForm: $("#llmForm"),
    llmBaseUrl: $("#llmBaseUrl"),
    llmApiKey: $("#llmApiKey"),
    llmKeyStatus: $("#llmKeyStatus"),
    llmModel: $("#llmModel"),
    llmEnabled: $("#llmEnabled"),
    llmRequireReview: $("#llmRequireReview"),
    llmMinStars: $("#llmMinStars"),
    llmBatch: $("#llmBatch"),
    llmConc: $("#llmConc"),
    btnLlmSaveTest: $("#btnLlmSaveTest"),
    btnLlmAnalyze: $("#btnLlmAnalyze"),
    btnEnrichBody: $("#btnEnrichBody"),
    btnLlmClearKey: $("#btnLlmClearKey"),
    llmFeedback: $("#llmFeedback"),
    embStatsLine: $("#embStatsLine"),
    embLiveBanner: $("#embLiveBanner"),
    embForm: $("#embForm"),
    embBaseUrl: $("#embBaseUrl"),
    embApiKey: $("#embApiKey"),
    embKeyStatus: $("#embKeyStatus"),
    embModel: $("#embModel"),
    embDimInfo: $("#embDimInfo"),
    embEnabled: $("#embEnabled"),
    ragEnabled: $("#ragEnabled"),
    ragPublic: $("#ragPublic"),
    ragRateMin: $("#ragRateMin"),
    ragRateDay: $("#ragRateDay"),
    btnEmbSaveTest: $("#btnEmbSaveTest"),
    btnEmbRun: $("#btnEmbRun"),
    btnEmbReset: $("#btnEmbReset"),
    btnEmbClearKey: $("#btnEmbClearKey"),
    embFeedback: $("#embFeedback"),
    proxyForm: $("#proxyForm"),
    defaultProxyInput: $("#defaultProxyInput"),
    proxyUpdatedRel: $("#proxyUpdatedRel"),
    btnProxySave: $("#btnProxySave"),
    btnProxyTest: $("#btnProxyTest"),
    btnProxyClear: $("#btnProxyClear"),
    proxyFeedback: $("#proxyFeedback"),
    credGrid: $("#credGrid"),
    sourceTableBody: $("#sourceTableBody"),
    btnCrawlAll: $("#btnCrawlAll"),
    btnCrawlAllText: $("#btnCrawlAllText"),
    btnLogout: $("#btnLogout"),
    btnTheme: $("#btnTheme"),
    pwForm: $("#pwForm"),
    toast: $("#toast"),
  };

  let toastTimer = null;
  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.hidden = true;
    }, 2600);
  }

  function escHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function apiFetch(url, opts = {}) {
    const res = await fetch(url, opts);
    if (res.status === 401) {
      window.location.href = "/admin";
      throw new Error("Unauthorized");
    }
    return res;
  }

  function renderCredentials(list) {
    els.credGrid.innerHTML = list
      .map((c) => {
        let badgeText = "待填 Cookie";
        let badgeCls = "src-status-auth";
        if (c.run_status === "ok") {
          badgeText = `在线 · HTTP ${c.http_code} · 库内 ${c.count} 条`;
          badgeCls = "src-status-ok";
        } else if (!c.required && !c.has_cookie) {
          badgeText = "免 Cookie 可用（选填）";
          badgeCls = "src-status-ok";
        } else if (c.run_status === "need_auth") {
          badgeText = c.has_cookie ? "需更新 Cookie" : "待填 Cookie";
          badgeCls = "src-status-auth";
        }

        const cookiePlaceholder = c.has_cookie
          ? `已保存 (${c.cookie_len} 字符 · ${escHtml(c.cookie_masked)})，留空保持不变`
          : c.cookie_placeholder;

        const errBlock = c.error_msg
          ? `<div class="cred-feedback is-err">${escHtml(c.error_msg)}</div>`
          : "";

        return `
          <form class="cred-card" data-cred-form="${escHtml(c.source_id)}">
            <div class="cred-head">
              <span class="cred-title">
                ${escHtml(c.name)}
                <a class="expand-btn" href="${escHtml(c.site_url)}" target="_blank" rel="noopener noreferrer">打开原站 ↗</a>
              </span>
              <span class="src-card-meta ${badgeCls}">${escHtml(badgeText)}</span>
            </div>
            <p class="cred-guide">${escHtml(c.guide)}</p>

            <div class="cred-field">
              <div class="cred-label-row">
                <label>Cookie ${c.required ? "(必填)" : "(可选)"}</label>
                <span>${c.has_cookie ? `上次更新: ${escHtml(c.updated_rel)}` : "未保存"}</span>
              </div>
              <textarea class="cred-textarea" name="cookie" placeholder="${escHtml(cookiePlaceholder)}"></textarea>
            </div>

            <div class="cred-field">
              <div class="cred-label-row">
                <label>User-Agent (建议与复制 Cookie 的浏览器一致)</label>
                <button type="button" class="expand-btn" data-fill-ua="1">填入当前浏览器 UA</button>
              </div>
              <input class="cred-input" type="text" name="user_agent" value="${escHtml(c.user_agent)}" placeholder="留空使用默认 UA；Chiphell / 贴吧建议点击右侧填入">
            </div>

            <div class="cred-field">
              <div class="cred-label-row">
                <label>${escHtml(c.extra_label)}</label>
              </div>
              <input class="cred-input" type="text" name="extra_value" value="${escHtml(c.extra_value)}">
            </div>

            <div class="cred-actions">
              <button type="submit" class="btn btn-primary" data-cred-submit>保存并测试采集</button>
              ${c.has_cookie ? `<button type="button" class="btn" data-clear-cred="${escHtml(c.source_id)}">清除 Cookie</button>` : ""}
            </div>
            <div class="cred-feedback" data-cred-msg hidden></div>
            ${errBlock}
          </form>`;
      })
      .join("");
  }

  function renderSourceTable(sources) {
    // Skip re-rendering table if user is actively typing inside a custom proxy input
    if (document.activeElement && els.sourceTableBody.contains(document.activeElement) && document.activeElement.tagName === "INPUT") {
      return;
    }
    els.sourceTableBody.innerHTML = sources
      .map((s) => {
        const stCls = s.status === "ok" ? "src-status-ok" : "src-status-err";
        const stText =
          s.status === "ok"
            ? `HTTP ${s.http_code} · ${s.latency_ms}ms`
            : s.status === "need_auth"
            ? "需配置/更新 Cookie"
            : s.status === "pending"
            ? "待采集"
            : `异常 (${s.http_code})`;
        const errLine = s.error_msg
          ? `<div style="font-size:11px;color:var(--accent-copper);margin-top:2px">${escHtml(s.error_msg)}</div>`
          : "";
        const pm = s.proxy_mode || "direct";
        const customVisible = pm === "custom" ? "" : "hidden";
        return `
          <tr data-src-row="${escHtml(s.id)}">
            <td>
              <div style="font-weight:600">${escHtml(s.name)}</div>
              ${errLine}
            </td>
            <td><span class="hw-tag">${escHtml(s.kind)}</span></td>
            <td style="min-width:190px">
              <div class="proxy-cell">
                <select class="mini-select" data-proxy-mode="${escHtml(s.id)}" aria-label="${escHtml(s.name)}代理模式">
                  <option value="direct" ${pm === "direct" ? "selected" : ""}>直连</option>
                  <option value="default" ${pm === "default" ? "selected" : ""}>默认代理</option>
                  <option value="custom" ${pm === "custom" ? "selected" : ""}>独立代理</option>
                </select>
                <div class="proxy-custom-wrap" data-custom-wrap="${escHtml(s.id)}" ${customVisible}>
                  <input class="cred-input proxy-custom-input" type="text" data-custom-input="${escHtml(s.id)}" value="${escHtml(s.custom_proxy || "")}" placeholder="http:// 或 socks5://...">
                  <button type="button" class="btn" style="height:26px;font-size:11px;padding:0 7px" data-save-custom-proxy="${escHtml(s.id)}">存</button>
                </div>
              </div>
            </td>
            <td class="mono-cell ${stCls}">${escHtml(stText)}</td>
            <td class="mono-cell">${s.count} / ${s.fetched_count}</td>
            <td class="mono-cell">${escHtml(s.last_run_rel)}</td>
            <td>
              <button type="button" class="btn" style="height:26px;font-size:11.5px" data-crawl-one="${escHtml(s.id)}">单独采集</button>
            </td>
          </tr>`;
      })
      .join("");
  }

  let llmPollTimer = null;

  function renderLlmPanel(data) {
    const llm = data.llm || {};
    const prog = llm.progress || {};
    const blockedTotal = (data.invalid_count || 0) + (data.low_star_count || 0);
    const gateTag = data.require_review
      ? `先审后发 · ≥${data.min_worth_stars || 3}星公开`
      : "直发模式（未开启审核门禁）";
    els.llmStatsLine.innerHTML =
      `已核准公开 <strong>${data.total}</strong> / 入库 <strong>${data.raw_total ?? data.total}</strong> 条（${gateTag}）· ` +
      `待审队列 <strong>${data.ai_pending}</strong> 条` +
      (blockedTotal ? ` · 已拦截 <strong>${blockedTotal}</strong> 条（无效 ${data.invalid_count || 0} / 低分 ${data.low_star_count || 0}）` : "") +
      (data.ai_error ? ` · <span style="color:var(--accent-copper)">异常 ${data.ai_error} 条</span>` : "");

    // Live AI runner telemetry banner
    if (llm.running || prog.running) {
      els.llmLiveBanner.className = "cred-feedback is-ok";
      els.llmLiveBanner.innerHTML =
        `<strong>● AI 正在实时分析中</strong> · 当前批次已完成 <strong>${prog.done_in_batch || 0}/${prog.batch_total || 0}</strong>` +
        (prog.failed_in_batch ? `（失败 ${prog.failed_in_batch}）` : "") +
        (prog.current_title ? ` · 正在处理：${escHtml(prog.current_title)}` : "");
      if (!llmPollTimer) {
        llmPollTimer = setInterval(loadOverview, 3000);
      }
    } else {
      if (llmPollTimer) {
        clearInterval(llmPollTimer);
        llmPollTimer = null;
      }
      const errList = llm.recent_errors || [];
      const errHtml = errList.length
        ? `<div style="margin-top:4px;font-size:11px">最近报错：${errList.map((e) => `「${escHtml(e.title)}」→ ${escHtml(e.error)}`).join("；")}</div>`
        : "";
      if (data.ai_error > 0 && data.ai_done === 0) {
        els.llmLiveBanner.className = "cred-feedback is-err";
        els.llmLiveBanner.innerHTML = `<strong>⚠ AI 队列最近执行失败 (${data.ai_error} 条)</strong>${errHtml}`;
      } else if (llm.enabled) {
        els.llmLiveBanner.className = "cred-feedback is-ok";
        els.llmLiveBanner.innerHTML =
          `<strong>● 自动 AI 审核队列已开启</strong>（待审队列不为空时每 2 秒自动接续，核验通过且达标后自动推上首页）` +
          (prog.last_summary ? ` · ${escHtml(prog.last_summary)}` : "") +
          errHtml;
      } else {
        els.llmLiveBanner.className = "cred-feedback";
        els.llmLiveBanner.innerHTML =
          `<strong>○ 自动 AI 审核未开启</strong>（勾选下方「采集后自动 AI 审核」并保存，待审情报通过核验后才会公开展示）` +
          errHtml;
      }
    }

    // Avoid overwriting user's active edits inside form inputs while polling
    const activeEl = document.activeElement;
    if (!activeEl || !els.llmForm.contains(activeEl)) {
      els.llmBaseUrl.value = llm.api_base_url || "https://api.openai.com/v1";
      els.llmModel.value = llm.model || "gpt-4o-mini";
      els.llmEnabled.checked = Boolean(llm.enabled);
      els.llmRequireReview.checked = llm.require_review !== false;
      els.llmMinStars.value = String(llm.min_worth_stars || 3);
      els.llmBatch.value = String(llm.batch_size || 12);
      els.llmConc.value = String(llm.concurrency || 3);
      els.llmApiKey.value = "";
    }
    if (llm.has_api_key) {
      els.llmKeyStatus.textContent = `已保存 (${llm.api_key_masked}) · 更新于 ${llm.updated_rel}`;
      els.llmApiKey.placeholder = `已保存 (${llm.api_key_masked})，留空保持不变`;
      els.btnLlmClearKey.hidden = false;
    } else {
      els.llmKeyStatus.textContent = "未配置";
      els.llmApiKey.placeholder = "sk-...（本地 Ollama 可留空）";
      els.btnLlmClearKey.hidden = true;
    }
  }

  function renderEmbeddingPanel(data) {
    const emb = data.embedding || {};
    if (!els.embForm) return;
    const prog = emb.progress || {};
    els.embStatsLine.innerHTML =
      `引擎：<strong>${escHtml(emb.db_backend || "SQLite")}</strong> · ` +
      `已向量化 <strong>${emb.embedded_count || 0}</strong> 条 · ` +
      `待向量化 <strong>${emb.pending_embed_count || 0}</strong> 条` +
      (emb.active_dim ? ` · 维度 <strong>${emb.active_dim}</strong>` : "");

    if (emb.running || prog.running) {
      els.embLiveBanner.className = "cred-feedback is-ok";
      els.embLiveBanner.innerHTML = `<strong>● 正在后台向量化</strong> · 本批进度 ${prog.done_in_batch || 0}/${prog.batch_total || 0}`;
    } else if (prog.last_error) {
      els.embLiveBanner.className = "cred-feedback is-err";
      els.embLiveBanner.innerHTML = `<strong>⚠ 最近向量化异常</strong>：${escHtml(prog.last_error)}`;
    } else if (emb.enabled) {
      els.embLiveBanner.className = "cred-feedback is-ok";
      els.embLiveBanner.innerHTML =
        `<strong>● 自动向量化已开启</strong>（RAG 将采用 pgvector 向量 + 关键词混合召回）` +
        (prog.last_summary ? ` · ${escHtml(prog.last_summary)}` : "");
    } else {
      els.embLiveBanner.className = "cred-feedback";
      els.embLiveBanner.innerHTML =
        `<strong>○ 向量化未开启</strong>（当前 AI 问答使用结构化品类 + 关键词 + 历史价格统计；填好下方 Embedding 接口并开启即可启用语义向量混合检索）`;
    }

    const activeEl = document.activeElement;
    if (!activeEl || !els.embForm.contains(activeEl)) {
      els.embBaseUrl.value = emb.api_base_url || "";
      els.embModel.value = emb.model || "text-embedding-3-small";
      els.embEnabled.checked = Boolean(emb.enabled);
      els.ragEnabled.checked = emb.rag_enabled !== false;
      els.ragPublic.checked = emb.rag_public !== false;
      els.ragRateMin.value = String(emb.rag_rate_per_min || 4);
      els.ragRateDay.value = String(emb.rag_rate_per_day || 30);
      els.embApiKey.value = "";
    }
    els.embDimInfo.textContent = emb.active_dim ? `当前库内向量维度: ${emb.active_dim}` : "自动适配任意维度";
    if (emb.has_api_key) {
      els.embKeyStatus.textContent = `已存独立 Key (${emb.api_key_masked})`;
      els.btnEmbClearKey.hidden = false;
    } else {
      els.embKeyStatus.textContent = "默认复用上方 LLM Key";
      els.btnEmbClearKey.hidden = true;
    }
  }

  async function loadOverview() {
    try {
      const res = await apiFetch("/api/admin/overview");
      const data = await res.json();
      const okCount = data.sources.filter((s) => s.status === "ok").length;
      els.adminSummary.textContent = `${okCount}/${data.sources.length} 源在线 · 已公开 ${data.total} 条 · 待审 ${data.ai_pending} 条`;
      renderLlmPanel(data);
      renderEmbeddingPanel(data);
      const px = data.proxy || {};
      if (document.activeElement !== els.defaultProxyInput) {
        els.defaultProxyInput.value = px.default_proxy || "";
      }
      els.proxyUpdatedRel.textContent = px.default_proxy ? `已配置 · ${px.updated_rel}` : "未配置（直连）";
      renderCredentials(data.credentials);
      renderSourceTable(data.sources);
    } catch {
      // Handled by redirect or toast
    }
  }

  // LLM preset quick-fill
  els.llmForm.addEventListener("click", async (e) => {
    const presetBtn = e.target.closest("[data-llm-preset]");
    if (presetBtn) {
      const [base, model] = presetBtn.dataset.llmPreset.split("|");
      els.llmBaseUrl.value = base;
      els.llmModel.value = model;
      showToast(`已填入 ${presetBtn.textContent} 预设`);
    }
  });

  function collectLlmPayload() {
    return {
      api_base_url: els.llmBaseUrl.value.trim(),
      api_key: els.llmApiKey.value.trim(),
      model: els.llmModel.value.trim(),
      enabled: els.llmEnabled.checked,
      require_review: els.llmRequireReview.checked,
      min_worth_stars: Number(els.llmMinStars.value) || 3,
      batch_size: Number(els.llmBatch.value) || 12,
      concurrency: Number(els.llmConc.value) || 3,
    };
  }

  // Instant-save editorial gate switches (require_review & min_worth_stars) without re-testing LLM API
  async function saveReviewGateOnly() {
    try {
      const res = await apiFetch("/api/admin/llm", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          require_review: els.llmRequireReview.checked,
          min_worth_stars: Number(els.llmMinStars.value) || 3,
        }),
      });
      if (res.ok) {
        const modeTxt = els.llmRequireReview.checked
          ? `先审后发已开启（≥${els.llmMinStars.value} 星公开）`
          : "已关闭先审后发（直发模式）";
        showToast(modeTxt);
        await loadOverview();
      }
    } catch {
      showToast("保存审核策略失败");
    }
  }
  els.llmRequireReview.addEventListener("change", saveReviewGateOnly);
  els.llmMinStars.addEventListener("change", saveReviewGateOnly);

  els.llmForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    els.btnLlmSaveTest.disabled = true;
    els.btnLlmSaveTest.textContent = "测试连通中...";
    els.llmFeedback.hidden = true;
    try {
      const res = await apiFetch("/api/admin/llm/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(collectLlmPayload()),
      });
      const data = await res.json();
      els.llmFeedback.hidden = false;
      if (data.ok) {
        els.llmFeedback.className = "cred-feedback is-ok";
        els.llmFeedback.innerHTML = `<strong>配置已保存并连通</strong> · 模型 <code>${escHtml(data.model)}</code> · ${data.latency_ms}ms · 回复：${escHtml(data.reply)}`;
        showToast("LLM 接口测试通过");
        await loadOverview();
      } else {
        els.llmFeedback.className = "cred-feedback is-err";
        els.llmFeedback.textContent = `配置已保存，但连通测试失败：${data.error || "请检查 Base URL / API Key / Model"}`;
        await loadOverview();
      }
    } catch {
      els.llmFeedback.hidden = false;
      els.llmFeedback.className = "cred-feedback is-err";
      els.llmFeedback.textContent = "请求异常，请检查服务状态";
    } finally {
      els.btnLlmSaveTest.disabled = false;
      els.btnLlmSaveTest.textContent = "保存并测试连通";
    }
  });

  els.btnLlmAnalyze.addEventListener("click", async () => {
    // Save current settings first (in case user changed batch_size or model without clicking save)
    await apiFetch("/api/admin/llm", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(collectLlmPayload()),
    });
    els.btnLlmAnalyze.disabled = true;
    els.btnLlmAnalyze.textContent = "AI 分析中...";
    els.llmFeedback.hidden = true;
    try {
      const res = await apiFetch("/api/admin/llm/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ limit: Number(els.llmBatch.value) || 12, include_errors: true }),
      });
      const data = await res.json();
      els.llmFeedback.hidden = false;
      if (data.ok) {
        const preview = (data.samples || [])
          .map((s) =>
            s.is_valid === false
              ? `· <span style="opacity:0.75">[已过滤无效] ${escHtml(s.title)}（${escHtml(s.invalid_reason || "非资讯帖")}）</span>`
              : `· [${escHtml(s.deal_type || "情报")}] ${s.product_name ? `<strong>${escHtml(s.product_name)}</strong> · ` : ""}${escHtml(s.one_liner || s.title)}`
          )
          .join("<br>");
        els.llmFeedback.className = "cred-feedback is-ok";
        els.llmFeedback.innerHTML =
          `<strong>批量分析完成</strong> · 成功 ${data.analyzed} 条，失败 ${data.failed} 条（模型：${escHtml(data.model || "")}）` +
          (preview ? `<div style="margin-top:4px;opacity:0.92">${preview}</div>` : "");
        showToast(`AI 分析完成：成功 ${data.analyzed} 条`);
        await loadOverview();
      } else {
        els.llmFeedback.className = "cred-feedback is-err";
        els.llmFeedback.textContent = data.message || (data.errors && data.errors[0]) || "分析失败，请检查模型配置";
      }
    } catch {
      els.llmFeedback.hidden = false;
      els.llmFeedback.className = "cred-feedback is-err";
      els.llmFeedback.textContent = "AI 分析请求异常";
    } finally {
      els.btnLlmAnalyze.disabled = false;
      els.btnLlmAnalyze.textContent = "立即批量分析待处理";
    }
  });

  els.btnEnrichBody.addEventListener("click", async () => {
    els.btnEnrichBody.disabled = true;
    els.btnEnrichBody.textContent = "抓取正文中...";
    els.llmFeedback.hidden = true;
    try {
      const res = await apiFetch("/api/admin/enrich?limit=25", { method: "POST" });
      const data = await res.json();
      els.llmFeedback.hidden = false;
      els.llmFeedback.className = "cred-feedback is-ok";
      els.llmFeedback.textContent = `正文补抓完成：检查 ${data.checked} 条，成功提取完整正文 ${data.enriched} 条（同时已重新提取正文内隐藏价格）。`;
      showToast(`正文补抓完成：${data.enriched} 条`);
      await loadOverview();
    } catch {
      showToast("正文补抓失败");
    } finally {
      els.btnEnrichBody.disabled = false;
      els.btnEnrichBody.textContent = "补抓未采集正文 (25条)";
    }
  });

  els.btnLlmClearKey.addEventListener("click", async () => {
    await apiFetch("/api/admin/llm", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ clear_api_key: true }),
    });
    showToast("已清除 LLM API Key");
    await loadOverview();
  });

  // Credential card events
  els.credGrid.addEventListener("click", async (e) => {
    const fillBtn = e.target.closest("[data-fill-ua]");
    if (fillBtn) {
      const form = fillBtn.closest("form");
      const uaInput = form && form.querySelector("input[name='user_agent']");
      if (uaInput) {
        uaInput.value = navigator.userAgent;
        showToast("已填入当前浏览器 User-Agent");
      }
      return;
    }
    const clearBtn = e.target.closest("[data-clear-cred]");
    if (clearBtn) {
      const sid = clearBtn.dataset.clearCred;
      await apiFetch(`/api/admin/credentials/${sid}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_cookie: true }),
      });
      showToast("已清除该信源 Cookie");
      await loadOverview();
    }
  });

  els.credGrid.addEventListener("submit", async (e) => {
    const form = e.target.closest("[data-cred-form]");
    if (!form) return;
    e.preventDefault();
    const sid = form.dataset.credForm;
    const submitBtn = form.querySelector("[data-cred-submit]");
    const msgEl = form.querySelector("[data-cred-msg]");
    const payload = {
      cookie: form.querySelector("textarea[name='cookie']").value,
      user_agent: form.querySelector("input[name='user_agent']").value,
      extra_value: form.querySelector("input[name='extra_value']").value,
    };
    submitBtn.disabled = true;
    submitBtn.textContent = "测试采集中...";
    msgEl.hidden = true;
    try {
      const res = await apiFetch(`/api/admin/credentials/${sid}/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      const r = data.result || {};
      msgEl.hidden = false;
      if (data.ok) {
        const samples = (r.samples || []).slice(0, 2).map((t) => `· ${escHtml(t)}`).join("<br>");
        let subNote = "";
        if (sid === "bilibili_junk") {
          subNote = r.has_sessdata
            ? ` · 已提取中文字幕累计 <strong>${r.subtitle_count || 0}</strong> 条`
            : ` · 当前未检测到 SESSDATA（仅简介，填入含 SESSDATA 的 Cookie 可抓中文字幕）`;
        }
        msgEl.className = "cred-feedback is-ok";
        msgEl.innerHTML = `<strong>采集成功</strong> · HTTP ${r.http_code} · ${r.latency_ms}ms · 命中 ${r.fetched} 条（新增 ${r.saved} 条）${subNote}${samples ? `<div style="margin-top:4px;opacity:0.9">${samples}</div>` : ""}`;
        showToast(`采集成功：命中 ${r.fetched} 条`);
        await loadOverview();
      } else {
        msgEl.className = "cred-feedback is-err";
        msgEl.textContent = r.error || "采集未通过，请确认 Cookie 是否最新";
      }
    } catch {
      msgEl.hidden = false;
      msgEl.className = "cred-feedback is-err";
      msgEl.textContent = "请求失败，请检查服务状态";
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "保存并测试采集";
    }
  });

  // Global default proxy events
  els.proxyForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    els.btnProxySave.disabled = true;
    els.proxyFeedback.hidden = true;
    try {
      const res = await apiFetch("/api/admin/proxy", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ default_proxy: els.defaultProxyInput.value.trim() }),
      });
      const data = await res.json();
      els.proxyFeedback.hidden = false;
      if (!res.ok) {
        els.proxyFeedback.className = "cred-feedback is-err";
        els.proxyFeedback.textContent = data.detail || "保存失败";
      } else {
        els.proxyFeedback.className = "cred-feedback is-ok";
        els.proxyFeedback.textContent = data.default_proxy
          ? `默认代理已保存：${data.default_proxy}（可在下方点击对应信源的「单独采集」验证）`
          : "已清空默认代理，全部信源回落直连";
        showToast("默认代理已保存");
        await loadOverview();
      }
    } finally {
      els.btnProxySave.disabled = false;
    }
  });

  els.btnProxyTest.addEventListener("click", async () => {
    els.btnProxyTest.disabled = true;
    els.btnProxyTest.textContent = "测试中...";
    els.proxyFeedback.hidden = true;
    try {
      const res = await apiFetch("/api/admin/proxy/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ proxy_url: els.defaultProxyInput.value.trim() }),
      });
      const data = await res.json();
      els.proxyFeedback.hidden = false;
      if (data.ok) {
        els.proxyFeedback.className = "cred-feedback is-ok";
        els.proxyFeedback.textContent = `V2EX 代理测试通过 · ${data.message}`;
      } else {
        els.proxyFeedback.className = "cred-feedback is-err";
        els.proxyFeedback.textContent = `代理测试失败：${data.error || data.message}`;
      }
    } finally {
      els.btnProxyTest.disabled = false;
      els.btnProxyTest.textContent = "测试连 V2EX";
    }
  });

  els.btnProxyClear.addEventListener("click", async () => {
    els.defaultProxyInput.value = "";
    await apiFetch("/api/admin/proxy", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ default_proxy: "" }),
    });
    showToast("已清除默认代理");
    await loadOverview();
  });

  // Per-source proxy mode change
  els.sourceTableBody.addEventListener("change", async (e) => {
    const sel = e.target.closest("[data-proxy-mode]");
    if (!sel) return;
    const sid = sel.dataset.proxyMode;
    const mode = sel.value;
    const wrap = els.sourceTableBody.querySelector(`[data-custom-wrap="${sid}"]`);
    if (wrap) wrap.hidden = mode !== "custom";
    if (mode !== "custom") {
      const res = await apiFetch("/api/admin/proxy", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_id: sid, mode }),
      });
      if (res.ok) showToast(`${sid} 已切换为「${mode === "default" ? "默认代理" : "直连"}」`);
    }
  });

  // Single-source crawl + save custom proxy
  els.sourceTableBody.addEventListener("click", async (e) => {
    const savePxBtn = e.target.closest("[data-save-custom-proxy]");
    if (savePxBtn) {
      const sid = savePxBtn.dataset.saveCustomProxy;
      const inp = els.sourceTableBody.querySelector(`[data-custom-input="${sid}"]`);
      const custom_proxy = inp ? inp.value.trim() : "";
      const res = await apiFetch("/api/admin/proxy", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_id: sid, mode: "custom", custom_proxy }),
      });
      const data = await res.json();
      if (!res.ok) {
        showToast(data.detail || "代理地址格式不正确");
      } else {
        showToast(`${sid} 独立代理已保存`);
      }
      return;
    }
    const btn = e.target.closest("[data-crawl-one]");
    if (!btn) return;
    const sid = btn.dataset.crawlOne;
    btn.disabled = true;
    btn.textContent = "采集中...";
    try {
      const res = await apiFetch(`/api/admin/crawl?source=${encodeURIComponent(sid)}`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) {
        showToast(data.message || "采集失败");
      } else {
        const r = (data.results && data.results[0]) || {};
        showToast(r.status === "ok" ? `${sid} 命中 ${r.fetched} 条，新增 ${r.saved} 条` : r.error || "采集未通过");
        await loadOverview();
      }
    } catch {
      showToast("采集请求异常");
    } finally {
      btn.disabled = false;
      btn.textContent = "单独采集";
    }
  });

  // Full crawl
  els.btnCrawlAll.addEventListener("click", async () => {
    els.btnCrawlAll.disabled = true;
    const svg = $(".spin-target", els.btnCrawlAll);
    svg.classList.add("is-spinning");
    els.btnCrawlAllText.textContent = "采集中...";
    try {
      const res = await apiFetch("/api/admin/crawl", { method: "POST" });
      const data = await res.json();
      if (!res.ok) {
        showToast(data.message || "已有采集任务在运行");
      } else {
        showToast(`全量采集完成：${data.ok_sources}/${data.total_sources} 源正常，新增 ${data.saved} 条`);
        await loadOverview();
      }
    } catch {
      showToast("采集失败");
    } finally {
      els.btnCrawlAll.disabled = false;
      svg.classList.remove("is-spinning");
      els.btnCrawlAllText.textContent = "全量采集";
    }
  });

  // Logout
  els.btnLogout.addEventListener("click", async () => {
    await fetch("/admin/logout", { method: "POST" });
    window.location.href = "/admin";
  });

  // Theme
  els.btnTheme.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("binlog-theme", next);
  });

  // Change password
  if (els.pwForm) {
    els.pwForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("#pwSubmitBtn");
      const msg = $("#pwMsg");
      btn.disabled = true;
      msg.hidden = true;
      try {
        const res = await apiFetch("/api/admin/password", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            current_password: $("#curPw").value,
            new_password: $("#newPw").value,
          }),
        });
        const data = await res.json();
        msg.hidden = false;
        if (!res.ok) {
          msg.className = "cred-feedback is-err";
          msg.textContent = data.detail || "修改失败";
        } else {
          msg.className = "cred-feedback is-ok";
          msg.textContent = data.message || "密码已更新";
          els.pwForm.reset();
        }
      } catch {
        msg.hidden = false;
        msg.className = "cred-feedback is-err";
        msg.textContent = "请求异常";
      } finally {
        btn.disabled = false;
      }
    });
  }

  // --- Embedding & RAG Settings Handlers ---
  if (els.embForm) {
    els.embForm.addEventListener("click", (e) => {
      const preset = e.target.closest("[data-emb-preset]");
      if (preset) {
        const [base, model] = preset.dataset.embPreset.split("|");
        els.embBaseUrl.value = base;
        els.embModel.value = model;
        showToast(`已填入 ${preset.textContent} 预设`);
      }
    });

    function collectEmbPayload() {
      return {
        api_base_url: els.embBaseUrl.value.trim(),
        api_key: els.embApiKey.value.trim(),
        model: els.embModel.value.trim(),
        enabled: els.embEnabled.checked,
        rag_enabled: els.ragEnabled.checked,
        rag_public: els.ragPublic.checked,
        rag_rate_per_min: Number(els.ragRateMin.value) || 4,
        rag_rate_per_day: Number(els.ragRateDay.value) || 30,
      };
    }

    async function saveRagTogglesOnly() {
      const res = await apiFetch("/api/admin/embedding", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          rag_enabled: els.ragEnabled.checked,
          rag_public: els.ragPublic.checked,
          rag_rate_per_min: Number(els.ragRateMin.value) || 4,
          rag_rate_per_day: Number(els.ragRateDay.value) || 30,
        }),
      });
      if (res.ok) {
        showToast("已保存 AI 行情问答访问策略");
        await loadOverview();
      }
    }
    els.ragEnabled.addEventListener("change", saveRagTogglesOnly);
    els.ragPublic.addEventListener("change", saveRagTogglesOnly);

    els.embForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      els.btnEmbSaveTest.disabled = true;
      els.btnEmbSaveTest.textContent = "测试向量接口中...";
      els.embFeedback.hidden = true;
      try {
        const res = await apiFetch("/api/admin/embedding/test", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(collectEmbPayload()),
        });
        const data = await res.json();
        els.embFeedback.hidden = false;
        if (data.ok) {
          els.embFeedback.className = "cred-feedback is-ok";
          els.embFeedback.textContent = data.message || `连通成功（维度 ${data.dimension}）`;
          showToast("Embedding 向量接口测试通过");
        } else {
          els.embFeedback.className = "cred-feedback is-err";
          els.embFeedback.textContent = `配置已保存，但向量接口测试失败：${data.error || "请检查地址与模型名"}`;
        }
        await loadOverview();
      } catch {
        els.embFeedback.hidden = false;
        els.embFeedback.className = "cred-feedback is-err";
        els.embFeedback.textContent = "测试请求异常";
      } finally {
        els.btnEmbSaveTest.disabled = false;
        els.btnEmbSaveTest.textContent = "保存并测试向量接口";
      }
    });

    els.btnEmbRun.addEventListener("click", async () => {
      await apiFetch("/api/admin/embedding", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(collectEmbPayload()),
      });
      els.btnEmbRun.disabled = true;
      els.btnEmbRun.textContent = "向量化中...";
      try {
        const res = await apiFetch("/api/admin/embedding/run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ limit: 48 }),
        });
        const data = await res.json();
        els.embFeedback.hidden = false;
        if (data.ok) {
          els.embFeedback.className = "cred-feedback is-ok";
          els.embFeedback.textContent = data.message || `已完成批量向量化：${data.embedded} 条`;
          showToast(`已向量化 ${data.embedded} 条`);
        } else {
          els.embFeedback.className = "cred-feedback is-err";
          els.embFeedback.textContent = data.error || "批量向量化失败";
        }
        await loadOverview();
      } finally {
        els.btnEmbRun.disabled = false;
        els.btnEmbRun.textContent = "立即批量向量化";
      }
    });

    els.btnEmbReset.addEventListener("click", async () => {
      if (!confirm("确定清空全部历史向量并用当前 Embedding 模型重新生成吗？")) return;
      const res = await apiFetch("/api/admin/embedding/reset", { method: "POST" });
      if (res.ok) {
        const d = await res.json();
        showToast(`已清空 ${d.cleared} 条向量，将重新向量化`);
        await loadOverview();
      }
    });

    els.btnEmbClearKey.addEventListener("click", async () => {
      await apiFetch("/api/admin/embedding", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_api_key: true }),
      });
      showToast("已清除独立 Embedding Key，将默认复用 LLM Key");
      await loadOverview();
    });
  }

  loadOverview();
})();
