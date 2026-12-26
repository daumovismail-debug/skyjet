(() => {
  const $ = (id) => document.getElementById(id);

  const state = {
    listening: false,
    handsFree: false,
    guardEnabled: localStorage.getItem("skyjet_guard_enabled") !== "false",
    guardState: localStorage.getItem("skyjet_guard_enabled") === "false" ? "unlocked" : "locked",
    codeword: localStorage.getItem("skyjet_codeword") || "комета",
    voiceURI: localStorage.getItem("skyjet_voice_uri") || "",
    apiKey: localStorage.getItem("skyjet_api_key") || "",
    autoOpen: localStorage.getItem("skyjet_auto_open") !== "false",
    tts: localStorage.getItem("skyjet_tts") !== "false",
    shortcutSend: localStorage.getItem("skyjet_shortcut_send") === "true",
    notes: JSON.parse(localStorage.getItem("skyjet_notes") || "[]"),
    contacts: JSON.parse(localStorage.getItem("skyjet_contacts") || "[]"),
    pendingCommand: "",
    history: [],
    lastCommand: "",
    timerInterval: null,
    timerLeft: 0,
    macros: [],
    habits: [],
    voices: [],
  };

  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  let recognition = null;

  function initServiceWorker() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
  }

  function renderNotes() {
    const card = $("notesCard");
    const list = $("notesList");
    list.innerHTML = "";
    if (!state.notes.length) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");
    state.notes.forEach((n) => {
      const li = document.createElement("li");
      li.textContent = n;
      list.appendChild(li);
    });
    localStorage.setItem("skyjet_notes", JSON.stringify(state.notes));
  }

  function loadVoices() {
    if (!("speechSynthesis" in window)) return;
    const all = window.speechSynthesis.getVoices() || [];
    const ru = all.filter((v) => (v.lang || "").toLowerCase().startsWith("ru"));
    state.voices = ru.length ? ru : all;

    const select = $("voiceSelect");
    if (!select) return;
    select.innerHTML = "";
    state.voices.forEach((v) => {
      const opt = document.createElement("option");
      opt.value = v.voiceURI;
      opt.textContent = `${v.name} (${v.lang})`;
      select.appendChild(opt);
    });
    if (!state.voiceURI && state.voices.length) {
      const preferred =
        state.voices.find((v) => /milena|yuri|katya|google|siri/i.test(v.name)) || state.voices[0];
      state.voiceURI = preferred.voiceURI;
      localStorage.setItem("skyjet_voice_uri", state.voiceURI);
    }
    if (state.voiceURI) select.value = state.voiceURI;
  }

  function updateGuardUI() {
    const orb = $("voiceOrb");
    const lockBtn = $("lockBtn");
    orb.classList.remove("locked", "challenge");

    if (!state.guardEnabled || state.guardState === "unlocked") {
      lockBtn.textContent = "🔓";
      lockBtn.title = "Нажми, чтобы заблокировать";
      if (!state.listening) {
        $("orbIcon").textContent = "🎙️";
        $("orbLabel").textContent = "Говорить";
        $("statusPill").textContent = "Доступ открыт · iPhone";
      }
      return;
    }

    if (state.guardState === "awaiting_codeword") {
      orb.classList.add("challenge");
      lockBtn.textContent = "🔑";
      if (!state.listening) {
        $("orbIcon").textContent = "🔑";
        $("orbLabel").textContent = "Кодовое слово";
        $("statusPill").textContent = "Назовите кодовое слово";
      }
      return;
    }

    orb.classList.add("locked");
    lockBtn.textContent = "🔒";
    if (!state.listening) {
      $("orbIcon").textContent = "🔒";
      $("orbLabel").textContent = "Старт SkyJet";
      $("statusPill").textContent = "Заблокирован · скажи «Старт SkyJet»";
    }
  }

  function speak(text, onEnd) {
    if (!state.tts || !("speechSynthesis" in window) || !text) {
      if (onEnd) onEnd();
      return;
    }
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = "ru-RU";
      utter.rate = 1.06;
      const chosen = state.voices.find((v) => v.voiceURI === state.voiceURI);
      if (chosen) utter.voice = chosen;
      if (onEnd) {
        utter.onend = () => onEnd();
        utter.onerror = () => onEnd();
      }
      window.speechSynthesis.speak(utter);
    } catch (_) {
      if (onEnd) onEnd();
    }
  }

  function startTimer(seconds, label) {
    clearInterval(state.timerInterval);
    state.timerLeft = Math.max(1, Number(seconds) || 60);
    $("timerLabel").textContent = label || "Таймер";
    $("timerBar").classList.remove("hidden");

    const tick = () => {
      const m = String(Math.floor(state.timerLeft / 60)).padStart(2, "0");
      const s = String(state.timerLeft % 60).padStart(2, "0");
      $("timerText").textContent = `${m}:${s}`;
      if (state.timerLeft <= 0) {
        clearInterval(state.timerInterval);
        $("timerText").textContent = "Готово!";
        speak("Таймер завершён!");
      }
      state.timerLeft -= 1;
    };
    tick();
    state.timerInterval = setInterval(tick, 1000);
  }

  function executeAction(action) {
    if (!action || !action.type) return;
    switch (action.type) {
      case "open_url":
      case "run_shortcut":
        if (action.url) {
          window.location.href = action.url;
        }
        break;
      case "save_note":
        if (action.text) {
          state.notes.unshift(action.text);
          renderNotes();
        }
        break;
      case "start_timer":
        startTimer(action.seconds, action.label);
        break;
      case "copy_clipboard":
        if (action.text && navigator.clipboard) {
          navigator.clipboard.writeText(action.text).catch(() => {});
        }
        break;
      case "undo":
        if (state.notes.length) {
          state.notes.shift();
          renderNotes();
        }
        break;
      case "repeat":
        if (state.lastCommand) {
          sendCommand(state.lastCommand);
        }
        break;
    }
  }

  function addFeedCard(userText, data) {
    const feed = $("feed");
    const card = document.createElement("div");
    card.className = "msg-card";

    const u = document.createElement("div");
    u.className = "msg-user";
    u.textContent = `Вы: ${userText}`;
    card.appendChild(u);

    const r = document.createElement("div");
    r.className = "msg-reply";
    r.textContent = data.reply || "Готово.";
    card.appendChild(r);

    const actions = Array.isArray(data.actions) ? data.actions : [];
    if (actions.length) {
      const row = document.createElement("div");
      row.className = "action-row";
      actions.forEach((act) => {
        const btn = document.createElement("button");
        btn.className = "action-btn" + (data.needs_confirmation ? " confirm" : "");
        btn.textContent = act.label || act.type;
        btn.addEventListener("click", () => executeAction(act));
        row.appendChild(btn);
      });
      card.appendChild(row);
    }

    const meta = document.createElement("div");
    meta.className = "msg-meta";
    const engineLabels = {
      local: "⚡ Локально",
      pattern: "⚡ Паттерн",
      cache: "⚡ Кэш",
      autopilot: "⚡ Автомат",
      gemini: "✨ Gemini",
    };
    const engineName = engineLabels[data.engine] || "ℹ️ Инфо";
    const autoBadge = data.auto_promoted ? " · 🧠 В автомате!" : data.habit_count ? ` · ×${data.habit_count}` : "";
    meta.innerHTML = `<span>${engineName}${autoBadge}</span><span>${data.latency_ms ?? 0} ms</span>`;
    card.appendChild(meta);

    feed.prepend(card);
    while (feed.children.length > 12) {
      feed.removeChild(feed.lastChild);
    }
  }

  function handleCommandResponse(cleaned, data, totalMs) {
    if (data.guard_state) {
      state.guardState = data.guard_state;
    }
    if (data.pending_command) {
      state.pendingCommand = data.pending_command;
    }

    if (cleaned) {
      state.history.push({ role: "user", text: cleaned });
    }
    if (data.reply) {
      state.history.push({ role: "assistant", text: data.reply });
    }

    const badge = $("speedBadge");
    badge.classList.remove("hidden");
    const isFast = ["local", "pattern", "cache", "autopilot"].includes(data.engine);
    const fastLabel =
      data.engine === "pattern"
        ? "Паттерн"
        : data.engine === "cache"
          ? "Кэш"
          : data.engine === "autopilot"
            ? "Автомат"
            : "Локально";
    badge.textContent = isFast
      ? `⚡ ${data.latency_ms ?? 0} ms (всего ${totalMs} ms) · ${fastLabel}`
      : `✨ ${totalMs} ms · Gemini`;

    addFeedCard(cleaned || "🎤 Голос", data);
    updateGuardUI();
    loadHabits();

    // If unlocked and a queued command was spoken with "Старт SkyJet ...", run it right away
    if (data.intent === "unlock_success" && state.pendingCommand) {
      const queued = state.pendingCommand;
      state.pendingCommand = "";
      setTimeout(() => sendCommand(queued), 200);
      return;
    }

    const shouldAutoListen =
      data.guard_state === "awaiting_codeword" ||
      (state.handsFree && data.intent !== "lock");

    if (data.guard_state === "awaiting_codeword") {
      $("liveTranscript").textContent = "Говорите кодовое слово (Комета)...";
    }

    speak(data.reply, () => {
      if (shouldAutoListen && !state.listening && micStream) {
        setTimeout(() => {
          if (!state.listening && micStream) startListening();
        }, 280);
      }
    });

    if (!data.needs_confirmation && Array.isArray(data.actions)) {
      for (const act of data.actions) {
        if (act.optional) continue;
        if (act.type === "open_url" || act.type === "run_shortcut") {
          if (!state.autoOpen) continue;
          // Show transcript & SkyJet reply clearly for 750ms before switching to another iPhone app
          setTimeout(() => executeAction(act), 750);
          continue;
        }
        executeAction(act);
      }
    }
  }

  function compressImageToBase64(file, maxW = 800) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const img = new Image();
        img.onload = () => {
          const scale = Math.min(1, maxW / (img.width || maxW));
          const canvas = document.createElement("canvas");
          canvas.width = Math.max(1, Math.round(img.width * scale));
          canvas.height = Math.max(1, Math.round(img.height * scale));
          const ctx = canvas.getContext("2d");
          ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
          const dataUrl = canvas.toDataURL("image/jpeg", 0.72);
          resolve(dataUrl.split(",")[1] || "");
        };
        img.onerror = reject;
        img.src = reader.result;
      };
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
  }

  async function sendCommand(text, imageB64 = "") {
    const cleaned = (text || "").trim();
    if (!cleaned && !imageB64) return;

    if (cleaned && !["отмени", "отмена", "повтори", "еще раз", "ещё раз"].includes(cleaned.toLowerCase())) {
      state.lastCommand = cleaned;
    }

    $("liveTranscript").textContent = imageB64 ? `📷 ${cleaned || "Смотрю изображение..."}` : `«${cleaned}»`;
    $("statusPill").textContent = imageB64 ? "Смотрю кадр..." : "Выполняю...";
    const t0 = performance.now();

    try {
      const res = await fetch("/api/command", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: cleaned,
          screenshot: imageB64 || undefined,
          screenshotMime: imageB64 ? "image/jpeg" : undefined,
          platform: "ios",
          sessionId: "web-iphone",
          apiKey: state.apiKey,
          guardEnabled: state.guardEnabled,
          guardState: state.guardState,
          codeword: state.codeword,
          contacts: state.contacts,
          shortcutSend: state.shortcutSend,
          history: state.history.slice(-6),
        }),
      });
      const data = await res.json();
      handleCommandResponse(cleaned || "📷 Кадр", data, Math.round(performance.now() - t0));
    } catch (err) {
      $("statusPill").textContent = "Нет связи с сервером";
      addFeedCard(cleaned || "📷 Кадр", {
        engine: "error",
        reply: "Не удалось связаться с сервером SkyJet.",
        latency_ms: 0,
        actions: [],
      });
    }
  }

  function blobToBase64(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onloadend = () => {
        const res = String(reader.result || "");
        const comma = res.indexOf(",");
        resolve(comma >= 0 ? res.slice(comma + 1) : res);
      };
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }

  async function sendVoiceBlob(blob, mimeType) {
    if (!blob || blob.size < 300) {
      $("liveTranscript").textContent = "Не расслышал — скажи чуть громче.";
      updateGuardUI();
      if (state.handsFree && micStream) {
        setTimeout(() => { if (state.handsFree && !state.listening) startListening(); }, 450);
      }
      return;
    }

    $("statusPill").textContent = "Распознаю голос...";
    $("liveTranscript").textContent = "⏳ Распознаю речь...";
    const t0 = performance.now();

    try {
      const audioB64 = await blobToBase64(blob);
      const res = await fetch("/api/voice", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          audio: audioB64,
          mimeType: mimeType || blob.type || "audio/mp4",
          platform: "ios",
          sessionId: "web-iphone",
          apiKey: state.apiKey,
          guardEnabled: state.guardEnabled,
          guardState: state.guardState,
          codeword: state.codeword,
          contacts: state.contacts,
          shortcutSend: state.shortcutSend,
          history: state.history.slice(-6),
        }),
      });
      const data = await res.json();
      const totalMs = Math.round(performance.now() - t0);

      if (data.intent === "no_speech") {
        $("liveTranscript").textContent = "Тишина — нажми и скажи команду.";
        updateGuardUI();
        if (state.handsFree && micStream) {
          setTimeout(() => { if (state.handsFree && !state.listening) startListening(); }, 500);
        }
        return;
      }

      if (data.transcript) {
        $("liveTranscript").textContent = `«${data.transcript}»`;
      }
      handleCommandResponse(data.transcript || "", data, totalMs);
    } catch (err) {
      $("statusPill").textContent = "Ошибка отправки голоса";
      $("liveTranscript").textContent = "Нет связи с сервером — проверь интернет.";
    }
  }

  function setListeningUI(active) {
    state.listening = active;
    const orb = $("voiceOrb");
    const meter = $("micMeter");
    const micBtn = $("micQuickBtn");
    const core = orb.querySelector(".orb-core");
    orb.classList.toggle("listening", active);
    if (meter) meter.classList.toggle("active", active);
    if (micBtn) {
      micBtn.classList.toggle("on", active);
      micBtn.textContent = active ? "🎙️ ВКЛ" : "🎙️ ВЫКЛ";
    }
    if (!active) {
      if (core) core.style.transform = "";
      if ($("micMeterFill")) $("micMeterFill").style.width = "0%";
      updateGuardUI();
    } else {
      $("orbIcon").textContent = "🎙️";
      $("orbLabel").textContent =
        state.guardState === "awaiting_codeword" ? "Кодовое слово" : "Слушаю...";
      $("statusPill").textContent =
        state.guardState === "awaiting_codeword" ? "Микрофон активен · жду слово" : "Микрофон активен · говорите";
    }
  }

  // Pro Audio Recorder Engine (getUserMedia + MediaRecorder + WebAudio VAD + live level meter)
  // 100% reliable on iPhone Safari & Standalone PWA (unlike flaky webkitSpeechRecognition)
  let micStream = null;
  let audioCtx = null;
  let analyser = null;
  let mediaRecorder = null;
  let audioChunks = [];
  let vadInterval = null;
  let maxRecTimer = null;
  let recordingStoppedManually = false;

  function resetMicStream() {
    stopVadTimers();
    if (mediaRecorder && mediaRecorder.state === "recording") {
      try { mediaRecorder.ondataavailable = mediaRecorder.onstop = null; mediaRecorder.stop(); } catch (_) {}
    }
    mediaRecorder = null;
    if (micStream) {
      try { micStream.getTracks().forEach((t) => t.stop()); } catch (_) {}
      micStream = null;
    }
    if (audioCtx) {
      try { audioCtx.close(); } catch (_) {}
      audioCtx = null;
      analyser = null;
    }
    setListeningUI(false);
  }

  async function ensureMicStream() {
    const trackAlive =
      micStream &&
      micStream.getAudioTracks().some((t) => t.readyState === "live" && t.enabled && !t.muted);

    if (trackAlive && audioCtx && audioCtx.state !== "closed") {
      if (audioCtx.state === "suspended" || audioCtx.state === "interrupted") {
        try { await audioCtx.resume(); } catch (_) {}
      }
      if (audioCtx.state === "running") {
        return micStream;
      }
    }

    // Tear down any stale/interrupted iOS audio session and acquire a fresh live mic + analyser
    resetMicStream();
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (AudioCtx) {
      audioCtx = new AudioCtx();
      if (audioCtx.state !== "running") {
        try { await audioCtx.resume(); } catch (_) {}
      }
      const source = audioCtx.createMediaStreamSource(micStream);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 512;
      source.connect(analyser);
    }
    return micStream;
  }

  // On iPhone, switching to WhatsApp/Telegram suspends the mic & AudioContext.
  // Reset cleanly on hide so returning to SkyJet always gets a live mic + working volume bar!
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      resetMicStream();
    } else {
      updateGuardUI();
    }
  });
  window.addEventListener("pageshow", () => {
    resetMicStream();
  });

  function pickAudioMimeType() {
    if (typeof MediaRecorder === "undefined") return "";
    const list = ["audio/webm;codecs=opus", "audio/mp4", "audio/webm", "audio/ogg;codecs=opus"];
    for (const m of list) {
      if (MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(m)) return m;
    }
    return "";
  }

  function stopVadTimers() {
    clearInterval(vadInterval);
    vadInterval = null;
    clearTimeout(maxRecTimer);
    maxRecTimer = null;
  }

  async function startListening() {
    // Always stop TTS first
    if ("speechSynthesis" in window) {
      try { window.speechSynthesis.cancel(); } catch (_) {}
    }

    const canRecord =
      navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === "function" &&
      typeof MediaRecorder !== "undefined";

    if (!canRecord) {
      $("liveTranscript").textContent =
        "Микрофон недоступен в этом браузере — открой в Safari на iPhone или введи команду текстом.";
      return;
    }

    try {
      const stream = await ensureMicStream();
      const mimeType = pickAudioMimeType();
      audioChunks = [];
      recordingStoppedManually = false;

      const options = mimeType ? { mimeType } : {};
      mediaRecorder = new MediaRecorder(stream, options);

      mediaRecorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) audioChunks.push(e.data);
      };

      mediaRecorder.onstop = () => {
        stopVadTimers();
        const usedMime = (mediaRecorder && mediaRecorder.mimeType) || mimeType || "audio/mp4";
        const chunks = audioChunks.slice();
        audioChunks = [];
        mediaRecorder = null;
        setListeningUI(false);
        const blob = new Blob(chunks, { type: usedMime });
        sendVoiceBlob(blob, usedMime);
      };

      mediaRecorder.start(250);
      setListeningUI(true);
      $("liveTranscript").textContent =
        state.guardState === "awaiting_codeword"
          ? "🎙️ Говорите кодовое слово..."
          : "🎙️ Говорите — я слушаю...";

      // Live volume visualizer + Auto-VAD (auto-stop 0.95s after user finishes speaking)
      const dataBuf = analyser ? new Uint8Array(analyser.fftSize) : null;
      const core = $("voiceOrb").querySelector(".orb-core");
      const meterFill = $("micMeterFill");
      let heardSpeech = false;
      let silenceStart = 0;
      const recStartedAt = Date.now();

      vadInterval = setInterval(() => {
        if (!state.listening || !mediaRecorder || mediaRecorder.state !== "recording") return;
        let rms = 0;
        if (analyser && dataBuf) {
          analyser.getByteTimeDomainData(dataBuf);
          let sum = 0;
          for (let k = 0; k < dataBuf.length; k++) {
            const v = (dataBuf[k] - 128) / 128;
            sum += v * v;
          }
          rms = Math.sqrt(sum / dataBuf.length);
        }

        const pct = Math.min(100, Math.round(rms * 380));
        if (meterFill) meterFill.style.width = `${pct}%`;
        if (core) core.style.transform = `scale(${(1 + Math.min(0.18, rms * 0.9)).toFixed(3)})`;

        const now = Date.now();
        if (rms > 0.018) {
          if (!heardSpeech) {
            heardSpeech = true;
            $("statusPill").textContent = "Слышу голос...";
          }
          silenceStart = 0;
        } else if (heardSpeech) {
          if (!silenceStart) silenceStart = now;
          if (now - silenceStart > 950) {
            stopListening();
          }
        } else if (now - recStartedAt > 5500) {
          stopListening();
        }
      }, 60);

      maxRecTimer = setTimeout(() => {
        if (state.listening) stopListening();
      }, 11000);
    } catch (err) {
      stopVadTimers();
      setListeningUI(false);
      const name = err && err.name ? err.name : "";
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        $("liveTranscript").textContent = "Разреши микрофон в Safari: нажми Aa слева от адреса → Настройки веб-сайта → Микрофон: Разрешить.";
      } else {
        $("liveTranscript").textContent = `Не удалось включить микрофон (${name || "ошибка"}). Нажми ещё раз.`;
      }
    }
  }

  function stopListening() {
    stopVadTimers();
    recordingStoppedManually = true;
    if (mediaRecorder && mediaRecorder.state === "recording") {
      try { mediaRecorder.stop(); } catch (_) { setListeningUI(false); }
    } else {
      setListeningUI(false);
    }
  }

  async function loadHabits() {
    try {
      const res = await fetch("/api/habits");
      const data = await res.json();
      state.habits = data.habits || [];
      renderQuickChipsFromHabits();
      renderHabitsModal();
    } catch (_) {}
  }

  function renderQuickChipsFromHabits() {
    const bar = $("quickChips");
    if (!bar) return;
    bar.innerHTML = "";
    const top = state.habits.slice(0, 6);
    if (!top.length) {
      bar.classList.add("hidden");
      return;
    }
    bar.classList.remove("hidden");
    top.forEach((h) => {
      const btn = document.createElement("button");
      btn.className = "chip-btn";
      btn.textContent = h.promoted ? `⚡ ${h.phrase}` : `${h.phrase} · ×${h.count}`;
      btn.addEventListener("click", () => sendCommand(h.phrase));
      bar.appendChild(btn);
    });
  }

  function renderHabitsModal() {
    const box = $("habitsList");
    if (!box) return;
    box.innerHTML = "";
    if (!state.habits.length) {
      box.innerHTML = `<div style="color:#94a3b8;font-size:13px">Пока пусто — просто начни говорить команды, и SkyJet сам запомнит самые частые.</div>`;
      return;
    }
    state.habits.slice(0, 12).forEach((h) => {
      const row = document.createElement("div");
      row.className = "macro-item";
      const canPromote = !h.promoted && Array.isArray(h.actions) && h.actions.length > 0;
      row.innerHTML = `
        <div>
          <strong>${h.phrase}</strong><br />
          <small style="color:#94a3b8">Сказано: ${h.count} раз${h.promoted ? " · ⚡ В автомате" : ""}</small>
        </div>
        ${canPromote ? `<button type="button" class="chip-btn" data-promote>⚡ В автомат</button>` : ""}
      `;
      if (canPromote) {
        row.querySelector("[data-promote]").addEventListener("click", async () => {
          await fetch("/api/habits/promote", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ phrase: h.phrase, actions: h.actions }),
          });
          loadHabits();
          loadMacros();
        });
      }
      box.appendChild(row);
    });
  }

  async function loadMacros() {
    try {
      const res = await fetch("/api/macros");
      const data = await res.json();
      state.macros = data.macros || [];
      renderMacrosModal();
    } catch (_) {}
  }

  async function loadBrainPanel() {
    const summaryEl = $("brainStatsSummary");
    const memEl = $("memoryList");
    const thEl = $("thoughtsList");
    if (!summaryEl || !memEl || !thEl) return;
    try {
      const [sRes, mRes, tRes] = await Promise.all([
        fetch("/api/brain/stats"),
        fetch("/api/memory"),
        fetch("/api/thoughts"),
      ]);
      const stats = await sRes.json();
      const mem = await mRes.json();
      const th = await tRes.json();

      const patterns = (stats.compiled_patterns || []).map((p) => `«${p.prefix}»`).join(", ");
      const macState = stats.mac_online ? "🟢 Онлайн" : "⚪ Оффлайн";
      const safeState = stats.safety_gate ? "ВКЛ" : "ВЫКЛ";
      summaryEl.innerHTML =
        `⚡ Мгновенных ответов: <strong>${stats.fast_percent ?? 0}%</strong> · Средняя скорость: <strong>${stats.avg_latency_ms ?? 0} ms</strong><br>` +
        `Запросов: ${stats.total_requests ?? 0} · Кэш: ${stats.cache_hits ?? 0} · Контакты WA: ${stats.contacts_cached ?? 0}<br>` +
        `Mac-агент: <strong>${macState}</strong> · Защита действий: <strong>${safeState}</strong>` +
        (patterns ? `<br>Выученные слова-триггеры: <strong>${patterns}</strong>` : "");

      const facts = mem.facts || [];
      memEl.innerHTML = "";
      if (!facts.length) {
        memEl.innerHTML = `<div style="color:#94a3b8;font-size:12px">Пусто — скажи: «Запомни, что...»</div>`;
      } else {
        facts.slice(0, 8).forEach((f) => {
          const row = document.createElement("div");
          row.className = "macro-item";
          const txt = document.createElement("span");
          txt.style.fontSize = "12px";
          txt.textContent = f.text;
          const del = document.createElement("button");
          del.type = "button";
          del.className = "chip-btn danger";
          del.textContent = "✕";
          del.addEventListener("click", async () => {
            await fetch(`/api/memory/${encodeURIComponent(f.id)}`, { method: "DELETE" });
            loadBrainPanel();
          });
          row.appendChild(txt);
          row.appendChild(del);
          memEl.appendChild(row);
        });
      }

      const thoughts = th.thoughts || [];
      thEl.innerHTML = "";
      if (!thoughts.length) {
        thEl.innerHTML = `<div style="color:#94a3b8;font-size:12px">Пусто — скажи: «Мысль: ...»</div>`;
      } else {
        thoughts.slice(0, 6).forEach((t) => {
          const row = document.createElement("div");
          row.className = "macro-item";
          const wrap = document.createElement("div");
          const body = document.createElement("div");
          body.style.fontSize = "12px";
          body.textContent = t.text;
          const tag = document.createElement("small");
          tag.style.color = "#38bdf8";
          tag.textContent = (t.tags || []).map((x) => `#${x}`).join(" ");
          wrap.appendChild(body);
          wrap.appendChild(tag);
          row.appendChild(wrap);
          thEl.appendChild(row);
        });
      }
    } catch (_) {
      summaryEl.textContent = "Не удалось загрузить телеметрию мозга.";
    }
  }

  function renderContacts() {
    const box = $("contactsList");
    if (!box) return;
    box.innerHTML = "";
    state.contacts.forEach((c, idx) => {
      const row = document.createElement("div");
      row.className = "macro-item";
      row.innerHTML = `
        <div>
          <strong>${c.name}</strong><br />
          <small style="color:#94a3b8">${c.phone || ""} ${c.telegram ? "@" + c.telegram.replace(/^@/, "") : ""}</small>
        </div>
        <button type="button" class="chip-btn danger" data-del-contact="${idx}">✕</button>
      `;
      row.querySelector("[data-del-contact]").addEventListener("click", () => {
        state.contacts.splice(idx, 1);
        localStorage.setItem("skyjet_contacts", JSON.stringify(state.contacts));
        renderContacts();
      });
      box.appendChild(row);
    });
  }

  function renderMacrosModal() {
    const box = $("macrosList");
    box.innerHTML = "";
    state.macros.forEach((m) => {
      const row = document.createElement("div");
      row.className = "macro-item";
      row.innerHTML = `
        <div>
          <strong>${m.name}</strong><br />
          <small style="color:#94a3b8">Фраза: «${m.trigger}»</small>
        </div>
        <button class="chip-btn danger" data-del="${m.id}">Удалить</button>
      `;
      row.querySelector("[data-del]").addEventListener("click", async () => {
        await fetch(`/api/macros/${encodeURIComponent(m.id)}`, { method: "DELETE" });
        loadMacros();
      });
      box.appendChild(row);
    });
  }

  function bindEvents() {
    $("voiceOrb").addEventListener("click", () => {
      if (state.listening) stopListening();
      else startListening();
    });

    if ($("micQuickBtn")) {
      $("micQuickBtn").addEventListener("click", () => {
        if (state.listening) stopListening();
        else startListening();
      });
    }

    $("handsFreeBtn").addEventListener("click", () => {
      state.handsFree = !state.handsFree;
      const btn = $("handsFreeBtn");
      btn.classList.toggle("active", state.handsFree);
      btn.textContent = state.handsFree
        ? "🔁 Непрерывный режим: ВКЛ"
        : "🔁 Непрерывный режим: ВЫКЛ";
      if (state.handsFree && !state.listening) startListening();
      if (!state.handsFree && state.listening) stopListening();
    });

    $("commandForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const input = $("commandInput");
      const val = input.value.trim();
      if (!val) return;
      input.value = "";
      sendCommand(val);
    });

    if ($("visionBtn") && $("visionInput")) {
      $("visionBtn").addEventListener("click", () => $("visionInput").click());
      $("visionInput").addEventListener("change", async (e) => {
        const file = e.target.files && e.target.files[0];
        if (!file) return;
        const promptText = $("commandInput").value.trim() || "Что на этом экране и чем помочь?";
        $("commandInput").value = "";
        try {
          const b64 = await compressImageToBase64(file, 800);
          sendCommand(promptText, b64);
        } catch (_) {
          $("liveTranscript").textContent = "Не удалось обработать фото.";
        } finally {
          $("visionInput").value = "";
        }
      });
    }

    document.querySelectorAll("#quickChips .chip-btn").forEach((btn) => {
      btn.addEventListener("click", () => sendCommand(btn.dataset.cmd));
    });

    $("timerStopBtn").addEventListener("click", () => {
      clearInterval(state.timerInterval);
      $("timerBar").classList.add("hidden");
    });

    $("clearNotesBtn").addEventListener("click", () => {
      state.notes = [];
      renderNotes();
    });

    // Modals & Guard controls
    $("lockBtn").addEventListener("click", () => {
      if (!state.guardEnabled) {
        state.guardEnabled = true;
        localStorage.setItem("skyjet_guard_enabled", "true");
      }
      state.guardState = "locked";
      updateGuardUI();
      speak("SkyJet заблокирован. Для запуска скажите Старт SkyJet.");
    });

    $("settingsBtn").addEventListener("click", () => {
      loadVoices();
      renderContacts();
      loadBrainPanel();
      $("codewordInput").value = state.codeword;
      $("guardToggle").checked = state.guardEnabled;
      $("apiKeyInput").value = state.apiKey;
      $("autoOpenToggle").checked = state.autoOpen;
      $("ttsToggle").checked = state.tts;
      if ($("shortcutSendToggle")) $("shortcutSendToggle").checked = state.shortcutSend;
      $("settingsModal").classList.remove("hidden");
    });

    $("addContactBtn").addEventListener("click", () => {
      const name = $("contactName").value.trim();
      const phone = $("contactPhone").value.trim();
      const telegram = $("contactTg").value.trim().replace(/^@/, "");
      if (!name || (!phone && !telegram)) return;
      state.contacts.push({ name, phone, telegram });
      localStorage.setItem("skyjet_contacts", JSON.stringify(state.contacts));
      $("contactName").value = "";
      $("contactPhone").value = "";
      $("contactTg").value = "";
      renderContacts();
    });

    document.querySelectorAll("[data-codeword]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("codewordInput").value = btn.dataset.codeword;
      });
    });

    $("testVoiceBtn").addEventListener("click", () => {
      state.voiceURI = $("voiceSelect").value;
      speak("Назовите кодовое слово. SkyJet готов к работе.");
    });

    $("macrosBtn").addEventListener("click", () => {
      $("settingsModal").classList.add("hidden");
      loadHabits();
      loadMacros();
      $("macrosModal").classList.remove("hidden");
    });

    if ($("shortcutsBtn")) {
      $("shortcutsBtn").addEventListener("click", () => {
        $("shortcutsModal").classList.remove("hidden");
      });
    }

    document.querySelectorAll("[data-close]").forEach((btn) => {
      btn.addEventListener("click", () => $(btn.dataset.close).classList.add("hidden"));
    });

    $("saveSettingsBtn").addEventListener("click", () => {
      state.codeword = ($("codewordInput").value || "комета").trim().toLowerCase();
      state.guardEnabled = $("guardToggle").checked;
      state.voiceURI = $("voiceSelect").value || state.voiceURI;
      state.apiKey = $("apiKeyInput").value.trim();
      state.autoOpen = $("autoOpenToggle").checked;
      state.tts = $("ttsToggle").checked;
      if ($("shortcutSendToggle")) state.shortcutSend = $("shortcutSendToggle").checked;
      localStorage.setItem("skyjet_codeword", state.codeword);
      localStorage.setItem("skyjet_guard_enabled", String(state.guardEnabled));
      localStorage.setItem("skyjet_voice_uri", state.voiceURI);
      localStorage.setItem("skyjet_api_key", state.apiKey);
      localStorage.setItem("skyjet_auto_open", String(state.autoOpen));
      localStorage.setItem("skyjet_tts", String(state.tts));
      localStorage.setItem("skyjet_shortcut_send", String(state.shortcutSend));
      if (!state.guardEnabled) state.guardState = "unlocked";
      updateGuardUI();
      $("settingsModal").classList.add("hidden");
      $("statusPill").textContent = "Настройки сохранены";
    });

    $("newMacroForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = $("macroName").value.trim();
      const trigger = $("macroTrigger").value.trim();
      const url = $("macroUrl").value.trim();
      if (!name || !trigger || !url) return;
      await fetch("/api/macros", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name,
          trigger,
          actions: [{ type: "open_url", url, label: `Открыть ${name}` }],
        }),
      });
      $("macroName").value = "";
      $("macroTrigger").value = "";
      $("macroUrl").value = "";
      loadMacros();
    });
  }

  function handleAutoWakeParam() {
    const params = new URLSearchParams(window.location.search);
    const wake = params.get("wake");
    if (wake === "listen") {
      state.guardState = "unlocked";
      updateGuardUI();
      $("liveTranscript").textContent = "Готово! Нажми на сферу для следующей команды.";
      return;
    }
    if (wake === "1" && state.guardEnabled) {
      state.guardState = "awaiting_codeword";
      updateGuardUI();
      $("liveTranscript").textContent = "Назовите кодовое слово...";
      speak("Назовите кодовое слово.", () => {
        if (!state.listening) startListening();
      });
    }
  }

  initServiceWorker();
  if ("speechSynthesis" in window) {
    loadVoices();
    window.speechSynthesis.onvoiceschanged = loadVoices;
  }
  renderNotes();
  updateGuardUI();
  bindEvents();
  loadMacros();
  loadHabits();
  setTimeout(handleAutoWakeParam, 350);
})();
