/* Frontend Controller for XSTK Lô Tô Lab (Simple, Plain-Vietnamese Edition) */

const COST_PER_POINT = 23000;

const STRATEGY_NAMES = {
  composite: "Điểm tổng hợp",
  hot: "Về nhiều nhất",
  lo_gan: "Lô gan",
  lo_roi: "Lô rơi",
  random: "Ngẫu nhiên",
  manual: "Tự chọn",
  bayesian_hot: "Về nhiều nhất",
  contrarian_cold: "Ít về 30 ngày",
  sweet_spot_3: "Điểm ngọt 3 số",
  bold_target: "Đánh dồn chạm đích",
  frame_3_days: "Nuôi khung 3 ngày",
  safe_duo: "Song thủ an toàn",
  daily_3_plus_1: "3 chủ lực + 1 lót",
  daily_even_3: "Chia đều 3 số",
  daily_spread_10: "Dàn đều 10 số",
  daily_even_2: "Song thủ 2 số",
  daily_single_1: "Bạch thủ 1 số",
};

const MC_PLAIN_LABELS = {
  bold_play: {
    label: "Đánh dồn tập trung",
    desc: "Đánh lớn 1 số đủ chạm mục tiêu nếu trúng để rút ngắn số ván chơi.",
  },
  flat_1: {
    label: "Đánh đều 1 số (5% vốn/ngày)",
    desc: "Mỗi ngày đánh 1 số với số tiền cố định.",
  },
  spread_10: {
    label: "Rải rộng 10 số mỗi ngày",
    desc: "Hầu như ngày nào cũng có số trúng, nhưng tiền mòn dần do luật 23 ăn 80.",
  },
  martingale: {
    label: "Gấp thếp (thua tăng tiền 1.5x)",
    desc: "Thua thì tăng cược lên để gỡ — dễ ăn ván nhỏ nhưng nguy cơ cháy túi cao.",
  },
};

const BT_PLAIN_LABELS = {
  random: "Chọn ngẫu nhiên",
  lo_gan: "Lô gan (lâu chưa về nhất)",
  bayesian_hot: "Về nhiều nhất trong lịch sử",
  lo_roi: "Lô rơi (vừa về hôm qua)",
  contrarian_cold: "Ít về nhất 30 ngày qua",
};

const state = {
  mode: "live", // 'live' (default: real latest draw & today's bet) | 'replay'
  authRequired: false,
  currentUser: null,
  telegramBot: null,
  composerExpanded: false,
  lastCreatedCredsText: "",
  playerId: null,
  players: [],
  data: null,
  recommended: [], // list from /api/recommend
  recCount: 5,
  recMethod: "composite",
  defaultPoints: 10,
  strategyTag: "composite",
  slip: new Map(), // number (0..99) -> points
  lastMatchedNumbers: new Set(),
  dailyPlan: null,
  advisor: null,
  backtest: null,
  mc: null,
  charts: {},
};

const fmtVND = (v) => {
  const n = Math.round(Number(v) || 0);
  if (n === 0) return "0k";
  return Math.round(n / 1000).toLocaleString("vi-VN") + "k";
};
const fmtSignedVND = (v) => {
  const n = Math.round(Number(v) || 0);
  if (n === 0) return "0k";
  const k = Math.round(n / 1000);
  return (k > 0 ? "+" : "") + k.toLocaleString("vi-VN") + "k";
};
const kToVND = (kVal, fallbackVnd) => {
  const k = Number(kVal);
  return k > 0 ? Math.round(k * 1000) : fallbackVnd;
};
const pad2 = (n) => String(n).padStart(2, "0");
const esc = (s) =>
  String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");

let toastTimer = null;
function showToast(msg, isError = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3800);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (res.status === 401) {
    window.location.replace("/login");
    throw new Error("Phiên đăng nhập đã hết hạn. Đang chuyển về trang đăng nhập...");
  }
  const json = await res.json();
  if (!res.ok || json.error) {
    throw new Error(json.error || `HTTP ${res.status}`);
  }
  return json;
}

function updateAuthTopbar() {
  const pill = document.getElementById("current-user-pill");
  const select = document.getElementById("player-select");
  const btnNew = document.getElementById("btn-new-player");
  const btnDel = document.getElementById("btn-delete-player");
  const btnAdmin = document.getElementById("btn-admin-panel");
  const btnLogout = document.getElementById("btn-logout");

  if (state.authRequired && state.currentUser) {
    const isAdmin = Boolean(state.currentUser.is_admin);
    pill.textContent = isAdmin
      ? `👑 Admin · ${state.currentUser.name}`
      : `👤 ${state.currentUser.name}`;
    pill.classList.toggle("is-admin", isAdmin);
    pill.classList.remove("hidden");
    select.classList.add("hidden");
    btnNew.classList.add("hidden");
    btnDel.classList.add("hidden");
    btnAdmin.classList.toggle("hidden", !isAdmin);
    btnLogout.classList.remove("hidden");
  } else {
    pill.classList.add("hidden");
    select.classList.remove("hidden");
    btnNew.classList.remove("hidden");
    btnDel.classList.remove("hidden");
    btnAdmin.classList.add("hidden");
    btnLogout.classList.add("hidden");
  }
}

// ---------------- Initialization ----------------
async function init() {
  bindEvents();
  try {
    const me = await api("/api/auth/me");
    state.authRequired = Boolean(me.require_auth);
    state.currentUser = me.user || null;
    if (state.authRequired && !me.authenticated) {
      window.location.replace("/login");
      return;
    }

    const savedPlayer = localStorage.getItem("xstk_player_id");
    const savedMode = localStorage.getItem("xstk_mode_v2");
    if (savedMode === "live" || savedMode === "replay") state.mode = savedMode;

    const pRes = await api("/api/players");
    state.players = pRes.players || [];
    if (state.authRequired && state.currentUser) {
      state.playerId = state.currentUser.id;
    } else {
      const found = state.players.find((p) => String(p.id) === savedPlayer);
      state.playerId = found ? found.id : state.players[0].id;
    }
    updateAuthTopbar();
    renderPlayerSelect();
    updateModeUI();
    await loadState(true);
  } catch (err) {
    showToast("Lỗi khởi tạo: " + err.message, true);
  }
}

