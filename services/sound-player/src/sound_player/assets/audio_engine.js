(() => {
  const PROFILE_IDS = [
    "monsoon_storm",
    "gathering_storm",
    "ambient_jungle",
    "calm_forest",
    "sunny_canopy",
  ];

  let audioCtx = null;
  let masterGain = null;
  let masterVolume = 0.7;
  let isPlaying = false;
  let soundCatalog = { loops: {}, triggers: {} };
  let latestWeights = { ambient_jungle: 1.0 };
  const loopNodes = {};
  const triggerBuffers = {};
  const activeTriggerCategories = new Set();

  function setMasterVolume(val) {
    const parsed = Number(val);
    if (Number.isNaN(parsed)) return;
    masterVolume = Math.max(0, Math.min(1, parsed));
    if (masterGain && audioCtx) {
      masterGain.gain.setTargetAtTime(masterVolume, audioCtx.currentTime, 0.02);
    }
  }

  window.jungleAudio = { setVolume: setMasterVolume };

  function setStatus(text, isLive) {
    const pill = document.getElementById("audio-status");
    if (!pill) return;
    pill.textContent = text;
    pill.classList.toggle("live", Boolean(isLive));
  }

  function applyBlendWeights(weights) {
    if (!weights) return;
    latestWeights = weights;
    if (!audioCtx || !isPlaying) return;
    const now = audioCtx.currentTime;
    for (const id of PROFILE_IDS) {
      const entry = loopNodes[id];
      if (!entry) continue;
      const target = Math.max(0, Math.min(1, Number(weights[id] || 0)));
      if (entry.lastTarget !== undefined && Math.abs(target - entry.lastTarget) < 0.0001) {
        continue;
      }
      entry.lastTarget = target;
      if (typeof entry.gain.gain.cancelAndHoldAtTime === "function") {
        entry.gain.gain.cancelAndHoldAtTime(now);
      } else {
        entry.gain.gain.cancelScheduledValues(now);
      }
      entry.gain.gain.setTargetAtTime(target, now, 0.35);
    }
  }

  async function loadAudioBuffer(url) {
    const resp = await fetch(encodeURI(url));
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.arrayBuffer();
    return await audioCtx.decodeAudioData(data);
  }

  async function startLoopTrack(profileId) {
    const url = soundCatalog.loops && soundCatalog.loops[profileId];
    if (!url) {
      console.warn(`No loop audio file found for ${profileId}`);
      return;
    }

    try {
      const buffer = await loadAudioBuffer(url);
      const trackGain = audioCtx.createGain();
      trackGain.gain.value = 0;
      trackGain.connect(masterGain);

      const source = audioCtx.createBufferSource();
      source.buffer = buffer;
      source.loop = true;
      source.connect(trackGain);
      source.start();
      loopNodes[profileId] = { source, gain: trackGain, lastTarget: 0 };
    } catch (err) {
      console.warn(`Failed to load loop ${profileId} from ${url}:`, err);
    }
  }

  function getTriggerCategory(event) {
    if (event.polarity === "positive" || event.polarity === "negative") {
      return event.polarity;
    }
    const soundId = String(event.sound_id || "");
    if (soundId.startsWith("positive/")) return "positive";
    if (soundId.startsWith("negative/")) return "negative";
    return soundId || "trigger";
  }

  async function playTriggerSound(event) {
    if (!audioCtx || !isPlaying) return;
    const soundId = event.sound_id;
    const volume = Math.max(0, Math.min(1, Number(event.volume ?? 0.9)));
    const url = soundCatalog.triggers && soundCatalog.triggers[soundId];

    if (!url) {
      console.warn(`No trigger audio file found for ${soundId}`);
      return;
    }

    const category = getTriggerCategory(event);
    if (activeTriggerCategories.has(category)) {
      return;
    }
    activeTriggerCategories.add(category);

    try {
      if (!triggerBuffers[soundId]) {
        triggerBuffers[soundId] = await loadAudioBuffer(url);
      }
      if (!audioCtx || !isPlaying) {
        activeTriggerCategories.delete(category);
        return;
      }
      const source = audioCtx.createBufferSource();
      source.buffer = triggerBuffers[soundId];
      const gain = audioCtx.createGain();
      gain.gain.value = volume;
      source.connect(gain);
      gain.connect(masterGain);
      source.onended = () => {
        activeTriggerCategories.delete(category);
      };
      source.start();
    } catch (err) {
      activeTriggerCategories.delete(category);
      console.warn(`Failed to play trigger ${soundId} from ${url}:`, err);
    }
  }

  async function startAudio() {
    const AudioContextCtor = window.AudioContext || window.webkitAudioContext;
    audioCtx = new AudioContextCtor();
    masterGain = audioCtx.createGain();
    masterGain.gain.value = masterVolume;
    masterGain.connect(audioCtx.destination);

    try {
      const resp = await fetch("/sounds");
      if (resp.ok) soundCatalog = await resp.json();
    } catch (err) {
      console.warn("Could not fetch /sounds catalog:", err);
    }

    for (const id of PROFILE_IDS) {
      await startLoopTrack(id);
    }
    isPlaying = true;
    applyBlendWeights(latestWeights);
    setStatus("Audio Live", true);
  }

  async function stopAudio() {
    isPlaying = false;
    activeTriggerCategories.clear();
    for (const id of Object.keys(loopNodes)) {
      try {
        loopNodes[id].source.stop();
      } catch (_) {}
      delete loopNodes[id];
    }
    if (audioCtx) {
      await audioCtx.close();
      audioCtx = null;
    }
    setStatus("Audio Off", false);
  }

  document.addEventListener("click", async (ev) => {
    const btn = ev.target && ev.target.closest("#audio-toggle-btn");
    if (!btn) return;
    if (!isPlaying) {
      await startAudio();
      btn.textContent = "Mute Audio";
      btn.classList.add("active");
    } else {
      await stopAudio();
      btn.textContent = "Start Audio";
      btn.classList.remove("active");
    }
  });

  function connectSSE() {
    const es = new EventSource("/events");
    es.addEventListener("snapshot", (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data.sounds) soundCatalog = data.sounds;
        if (data.blend_weights) applyBlendWeights(data.blend_weights);
      } catch (err) {
        console.warn("Invalid SSE snapshot:", err);
      }
    });
    es.addEventListener("signal", (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data.blend_weights) applyBlendWeights(data.blend_weights);
      } catch (err) {
        console.warn("Invalid SSE signal:", err);
      }
    });
    es.addEventListener("trigger", (ev) => {
      try {
        const data = JSON.parse(ev.data);
        playTriggerSound(data);
      } catch (err) {
        console.warn("Invalid SSE trigger:", err);
      }
    });
    es.onerror = () => {
      es.close();
      setTimeout(connectSSE, 3000);
    };
  }

  connectSSE();
})();
