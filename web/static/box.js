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

  function playOne(order) {
    return new Promise((done) => {
      const url = `/api/orders/${order.id}/announce?code=${encodeURIComponent(Jawab.code())}`;
      const audio = new Audio(url);
      audio.onplaying = () => onState("speaking", order);
      audio.onended = () => done();
      audio.onerror = async () => {  // no voice: the chime and the browser's own voice
        onState("speaking", order);
        const chime = new Audio("/static/box/chime.wav");
        await chime.play().catch(() => {});
        await new Promise((r) => setTimeout(r, 1100));
        await speakFallback(`New ${order.kind || "order"}. ${order.quantity || ""} ${order.item || ""}`);
        done();
      };
      audio.play().catch(() => audio.onerror());
    });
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