function bindEvents() {
  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  // Mode toggle
  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (state.mode === btn.dataset.mode) return;
      state.mode = btn.dataset.mode;
      localStorage.setItem("xstk_mode_v2", state.mode);
      state.slip.clear();
      state.lastMatchedNumbers.clear();
      document.getElementById("reveal-banner").classList.add("hidden");
      updateModeUI();
      await loadState(true);
    });
  });

  // Player switch
  document.getElementById("player-select").addEventListener("change", async (e) => {
    state.playerId = Number(e.target.value);
    localStorage.setItem("xstk_player_id", String(state.playerId));
    state.slip.clear();
    state.lastMatchedNumbers.clear();
    document.getElementById("reveal-banner").classList.add("hidden");
    await loadState(true);
  });

  // Delete Player button
  document.getElementById("btn-delete-player").addEventListener("click", async () => {
    const current = state.players.find((p) => p.id === state.playerId);
    if (!current) return;
    const msg =
      state.players.length <= 1
        ? `Xóa người chơi "${current.name}" và tạo lại hồ sơ trắng mới?`
        : `Bạn có chắc muốn xóa người chơi "${current.name}" cùng toàn bộ lịch sử chơi không?`;
    if (!confirm(msg)) return;
    try {
      const res = await api(`/api/players/${state.playerId}`, { method: "DELETE" });
      state.players = res.players;
      state.playerId = res.active_player.id;
      localStorage.setItem("xstk_player_id", String(state.playerId));
      renderPlayerSelect();
      state.slip.clear();
      state.lastMatchedNumbers.clear();
      document.getElementById("reveal-banner").classList.add("hidden");
      await loadState(true);
      showToast(`Đã xóa người chơi "${res.deleted_name}".`);
    } catch (err) {
      showToast("Không xóa được người chơi: " + err.message, true);
    }
  });

  // Sync KQXS button
  document.getElementById("btn-sync").addEventListener("click", async () => {
    const btn = document.getElementById("btn-sync");
    btn.disabled = true;
    btn.textContent = "↻ Đang cập nhật...";
    try {
      const res = await api("/api/sync", { method: "POST" });
      const settled = res.meta.auto_settled_live_bets || 0;
      showToast(
        `Đã cập nhật ${res.meta.count} ngày (mới nhất: ${res.meta.last_date})` +
          (settled > 0 ? ` · Đã tự động tính tiền ${settled} vé!` : "")
      );
      await loadState(true);
    } catch (err) {
      showToast("Cập nhật thất bại: " + err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "↻ Cập nhật KQXS";
    }
  });

  // Local shutdown button
  document.getElementById("btn-shutdown").addEventListener("click", async () => {
    if (!confirm("Tắt hẳn tiến trình server chạy ngầm của XSTK Lô Tô Lab?")) return;
    try {
      await api("/api/shutdown", { method: "POST" });
      showToast("Đã tắt server chạy ngầm. Bạn có thể đóng tab trình duyệt này.");
      document.getElementById("btn-shutdown").disabled = true;
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Recommender controls
  document.getElementById("btn-get-rec").addEventListener("click", () => fetchRecommendations(true));
  document.getElementById("rec-method").addEventListener("change", (e) => {
    state.recMethod = e.target.value;
    fetchRecommendations(true);
  });
  document.getElementById("rec-count").addEventListener("change", (e) => {
    const v = Math.max(1, Math.min(50, Math.floor(Number(e.target.value) || 5)));
    e.target.value = v;
    state.recCount = v;
    syncQuickCountButtons();
    fetchRecommendations(true);
  });
  document.querySelectorAll("[data-rec-count]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.recCount = Number(btn.dataset.recCount);
      document.getElementById("rec-count").value = state.recCount;
      syncQuickCountButtons();
      fetchRecommendations(true);
    });
  });

  // Manual number add
  document.getElementById("btn-add-manual").addEventListener("click", addManualNumbers);
  document.getElementById("manual-num-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") addManualNumbers();
  });

  // Default points buttons
  document.querySelectorAll("[data-default-pts]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.defaultPoints = Number(btn.dataset.defaultPts);
      document.querySelectorAll("[data-default-pts]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      for (const num of state.slip.keys()) {
        state.slip.set(num, state.defaultPoints);
      }
      renderSlip();
    });
  });

  document.getElementById("btn-clear-slip").addEventListener("click", () => {
    state.slip.clear();
    renderRecommendations();
    renderSlip();
  });

  // Submit bet / skip day
  document.getElementById("btn-submit-bet").addEventListener("click", submitBet);
  document.getElementById("btn-skip-day").addEventListener("click", skipReplayDay);

  // Reset Live wallet
  document.getElementById("btn-reset-live").addEventListener("click", async () => {
    if (!confirm("Đặt lại ví Chơi Ngày Thật về 10.000k và xóa lịch sử cũ?")) return;
    try {
      await api(`/api/players/${state.playerId}/reset-live`, {
        method: "POST",
        body: JSON.stringify({ initial_balance: 10000000 }),
      });
      showToast("Đã đặt lại ví về 10.000k.");
      await loadState(true);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Modal: Create Player
  const modalP = document.getElementById("modal-player");
  document.getElementById("btn-new-player").addEventListener("click", () => modalP.classList.remove("hidden"));
  document.getElementById("btn-cancel-player").addEventListener("click", () => modalP.classList.add("hidden"));
  document.getElementById("btn-confirm-player").addEventListener("click", async () => {
    const name = document.getElementById("input-player-name").value.trim();
    const bal = kToVND(document.getElementById("input-player-balance").value, 10000000);
    const password = document.getElementById("input-player-password").value.trim();
    try {
      const res = await api("/api/players", {
        method: "POST",
        body: JSON.stringify({ name, initial_balance: bal, password: password || null }),
      });
      state.players = res.players;
      state.playerId = res.player.id;
      localStorage.setItem("xstk_player_id", String(state.playerId));
      renderPlayerSelect();
      modalP.classList.add("hidden");
      document.getElementById("input-player-name").value = "";
      document.getElementById("input-player-password").value = "";
      state.slip.clear();
      await loadState(true);
      showToast(`Đã tạo và chuyển sang "${res.player.name}"`);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Modal: Set / Change Password
  const modalPw = document.getElementById("modal-password");
  document.getElementById("btn-player-password").addEventListener("click", () => {
    const cur = state.players.find((p) => p.id === state.playerId);
    if (!cur) return;
    document.getElementById("modal-pw-title").textContent = cur.has_password
      ? `Đổi Mật Khẩu · ${cur.name}`
      : `Đặt Mật Khẩu · ${cur.name}`;
    document.getElementById("field-cur-password").classList.toggle("hidden", !cur.has_password);
    document.getElementById("input-cur-password").value = "";
    document.getElementById("input-new-password").value = "";
    modalPw.classList.remove("hidden");
  });
  document.getElementById("btn-cancel-pw").addEventListener("click", () => modalPw.classList.add("hidden"));
  document.getElementById("btn-confirm-pw").addEventListener("click", async () => {
    const curPw = document.getElementById("input-cur-password").value.trim();
    const newPw = document.getElementById("input-new-password").value.trim();
    try {
      const res = await api(`/api/players/${state.playerId}/password`, {
        method: "POST",
        body: JSON.stringify({ current_password: curPw || null, new_password: newPw }),
      });
      state.players = res.players;
      renderPlayerSelect();
      modalPw.classList.add("hidden");
      showToast(`Đã lưu mật khẩu cho "${res.player.name}"! Bạn có thể dùng /login trên Telegram.`);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Modal: New Replay Session
  const modalR = document.getElementById("modal-replay");
  document.getElementById("btn-new-replay").addEventListener("click", () => modalR.classList.remove("hidden"));
  document.getElementById("btn-cancel-replay").addEventListener("click", () => modalR.classList.add("hidden"));
  document.getElementById("btn-confirm-replay").addEventListener("click", async () => {
    const startIdx = Number(document.getElementById("input-replay-start").value) || 470;
    const bal = kToVND(document.getElementById("input-replay-balance").value, 10000000);
    try {
      await api("/api/replay/new", {
        method: "POST",
        body: JSON.stringify({
          player_id: state.playerId,
          start_index: startIdx,
          initial_balance: bal,
        }),
      });
      modalR.classList.add("hidden");
      state.slip.clear();
      state.lastMatchedNumbers.clear();
      document.getElementById("reveal-banner").classList.add("hidden");
      await loadState(true);
      showToast("Đã bắt đầu lượt chơi mới!");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Daily X-point budget planner events
  document.getElementById("btn-run-daily-plan").addEventListener("click", loadDailyBudgetPlan);
  document.getElementById("dp-method").addEventListener("change", loadDailyBudgetPlan);
  document.getElementById("dp-points").addEventListener("change", () => {
    const v = Math.max(1, Math.min(5000, Math.floor(Number(document.getElementById("dp-points").value) || 30)));
    document.getElementById("dp-points").value = v;
    document.querySelectorAll("[data-dp-pts]").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.dpPts) === v);
    });
    loadDailyBudgetPlan();
  });
  document.querySelectorAll("[data-dp-pts]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("dp-points").value = btn.dataset.dpPts;
      document.querySelectorAll("[data-dp-pts]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      loadDailyBudgetPlan();
    });
  });

  // Logout button
  document.getElementById("btn-logout").addEventListener("click", async () => {
    try {
      await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
    } catch (_) {}
    window.location.replace("/login");
  });

  // Modal: Admin Account Manager
  const modalAdmin = document.getElementById("modal-admin");
  document.getElementById("btn-admin-panel").addEventListener("click", async () => {
    modalAdmin.classList.remove("hidden");
    document.getElementById("admin-created-box").classList.add("hidden");
    await refreshAdminUsers();
  });
  document.getElementById("btn-close-admin").addEventListener("click", () => {
    modalAdmin.classList.add("hidden");
  });
  document.getElementById("btn-gen-pw").addEventListener("click", () => {
    const chars = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789";
    let out = "";
    const buf = new Uint32Array(8);
    if (window.crypto && window.crypto.getRandomValues) {
      window.crypto.getRandomValues(buf);
      for (let i = 0; i < buf.length; i++) out += chars[buf[i] % chars.length];
    } else {
      for (let i = 0; i < 8; i++) out += chars[Math.floor(Math.random() * chars.length)];
    }
    document.getElementById("admin-new-password").value = out;
  });
  document.getElementById("btn-admin-create").addEventListener("click", async () => {
    const name = document.getElementById("admin-new-name").value.trim();
    const password = document.getElementById("admin-new-password").value.trim();
    const bal = kToVND(document.getElementById("admin-new-balance").value, 10000000);
    if (!name) {
      showToast("Vui lòng nhập tên đăng nhập cho người dùng.", true);
      return;
    }
    if (password.length < 6) {
      showToast("Mật khẩu phải có ít nhất 6 ký tự.", true);
      return;
    }
    try {
      const res = await api("/api/players", {
        method: "POST",
        body: JSON.stringify({ name, initial_balance: bal, password }),
      });
      state.players = res.players || [];
      renderAdminUserTable();
      document.getElementById("admin-new-name").value = "";
      document.getElementById("admin-new-password").value = "";
      const appUrl = window.location.origin;
      const botLine = state.telegramBot?.bot_url
        ? `\nBot Telegram: ${state.telegramBot.bot_url}`
        : "";
      state.lastCreatedCredsText =
        `Link web: ${appUrl}${botLine}\nTài khoản: ${res.player.name}\nMật khẩu: ${password}`;
      document.getElementById("admin-created-text").textContent =
        `✅ Đã tạo tài khoản "${res.player.name}" thành công!\n${state.lastCreatedCredsText}`;
      document.getElementById("admin-created-box").classList.remove("hidden");
      showToast(`Đã tạo tài khoản "${res.player.name}" thành công!`);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  document.getElementById("btn-copy-creds").addEventListener("click", async () => {
    if (!state.lastCreatedCredsText) return;
    try {
      await navigator.clipboard.writeText(state.lastCreatedCredsText);
      showToast("Đã copy thông tin đăng nhập! Bạn có thể dán gửi cho người dùng.");
    } catch (_) {
      showToast("Hãy bôi đen khung màu xanh để copy nhé.", true);
    }
  });
  document.getElementById("btn-admin-backup").addEventListener("click", async () => {
    const btn = document.getElementById("btn-admin-backup");
    btn.disabled = true;
    try {
      const res = await api("/api/drive/backup", { method: "POST" });
      if (res.skipped) {
        showToast("Google Drive chưa được cấu hình.", true);
      } else if (res.ok) {
        showToast("Đã sao lưu toàn bộ dữ liệu lên Google Drive!");
      } else {
        showToast("Sao lưu chưa thành công: " + (res.error || ""), true);
      }
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  // Modal: Telegram Bot QR & Desktop Launcher
  const modalTg = document.getElementById("modal-telegram");
  document.getElementById("btn-telegram-bot").addEventListener("click", openTelegramModal);
  document.getElementById("btn-close-telegram").addEventListener("click", () => {
    modalTg.classList.add("hidden");
  });
  modalTg.addEventListener("click", (e) => {
    if (e.target === modalTg) modalTg.classList.add("hidden");
  });
  document.getElementById("btn-tg-copy").addEventListener("click", async () => {
    const botUrl = state.telegramBot?.bot_url;
    if (!botUrl) return;
    try {
      await navigator.clipboard.writeText(botUrl);
      showToast("Đã copy link Bot Telegram!");
    } catch (_) {
      showToast(botUrl);
    }
  });

  // Toggle draft composer when today's ticket is already locked in
  document.getElementById("btn-toggle-composer").addEventListener("click", () => {
    state.composerExpanded = true;
    syncSlipComposerVisibility();
  });

  // Backtest, Strategy Advisor & Simulator buttons
  document.getElementById("btn-run-advisor").addEventListener("click", loadStrategyAdvisor);
  document.getElementById("adv-risk").addEventListener("change", loadStrategyAdvisor);
  document.querySelectorAll("[data-adv-days]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("adv-days").value = btn.dataset.advDays;
      document.querySelectorAll("[data-adv-days]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      loadStrategyAdvisor();
    });
  });
  document.getElementById("adv-days").addEventListener("change", () => {
    const v = Number(document.getElementById("adv-days").value);
    document.querySelectorAll("[data-adv-days]").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.advDays) === v);
    });
  });
  document.getElementById("btn-run-backtest").addEventListener("click", loadBacktest);
  document.getElementById("btn-run-mc").addEventListener("click", loadMonteCarlo);
}

function syncQuickCountButtons() {
  document.querySelectorAll("[data-rec-count]").forEach((b) => {
    b.classList.toggle("active", Number(b.dataset.recCount) === state.recCount);
  });
}

function updateModeUI() {
  document.querySelectorAll(".mode-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === state.mode);
  });
  const isReplay = state.mode === "replay";
  document.getElementById("btn-new-replay").classList.toggle("hidden", !isReplay);
  document.getElementById("btn-reset-live").classList.toggle("hidden", isReplay);
  document.getElementById("btn-skip-day").classList.toggle("hidden", !isReplay);
  document.getElementById("btn-submit-bet").textContent = isReplay
    ? "🚀 Đặt Cược & Quay Kết Quả"
    : "📡 Chốt Vé Kỳ Tiếp Theo";
  if (isReplay) {
    const ticketEl = document.getElementById("daily-ticket-card");
    if (ticketEl) ticketEl.classList.add("hidden");
  }
  syncSlipComposerVisibility();
}

function renderPlayerSelect() {
  const sel = document.getElementById("player-select");
  sel.innerHTML = state.players
    .map((p) => `<option value="${p.id}" ${p.id === state.playerId ? "selected" : ""}>👤 ${esc(p.name)}</option>`)
    .join("");
}

async function refreshAdminUsers() {
  try {
    const res = await api("/api/players");
    state.players = res.players || [];
    renderAdminUserTable();
  } catch (err) {
    showToast("Không tải được danh sách tài khoản: " + err.message, true);
  }
}

function renderAdminUserTable() {
  const tbody = document.getElementById("admin-user-tbody");
  const countEl = document.getElementById("admin-user-count");
  if (!tbody) return;
  const users = state.players || [];
  if (countEl) countEl.textContent = String(users.length);
  const myId = state.currentUser ? state.currentUser.id : state.playerId;

  tbody.innerHTML = users
    .map((u) => {
      const isSelf = u.id === myId;
      const isActive = u.is_active !== false;
      const roleBadge = u.is_admin ? `<span class="role-badge-admin">Admin</span>` : "";
      const pwHint = u.has_password ? "" : ` <span class="muted">(chưa có MK)</span>`;
      const statusHtml = isActive
        ? `<span class="status-badge active">Hoạt động</span>`
        : `<span class="status-badge locked">Đã khóa</span>`;
      const lockLabel = isActive ? "🔒 Khóa" : "🔓 Mở";
      const selfBtns = isSelf
        ? `<span class="muted">Tài khoản của bạn</span>`
        : `
          <button class="btn btn-ghost btn-sm" data-admin-action="reset-pw" data-uid="${u.id}">🔑 Đặt lại MK</button>
          <button class="btn btn-ghost btn-sm" data-admin-action="toggle-active" data-uid="${u.id}" data-next="${isActive ? "0" : "1"}">${lockLabel}</button>
          <button class="btn btn-danger-ghost btn-sm" data-admin-action="delete" data-uid="${u.id}">🗑 Xóa</button>
        `;
      return `
        <tr>
          <td><strong>${esc(u.name)}</strong>${roleBadge}${pwHint}</td>
          <td class="num mono">${fmtVND(u.live_balance)}</td>
          <td>${statusHtml}</td>
          <td class="num"><div class="admin-row-actions">${selfBtns}</div></td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("[data-admin-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.dataset.adminAction;
      const uid = Number(btn.dataset.uid);
      const target = users.find((x) => x.id === uid);
      if (!target) return;

      if (action === "reset-pw") {
        const nextPw = prompt(`Nhập mật khẩu mới cho "${target.name}" (tối thiểu 6 ký tự):`);
        if (nextPw === null) return;
        const cleanPw = nextPw.trim();
        if (cleanPw.length < 6) {
          showToast("Mật khẩu mới phải có ít nhất 6 ký tự.", true);
          return;
        }
        try {
          const res = await api(`/api/players/${uid}/admin-reset-password`, {
            method: "POST",
            body: JSON.stringify({ new_password: cleanPw }),
          });
          state.players = res.players || [];
          renderAdminUserTable();
          showToast(`Đã đặt lại mật khẩu cho "${target.name}" và đăng xuất các phiên cũ.`);
        } catch (err) {
          showToast(err.message, true);
        }
      } else if (action === "toggle-active") {
        const nextActive = btn.dataset.next === "1";
        const confirmMsg = nextActive
          ? `Mở khóa lại tài khoản "${target.name}"?`
          : `Khóa tài khoản "${target.name}"? Người này sẽ bị đăng xuất ngay khỏi Web và Telegram.`;
        if (!confirm(confirmMsg)) return;
        try {
          const res = await api(`/api/players/${uid}/toggle-active`, {
            method: "POST",
            body: JSON.stringify({ is_active: nextActive }),
          });
          state.players = res.players || [];
          renderAdminUserTable();
          showToast(
            nextActive
              ? `Đã mở khóa tài khoản "${target.name}".`
              : `Đã khóa tài khoản "${target.name}".`
          );
        } catch (err) {
          showToast(err.message, true);
        }
      } else if (action === "delete") {
        if (!confirm(`Xóa vĩnh viễn tài khoản "${target.name}" cùng toàn bộ lịch sử chơi?`)) return;
        try {
          const res = await api(`/api/players/${uid}`, { method: "DELETE" });
          state.players = res.players || [];
          renderAdminUserTable();
          showToast(`Đã xóa tài khoản "${res.deleted_name}".`);
        } catch (err) {
          showToast(err.message, true);
        }
      }
    });
  });
}

function switchTab(tabId) {
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabId}`));
  if (tabId === "strategy") {
    syncAdvisorBalanceFromWallet();
    loadDailyBudgetPlan();
    loadStrategyAdvisor();
  } else if (tabId === "finance") {
    renderFinanceTab();
    loadLeaderboard();
  } else if (tabId === "arena") {
    if (!state.backtest) loadBacktest();
    if (!state.mc) loadMonteCarlo();
  }
}

async function loadDailyBudgetPlan() {
  const btn = document.getElementById("btn-run-daily-plan");
  btn.disabled = true;
  btn.textContent = "Đang tính...";
  try {
    const res = await api("/api/daily-budget-plan", {
      method: "POST",
      body: JSON.stringify({
        player_id: state.playerId,
        mode: state.mode,
        daily_points: Number(document.getElementById("dp-points").value) || 30,
        method: document.getElementById("dp-method").value || "composite",
      }),
    });
    state.dailyPlan = res;
    const hl = document.getElementById("dp-headline");
    hl.classList.remove("hidden");
    hl.innerHTML = `<strong>🎯 Gợi ý chia ${res.daily_points} điểm (${esc(res.daily_stake_k)}/ngày):</strong> ${esc(res.headline_tip)}`;
    renderDailyPlanCards(res);
  } catch (err) {
    showToast("Lỗi tính phân bổ điểm: " + err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "✨ Tính Cách Chia Điểm";
  }
}

function renderDailyPlanCards(res) {
  const wrap = document.getElementById("daily-plan-cards");
  wrap.innerHTML = res.plans
    .map((p) => {
      const picksHtml = p.picks
        .map((it) => {
          const isHedge = it.role === "hedge";
          const roleBadge =
            it.role === "anchor"
              ? `<span class="role-tag">Chủ lực</span>`
              : isHedge
                ? `<span class="role-tag">Lót</span>`
                : "";
          return `
            <div class="strat-pick-pill ${isHedge ? "hedge" : ""}">
              <span class="strat-pick-num">${it.label}</span>
              ${roleBadge}
              <span class="strat-pick-pts mono">${it.points}đ (${fmtVND(it.stake)})</span>
            </div>
          `;
        })
        .join("");

      const pnl1 = p.pnl_if_anchor_1hit;
      const pnl1Text =
        pnl1 > 0
          ? `<span class="text-emerald">${fmtSignedVND(pnl1)}</span>`
          : `<span class="text-amber">${fmtSignedVND(pnl1)} (cần thêm nháy)</span>`;

      return `
        <div class="strat-card ${p.recommended ? "featured" : ""}">
          <div>
            <div class="strat-badge-row">
              <span class="badge ${p.recommended ? "badge-cyan" : ""}">${esc(p.badge)}</span>
              ${p.recommended ? `<span class="badge badge-emerald">★ Tỷ lệ lãi cao nhất</span>` : ""}
            </div>
            <h3 class="strat-title">${esc(p.title)}</h3>
            <p class="muted">${esc(p.summary)}</p>

            <div class="strat-picks">${picksHtml}</div>

            <div class="strat-metrics">
              <div>
                <span class="q-label">Cơ hội hôm nay CÓ LÃI</span>
                <strong class="mono text-emerald">${p.prob_profit_pct}%</strong>
              </div>
              <div>
                <span class="q-label">Cơ hội có số về</span>
                <strong class="mono text-cyan">${p.prob_any_hit_pct}%</strong>
              </div>
              <div>
                <span class="q-label">Nguy cơ mất trắng</span>
                <strong class="mono text-danger">${p.prob_wipeout_pct}%</strong>
              </div>
            </div>

            <div class="ev-note">
              Tổng cược: <strong class="mono">${p.total_points}đ (${fmtVND(p.total_stake)})</strong> ·
              Nếu trúng 1 nháy con #1: <strong class="mono">${pnl1Text}</strong>
            </div>
          </div>

          <button class="btn btn-primary btn-lg" data-apply-daily-plan="${esc(p.id)}">
            ⚡ Nạp Cách Chia Này Vào Phiếu Cược
          </button>
        </div>
      `;
    })
    .join("");

  wrap.querySelectorAll("[data-apply-daily-plan]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const plan = state.dailyPlan?.plans?.find((x) => x.id === btn.dataset.applyDailyPlan);
      if (!plan) return;
      state.slip.clear();
      plan.picks.forEach((pk) => state.slip.set(pk.number, pk.points));
      state.strategyTag = plan.id;
      renderRecommendations();
      renderSlip();
      switchTab("play");
      showToast(`Đã nạp "${plan.title}" (${plan.total_points}đ = ${fmtVND(plan.total_stake)}) vào Phiếu Cược!`);
    });
  });
}

function syncAdvisorBalanceFromWallet() {
  const bal = state.data?.financial?.current_balance;
  if (!bal || bal < COST_PER_POINT) return;
  const balK = Math.round(bal / 1000);
  const balInp = document.getElementById("adv-balance");
  const tgtInp = document.getElementById("adv-target");
  balInp.value = balK;
  if (Number(tgtInp.value) <= balK) {
    tgtInp.value = Math.round((balK * 1.5) / 100) * 100;
  }
}

async function loadStrategyAdvisor() {
  const btn = document.getElementById("btn-run-advisor");
  btn.disabled = true;
  btn.textContent = "Đang tính...";
  try {
    const res = await api("/api/strategy-advisor", {
      method: "POST",
      body: JSON.stringify({
        player_id: state.playerId,
        mode: state.mode,
        balance: kToVND(document.getElementById("adv-balance").value, 10000000),
        target_balance: kToVND(document.getElementById("adv-target").value, 15000000),
        horizon_days: Number(document.getElementById("adv-days").value) || 30,
        stop_loss_pct: Number(document.getElementById("adv-sl").value) || 30,
        risk_profile: document.getElementById("adv-risk").value || "balanced",
      }),
    });
    state.advisor = res;
    renderFeasibility(res);
    renderStrategyCards(res);
    renderSweetSpotChart(res.sweet_spot_curve || []);
  } catch (err) {
    showToast("Lỗi gợi ý chiến thuật: " + err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "✨ Tạo Gợi Ý Chiến Thuật";
  }
}

function renderFeasibility(res) {
  const el = document.getElementById("adv-feasibility");
  const f = res.feasibility;
  if (!f) {
    el.classList.add("hidden");
    return;
  }
  const icons = { good: "✅", medium: "⚠️", hard: "🚨" };
  el.className = `feasibility-banner ${f.level}`;
  el.innerHTML = `<strong>${icons[f.level] || "💡"} Đánh giá kế hoạch ${res.horizon_days} ngày:</strong> ${esc(f.note)}`;
}

function renderStrategyCards(res) {
  const wrap = document.getElementById("strategy-cards");
  const hDays = res.horizon_days || 30;
  wrap.innerHTML = res.strategies
    .map((s) => {
      const picksHtml = s.picks
        .map(
          (p) => `
          <div class="strat-pick-pill">
            <span class="strat-pick-num">${p.label}</span>
            <span class="strat-pick-pts mono">${p.points}đ (${fmtVND(p.stake)})</span>
          </div>
        `
        )
        .join("");
      const rulesHtml = s.rules.map((r) => `<li>${esc(r)}</li>`).join("");
      const hz = s.horizon || {};
      const avgDaysText = hz.avg_days_to_target ? `~${hz.avg_days_to_target} ngày` : "Hiếm đạt";
      const schedHtml = s.schedule
        ? `
          <div class="strat-schedule">
            <table>
              <thead>
                <tr>
                  <th>Lịch nuôi khung</th>
                  <th>Điểm</th>
                  <th>Tiền đánh</th>
                  <th>Lãi nếu nổ 1 nháy</th>
                </tr>
              </thead>
              <tbody>
                ${s.schedule
                  .map(
                    (row) => `
                  <tr>
                    <td>${esc(row.day)}</td>
                    <td class="mono">${row.points}đ</td>
                    <td class="mono">${fmtVND(row.stake)}</td>
                    <td class="mono text-emerald">+${fmtVND(row.profit_if_1hit)}</td>
                  </tr>
                `
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        `
        : "";

      return `
        <div class="strat-card ${s.recommended ? "featured" : ""}">
          <div>
            <div class="strat-badge-row">
              <span class="badge ${s.recommended ? "badge-cyan" : ""}">${esc(s.badge)}</span>
              ${s.recommended ? `<span class="badge badge-emerald">★ Khuyên dùng theo mục tiêu của bạn</span>` : ""}
            </div>
            <h3 class="strat-title">${esc(s.title)}</h3>
            <p class="muted">${esc(s.summary)}</p>

            <div class="strat-picks">${picksHtml}</div>

            <div class="strat-metrics">
              <div>
                <span class="q-label">Tiền đánh hôm nay</span>
                <strong class="mono">${fmtVND(s.today_stake)}</strong>
              </div>
              <div>
                <span class="q-label">Cơ hội có số trúng</span>
                <strong class="mono text-cyan">${s.prob_any_hit_pct}%</strong>
              </div>
              <div>
                <span class="q-label">Cơ hội hôm nay có LÃI</span>
                <strong class="mono text-emerald">${s.prob_profit_today_pct}%</strong>
              </div>
            </div>

            <div class="strat-horizon-bar">
              <div>
                <span class="q-label">Đạt đích trong ${hDays} ngày</span>
                <strong class="mono text-emerald">${hz.prob_reach_target_pct ?? 0}%</strong>
              </div>
              <div>
                <span class="q-label">Thời gian dự kiến</span>
                <strong class="mono text-cyan">${avgDaysText}</strong>
              </div>
              <div>
                <span class="q-label">Nguy cơ chạm cắt lỗ</span>
                <strong class="mono text-danger">${hz.prob_hit_stoploss_pct ?? 0}%</strong>
              </div>
            </div>

            <ul class="strat-rules">${rulesHtml}</ul>
            ${schedHtml}
          </div>

          <button class="btn btn-primary btn-lg" data-apply-strategy="${esc(s.id)}">
            ⚡ Áp Dụng Chiến Thuật Này Vào Phiếu Cược
          </button>
        </div>
      `;
    })
    .join("");

  wrap.querySelectorAll("[data-apply-strategy]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const strat = state.advisor?.strategies?.find((s) => s.id === btn.dataset.applyStrategy);
      if (!strat) return;
      state.slip.clear();
      strat.picks.forEach((p) => state.slip.set(p.number, p.points));
      state.strategyTag = strat.id;
      renderRecommendations();
      renderSlip();
      switchTab("play");
      showToast(`Đã nạp chiến thuật "${strat.title}" vào Phiếu Cược!`);
    });
  });
}

