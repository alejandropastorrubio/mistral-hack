// AudioWorklet from the alonso branch (beta/pcm.js): 100 ms frames of 16 kHz mono PCM.
// AudioContext resamples the media to 16 kHz and supplies a mono input.
class PCM extends AudioWorkletProcessor {
  constructor() { super(); this.frame=new Int16Array(1600); this.used=0; }
  process(inputs) {
    for(const sample of inputs[0][0] || []) {
      this.frame[this.used++]=Math.round(Math.max(-1,Math.min(1,sample))*32767);
      if(this.used===this.frame.length) {
        this.port.postMessage(this.frame.buffer,[this.frame.buffer]);
        this.frame=new Int16Array(1600);
        this.used=0;
      }
    }
    return true;
  }
}
registerProcessor('pcm',PCM);
