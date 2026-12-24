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
    const engineName = data.engine === "local" ? "⚡ Локально" : data.engine === "gemini" ? "✨ Gemini" : "ℹ️ Инфо";
    const autoBadge = data.auto_promoted ? " · 🧠 В автомате!" : data.habit_count ? ` · ×${data.habit_count}` : "";
    meta.innerHTML = `<span>${engineName}${autoBadge}</span><span>${data.latency_ms ?? 0} ms</span>`;
    card.appendChild(meta);

    feed.prepend(card);
    while (feed.children.length > 12) {
      feed.removeChild(feed.lastChild);
    }
  }

  async function sendCommand(text) {
    const cleaned = (text || "").trim();
    if (!cleaned) return;

    if (!["отмени", "отмена", "повтори", "еще раз", "ещё раз"].includes(cleaned.toLowerCase())) {
      state.lastCommand = cleaned;
    }

    $("liveTranscript").textContent = `«${cleaned}»`;
    $("statusPill").textContent = "Выполняю...";
    const t0 = performance.now();

    try {
      const res = await fetch("/api/command", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: cleaned,
          platform: "ios",
          apiKey: state.apiKey,
          guardEnabled: state.guardEnabled,
          guardState: state.guardState,
          codeword: state.codeword,
          contacts: state.contacts,
          history: state.history.slice(-6),
        }),
      });
      const data = await res.json();
      const totalMs = Math.round(performance.now() - t0);

      if (data.guard_state) {
        state.guardState = data.guard_state;
      }
      if (data.pending_command) {
        state.pendingCommand = data.pending_command;
      }

      state.history.push({ role: "user", text: cleaned });
      state.history.push({ role: "assistant", text: data.reply || "" });

      const badge = $("speedBadge");
      badge.classList.remove("hidden");
      badge.textContent =
        data.engine === "local"
          ? `⚡ ${data.latency_ms} ms (всего ${totalMs} ms) · Локально`
          : `✨ ${totalMs} ms · Gemini`;

      addFeedCard(cleaned, data);
      updateGuardUI();
      loadHabits();

      // If unlocked and a queued command was spoken with "Старт SkyJet ...", run it right away
      if (data.intent === "unlock_success" && state.pendingCommand) {
        const queued = state.pendingCommand;
        state.pendingCommand = "";
        setTimeout(() => sendCommand(queued), 200);
        return;
      }

      // Speak reply; on iOS Safari, mic requires a direct tap after TTS, so update hint clearly
      const isIOS = /iP(hone|ad|od)/i.test(navigator.userAgent);
      const shouldAutoListenForCodeword = data.guard_state === "awaiting_codeword";
      if (shouldAutoListenForCodeword) {
        $("liveTranscript").textContent = isIOS
          ? "Нажми на оранжевую сферу и скажи кодовое слово."
          : "Слушаю кодовое слово...";
      }
      speak(data.reply, () => {
        if (shouldAutoListenForCodeword && !state.listening && !isIOS) {
          startListening();
        }
      });

      if (!data.needs_confirmation && Array.isArray(data.actions)) {
        for (const act of data.actions) {
          if (act.optional) continue;
          if ((act.type === "open_url" || act.type === "run_shortcut") && !state.autoOpen) continue;
          executeAction(act);
        }
      }
    } catch (err) {
      $("statusPill").textContent = "Нет связи с сервером";
      addFeedCard(cleaned, {
        engine: "error",
        reply: "Не удалось связаться с сервером SkyJet.",
        latency_ms: 0,
        actions: [],
      });
    }
  }

  function setListeningUI(active) {
    state.listening = active;
    const orb = $("voiceOrb");
    orb.classList.toggle("listening", active);
    if (active) {
      $("orbIcon").textContent = "🌊";
      $("orbLabel").textContent =
        state.guardState === "awaiting_codeword" ? "Назовите слово..." : "Слушаю...";
      $("statusPill").textContent =
        state.guardState === "awaiting_codeword" ? "Жду кодовое слово..." : "Слушаю тебя...";
    } else {
      updateGuardUI();
    }
  }

  let silenceTimer = null;
  let activeHeardText = "";

  function startListening() {
    if (!SpeechRecognition) {
      $("liveTranscript").textContent =
        "Голосовой ввод в этом браузере недоступен — открой в Safari на iPhone или введи команду текстом ниже.";
      return;
    }

    // Stop TTS first so iOS releases the speaker audio route
    if ("speechSynthesis" in window) {
      try { window.speechSynthesis.cancel(); } catch (_) {}
    }

    // Detach any previous recognition instance cleanly so its late events can NEVER interfere
    if (recognition) {
      const old = recognition;
      recognition = null;
      try { old.onstart = old.onresult = old.onerror = old.onend = null; old.abort(); } catch (_) {}
    }
    clearTimeout(silenceTimer);
    activeHeardText = "";

    const rec = new SpeechRecognition();
    recognition = rec;
    rec.lang = "ru-RU";
    rec.interimResults = true;
    rec.continuous = false;
    rec.maxAlternatives = 3;

    let dispatched = false;

    const commitSpeech = (overrideText) => {
      if (dispatched) return;
      const heard = (overrideText || activeHeardText || "").trim();
      if (heard) {
        dispatched = true;
        clearTimeout(silenceTimer);
        activeHeardText = "";
        sendCommand(heard);
      }
    };

    rec.onstart = () => {
      if (recognition !== rec) return;
      setListeningUI(true);
      $("liveTranscript").textContent =
        state.guardState === "awaiting_codeword"
          ? "🎙️ Говорите кодовое слово..."
          : "🎙️ Слушаю...";
    };

    rec.onaudiostart = () => {
      if (recognition !== rec) return;
      $("statusPill").textContent =
        state.guardState === "awaiting_codeword"
          ? "Микрофон активен · жду слово"
          : "Микрофон активен · говорите";
    };

    rec.onspeechstart = () => {
      if (recognition !== rec) return;
      $("statusPill").textContent = "Слышу голос...";
    };

    rec.onresult = (event) => {
      if (recognition !== rec) return;
      // Read from index 0..length (immune to iOS Safari event.resultIndex quirks)
      let transcript = "";
      const allAlts = [];
      for (let idx = 0; idx < event.results.length; idx++) {
        const res = event.results[idx];
        if (res && res[0] && res[0].transcript) {
          transcript += res[0].transcript + " ";
        }
        for (let a = 0; a < res.length; a++) {
          if (res[a] && res[a].transcript) allAlts.push(res[a].transcript.toLowerCase());
        }
      }
      transcript = transcript.trim();
      if (transcript) {
        activeHeardText = transcript;
        $("liveTranscript").textContent = transcript;
      }

      // Fast-path: if awaiting codeword, check ALL recognition alternatives (including iOS slips like "ко мне это")
      if (state.guardState === "awaiting_codeword" && allAlts.length) {
        const secret = (state.codeword || "комета").toLowerCase();
        const stem = secret.length >= 5 ? secret.slice(0, -1) : secret;
        const extraAliases = secret === "комета" ? ["ко мне это", "ко мне", "камета", "коммент"] : [];
        const matched = allAlts.find(
          (alt) =>
            alt.includes(secret) ||
            (stem.length >= 4 && alt.includes(stem)) ||
            extraAliases.some((a) => alt.includes(a))
        );
        if (matched) {
          try { rec.stop(); } catch (_) {}
          commitSpeech(matched);
          return;
        }
      }

      // Auto-finish after 1.1s of silence so iOS Safari responds fast
      clearTimeout(silenceTimer);
      silenceTimer = setTimeout(() => {
        if (recognition === rec) {
          try { rec.stop(); } catch (_) {}
        }
      }, 1100);
    };

    rec.onerror = (e) => {
      if (recognition !== rec) return;
      clearTimeout(silenceTimer);
      const code = e && e.error ? e.error : "unknown";
      recognition = null;
      setListeningUI(false);
      if (code === "not-allowed" || code === "service-not-allowed") {
        $("liveTranscript").textContent = "Нет доступа к микрофону. Разреши микрофон в Safari (Aa → Настройки веб-сайта).";
      } else if (code === "no-speech") {
        $("liveTranscript").textContent = "Тишина — нажми на сферу и скажи чуть громче.";
      } else if (code !== "aborted") {
        $("liveTranscript").textContent = `Ошибка микрофона (${code}) — нажми на сферу ещё раз.`;
      }
    };

    rec.onend = () => {
      if (recognition !== rec) return;
      clearTimeout(silenceTimer);
      recognition = null;
      setListeningUI(false);
      commitSpeech();
      if (state.handsFree && !dispatched) {
        setTimeout(() => {
          if (state.handsFree && !state.listening) startListening();
        }, 700);
      }
    };

    try {
      rec.start();
    } catch (err) {
      recognition = null;
      setListeningUI(false);
      $("liveTranscript").textContent = "Нажми на сферу ещё раз, чтобы включить микрофон.";
    }
  }

  function stopListening() {
    clearTimeout(silenceTimer);
    const pending = activeHeardText.trim();
    if (recognition) {
      const cur = recognition;
      recognition = null;
      try { cur.onstart = cur.onresult = cur.onerror = cur.onend = null; cur.stop(); } catch (_) {}
    }
    setListeningUI(false);
    if (pending) {
      activeHeardText = "";
      sendCommand(pending);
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
      $("codewordInput").value = state.codeword;
      $("guardToggle").checked = state.guardEnabled;
      $("apiKeyInput").value = state.apiKey;
      $("autoOpenToggle").checked = state.autoOpen;
      $("ttsToggle").checked = state.tts;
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
      localStorage.setItem("skyjet_codeword", state.codeword);
      localStorage.setItem("skyjet_guard_enabled", String(state.guardEnabled));
      localStorage.setItem("skyjet_voice_uri", state.voiceURI);
      localStorage.setItem("skyjet_api_key", state.apiKey);
      localStorage.setItem("skyjet_auto_open", String(state.autoOpen));
      localStorage.setItem("skyjet_tts", String(state.tts));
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
    if (params.get("wake") === "1" && state.guardEnabled) {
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