function renderSweetSpotChart(curve) {
  renderChart("chart-sweetspot", {
    type: "bar",
    data: {
      labels: curve.map((c) => `${c.m} số`),
      datasets: [
        {
          label: "Cơ hội hôm nay CÓ LÃI (%)",
          data: curve.map((c) => c.prob_profit_pct),
          backgroundColor: curve.map((c) => (c.m === 3 ? "#10b981" : "rgba(56, 189, 248, 0.75)")),
        },
        {
          label: "Cơ hội có ít nhất 1 số trúng (%)",
          data: curve.map((c) => c.prob_any_hit_pct),
          type: "line",
          borderColor: "#f59e0b",
          tension: 0.25,
          pointRadius: 3,
        },
      ],
    },
    options: baseChartOptions(false),
  });
}

// ---------------- Data Loading & Top-N Recommendations ----------------
async function loadState(refreshRecommendations = false) {
  const res = await api(`/api/state?player_id=${state.playerId}&mode=${state.mode}`);
  state.data = res;
  renderStatusBar();
  renderPlayKPIs();
  renderPrizeBoard(res.latest_draw, state.lastMatchedNumbers);
  renderPendingLiveBets();
  renderFinanceTab();
  if (refreshRecommendations) {
    const hasTodayTicket = Boolean(getTodayTicketContext());
    await fetchRecommendations(!hasTodayTicket);
  } else {
    renderSlip();
  }
}

