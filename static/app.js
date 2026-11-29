"use strict";
const $ = (id) => document.getElementById(id);
const qs = (sel) => document.querySelector(sel);

/* ── State ───────────────────────────────────────────────────────── */
let pending        = null;
let knownCustomers = [];
let allTx          = [];
let activeFilter   = "all";
let voiceReplies   = true;
let lastAudioUrl   = null;
let activePlayer   = null;
let activeRecorder = null;
let isStartingMic  = false;
let isTranscribing = false;

const SILENT_WAV =
  "data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA";
const replyPlayer = new Audio();

/* ── Helpers ──────────────────────────────────────────────────────── */
const language     = $("language");
const command      = $("command");
const reply        = $("reply");
const formatMoney  = (v) => `₹${Number(v || 0).toFixed(2)}`;
const clean        = (v) => {
  const n = document.createElement("span");
  n.textContent = v ?? "";
  return n.innerHTML;
};
const greetingText = () => {
  const h = new Date().getHours();
  if (h < 12) return "Good morning, shopkeeper";
  if (h < 17) return "Good afternoon, shopkeeper";
  if (h < 20) return "Good evening, shopkeeper";
  return "Good night, shopkeeper";
};

/* ── API ──────────────────────────────────────────────────────────── */
async function api(path, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const res = await fetch(path, {
      method: body ? "POST" : "GET",
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    });
    if (!res.ok) throw new Error("Connection issue. Your transaction was not saved.");
    return res.json();
  } catch (err) {
    if (err.name === "AbortError") throw new Error("Request timed out. Please try again.");
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

/* ── Tab Navigation ───────────────────────────────────────────────── */
function switchTab(name) {
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.hidden = p.dataset.panel !== name;
  });
  document.querySelectorAll(".bottom-nav button").forEach((b) => {
    b.classList.toggle("selected", b.dataset.tab === name);
  });
}
document.querySelectorAll(".bottom-nav button[data-tab]").forEach((btn) =>
  btn.addEventListener("click", () => switchTab(btn.dataset.tab))
);
document.querySelectorAll("button[data-go-tab]").forEach((btn) =>
  btn.addEventListener("click", () => switchTab(btn.dataset.goTab))
);

/* ── Audio Unlock ─────────────────────────────────────────────────── */
function unlockAudio() {
  try {
    if (!replyPlayer.dataset.unlocked) {
      replyPlayer.src = SILENT_WAV;
      const p = replyPlayer.play();
      if (p && typeof p.then === "function") {
        p.then(() => {
          replyPlayer.pause();
          replyPlayer.currentTime = 0;
          replyPlayer.dataset.unlocked = "1";
        }).catch(() => {});
      }
    }
  } catch (_) {}
}

function stopSpeaking() {
  if (activePlayer) {
    try { activePlayer.pause(); activePlayer.currentTime = 0; } catch (_) {}
    activePlayer = null;
  }
  if ("speechSynthesis" in window && (speechSynthesis.speaking || speechSynthesis.pending)) {
    speechSynthesis.cancel();
  }
}

/* ── Speech synthesis helpers ─────────────────────────────────────── */
function hasLocalVoice(lang) {
  if (!("speechSynthesis" in window)) return false;
  const prefix = (lang || "en").split("-")[0].toLowerCase();
  if (prefix === "en") return true;
  return speechSynthesis.getVoices().some((v) =>
    (v.lang || "").toLowerCase().startsWith(prefix)
  );
}

function speakLocal(text, lang) {
  return new Promise((resolve) => {
    let settled = false;
    const timer = setTimeout(done, Math.min(7000, Math.max(1500, text.length * 70)));
    function done() {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve();
    }
    const start = () => {
      if (settled) return;
      const utt = new SpeechSynthesisUtterance(text);
      utt.lang = lang;
      utt.rate = 1.05;
      utt.volume = 1;
      const voices = speechSynthesis.getVoices();
      const prefix = (lang || "en").split("-")[0].toLowerCase();
      const match =
        voices.find((v) => (v.lang || "").toLowerCase() === (lang || "").toLowerCase()) ||
        voices.find((v) => (v.lang || "").toLowerCase().startsWith(prefix));
      if (match) utt.voice = match;
      utt.onend  = done;
      utt.onerror = done;
      speechSynthesis.resume?.();
      speechSynthesis.speak(utt);
    };
    if (speechSynthesis.speaking || speechSynthesis.pending) {
      speechSynthesis.cancel();
      setTimeout(start, 60);
    } else {
      start();
    }
  });
}

