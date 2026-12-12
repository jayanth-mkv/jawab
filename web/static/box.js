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

  // Chime and the recorded headline at once (local files); the details (made by the server as soon as the order
  // was saved) right after. If the details can't be had, the headline has already told the owner.
  async function playOne(order) {
    onState("speaking", order);
    const details = new Audio(`/api/orders/${order.id}/announce?voice=1&code=${encodeURIComponent(Jawab.code())}`);
    details.preload = "auto";
    const ready = new Promise((ok) => {
      details.oncanplaythrough = () => ok(true);
      details.onerror = () => ok(false);
      setTimeout(() => ok(false), 15000);
    });
    const lang = /^hi/i.test((Jawab.profile && Jawab.profile.language) || "Hindi") ? "hi" : "en";
    const kind = order.kind === "appointment" ? "appointment" : "order";
    await play(new Audio("/static/box/chime.wav"));
    const said = await play(new Audio(`/static/box/${lang}-${kind}.wav`));
    if (await ready) await play(details);
    else if (!said) await speakFallback(`${kind === "appointment" ? "Naya appointment" : "Naya order"}. ${order.quantity || ""} ${order.item || ""}`);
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