async function fetchRecommendations(autoFillSlip = true) {
  try {
    const res = await api(
      `/api/recommend?player_id=${state.playerId}&mode=${state.mode}&count=${state.recCount}&method=${state.recMethod}`
    );
    state.recommended = res.items || [];
    state.strategyTag = res.method || "composite";
    document.getElementById("rec-summary").innerHTML =
      `Đang gợi ý <strong>${res.count} số</strong> theo kiểu <strong>${esc(res.method_label)}</strong> (dựa trên ${res.window_days} ngày quá khứ). Bấm vào thẻ số để thêm/bớt khỏi phiếu:<br><span class="muted">Lưu ý: kiểm tra trên dữ liệu thật cho thấy số được gợi ý về với tỷ lệ ~23,8%/ngày, đúng bằng mọi số khác. Cách chọn số không thay đổi kỳ vọng −6,09%.</span>`;

    if (autoFillSlip) {
      state.slip.clear();
      state.recommended.forEach((item) => state.slip.set(item.number, state.defaultPoints));
    }
    renderRecommendations();
    renderSlip();
  } catch (err) {
    showToast("Lỗi lấy gợi ý số: " + err.message, true);
  }
}

function renderRecommendations() {
  const grid = document.getElementById("rec-grid");
  if (!state.recommended.length) {
    grid.innerHTML = `<div class="empty-state">Chưa có gợi ý số.</div>`;
    return;
  }
  grid.innerHTML = state.recommended
    .map((item) => {
      const isSel = state.slip.has(item.number);
      return `
        <div class="rec-card ${isSel ? "selected" : ""}" data-rec-num="${item.number}">
          <div class="rec-card-top">
            <span class="rec-rank">#${item.rank}</span>
            <span class="rec-prob mono" title="Xác suất số này về ít nhất 1 nháy hôm nay = 1 − 0,99^27. Mọi số đều như nhau; thứ hạng gợi ý chỉ là cách sắp xếp, không làm số dễ về hơn.">${item.est_hit_prob_pct.toFixed(1)}%</span>
          </div>
          <div class="rec-num">${item.label}</div>
          <div class="rec-reason">${esc(item.reason)}</div>
          <div class="rec-check">${isSel ? "✓ Đang trong phiếu" : "+ Bấm để chọn"}</div>
        </div>
      `;
    })
    .join("");

  grid.querySelectorAll(".rec-card").forEach((card) => {
    card.addEventListener("click", () => {
      const num = Number(card.dataset.recNum);
      if (state.slip.has(num)) state.slip.delete(num);
      else state.slip.set(num, state.defaultPoints);
      renderRecommendations();
      renderSlip();
    });
  });
}