async function say(text) {
  if (!voiceReplies || !text) return;
  stopSpeaking();
  const maxWait = Math.min(12000, Math.max(2500, text.length * 90));
  try {
    const res = await fetch("/api/speak", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, language: language.value }),
    });
    if (!res.ok) throw new Error("unavailable");
    if (lastAudioUrl) URL.revokeObjectURL(lastAudioUrl);
    lastAudioUrl = URL.createObjectURL(await res.blob());
    replyPlayer.src = lastAudioUrl;
    activePlayer = replyPlayer;
    await new Promise((resolve) => {
      let settled = false;
      const timer = setTimeout(done, maxWait);
      function done() {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        replyPlayer.onended = null;
        replyPlayer.onerror = null;
        if (activePlayer === replyPlayer) activePlayer = null;
        resolve();
      }
      replyPlayer.onended = done;
      replyPlayer.onerror = done;
      replyPlayer.play().catch(done);
    });
  } catch (_) {
    if ("speechSynthesis" in window) {
      await speakLocal(text, language.value);
    }
  }
}

async function updateMessage(text, speak = true) {
  reply.textContent = text;
  if (speak) await say(text);
}

/* ── Dashboard Load ───────────────────────────────────────────────── */
function emptyHtml(label) {
  return `<p class="empty">No ${label} yet.</p>`;
}

