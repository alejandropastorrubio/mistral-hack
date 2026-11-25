// Microphone capture at the device's own rate, averaged down to 16 kHz mono PCM, in 100 ms frames.
class MicPCM extends AudioWorkletProcessor {
  constructor() { super(); this.ratio = sampleRate / 16000; this.pos = 0; this.acc = 0; this.n = 0; this.frame = new Int16Array(1600); this.used = 0; }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      this.acc += ch[i]; this.n++; this.pos += 1;
      if (this.pos >= this.ratio) {
        this.pos -= this.ratio;
        const v = this.acc / this.n; this.acc = 0; this.n = 0;
        this.frame[this.used++] = Math.round(Math.max(-1, Math.min(1, v)) * 32767);
        if (this.used === this.frame.length) { this.port.postMessage(this.frame.buffer, [this.frame.buffer]); this.frame = new Int16Array(1600); this.used = 0; }
      }
    }
    return true;
  }
}
registerProcessor("mic-pcm", MicPCM);