function addManualNumbers() {
  const inp = document.getElementById("manual-num-input");
  const raw = inp.value.trim();
  if (!raw) return;
  const tokens = raw.split(/[\s,;-]+/).filter(Boolean);
  let added = 0;
  for (const tok of tokens) {
    if (/^\d{1,2}$/.test(tok)) {
      const n = Number(tok);
      if (n >= 0 && n <= 99) {
        state.slip.set(n, state.defaultPoints);
        added++;
      }
    }
  }
  if (added === 0) {
    showToast("Nhập số từ 00 đến 99, cách nhau bằng dấu phẩy (VD: 23, 68).", true);
    return;
  }
  inp.value = "";
  state.strategyTag = "manual";
  renderRecommendations();
  renderSlip();
  showToast(`Đã thêm ${added} số vào phiếu cược.`);
}

function openTelegramModal() {
  const tg = state.telegramBot;
  if (!tg || !tg.bot_url) {
    showToast("Bot Telegram chưa sẵn sàng.", true);
    return;
  }
  const modal = document.getElementById("modal-telegram");
  const qrBox = document.getElementById("tg-qr-box");
  const handleEl = document.getElementById("tg-bot-handle");
  const desktopBtn = document.getElementById("btn-tg-desktop");
  const webBtn = document.getElementById("btn-tg-web");
  const userEl = document.getElementById("tg-current-username");

  handleEl.textContent = tg.username ? `@${tg.username}` : tg.bot_url;
  desktopBtn.href = tg.desktop_url || tg.bot_url;
  webBtn.href = tg.bot_url;
  const activeName =
    state.currentUser?.name ||
    state.data?.player?.name ||
    "của bạn";
  userEl.textContent = activeName;

  if (typeof window.qrcode === "function") {
    const qr = window.qrcode(0, "M");
    qr.addData(tg.bot_url);
    qr.make();
    qrBox.innerHTML = qr.createSvgTag({ cellSize: 6, margin: 0, scalable: true });
  } else {
    qrBox.innerHTML = `<a href="${esc(tg.bot_url)}" target="_blank" rel="noopener noreferrer">${esc(tg.bot_url)}</a>`;
  }
  modal.classList.remove("hidden");
}

function renderStatusBar() {
  const meta = state.data.meta;
  state.telegramBot = meta.telegram || null;
  document.getElementById("meta-range").textContent =
    `Dữ liệu trong máy: ${meta.count} ngày XSMB (${meta.first_date || "—"} → ${meta.last_date || "—"})`;
  document.getElementById("btn-shutdown").classList.toggle("hidden", !meta.is_local_mode);
  const tgBtn = document.getElementById("btn-telegram-bot");
  if (tgBtn) {
    tgBtn.classList.toggle("hidden", !(state.telegramBot && state.telegramBot.bot_url));
  }
}

function renderPlayKPIs() {
  const { financial, session, target_draw_date, meta } = state.data;
  document.getElementById("play-balance").textContent = fmtVND(financial.current_balance);
  document.getElementById("play-pending-note").textContent =
    financial.pending_stake > 0
      ? `Đang đặt chờ quay: ${fmtVND(financial.pending_stake)}`
      : `Vốn ban đầu: ${fmtVND(financial.initial_balance)}`;

  const pnlEl = document.getElementById("play-pnl");
  pnlEl.textContent = fmtSignedVND(financial.net_pnl);
  pnlEl.className = "kpi-value mono " + (financial.net_pnl > 0 ? "text-emerald" : financial.net_pnl < 0 ? "text-danger" : "");
  document.getElementById("play-roi").textContent =
    `Tỷ lệ: ${financial.roi_pct > 0 ? "+" : ""}${financial.roi_pct}% · Có lãi ${financial.winning_days}/${financial.days_bet} ngày`;

  document.getElementById("play-date-label").textContent =
    state.mode === "replay" ? "Ngày đang chơi thử" : "Kỳ mở thưởng tiếp theo";
  document.getElementById("play-target-date").textContent = target_draw_date || "Đã chơi hết dữ liệu";

  if (state.mode === "replay" && session) {
    const remaining = Math.max(0, meta.count - session.current_index);
    document.getElementById("play-progress").textContent =
      `Máy đã đọc ${session.current_index} ngày quá khứ · Còn ${remaining} ngày`;
    const statusMap = {
      active: "Chế độ công bằng: không xem trước tương lai",
      completed: "Đã chơi hết 500 ngày!",
      busted: "Hết tiền (< 23k)! Bấm Chơi lại từ đầu.",
    };
    document.getElementById("play-session-status").textContent = statusMap[session.status] || session.status;
  } else {
    document.getElementById("play-progress").textContent = "Tự động tính tiền khi có KQXS mới sau 18:15";
    document.getElementById("play-session-status").textContent = "Đang ở chế độ Ngày Thật";
  }
}