function timeAgo(isoString) {
  const d = new Date(isoString + (isoString.endsWith("Z") ? "" : "Z"));
  const diff = Date.now() - d.getTime();
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

function customerRow(x, withAction = false) {
  const actionHtml = withAction
    ? `<div class="row-actions">
        <button type="button" class="mini-btn" data-quick="Collect payment from ${clean(x.name)}">Collect</button>
       </div>`
    : `<strong>${formatMoney(x.balance)}</strong>`;
  return `<div class="customer-row">
    <span>👤</span>
    <div class="row-main">
      <b>${clean(x.name)}</b>
      <small>Outstanding udhaar</small>
    </div>
    ${actionHtml}
    ${withAction ? "" : ""}
  </div>`;
}

function txRow(x) {
  const badge = `<span class="type ${clean(x.type)}">${clean(x.type)}</span>`;
  const who   = clean(x.customer || x.note || "Shop activity");
  return `<div class="activity-row">
    ${badge}
    <div class="row-main">
      <b>${who}</b>
      <small>${timeAgo(x.created_at)}</small>
    </div>
    <strong>${formatMoney(x.amount)}</strong>
  </div>`;
}

function stockRow(x) {
  const low = x.stock <= 5;
  return `<div class="stock-row">
    <div class="row-main">
      <b>${clean(x.name)}</b>
      <small>${formatMoney(x.price)} / ${clean(x.unit)}</small>
    </div>
    <strong class="${low ? "low" : ""}">${x.stock} ${clean(x.unit)}</strong>
  </div>`;
}

function renderTx(list) {
  return list.length ? list.map(txRow).join("") : emptyHtml("transactions");
}

async function load() {
  try {
    const data = await api("/api/dashboard");
    const { report, products, customers, transactions } = data;
    knownCustomers = customers || [];
    allTx = transactions || [];

    /* Hero */
    $("sales-total").textContent = formatMoney(report.sales);
    $("hero-net").textContent    = `${formatMoney(report.net)} net`;
    $("hero-udhaar").textContent = `${formatMoney(report.pending_credit)} udhaar due`;
    const saleCt = transactions.filter((x) => x.type === "sale").length;
    $("hero-count").textContent  = `${saleCt} sale${saleCt !== 1 ? "s" : ""}`;

    /* Greeting */
    $("greeting").textContent = greetingText();

    /* Home: metrics */
    $("metrics").innerHTML =
      `<article><span>Pending udhaar</span><b>${formatMoney(report.pending_credit)}</b></article>` +
      `<article><span>Today's expenses</span><b>${formatMoney(report.expenses)}</b></article>` +
      `<article><span>Low stock items</span><b>${report.low_stock.length}</b></article>`;

    /* Home: udhaar summary */
    const withBalance = customers.filter((x) => x.balance > 0);
    $("customers").innerHTML = withBalance.length
      ? withBalance.slice(0, 5).map((x) => customerRow(x, false)).join("")
      : emptyHtml("udhaar accounts");

    /* Home: recent activity */
    $("history").innerHTML = renderTx(transactions.slice(0, 8));

    /* Home: inventory (all) */
    $("inventory").innerHTML = products.length ? products.map(stockRow).join("") : emptyHtml("products");
    const low = products.filter((x) => x.stock <= 5);
    $("stock-caption").textContent = low.length ? `${low.length} low` : "All good";

    /* Ledger tab: full customers */
    $("udhaar-count").textContent = `${withBalance.length} active`;
    $("customers-full").innerHTML = withBalance.length
      ? withBalance.map((x) => customerRow(x, true)).join("")
      : emptyHtml("udhaar accounts");
    renderFilteredTx();

    /* Stock tab */
    $("stock-total-caption").textContent = `${products.length} items`;
    renderStock(products, $("stock-search").value);

    /* Reports tab */
    $("report-summary").innerHTML =
      `<div class="report-card"><span>Total sales</span><strong>${formatMoney(report.sales)}</strong></div>` +
      `<div class="report-card"><span>Total expenses</span><strong>${formatMoney(report.expenses)}</strong></div>` +
      `<div class="report-card"><span>Net earnings</span><strong>${formatMoney(report.net)}</strong></div>` +
      `<div class="report-card"><span>Pending udhaar</span><strong>${formatMoney(report.pending_credit)}</strong></div>`;

    $("low-stock-list").innerHTML = report.low_stock.length
      ? report.low_stock.map(stockRow).join("")
      : `<p class="empty">No low-stock items — all stocked up!</p>`;

    /* Mini-buttons: pay now */
    document.querySelectorAll(".mini-btn[data-quick]").forEach((btn) =>
      btn.addEventListener("click", () => {
        command.value = btn.dataset.quick;
        switchTab("home");
        review();
      })
    );
  } catch (err) {
    updateMessage(err.message, false);
  }
}

function renderFilteredTx() {
  const filtered = activeFilter === "all"
    ? allTx
    : allTx.filter((x) => x.type === activeFilter);
  $("history-full").innerHTML = renderTx(filtered);
}

function renderStock(products, query) {
  const q = (query || "").trim().toLowerCase();
  const filtered = q ? products.filter((p) => p.name.toLowerCase().includes(q)) : products;
  $("inventory-full").innerHTML = filtered.length
    ? filtered.map(stockRow).join("")
    : emptyHtml("matching items");
}

/* ── Filter pills ─────────────────────────────────────────────────── */
document.querySelectorAll("#tx-filters .chip").forEach((chip) =>
  chip.addEventListener("click", () => {
    document.querySelectorAll("#tx-filters .chip").forEach((c) => c.classList.remove("active"));
    chip.classList.add("active");
    activeFilter = chip.dataset.filter;
    renderFilteredTx();
  })
);

/* ── Stock search ─────────────────────────────────────────────────── */
$("stock-search").addEventListener("input", async () => {
  const data = await api("/api/dashboard").catch(() => null);
  if (data) renderStock(data.products, $("stock-search").value);
});

/* ── Review / Confirm flow ────────────────────────────────────────── */
async function review() {
  const text = command.value.trim();
  if (!text) return updateMessage("Tell me what happened in the shop, or type it here.", false);
  $("interpret").disabled = true;
  $("voice-status").textContent = "Preparing review…";
  try {
    const data  = await api("/api/interpret", { text });
    pending     = data.draft;
    const needsSave    = !data.error && !["report", "stock_query"].includes(pending.action);
    const choosePayment =
      needsSave && pending.action === "sale" && pending.payment_mode === "unknown";
    $("confirmation").hidden       = !needsSave;
    $("confirmation-text").textContent = data.error || data.message;
    $("sale-choice").hidden            = !choosePayment;
    $("udhaar-customer-box").hidden    = true;
    $("standard-choice").hidden        = choosePayment;
    $("voice-status").textContent      = needsSave ? "Review ready" : "Ready to listen";
    await updateMessage(data.error || data.message);
    if (!needsSave && !data.error) {
      const result = await api("/api/confirm", { draft: pending });
      await updateMessage(result.message);
      await load();
    }
  } catch (err) {
    $("voice-status").textContent = "Try again or type it";
    await updateMessage(err.message, false);
  } finally {
    $("interpret").disabled = false;
  }
}

function openUdhaarPicker() {
  $("sale-choice").hidden            = true;
  $("standard-choice").hidden        = true;
  $("udhaar-customer-box").hidden    = false;
  const list = $("udhaar-customer-list");
  list.innerHTML = "";
  knownCustomers.filter((c) => c.balance >= 0).forEach((c) => {
    const btn = document.createElement("button");
    btn.type      = "button";
    btn.className = "customer-chip";
    btn.textContent = c.balance > 0
      ? `${c.name} (₹${Number(c.balance).toFixed(0)})`
      : c.name;
    btn.addEventListener("click", () => {
      list.querySelectorAll(".customer-chip").forEach((el) => el.classList.remove("selected"));
      btn.classList.add("selected");
      $("udhaar-customer-name").value = c.name;
    });
    list.appendChild(btn);
  });
  $("udhaar-customer-name").value = pending?.customer || "";
  $("udhaar-customer-name").focus();
  updateMessage("Select a customer or type a new name, then tap Save Udhaar.", false);
}

async function saveDraft(mode) {
  if (!pending) return;
  if (mode) pending.payment_mode = mode;
  if (pending.action === "sale" && pending.payment_mode === "credit" && !pending.customer) {
    openUdhaarPicker();
    return;
  }
  const result = await api("/api/confirm", { draft: pending });
  if (!result.ok) {
    await updateMessage(result.message, true);
    return;
  }
  pending = null;
  command.value = "";
  $("udhaar-customer-name").value = "";
  $("udhaar-customer-box").hidden = true;
  $("confirmation").hidden        = true;
  $("voice-status").textContent   = "Ready to listen";
  await load();
  await updateMessage(result.message);
}

$("interpret").addEventListener("click", () => review());
$("confirm").addEventListener("click", () => saveDraft());
$("cash").addEventListener("click", () => saveDraft("cash"));
$("udhaar").addEventListener("click", () => saveDraft("credit"));
$("back-sale-choice").addEventListener("click", () => {
  $("udhaar-customer-box").hidden = true;
  $("sale-choice").hidden         = false;
});
$("confirm-udhaar").addEventListener("click", () => {
  const name = $("udhaar-customer-name").value.trim();
  if (!name) {
    $("udhaar-customer-name").focus();
    updateMessage("Please select or type a customer name.", false);
    return;
  }
  pending.customer = name;
  saveDraft("credit");
});
$("cancel").addEventListener("click", () => {
  pending = null;
  $("udhaar-customer-box").hidden = true;
  $("confirmation").hidden        = true;
  command.focus();
  updateMessage("Nothing was saved. Change the words and review again.", false);
});

/* ── Quick command buttons ────────────────────────────────────────── */
document.querySelectorAll("button[data-command]").forEach((btn) =>
  btn.addEventListener("click", () => {
    command.value = btn.dataset.command;
    switchTab("home");
    review();
  })
);

/* ── Speak report ─────────────────────────────────────────────────── */
$("speak-report").addEventListener("click", async () => {
  const data = await api("/api/dashboard").catch(() => null);
  if (!data) return;
  const r = data.report;
  const msg =
    `Today's business: Sales ₹${Number(r.sales).toFixed(0)}, ` +
    `expenses ₹${Number(r.expenses).toFixed(0)}, ` +
    `net ₹${Number(r.net).toFixed(0)}, ` +
    `pending udhaar ₹${Number(r.pending_credit).toFixed(0)}.`;
  await say(msg);
});

/* ── Sound toggle ─────────────────────────────────────────────────── */
$("sound").addEventListener("click", () => {
  if (lastAudioUrl) return new Audio(lastAudioUrl).play();
  voiceReplies = !voiceReplies;
  $("sound").textContent = voiceReplies ? "🔊" : "🔇";
  if (!voiceReplies) stopSpeaking();
});

/* ── MediaRecorder / Voice ────────────────────────────────────────── */
function pickRecorderMimeType() {
  if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") return "";
  for (const type of ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus", "audio/ogg"]) {
    if (MediaRecorder.isTypeSupported(type)) return type;
  }
  return "";
}

function extensionForMime(mime) {
  const lower = (mime || "").toLowerCase();
  if (lower.includes("mp4") || lower.includes("aac")) return "mp4";
  if (lower.includes("ogg")) return "ogg";
  if (lower.includes("wav")) return "wav";
  return "webm";
}

function normalizeVoiceWords(text) {
  return (text || "").toLowerCase().replace(/[^\p{L}\p{N}\s]/gu, " ").replace(/\s+/g, " ").trim();
}

async function handleVoiceTranscript(transcript) {
  if (pending && !$("confirmation").hidden) {
    const words = normalizeVoiceWords(transcript);
    const isCancel = /\b(cancel|no|nope|stop|edit|dont save|don t save|nahi|mat karo|venda)\b/.test(words);
    if (isCancel) {
      pending = null;
      $("confirmation").hidden = true;
      $("voice-status").textContent = "Ready to listen";
      await updateMessage("Okay, nothing was saved.", true);
      return;
    }
    const isYes = /^(yes|yes please|yes do it|do it|go ahead|confirm|save|save it|yes save it|ok|okay|haan|ha|theek hai|karo|sheri|aama|sari|houdu)$/.test(words)
      || /\b(yes do it|confirm it|save it|yes save)\b/.test(words);
    if (pending.action === "sale" && pending.payment_mode === "unknown") {
      if (/\b(cash|nagad|nakad)\b/.test(words))   { await saveDraft("cash");   return; }
      if (/\b(udhaar|udhar|credit)\b/.test(words)) { await saveDraft("credit"); return; }
      if (isYes) {
        await updateMessage("Should I save this as cash or udhaar?", true);
        $("voice-status").textContent = "Say 'cash' or 'udhaar'";
        return;
      }
    } else if (isYes) {
      await saveDraft();
      return;
    }
  }
  command.value = transcript;
  $("voice-status").textContent = "Preparing review…";
  await review();
}

async function sendRecording(blob, mimeType) {
  if (!blob || blob.size === 0) {
    $("voice-status").textContent = "No audio captured — try again";
    updateMessage("No audio was captured. Tap the mic, speak clearly, then wait.", false);
    return;
  }
  const ext  = extensionForMime(mimeType || blob.type || "");
  const form = new FormData();
  form.append("audio", blob, `shop-command.${ext}`);
  form.append("language", language ? language.value : "en-IN");
  isTranscribing = true;
  $("mic").disabled = true;
  $("live-dot").style.background = "#f59e0b";
  $("voice-status").textContent = "Understanding your words…";
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 20000);
    let res;
    try {
      res = await fetch("/api/transcribe", { method: "POST", body: form, signal: controller.signal });
    } finally {
      clearTimeout(timer);
    }
    const text = await res.text();
    let data   = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) {}
    if (!res.ok || !data.ok) {
      throw new Error(data.message || "Voice recognition failed. Please try again or type it.");
    }
    const transcript = (data.transcript || "").trim();
    if (!transcript) throw new Error("I couldn't hear anything. Please try again.");
    isTranscribing = false;
    $("mic").disabled = false;
    $("live-dot").style.background = "";
    await handleVoiceTranscript(transcript);
  } catch (err) {
    $("voice-status").textContent = "Try again or type it";
    updateMessage(err.message, false);
  } finally {
    isTranscribing = false;
    $("mic").disabled = false;
    $("live-dot").style.background = "";
  }
}

