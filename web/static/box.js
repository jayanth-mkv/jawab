// The Jawab Box sound: chime + "Naya order aaya hai! ..." from the server, one after another.
// Browsers only play sound after a tap on the page, so pages call JawabBox.unlock() on the first tap.
const JawabBox = (() => {
  const queue = [];
  let busy = false, unlocked = false, onState = () => {};

  function unlock() {
    if (unlocked) return;
    unlocked = true;
    const a = new Audio("/static/box/chime.wav"); a.volume = 0.001;  // a silent play unlocks audio for this page
    a.play().catch(() => { unlocked = false; });
  }

  function speakFallback(text) {
    return new Promise((done) => {
      try {
        const u = new SpeechSynthesisUtterance(text); u.lang = /[ऀ-ॿ]/.test(text) ? "hi-IN" : "en-IN";
        u.onend = u.onerror = done; speechSynthesis.speak(u);
      } catch { done(); }
    });
  }

  const play = (audio) => new Promise((done) => {
    audio.onended = audio.onerror = () => done(true);
    audio.play().catch(() => done(false));
  });

  // The chime at once (a local file), the voice as soon as the server has it (it starts on the order).
  async function playOne(order) {
    onState("speaking", order);
    const voice = new Audio(`/api/orders/${order.id}/announce?voice=1&code=${encodeURIComponent(Jawab.code())}`);
    voice.preload = "auto";
    const ready = new Promise((ok) => {
      voice.oncanplaythrough = () => ok(true);
      voice.onerror = () => ok(false);
      setTimeout(() => ok(false), 20000);
    });
    await play(new Audio("/static/box/chime.wav"));
    if (await ready) await play(voice);
    else await speakFallback(`${order.kind === "appointment" ? "Naya appointment" : "Naya order"}. ${order.quantity || ""} ${order.item || ""}`);
  }

  async function drain() {
    if (busy) return;
    busy = true;
    while (queue.length) {
      const order = queue.shift();
      await playOne(order);
      onState("idle", order);
      await new Promise((r) => setTimeout(r, 400));
    }
    busy = false;
  }

  return {
    unlock,
    get unlocked() { return unlocked; },
    announce(order) { queue.push(order); drain(); },
    onState(fn) { onState = fn; },
  };
})();