// ---------------- Bet Slip & Preview ----------------
let analyticsReqSeq = 0;
function renderSlip() {
  const listEl = document.getElementById("bet-slip-list");
  const badge = document.getElementById("slip-count-badge");
  const submitBtn = document.getElementById("btn-submit-bet");
  const entries = Array.from(state.slip.entries()).sort((a, b) => a[0] - b[0]);

  badge.textContent = `${entries.length} số`;
  const sessionInactive = state.mode === "replay" && state.data?.session?.status !== "active";
  submitBtn.disabled = entries.length === 0 || sessionInactive;
  if (entries.length > 0) {
    state.composerExpanded = true;
  }
  syncSlipComposerVisibility();

  if (entries.length === 0) {
    listEl.innerHTML = `<div class="empty-state">Chưa có số nào trong phiếu. Bấm "✨ Lấy Gợi Ý" hoặc tự thêm số.</div>`;
    updateQuantPreview({
      total_stake: 0,
      prob_any_hit: 0,
      prob_profitable_day: 0,
      expected_net_pnl: 0,
      breakeven_hits: 0,
    });
    return;
  }

  listEl.innerHTML = entries
    .map(([num, pts]) => {
      const cost = pts * COST_PER_POINT;
      return `
        <div class="slip-item" data-num="${num}">
          <div class="slip-num">${pad2(num)}</div>
          <div class="slip-pts-ctrl">
            <input type="number" class="slip-pts-input mono" value="${pts}" min="1" max="10000" data-num="${num}" />
            <span class="small-label">điểm</span>
          </div>
          <div class="slip-cost mono">${fmtVND(cost)}</div>
          <button class="slip-remove" data-remove="${num}" title="Bỏ số này">✕</button>
        </div>
      `;
    })
    .join("");

  listEl.querySelectorAll(".slip-pts-input").forEach((inp) => {
    inp.addEventListener("change", (e) => {
      const n = Number(e.target.dataset.num);
      const v = Math.max(1, Math.floor(Number(e.target.value) || 1));
      state.slip.set(n, v);
      renderSlip();
    });
  });
  listEl.querySelectorAll(".slip-remove").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.slip.delete(Number(btn.dataset.remove));
      renderRecommendations();
      renderSlip();
    });
  });

  const betsPayload = entries.map(([number, points]) => ({ number, points }));
  const seq = ++analyticsReqSeq;
  api("/api/bet-analytics", {
    method: "POST",
    body: JSON.stringify({ bets: betsPayload }),
  })
    .then((q) => {
      if (seq === analyticsReqSeq) updateQuantPreview(q);
    })
    .catch(() => {});
}

function updateQuantPreview(q) {
  document.getElementById("q-stake").textContent = fmtVND(q.total_stake);
  document.getElementById("q-hit-prob").textContent = `${q.prob_any_hit}%`;
  document.getElementById("q-profit-prob").textContent = `${q.prob_profitable_day}%`;
  document.getElementById("q-breakeven").textContent = `${q.breakeven_hits} nháy`;
  document.getElementById("q-ev").textContent = fmtSignedVND(q.expected_net_pnl);
}

// ---------------- Play Actions ----------------
async function submitBet() {
  const bets = Array.from(state.slip.entries()).map(([number, points]) => ({ number, points }));
  if (!bets.length) return;
  const btn = document.getElementById("btn-submit-bet");
  btn.disabled = true;

  try {
    if (state.mode === "replay") {
      const res = await api("/api/replay/play", {
        method: "POST",
        body: JSON.stringify({
          session_id: state.data.session.id,
          bets,
          strategy_tag: state.strategyTag,
          skip_day: false,
        }),
      });
      await applyReplayResult(res);
    } else {
      const res = await api("/api/live/bet", {
        method: "POST",
        body: JSON.stringify({
          player_id: state.playerId,
          draw_date: state.data.target_draw_date,
          bets,
          strategy_tag: state.strategyTag,
        }),
      });
      state.data.financial = res.financial;
      state.data.player = res.player;
      state.slip.clear();
      state.composerExpanded = false;
      renderPlayKPIs();
      renderRecommendations();
      renderPendingLiveBets();
      renderSlip();
      showToast(`Đã chốt vé cho ngày ${res.bet.draw_date} (${fmtVND(res.bet.total_stake)})!`);
    }
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = state.slip.size === 0;
  }
}

async function skipReplayDay() {
  if (state.mode !== "replay" || state.data?.session?.status !== "active") return;
  try {
    const res = await api("/api/replay/play", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.data.session.id,
        bets: [],
        skip_day: true,
      }),
    });
    await applyReplayResult(res);
  } catch (err) {
    showToast(err.message, true);
  }
}

async function applyReplayResult(res) {
  state.data.session = res.session;
  state.data.target_draw_date = res.target_draw_date;
  state.data.latest_draw = res.latest_draw;
  state.data.analysis = res.analysis;
  state.data.financial = res.financial;

  const sum = res.outcome.summary;
  state.lastMatchedNumbers = new Set(
    (sum.items || []).filter((it) => it.hits > 0).map((it) => it.number)
  );

  const banner = document.getElementById("reveal-banner");
  banner.classList.remove("hidden", "win", "loss", "neutral");
  if (res.outcome.skipped) {
    banner.classList.add("neutral");
    banner.innerHTML = `
      <div><strong>Đã bỏ qua ngày ${esc(sum.draw_date)}</strong> · Không đánh. Tiền hiện có: <span class="mono">${fmtVND(sum.balance_after)}</span>.</div>
    `;
  } else {
    const isWin = sum.net_pnl > 0;
    banner.classList.add(isWin ? "win" : "loss");
    const hitTags = sum.items
      .map((it) =>
        it.hits > 0
          ? `<span class="badge badge-emerald mono">${it.label} (trúng ${it.hits} nháy)</span>`
          : `<span class="badge mono">${it.label} (trượt)</span>`
      )
      .join(" ");
    banner.innerHTML = `
      <div>
        <div style="font-weight:700;font-size:1rem;">
          ${isWin ? "🎉 CÓ LÃI" : "📉 LỖ VÁN NÀY"} · Kỳ quay ${esc(sum.draw_date)}
        </div>
        <div style="margin-top:6px;display:flex;flex-wrap:wrap;gap:6px;">${hitTags}</div>
      </div>
      <div style="text-align:right;" class="mono">
        <div style="font-size:1.25rem;font-weight:800;" class="${isWin ? "text-emerald" : "text-danger"}">
          ${fmtSignedVND(sum.net_pnl)}
        </div>
        <div class="muted">Bỏ ra ${fmtVND(sum.total_stake)} → Ăn ${fmtVND(sum.total_payout)}</div>
      </div>
    `;
  }

  renderPlayKPIs();
  renderPrizeBoard(res.latest_draw, state.lastMatchedNumbers);
  renderFinanceTab();
  // Automatically refresh Top-N recommendations for the new day!
  await fetchRecommendations(true);
}

function renderPrizeBoard(draw, matchedSet = new Set()) {
  const board = document.getElementById("prize-board");
  const title = document.getElementById("latest-draw-title");
  if (!draw) {
    board.innerHTML = `<div class="empty-state">Chưa có kết quả để hiển thị.</div>`;
    return;
  }
  title.textContent = `Kết Quả 27 Giải Ngày ${draw.date}`;
  const labels = state.data.meta.prize_labels || [];
  board.innerHTML = labels
    .map(([tier, keys]) => {
      const isSp = tier === "ĐB";
      const pills = keys
        .map((k) => {
          const valStr = draw.prizes[k] ?? "--";
          const valNum = Number(valStr);
          const matched = matchedSet.has(valNum);
          return `<span class="prize-pill ${isSp ? "special" : ""} ${matched ? "matched" : ""}">${esc(valStr)}</span>`;
        })
        .join("");
      return `
        <div class="prize-row">
          <div class="prize-tier ${isSp ? "special" : ""}">${esc(tier)}</div>
          <div class="prize-nums">${pills}</div>
        </div>
      `;
    })
    .join("");
}

function getTodayVnDateStr() {
  const now = new Date();
  const vnMs = now.getTime() + 7 * 3600 * 1000;
  return new Date(vnMs).toISOString().slice(0, 10);
}