async function startServerVoice() {
  if (isTranscribing) return;
  unlockAudio();
  if (activeRecorder?.state === "recording") {
    activeRecorder._manualStop = true;
    try { activeRecorder.requestData?.(); } catch (_) {}
    activeRecorder.stop();
    return;
  }
  if (isStartingMic) return;
  isStartingMic = true;
  stopSpeaking();
  $("voice-status").textContent = "Starting microphone…";
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    const chunks       = [];
    const preferredMime = pickRecorderMimeType();
    const recorder     = preferredMime
      ? new MediaRecorder(stream, { mimeType: preferredMime })
      : new MediaRecorder(stream);
    let finalized             = false;
    let vadTimer              = null;
    let audioCtx              = null;
    let hasSpoken             = false;
    let discardSilentTimeout  = false;
    const cleanup = () => {
      if (vadTimer)  { clearInterval(vadTimer); vadTimer = null; }
      if (audioCtx)  { audioCtx.close().catch(() => {}); audioCtx = null; }
      stream.getTracks().forEach((t) => t.stop());
      activeRecorder = null;
      $("mic").classList.remove("listening");
      $("live-dot").style.background = "";
    };
    activeRecorder = recorder;
    recorder.ondataavailable = (e) => { if (e.data?.size > 0) chunks.push(e.data); };
    recorder.onerror = () => {
      if (finalized) return;
      finalized = true;
      cleanup();
      $("voice-status").textContent = "Try again or type it";
      updateMessage("Microphone error. Please try again.", false);
    };
    recorder.onstart = () => {
      $("voice-status").textContent = "Listening… speak now";
      $("mic").classList.add("listening");
      $("live-dot").style.background = "#f59e0b";
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (AudioCtx) {
        try {
          audioCtx = new AudioCtx();
          const source   = audioCtx.createMediaStreamSource(stream);
          const analyser = audioCtx.createAnalyser();
          analyser.fftSize = 1024;
          source.connect(analyser);
          const samples    = new Uint8Array(analyser.fftSize);
          const startedAt  = Date.now();
          let lastSpeechAt = startedAt;
          vadTimer = setInterval(() => {
            if (recorder.state !== "recording") return;
            analyser.getByteTimeDomainData(samples);
            let sum = 0;
            for (let i = 0; i < samples.length; i++) {
              const v = (samples[i] - 128) / 128;
              sum += v * v;
            }
            const rms = Math.sqrt(sum / samples.length);
            const now = Date.now();
            if (rms > 0.015) {
              if (!hasSpoken) {
                hasSpoken = true;
                $("voice-status").textContent = "Listening… I'll stop when you finish";
              }
              lastSpeechAt = now;
            }
            if (hasSpoken && now - lastSpeechAt >= 850) {
              try { recorder.requestData?.(); } catch (_) {}
              recorder.stop();
            } else if (!hasSpoken && now - startedAt >= 6500) {
              discardSilentTimeout = true;
              recorder.stop();
            } else if (now - startedAt >= 15000) {
              try { recorder.requestData?.(); } catch (_) {}
              recorder.stop();
            }
          }, 50);
        } catch (_) {}
      }
    };
    recorder.onstop = () => {
      if (finalized) return;
      finalized = true;
      const mimeType = recorder.mimeType || preferredMime || "audio/webm";
      const discard  = discardSilentTimeout && !recorder._manualStop;
      cleanup();
      if (discard) {
        $("voice-status").textContent = "Ready to listen";
        updateMessage("I didn't hear anything. Tap the mic and speak clearly.", false);
        return;
      }
      sendRecording(new Blob(chunks, { type: mimeType }), mimeType);
    };
    recorder.start(250);
  } catch (_) {
    $("voice-status").textContent = "Ready to listen";
    updateMessage("Microphone permission is needed. Allow it in your browser and try again.", false);
  } finally {
    isStartingMic = false;
  }
}

