(() => {
  const state = { sessionId: null, currency: "₹" };

  // ---------------- Tabs ----------------
  const tabBtns = document.querySelectorAll(".tab-btn");
  const tabPanels = document.querySelectorAll(".tab-panel");
  let activeTab = "file";
  tabBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      activeTab = btn.dataset.tab;
      tabBtns.forEach((b) => b.classList.toggle("active", b === btn));
      tabPanels.forEach((p) => p.classList.toggle("active", p.dataset.panel === activeTab));
    });
  });

  // ---------------- Dropzone ----------------
  const dropzone = document.getElementById("dropzone");
  const fileInput = document.getElementById("file-input");
  const fileChosen = document.getElementById("file-chosen");

  fileInput.addEventListener("change", () => {
    if (fileInput.files[0]) {
      fileChosen.textContent = fileInput.files[0].name;
    }
  });

  ["dragover", "dragenter"].forEach((evt) =>
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropzone.classList.add("dragover");
    })
  );
  ["dragleave", "drop"].forEach((evt) =>
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropzone.classList.remove("dragover");
    })
  );
  dropzone.addEventListener("drop", (e) => {
    const file = e.dataTransfer.files[0];
    if (file) {
      fileInput.files = e.dataTransfer.files;
      fileChosen.textContent = file.name;
    }
  });

  // ---------------- Analyze ----------------
  const form = document.getElementById("analyze-form");
  const postBtn = document.getElementById("post-btn");
  const postLabel = postBtn.querySelector(".post-btn-label");
  const postSpinner = postBtn.querySelector(".post-btn-spinner");
  const formError = document.getElementById("form-error");

  function setLoading(loading) {
    postBtn.disabled = loading;
    postSpinner.hidden = !loading;
    postLabel.textContent = loading ? "Posting…" : "Post to Ledger";
  }

  function showError(msg) {
    formError.textContent = msg;
    formError.hidden = false;
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    formError.hidden = true;

    const fd = new FormData();
    if (activeTab === "file") {
      if (!fileInput.files[0]) return showError("Choose a file first.");
      fd.append("file", fileInput.files[0]);
    } else {
      const text = document.getElementById("text-input").value.trim();
      if (!text) return showError("Describe at least one transaction.");
      fd.append("text", text);
    }

    setLoading(true);
    try {
      const res = await fetchWithRetry("/api/analyze", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Analysis failed.");
      state.sessionId = data.session_id;
      renderResults(data.stats, data.transactions);
      document.getElementById("teller").hidden = false;
      document.getElementById("results").hidden = false;
      document.getElementById("results").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (err) {
      const friendly = err.message === "Failed to fetch"
        ? "Couldn't reach the server — it may be waking up from sleep. Try again in a few seconds."
        : err.message;
      showError(friendly);
    } finally {
      setLoading(false);
    }
  });

  // ---------------- Render results ----------------
  function fmt(n) {
    const sign = n < 0 ? "-" : "";
    return `${sign}${state.currency}${Math.abs(n).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
  }

  function renderResults(stats, transactions) {
    document.getElementById("narrative-text").textContent = stats.narrative;
    document.getElementById("period-text").textContent =
      `${stats.period.start} → ${stats.period.end} · ${stats.transaction_count} transactions`;

    document.getElementById("stat-income").textContent = fmt(stats.total_income);
    document.getElementById("stat-expense").textContent = fmt(stats.total_expense);
    document.getElementById("stat-net").textContent = fmt(stats.net_savings);
    document.getElementById("stat-rate").textContent =
      stats.savings_rate_pct !== null ? `${stats.savings_rate_pct}%` : "—";

    // stamp-in animation, staggered
    document.querySelectorAll(".stamp-card").forEach((card, i) => {
      card.classList.remove("stamped");
      void card.offsetWidth; // restart animation if re-analyzing
      setTimeout(() => card.classList.add("stamped"), i * 90);
    });

    // category rows
    const catContainer = document.getElementById("category-rows");
    catContainer.innerHTML = "";
    const catEntries = Object.entries(stats.by_category).slice(0, 10);
    const maxCat = Math.max(...catEntries.map(([, v]) => v), 1);
    catEntries.forEach(([name, amount]) => {
      const row = document.createElement("div");
      row.className = "category-row";
      row.innerHTML = `
        <span class="cat-name" title="${name}">${name}</span>
        <span class="cat-bar-track"><span class="cat-bar-fill" style="width:${(amount / maxCat) * 100}%"></span></span>
        <span class="cat-amount">${fmt(amount)}</span>
      `;
      catContainer.appendChild(row);
    });
    if (catEntries.length === 0) {
      catContainer.innerHTML = `<p style="color:var(--ink-soft);font-size:0.85rem;">No expense categories yet.</p>`;
    }

    // transaction register
    const body = document.getElementById("register-body");
    body.innerHTML = "";
    transactions.forEach((t) => {
      const tr = document.createElement("tr");
      const posNeg = t.amount >= 0 ? "pos" : "neg";
      tr.innerHTML = `
        <td>${t.date}</td>
        <td class="desc">${escapeHtml(t.description)}</td>
        <td><span class="cat-pill">${escapeHtml(t.category)}</span></td>
        <td class="num amt ${posNeg}">${fmt(t.amount)}</td>
      `;
      body.appendChild(tr);
    });
  }

  function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML;
  }

  // ---------------- Teller (chat) ----------------
  const tellerForm = document.getElementById("teller-form");
  const tellerInput = document.getElementById("teller-input");
  const tellerThread = document.getElementById("teller-thread");
  const tellerSend = document.getElementById("teller-send");

  function addMessage(text, who) {
    const div = document.createElement("div");
    div.className = `teller-msg ${who}`;
    div.innerHTML = renderLiteMarkdown(text);
    tellerThread.appendChild(div);
    tellerThread.scrollTop = tellerThread.scrollHeight;
    return div;
  }

  // Escapes HTML first, then renders **bold** only — a deliberately tiny
  // markdown subset so the LLM's occasional bold-formatted numbers show
  // correctly, without opening up to arbitrary HTML injection.
  function renderLiteMarkdown(text) {
    const escaped = escapeHtml(text);
    return escaped.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  }

  async function fetchWithRetry(url, options, retries = 1) {
    for (let attempt = 0; attempt <= retries; attempt++) {
      try {
        return await fetch(url, options);
      } catch (err) {
        if (attempt === retries) throw err;
        // Likely a cold start (Render free tier) or transient network blip — wait and retry once.
        await new Promise((r) => setTimeout(r, 1500));
      }
    }
  }

  tellerForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = tellerInput.value.trim();
    if (!msg || !state.sessionId) return;
    addMessage(msg, "user");
    tellerInput.value = "";
    tellerSend.disabled = true;
    const pending = addMessage("Checking the books…", "agent pending");

    try {
      const res = await fetchWithRetry("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: state.sessionId, message: msg }),
      });
      const data = await res.json();
      pending.remove();
      if (!res.ok) throw new Error(data.detail || "Something went wrong.");
      addMessage(data.reply, "agent");
    } catch (err) {
      pending.remove();
      const friendly = err.message === "Failed to fetch"
        ? "Couldn't reach the server — it may be waking up from sleep. Try again in a few seconds."
        : err.message;
      addMessage(`Couldn't get an answer: ${friendly}`, "agent");
    } finally {
      tellerSend.disabled = false;
    }
  });
})();