/**
 * Event-driven Voice Announcer for Octop Mission Control.
 *
 * Features:
 * - User-gesture audio unlock to satisfy browser autoplay policy.
 * - Priority queue (P0 preempts / alerts, P1 ordered, P2 optional).
 * - Coalescing buffer for bursts of P1/P2 events within a configurable window.
 * - Dual-engine playback: Octop /api/voice/tts (primary) + Web Speech API fallback.
 */

export class VoiceAnnouncer {
  constructor({ getToken, synthesizeTts, onStateChange, onError }) {
    this.getToken = getToken;
    this.synthesizeTts = synthesizeTts || null;
    this.onStateChange = onStateChange || (() => {});
    this.onError = onError || (() => {});

    this.unlocked = false;
    this.muted = true; // Starts muted until user clicks "开启播报" to satisfy autoplay policy
    this.speaking = false;
    this.currentText = "";

    this._queue = [];
    this._burstBuffer = [];
    this._burstTimer = null;
    this._audio = null;
    this._audioCtx = null;
    this._abortCtrl = null;
  }

  unlockAndEnable({ silent = false } = {}) {
    this.muted = false;
    this.unlocked = true;
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (AudioCtx) {
        if (!this._audioCtx) this._audioCtx = new AudioCtx();
        if (this._audioCtx.state === "suspended") {
          void this._audioCtx.resume();
        }
      }
      if (!silent) {
        // Play a tiny chime to confirm unlock
        this._playTone(660, 0.06);
      }
    } catch {
      /* ignore unlock errors */
    }
    this._emitState();
    this._pump();
  }

  /** Restore a persisted "enabled" state across reloads and unlock audio on first gesture. */
  enablePersisted() {
    this.muted = false;
    this._emitState();
    if (!this.unlocked && !this._gestureHooked) {
      this._gestureHooked = true;
      const onGesture = () => {
        this._gestureHooked = false;
        window.removeEventListener("pointerdown", onGesture, true);
        window.removeEventListener("keydown", onGesture, true);
        if (!this.muted) {
          this.unlockAndEnable({ silent: true });
        }
      };
      window.addEventListener("pointerdown", onGesture, true);
      window.addEventListener("keydown", onGesture, true);
    }
  }

  mute() {
    this.muted = true;
    this.stopCurrent();
    this._queue = [];
    this._clearBurst();
    this._emitState();
  }

  toggle() {
    if (this.muted) {
      this.unlockAndEnable();
    } else {
      this.mute();
    }
    return !this.muted;
  }

  stopCurrent() {
    if (this._abortCtrl) {
      try { this._abortCtrl.abort(); } catch { /* ignore */ }
      this._abortCtrl = null;
    }
    if (this._audio) {
      try {
        this._audio.pause();
        this._audio.src = "";
      } catch { /* ignore */ }
      this._audio = null;
    }
    if ("speechSynthesis" in window) {
      try { window.speechSynthesis.cancel(); } catch { /* ignore */ }
    }
    this.speaking = false;
    this.currentText = "";
    this._emitState();
  }

  enqueue(announcement, { force = false } = {}) {
    if (!announcement || !announcement.text) return;
    if (this.muted && !force) return;
    if (force && this.muted) {
      this.unlockAndEnable();
    }

    const priority = announcement.priority || "P1";
    const coalesceMs = Number(announcement.coalesce_window_ms ?? 4000);

    // P0 urgent events bypass coalescing and jump to front of queue
    if (priority === "P0" || force || coalesceMs <= 0) {
      if (priority === "P0") {
        this._playTone(880, 0.12);
        this._queue.unshift(announcement);
      } else {
        this._queue.push(announcement);
      }
      this._pump();
      return;
    }

    // Coalesce burst P1/P2 announcements within window
    this._burstBuffer.push(announcement);
    if (!this._burstTimer) {
      this._burstTimer = window.setTimeout(() => this._flushBurst(), coalesceMs);
    }
  }

  _clearBurst() {
    if (this._burstTimer) {
      clearTimeout(this._burstTimer);
      this._burstTimer = null;
    }
    this._burstBuffer = [];
  }

  _flushBurst() {
    this._burstTimer = null;
    const batch = this._burstBuffer.splice(0);
    if (!batch.length) return;
    if (batch.length === 1) {
      this._queue.push(batch[0]);
    } else {
      const first = batch[0];
      const merged = {
        ...first,
        text: `${first.text} 另外还有 ${batch.length - 1} 条最新动态，请在看板查看。`,
      };
      this._queue.push(merged);
    }
    this._pump();
  }

  async _pump() {
    if (this.speaking || this.muted || this._queue.length === 0) return;
    const next = this._queue.shift();
    if (!next) return;

    this.speaking = true;
    this.currentText = next.text;
    this._emitState();

    const engine = next.engine || "auto";
    try {
      if (engine === "browser") {
        await this._speakBrowser(next);
      } else if (engine === "octop_tts") {
        await this._speakOctopTts(next);
      } else {
        try {
          await this._speakOctopTts(next);
        } catch {
          await this._speakBrowser(next);
        }
      }
    } catch (err) {
      this.onError(`语音播报失败：${err?.message || err}`);
    } finally {
      this.speaking = false;
      this.currentText = "";
      this._emitState();
      if (this._queue.length > 0 && !this.muted) {
        window.setTimeout(() => this._pump(), 180);
      }
    }
  }

  async _speakOctopTts(item) {
    const ctrl = new AbortController();
    this._abortCtrl = ctrl;

    const payload = {
      text: item.text,
      speed: Number(item.speed || 1.0),
    };
    if (item.voice_id) payload.voice_id = item.voice_id;

    let url = "";
    let shouldRevoke = false;
    if (typeof this.synthesizeTts === "function") {
      const result = await this.synthesizeTts(payload, ctrl.signal);
      if (ctrl.signal.aborted) return;
      url = result?.url || "";
      shouldRevoke = Boolean(result?.revoke);
    } else {
      const token = this.getToken();
      const res = await fetch("/api/voice/tts", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify(payload),
        signal: ctrl.signal,
      });

      if (!res.ok) {
        throw new Error(`TTS HTTP ${res.status}`);
      }

      const blob = await res.blob();
      if (!blob || blob.size === 0) {
        throw new Error("empty TTS audio");
      }
      url = URL.createObjectURL(blob);
      shouldRevoke = true;
    }

    if (!url) {
      throw new Error("empty TTS audio");
    }

    const audio = new Audio(url);
    this._audio = audio;

    await new Promise((resolve, reject) => {
      const cleanup = () => {
        if (shouldRevoke) {
          URL.revokeObjectURL(url);
        }
      };
      audio.onended = () => {
        cleanup();
        resolve();
      };
      audio.onerror = () => {
        cleanup();
        reject(new Error("audio playback error"));
      };
      audio.play().catch((err) => {
        cleanup();
        reject(err);
      });
    });
  }

  _speakBrowser(item) {
    return new Promise((resolve, reject) => {
      if (!("speechSynthesis" in window)) {
        reject(new Error("浏览器不支持 Web Speech API"));
        return;
      }
      const utter = new SpeechSynthesisUtterance(item.text);
      utter.lang = "zh-CN";
      utter.rate = Math.max(0.5, Math.min(2.0, Number(item.speed || 1.0)));

      const voices = window.speechSynthesis.getVoices();
      const zhVoice =
        voices.find((v) => v.lang.toLowerCase().startsWith("zh")) ||
        voices[0];
      if (zhVoice) utter.voice = zhVoice;

      utter.onend = () => resolve();
      utter.onerror = (e) => reject(new Error(e.error || "speechSynthesis error"));
      window.speechSynthesis.speak(utter);
    });
  }

  _playTone(freq, durationSec) {
    try {
      if (!this._audioCtx) return;
      const osc = this._audioCtx.createOscillator();
      const gain = this._audioCtx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      gain.gain.value = 0.05;
      osc.connect(gain);
      gain.connect(this._audioCtx.destination);
      osc.start();
      osc.stop(this._audioCtx.currentTime + durationSec);
    } catch {
      /* ignore tone failures */
    }
  }

  _emitState() {
    this.onStateChange({
      muted: this.muted,
      speaking: this.speaking,
      currentText: this.currentText,
      queued: this._queue.length,
    });
  }
}