/* ── Wire mic button ──────────────────────────────────────────────── */
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (navigator.mediaDevices && window.MediaRecorder) {
  $("mic").addEventListener("click", startServerVoice);
} else if (Recognition) {
  /* Fallback: browser speech recognition */
  const recognition         = new Recognition();
  recognition.interimResults = true;
  recognition.continuous     = false;
  recognition.onstart   = () => {
    $("voice-status").textContent = "Listening… tap again to stop";
    $("mic").classList.add("listening");
    stopSpeaking();
  };
  recognition.onend     = () => {
    $("voice-status").textContent = "Preparing your review";
    $("mic").classList.remove("listening");
  };
  recognition.onerror   = (e) =>
    updateMessage(`Couldn't hear that (${e.error}). Type it below; nothing was saved.`, false);
  recognition.onresult  = (e) => {
    command.value = [...e.results].map((r) => r[0].transcript).join("");
    if (e.results[e.results.length - 1].isFinal) {
      $("voice-status").textContent = "Preparing your review";
      review();
    }
  };
  $("mic").addEventListener("click", () => {
    recognition.lang = language.value;
    try { recognition.start(); } catch (_) { recognition.stop(); }
  });
} else {
  $("mic").disabled = true;
  $("voice-status").textContent = window.isSecureContext
    ? "Use typed input in this browser"
    : "Mic needs HTTPS or localhost — use typed input";
}

/* ── Init ─────────────────────────────────────────────────────────── */
load();
