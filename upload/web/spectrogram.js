/* Draws a recording as a spectrogram in Batear's colours. Everything happens in the browser. */
const spectrogram = (() => {
  const N = 1024, H = 192, stops = [[6, 17, 20], [10, 48, 58], [38, 122, 146], [98, 194, 222], [238, 250, 250]];
  const palette = Array.from({length: 256}, (_, i) => {
    const x = i / 255 * 4, k = Math.min(3, x | 0);
    return stops[k].map((c, j) => c + (stops[k + 1][j] - c) * (x - k));
  });
  const win = Float32Array.from({length: N}, (_, i) => .5 - .5 * Math.cos(2 * Math.PI * i / N));
  function fft(re, im) {
    for (let i = 1, j = 0; i < N; i++) {
      let b = N >> 1;
      for (; j & b; b >>= 1) j ^= b;
      j ^= b;
      if (i < j) { const t = re[i]; re[i] = re[j]; re[j] = t; }
    }
    for (let n = 2; n <= N; n <<= 1) {
      const a = -2 * Math.PI / n, h = n >> 1;
      for (let k = 0; k < h; k++) {
        const c = Math.cos(a * k), s = Math.sin(a * k);
        for (let i = k; i < N; i += n) {
          const x = re[i + h] * c - im[i + h] * s, y = re[i + h] * s + im[i + h] * c;
          re[i + h] = re[i] - x; im[i + h] = im[i] - y; re[i] += x; im[i] += y;
        }
      }
    }
  }
  const median = a => Float32Array.from(a).sort()[a.length >> 1];
  /* bytes: ArrayBuffer of an audio file. Resolves to the length in seconds. */
  return async (canvas, bytes) => {
    const audio = await new OfflineAudioContext(1, 1, 16000).decodeAudioData(bytes);
    const x = audio.getChannelData(0), W = 900, step = Math.max(1, (x.length - N) / (W - 1)), db = [];
    if (x.length < N) throw Error('too short');
    for (let c = 0; c < W; c++) {
      const re = new Float32Array(N), im = new Float32Array(N), at = Math.floor(c * step);
      for (let i = 0; i < N; i++) re[i] = (x[at + i] || 0) * win[i];
      fft(re, im);
      db.push(Float32Array.from({length: H}, (_, r) => 10 * Math.log10(re[r * 2 + 1] ** 2 + im[r * 2 + 1] ** 2 + re[r * 2 + 2] ** 2 + im[r * 2 + 2] ** 2 + 1e-9)));
      if (c % 150 === 149) await new Promise(r => setTimeout(r));
    }
    /* Steady background is taken away per frequency, over neighbouring rows, so that lines stand out. */
    const row = Array.from({length: H}, (_, r) => median(db.map(d => d[r])));
    const base = row.map((_, r) => median(row.slice(Math.max(0, r - 12), r + 13)));
    canvas.width = W; canvas.height = H;
    const g = canvas.getContext('2d'), out = g.createImageData(W, H);
    for (let c = 0; c < W; c++) for (let r = 0; r < H; r++) {
      const p = palette[Math.max(0, Math.min(255, (db[c][r] - base[r] - 1) * 10)) | 0], o = 4 * ((H - 1 - r) * W + c);
      out.data[o] = p[0]; out.data[o + 1] = p[1]; out.data[o + 2] = p[2]; out.data[o + 3] = 255;
    }
    g.putImageData(out, 0, 0);
    return audio.duration;
  };
})();