function getTodayTicketContext() {
  if (state.mode !== "live" || !state.data?.financial) return null;
  const fin = state.data.financial;
  const pending = fin.pending_bets || [];
  if (pending.length > 0) {
    const targetDate = state.data.target_draw_date || pending[0].draw_date;
    const sameDay = pending.filter((b) => b.draw_date === targetDate);
    const bets = sameDay.length > 0 ? sameDay : pending;
    return { kind: "pending", drawDate: bets[0].draw_date, bets };
  }
  const todayVn = getTodayVnDateStr();
  const settledToday = (fin.history || []).filter((b) => b.draw_date === todayVn);
  if (settledToday.length > 0) {
    return { kind: "settled", drawDate: todayVn, bets: settledToday };
  }
  return null;
}

function syncSlipComposerVisibility() {
  const composer = document.getElementById("slip-composer");
  const toggleBtn = document.getElementById("btn-toggle-composer");
  const draftHeaderActions = document.getElementById("slip-draft-header-actions");
  if (!composer || !toggleBtn) return;

  const ticket = getTodayTicketContext();
  const hasTicket = Boolean(ticket);
  const showComposer = !hasTicket || state.composerExpanded || state.slip.size > 0;

  composer.classList.toggle("hidden", !showComposer);
  toggleBtn.classList.toggle("hidden", !(hasTicket && !showComposer));
  if (draftHeaderActions) {
    draftHeaderActions.classList.toggle("hidden", hasTicket && !showComposer);
  }
}

function renderPendingLiveBets() {
  const card = document.getElementById("daily-ticket-card");
  if (!card) return;

  const ticket = getTodayTicketContext();
  if (!ticket) {
    card.classList.add("hidden");
    card.classList.remove("settled-win", "settled-loss");
    card.innerHTML = "";
    syncSlipComposerVisibility();
    return;
  }

  const { kind, drawDate, bets } = ticket;
  const byNum = new Map();
  let totalPoints = 0;
  let totalStake = 0;
  let totalPayout = 0;
  let totalNet = 0;

  bets.forEach((b) => {
    totalPoints += Number(b.total_points || 0);
    totalStake += Number(b.total_stake || 0);
    totalPayout += Number(b.total_payout || 0);
    totalNet += Number(b.net_pnl || 0);
    (b.items || []).forEach((it) => {
      const lbl = it.label || pad2(it.number);
      const prev = byNum.get(lbl) || { label: lbl, points: 0, hits: 0 };
      prev.points += Number(it.points || 0);
      prev.hits += Number(it.hits || 0);
      byNum.set(lbl, prev);
    });
  });

  const sortedNums = Array.from(byNum.values()).sort((a, b) => a.label.localeCompare(b.label));
  card.classList.remove("hidden", "settled-win", "settled-loss");

  let pillHtml = `<span class="ticket-pill">⏳ Chờ mở thưởng 18:30</span>`;
  let kpiExtra = "";
  if (kind === "settled") {
    const isWin = totalNet > 0;
    card.classList.add(isWin ? "settled-win" : "settled-loss");
    pillHtml = isWin
      ? `<span class="ticket-pill win">🎉 Trúng ${fmtSignedVND(totalNet)}</span>`
      : `<span class="ticket-pill loss">📉 Đã đối chiếu ${fmtSignedVND(totalNet)}</span>`;
    kpiExtra = `
      <div class="ticket-kpi-item">
        <span class="ticket-kpi-label">Tiền ăn về</span>
        <span class="ticket-kpi-val mono text-emerald">${fmtVND(totalPayout)}</span>
      </div>
      <div class="ticket-kpi-item">
        <span class="ticket-kpi-label">Lãi / Lỗ hôm nay</span>
        <span class="ticket-kpi-val mono ${isWin ? "text-emerald" : "text-danger"}">${fmtSignedVND(totalNet)}</span>
      </div>
    `;
  }

  const chipsHtml = sortedNums
    .map((n) => {
      const cls =
        kind === "settled"
          ? n.hits > 0
            ? "ticket-chip hit"
            : "ticket-chip miss"
          : "ticket-chip";
      const hitTag =
        kind === "settled" && n.hits > 0
          ? `<span class="ticket-chip-hit">✓ x${n.hits}</span>`
          : "";
      return `
        <div class="${cls}">
          <span class="ticket-chip-num">${esc(n.label)}</span>
          <span class="ticket-chip-pts">${n.points}đ</span>
          ${hitTag}
        </div>
      `;
    })
    .join("");

  const rowsHtml = bets
    .map((b) => {
      const nums = (b.items || []).map((it) => `${it.label}(${it.points}đ)`).join(", ");
      const timePart = (b.created_at || "").slice(11, 16);
      const cancelBtn =
        kind === "pending"
          ? `<button class="btn btn-danger-ghost btn-sm" data-cancel-live="${b.id}">✕ Hủy vé</button>`
          : `<span class="mono">${fmtSignedVND(b.net_pnl)}</span>`;
      return `
        <div class="ticket-subrow">
          <div>
            <strong>Vé #${b.id}</strong>${timePart ? ` · ${esc(timePart)}` : ""} ·
            <span class="mono">${esc(nums)}</span>
            <span class="muted"> (${fmtVND(b.total_stake)})</span>
          </div>
          ${cancelBtn}
        </div>
      `;
    })
    .join("");

  card.innerHTML = `
    <div class="ticket-head">
      <div class="ticket-title-group">
        <span class="ticket-title">🎫 Vé Đã Chốt · ${esc(drawDate)}</span>
        ${pillHtml}
      </div>
    </div>

    <div class="ticket-kpi-strip">
      <div class="ticket-kpi-item">
        <span class="ticket-kpi-label">Tổng số điểm đã ghi</span>
        <span class="ticket-kpi-val mono text-cyan">${totalPoints} điểm (${sortedNums.length} số)</span>
      </div>
      <div class="ticket-kpi-item">
        <span class="ticket-kpi-label">Tổng tiền cược</span>
        <span class="ticket-kpi-val mono">${fmtVND(totalStake)}</span>
      </div>
      ${kpiExtra}
    </div>

    <div class="ticket-chips">${chipsHtml}</div>

    <div class="ticket-divider">${rowsHtml}</div>
  `;

  card.querySelectorAll("[data-cancel-live]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!confirm("Hủy vé này và hoàn tiền cược lại vào ví?")) return;
      try {
        await api("/api/live/cancel", {
          method: "POST",
          body: JSON.stringify({ player_id: state.playerId, bet_id: Number(btn.dataset.cancelLive) }),
        });
        showToast("Đã hủy vé và hoàn tiền về ví.");
        await loadState(false);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });

  syncSlipComposerVisibility();
}

// ---------------- Tab 2: Finance & Leaderboard ----------------
function renderFinanceTab() {
  const fin = state.data?.financial;
  if (!fin) return;

  document.getElementById("fin-balance").textContent = fmtVND(fin.current_balance);
  const pnlEl = document.getElementById("fin-pnl");
  pnlEl.textContent = fmtSignedVND(fin.net_pnl);
  pnlEl.className = "kpi-value mono " + (fin.net_pnl > 0 ? "text-emerald" : fin.net_pnl < 0 ? "text-danger" : "");

  const roiEl = document.getElementById("fin-roi");
  roiEl.textContent = `${fin.roi_pct > 0 ? "+" : ""}${fin.roi_pct}%`;
  roiEl.className = "kpi-value mono " + (fin.roi_pct > 0 ? "text-emerald" : fin.roi_pct < 0 ? "text-danger" : "");

  document.getElementById("fin-winrate").textContent =
    `${fin.win_day_rate_pct}% (${fin.winning_days}/${fin.days_bet})`;
  document.getElementById("fin-dd").textContent = `-${fin.max_drawdown_pct}%`;
  document.getElementById("fin-staked").textContent = fmtVND(fin.total_staked);

  const curve = fin.equity_curve || [];
  renderChart("chart-equity", {
    type: "line",
    data: {
      labels: curve.map((p) => p.date),
      datasets: [
        {
          label: "Tiền thực tế của bạn (k)",
          data: curve.map((p) => p.balance),
          borderColor: "#38bdf8",
          backgroundColor: "rgba(56, 189, 248, 0.12)",
          fill: true,
          tension: 0.2,
          pointRadius: curve.length > 40 ? 0 : 3,
        },
        {
          label: "Mức trung bình theo luật 23 ăn 80",
          data: curve.map((p) => p.ev_balance),
          borderColor: "#ef4444",
          borderDash: [6, 5],
          fill: false,
          tension: 0.1,
          pointRadius: 0,
        },
      ],
    },
    options: baseChartOptions(),
  });

  const tbody = document.getElementById("history-tbody");
  const hist = fin.history || [];
  if (!hist.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center;padding:24px;">Chưa có ngày chơi nào.</td></tr>`;
  } else {
    tbody.innerHTML = hist
      .map((h) => {
        const itemsHtml = h.items
          .map((it) =>
            it.hits > 0
              ? `<span class="text-emerald mono"><strong>${it.label}</strong>(${it.points}đ·x${it.hits})</span>`
              : `<span class="muted mono">${it.label}(${it.points}đ)</span>`
          )
          .join(", ");
        const cls = h.net_pnl > 0 ? "text-emerald" : h.net_pnl < 0 ? "text-danger" : "";
        const tagLabel = STRATEGY_NAMES[h.strategy_tag] || h.strategy_tag;
        return `
          <tr>
            <td class="mono">${esc(h.draw_date)}</td>
            <td><span class="badge">${esc(tagLabel)}</span></td>
            <td>${itemsHtml}</td>
            <td class="num">${fmtVND(h.total_stake)}</td>
            <td class="num">${fmtVND(h.total_payout)}</td>
            <td class="num ${cls}">${fmtSignedVND(h.net_pnl)}</td>
            <td class="num">${fmtVND(h.balance_after)}</td>
          </tr>
        `;
      })
      .join("");
  }
}

async function loadLeaderboard() {
  try {
    const res = await api(`/api/leaderboard?mode=${state.mode}`);
    const tbody = document.getElementById("leaderboard-tbody");
    tbody.innerHTML = res.leaderboard
      .map((row, idx) => {
        const cls = row.net_pnl > 0 ? "text-emerald" : row.net_pnl < 0 ? "text-danger" : "";
        return `
          <tr>
            <td class="mono">${idx + 1}</td>
            <td><strong>${esc(row.name)}</strong></td>
            <td class="num">${row.days_bet}</td>
            <td class="num">${fmtVND(row.current_balance)}</td>
            <td class="num ${cls}">${fmtSignedVND(row.net_pnl)}</td>
            <td class="num ${cls}">${row.roi_pct > 0 ? "+" : ""}${row.roi_pct}%</td>
          </tr>
        `;
      })
      .join("");
  } catch (err) {
    showToast("Lỗi tải bảng xếp hạng: " + err.message, true);
  }
}

// ---------------- Tab 3: Backtest & Money Simulator ----------------
async function loadBacktest() {
  const btn = document.getElementById("btn-run-backtest");
  btn.disabled = true;
  btn.textContent = "Đang chạy thử...";
  try {
    const res = await api("/api/backtest", {
      method: "POST",
      body: JSON.stringify({
        warmup_days: Number(document.getElementById("bt-warmup").value) || 100,
        numbers_per_day: Number(document.getElementById("bt-k").value) || 5,
        points_per_number: Number(document.getElementById("bt-pts").value) || 10,
        initial_balance: kToVND(document.getElementById("bt-capital").value, 10000000),
      }),
    });
    state.backtest = res;
    const colors = ["#38bdf8", "#f59e0b", "#10b981", "#a855f7", "#ec4899"];
    const datasets = res.strategies.map((s, idx) => ({
      label: BT_PLAIN_LABELS[s.key] || s.label,
      data: s.equity,
      borderColor: colors[idx % colors.length],
      fill: false,
      tension: 0.15,
      pointRadius: 0,
      borderWidth: 2,
    }));
    datasets.push({
      label: "Mức trung bình theo luật 23 ăn 80",
      data: res.theory_ev_curve,
      borderColor: "#ef4444",
      borderDash: [6, 5],
      fill: false,
      pointRadius: 0,
      borderWidth: 2,
    });

    renderChart("chart-backtest", {
      type: "line",
      data: { labels: res.dates, datasets },
      options: baseChartOptions(),
    });

    document.getElementById("backtest-tbody").innerHTML = res.strategies
      .map((s) => {
        const cls = s.net_pnl > 0 ? "text-emerald" : "text-danger";
        const name = BT_PLAIN_LABELS[s.key] || s.label;
        return `
          <tr>
            <td><strong>${esc(name)}</strong></td>
            <td class="num">${fmtVND(s.final_balance)}</td>
            <td class="num ${cls}">${fmtSignedVND(s.net_pnl)}</td>
            <td class="num ${cls}">${s.roi_pct > 0 ? "+" : ""}${s.roi_pct}%</td>
            <td class="num">${s.win_day_rate_pct}%</td>
            <td class="num">${s.total_hits} nháy</td>
            <td class="num text-amber">-${s.max_drawdown_pct}%</td>
            <td class="num ${s.significant_edge ? "text-emerald" : "muted"}" title="p gốc ${s.p_value_vs_fair} · p sau hiệu chỉnh Bonferroni ${s.p_value_bonferroni}">${s.significant_edge ? "Có" : "Không"} (p=${s.p_value_bonferroni})</td>
          </tr>
        `;
      })
      .join("");

    const lb = res.luck_benchmark;
    const luckEl = document.getElementById("backtest-luck");
    if (lb && luckEl) {
      luckEl.innerHTML =
        `<strong>Đọc kết quả cho đúng:</strong> nếu cho ${lb.n_strategies} cách chọn số <em>hoàn toàn ngẫu nhiên</em> chạy cùng số ngày, ` +
        `cách tốt nhất trong đó vẫn có ROI trung vị <strong>${lb.median_best_roi_pct > 0 ? "+" : ""}${lb.median_best_roi_pct}%</strong> ` +
        `và có lãi trong <strong>${lb.prob_best_positive_pct}%</strong> số lần thử, chỉ nhờ may mắn. ` +
        `Cách tốt nhất ở trên đạt ${lb.best_actual_roi_pct > 0 ? "+" : ""}${lb.best_actual_roi_pct}% ` +
        `(nằm ở bách phân vị ${lb.best_actual_luck_percentile} của mức may rủi). ` +
        (lb.any_significant_edge
          ? `Có chiến lược vượt ngưỡng ý nghĩa sau hiệu chỉnh; hãy kiểm tra lại trên giai đoạn dữ liệu khác trước khi tin.`
          : `Không chiến lược nào có lợi thế thật sau khi hiệu chỉnh đa kiểm định: chênh lệch giữa các dòng là do may rủi.`);
    }
  } catch (err) {
    showToast("Lỗi chạy thử 400 ngày: " + err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "▶ Chạy Thử 400 Ngày";
  }
}

async function loadMonteCarlo() {
  const btn = document.getElementById("btn-run-mc");
  btn.disabled = true;
  btn.textContent = "Đang giả lập...";
  try {
    const res = await api("/api/montecarlo", {
      method: "POST",
      body: JSON.stringify({
        initial_balance: kToVND(document.getElementById("mc-w0").value, 10000000),
        target_balance: kToVND(document.getElementById("mc-target").value, 20000000),
        max_days: Number(document.getElementById("mc-days").value) || 120,
        n_sims: Number(document.getElementById("mc-sims").value) || 2000,
      }),
    });
    state.mc = res;

    renderChart("chart-mc", {
      type: "bar",
      data: {
        labels: res.strategies.map((s) => (MC_PLAIN_LABELS[s.key] ? MC_PLAIN_LABELS[s.key].label : s.label)),
        datasets: [
          { label: "Cơ hội chạm mục tiêu (%)", data: res.strategies.map((s) => s.prob_reach_target_pct), backgroundColor: "#10b981" },
          { label: "Nguy cơ cháy túi (%)", data: res.strategies.map((s) => s.prob_ruin_pct), backgroundColor: "#ef4444" },
          { label: "Cơ hội kết thúc có lãi (%)", data: res.strategies.map((s) => s.prob_profit_pct), backgroundColor: "#38bdf8" },
        ],
      },
      options: baseChartOptions(false),
    });

    document.getElementById("mc-tbody").innerHTML = res.strategies
      .map((s) => {
        const meta = MC_PLAIN_LABELS[s.key] || { label: s.label, desc: s.description };
        return `
          <tr>
            <td>
              <strong>${esc(meta.label)}</strong>
              <div class="muted" style="white-space:normal;max-width:260px;">${esc(meta.desc)}</div>
            </td>
            <td class="num text-emerald"><strong>${s.prob_reach_target_pct}%</strong></td>
            <td class="num text-danger">${s.prob_ruin_pct}%</td>
            <td class="num text-cyan">${s.prob_profit_pct}%</td>
          </tr>
        `;
      })
      .join("");
  } catch (err) {
    showToast("Lỗi giả lập: " + err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "⚡ Chạy Giả Lập";
  }
}

function baseChartOptions(isCurrency = true) {
  return {
    responsive: true,
    maintainAspectRatio: false,
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: { labels: { color: "#cbd5e1", font: { size: 11 } } },
      tooltip: {
        callbacks: {
          label: (ctx) => {
            const val = ctx.parsed.y;
            return `${ctx.dataset.label}: ${isCurrency ? fmtVND(val) : val + "%"}`;
          },
        },
      },
    },
    scales: {
      x: { ticks: { color: "#8b9bb4", maxTicksLimit: 10 }, grid: { color: "rgba(31,43,66,0.5)" } },
      y: {
        ticks: {
          color: "#8b9bb4",
          callback: (val) => (isCurrency ? fmtVND(val) : val + "%"),
        },
        grid: { color: "rgba(31,43,66,0.5)" },
      },
    },
  };
}

function renderChart(canvasId, config) {
  if (typeof Chart === "undefined") return;
  if (state.charts[canvasId]) state.charts[canvasId].destroy();
  const ctx = document.getElementById(canvasId).getContext("2d");
  state.charts[canvasId] = new Chart(ctx, config);
}

window.addEventListener("DOMContentLoaded", init);
