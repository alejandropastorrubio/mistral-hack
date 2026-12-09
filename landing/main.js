/* Marx landing page: the opening scene and the demo player. No dependencies. */
(() => {
  "use strict";

  const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const clamp01 = (x) => (x < 0 ? 0 : x > 1 ? 1 : x);
  const ease = (x) => { x = clamp01(x); return x * x * (3 - 2 * x); };
  const ramp = (p, a, b) => clamp01((p - a) / (b - a));
  const lerp = (a, b, t) => a + (b - a) * t;

  /* ---- The scene -----------------------------------------------------------------------------
     One set of lines ("strands") drawn on a canvas, in three arrangements:
       waves       speech, as a field of slowly moving ridgelines
       transcript  the same lines laid out as lines of text, grouped by speaker
       tree        the same lines bundled into a trunk that splits by topic, then by argument
     Scrolling through the scene moves every strand from one arrangement to the next. A band of
     colour travels through the strands with time and with scroll. */
  const scene = document.querySelector(".scene");
  const stage = scene?.querySelector(".stage");
  const canvas = stage?.querySelector(".strands");
  const ctx = canvas?.getContext("2d");

  if (ctx) {
    const POINTS = 84;            // samples along each strand
    const INK = [18, 24, 32];
    const GREEN = [29, 92, 69];
    const turnEls = [...stage.querySelectorAll(".turn")];
    const topicEls = [...stage.querySelectorAll(".node.topic")];
    const leafEls = [...stage.querySelectorAll(".node.leaf")];
    const rootEl = stage.querySelector(".node.root");
    const stepEls = [...stage.querySelectorAll(".step")];
    const stepsEl = stage.querySelector(".steps");

    let W = 0, H = 0, n = 0, narrow = false;
    let transcript = [], tree = [], dots = [];

    const rand = (i) => { const x = Math.sin(i * 127.1 + 311.7) * 43758.5453; return x - Math.floor(x); };
    const place = (el, x, y, width) => {
      el.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
      if (width) el.style.width = `${Math.round(width)}px`;
    };

    /* Share `total` among parts in proportion to `weights`, every part getting at least one. */
    function share(total, weights) {
      const sum = weights.reduce((a, b) => a + b, 0);
      const out = weights.map((w) => Math.max(1, Math.floor(total * w / sum)));
      let left = total - out.reduce((a, b) => a + b, 0);
      for (let i = 0; left > 0; i = (i + 1) % out.length, left--) out[i]++;
      return out;
    }

    /* A polyline with rounded corners, as points evenly spaced along its length. */
    function roundedPath(v, radius, count) {
      const pts = [v[0]];
      for (let k = 1; k < v.length - 1; k++) {
        const [px, py] = v[k - 1], [cx, cy] = v[k], [nx, ny] = v[k + 1];
        const d1 = Math.hypot(cx - px, cy - py), d2 = Math.hypot(nx - cx, ny - cy);
        if (d1 < .5 || d2 < .5) continue;
        const r = Math.min(radius, d1 / 2, d2 / 2);
        const ax = cx + (px - cx) / d1 * r, ay = cy + (py - cy) / d1 * r;
        const bx = cx + (nx - cx) / d2 * r, by = cy + (ny - cy) / d2 * r;
        for (let s = 0; s <= 8; s++) {
          const t = s / 8, u = 1 - t;
          pts.push([u * u * ax + 2 * u * t * cx + t * t * bx, u * u * ay + 2 * u * t * cy + t * t * by]);
        }
      }
      pts.push(v[v.length - 1]);
      const len = [0];
      for (let k = 1; k < pts.length; k++) len.push(len[k - 1] + Math.hypot(pts[k][0] - pts[k - 1][0], pts[k][1] - pts[k - 1][1]));
      const out = new Float32Array(count * 2);
      let seg = 1;
      for (let k = 0; k < count; k++) {
        const target = len[len.length - 1] * k / (count - 1);
        while (seg < len.length - 1 && len[seg] < target) seg++;
        const span = len[seg] - len[seg - 1] || 1, t = (target - len[seg - 1]) / span;
        out[k * 2] = lerp(pts[seg - 1][0], pts[seg][0], t);
        out[k * 2 + 1] = lerp(pts[seg - 1][1], pts[seg][1], t);
      }
      return out;
    }

    function build() {
      const box = stage.getBoundingClientRect();
      W = box.width; H = box.height;
      const dpr = Math.min(devicePixelRatio || 1, 2);
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      narrow = W < 1000;
      n = narrow ? 18 : 28;
      const gutter = parseFloat(getComputedStyle(stage).paddingLeft) || 18;
      const captionBottom = narrow ? stepsEl.offsetTop + stepsEl.offsetHeight : 0;

      /* -- transcript: straight lines of text, in paragraphs, one per speaker turn -- */
      const perTurn = share(n, turnEls.map((el) => +el.dataset.lines || 1));
      const x0 = narrow ? gutter : W * .44;
      const x1 = W - gutter;
      const top = narrow ? captionBottom + 26 : H * .14;
      const bottom = narrow ? H - 22 : H * .9;
      const HEAD = 24, GAP = narrow ? 10 : 16;
      const fixed = turnEls.length * HEAD + (turnEls.length - 1) * GAP;
      const row = Math.max(5, Math.min(narrow ? 13 : 15, (bottom - top - fixed) / n));
      let y = (top + bottom) / 2 - (fixed + n * row) / 2;
      transcript = [];
      let s = 0;
      turnEls.forEach((el, t) => {
        place(el, x0, y - 2);
        y += HEAD;
        for (let j = 0; j < perTurn[t]; j++, s++) {
          const last = j === perTurn[t] - 1 && perTurn[t] > 1;
          const length = (x1 - x0) * (last ? .28 + .4 * rand(s) : .84 + .16 * rand(s));
          const pts = new Float32Array(POINTS * 2);
          for (let k = 0; k < POINTS; k++) { pts[k * 2] = x0 + length * k / (POINTS - 1); pts[k * 2 + 1] = y; }
          transcript.push(pts);
          y += row;
        }
        y += GAP;
      });

      /* -- tree: strands bundled into a trunk that splits by topic, then by argument -- */
      const leaves = leafEls.map((el) => ({ el, topic: +el.dataset.topic }));
      const perLeaf = share(n, leaves.map(() => 1));
      const topics = topicEls.map((el, t) => ({ el, leaves: leaves.filter((l) => l.topic === t) }));
      let e = 0;
      leaves.forEach((l, i) => { l.first = e; l.count = perLeaf[i]; e += perLeaf[i]; });
      topics.forEach((t) => { t.first = t.leaves[0].first; t.count = t.leaves.reduce((a, l) => a + l.count, 0); });
      tree = new Array(n);
      dots = [];
      narrow ? buildTreeNarrow(topics, gutter, captionBottom) : buildTreeWide(topics, leaves, gutter);
    }

    /* Wide screens: the tree grows left to right. */
    function buildTreeWide(topics, leaves, gutter) {
      const G = 2;                                   // gap between neighbouring strands
      const xStart = W * .40, xStub = xStart + W * .10, xTopic = xStart + W * .215;
      const xFlat = xTopic + W * .02, xBend = xStart + W * .325, xArg = xStart + W * .345;
      const leafGap = Math.min(132, H * .17), topicGap = leafGap * .22;
      const span = (leaves.length - 1) * leafGap + (topics.length - 1) * topicGap;
      let y = H * .53 - span / 2;
      topics.forEach((t) => { t.leaves.forEach((l) => { l.y = y; y += leafGap; }); y += topicGap; });
      topics.forEach((t) => { t.y = t.leaves.reduce((a, l) => a + l.y * l.count, 0) / t.count; });
      const rootY = topics.reduce((a, t) => a + t.y * t.count, 0) / n;

      // A bend from (xa, ya) to (xb, yb), with the strand held `off` to one side of the centre
      // line along its normal, so the strands of a bundle stay parallel through the curve.
      const bend = (x, xa, ya, xb, yb, off) => {
        const s = (x - xa) / (xb - xa);
        const slope = (yb - ya) * 6 * s * (1 - s) / (xb - xa);
        const k = 1 / Math.sqrt(1 + slope * slope);
        return [x - off * slope * k, lerp(ya, yb, ease(s)) + off * k];
      };

      topics.forEach((t) => {
        const tOnTrunk = rootY + (t.first + (t.count - 1) / 2 - (n - 1) / 2) * G;   // this topic's share of the trunk
        t.leaves.forEach((l) => {
          const lOnTopic = t.y + (l.first - t.first + (l.count - 1) / 2 - (t.count - 1) / 2) * G;
          for (let q = 0; q < l.count; q++) {
            const i = l.first + q;
            const offT = (i - t.first - (t.count - 1) / 2) * G;   // place within the topic's bundle
            const offL = (q - (l.count - 1) / 2) * G;             // place within the argument's bundle
            const pts = new Float32Array(POINTS * 2);
            for (let k = 0; k < POINTS; k++) {
              const x = lerp(xStart, xArg, k / (POINTS - 1));
              const [px, py] = x < xStub ? [x, tOnTrunk + offT]
                : x < xTopic ? bend(x, xStub, tOnTrunk, xTopic, t.y, offT)
                : x < xFlat ? [x, t.y + offT]
                : x < xBend ? bend(x, xFlat, lOnTopic, xBend, l.y, offL)
                : [x, l.y + offL];
              pts[k * 2] = px;
              pts[k * 2 + 1] = py;
            }
            tree[i] = pts;
          }
          dots.push([xArg, l.y]);
          place(l.el, xArg + 16, l.y - 10, W - gutter - xArg - 16);
        });
        // The label sits on the outer side of its branch, where no strand passes.
        const half = t.count * G / 2, above = t.y <= rootY;
        t.el.style.textAlign = "right";
        place(t.el, xFlat - 240, above ? t.y - half - 28 : t.y + half + 9, 240);
      });
      place(rootEl, xStart, rootY - n * G / 2 - 48, xStub - xStart);
    }

    /* Narrow screens: the trunk runs down the left edge and each branch peels off to the right. */
    function buildTreeNarrow(topics, gutter, captionBottom) {
      const G = 1.5, R = 9;
      const top = captionBottom + 22, bottom = H - 16;
      const trunkX = gutter + 1, subX = trunkX + n * G + 13;
      const leafX = subX + n * G + 4;
      const TOPIC = 34, HEADROOM = 52;
      const leafCount = topics.reduce((a, t) => a + t.leaves.length, 0);
      const leafRow = Math.max(64, Math.min(104, (bottom - top - HEADROOM - topics.length * TOPIC) / leafCount));
      let y = top + HEADROOM;
      place(rootEl, trunkX + n * G + 12, top - 6, W - gutter - trunkX - n * G - 12);
      topics.forEach((t) => {
        t.y = y;
        t.el.style.textAlign = "left";
        place(t.el, subX + t.count * G + 10, t.y - 10, W - gutter - subX - t.count * G - 10);
        y += TOPIC;
        t.leaves.forEach((l) => {
          l.y = y;
          for (let q = 0; q < l.count; q++) {
            const i = l.first + q, j = i - t.first;
            const xTrunk = trunkX + (n - 1 - i) * G;
            const yTurn = t.y + (j - (t.count - 1) / 2) * G;
            const xSub = subX + (t.count - 1 - j) * G;
            const yLeaf = l.y + (q - (l.count - 1) / 2) * G;
            tree[i] = roundedPath([[xTrunk, top], [xTrunk, yTurn], [xSub, yTurn], [xSub, yLeaf], [leafX, yLeaf]], R, POINTS);
          }
          dots.push([leafX, l.y]);
          place(l.el, leafX + 12, l.y - 10, W - gutter - leafX - 12);
          y += leafRow;
        });
      });
    }

    /* Speech: ridgelines, tall at the back and calm at the front, with bursts that drift like a
       voice rising and falling. `u` runs 0..1 across the stage, `d` 0 (back) to 1 (front). */
    const BURSTS = [
      { c: .19, a: .62, w: .075, drift: .016, speed: .21, phase: 0, skew: .05 },
      { c: .30, a: .36, w: .12, drift: .022, speed: .16, phase: 1.7, skew: -.03 },
      { c: .535, a: .30, w: .05, drift: .012, speed: .27, phase: 3.1, skew: .02 },
      { c: .68, a: .70, w: .07, drift: .018, speed: .19, phase: 4.4, skew: -.05 },
      { c: .93, a: .52, w: .16, drift: .014, speed: .13, phase: 5.6, skew: -.09 },
    ];
    function waveY(i, u, d, tau) {
      const base = H * (.36 + .62 * Math.pow(d, 1.25));
      const amp = H * ((narrow ? .2 : .34) * Math.pow(1 - d, 1.35) + .016);   // lower on a phone, to stay clear of the headline
      let h = 0;
      for (const b of BURSTS) {
        const c = b.c + b.drift * Math.sin(tau * b.speed + b.phase + d * 2) + d * b.skew;
        const dx = Math.abs(u - c) / (b.w * (narrow ? 1.9 : 1) * (.75 + .9 * d));
        h += b.a * (1 - .35 * d) * Math.exp(-Math.pow(dx, 1.55));
      }
      const swell = .09 * Math.sin(u * 7.5 + i * .42 + tau * .33) + .05 * Math.sin(u * 17 - i * .31 - tau * .47);
      const voice = .022 * Math.sin(u * 44 + i * .9 - tau * 1.1) * (.4 + h);
      return base - amp * (h + swell * (.35 + .65 * d) + voice);
    }

    let lastKey = "";
    function draw(now) {
      const rect = scene.getBoundingClientRect();
      const distance = Math.max(1, rect.height - innerHeight);
      const p = clamp01(-rect.top / distance);
      const tau = reduceMotion ? 0 : now / 1000;

      // Scroll positions of each change. With reduced motion the lines switch instead of gliding.
      let toText = ramp(p, .09, .31), toTree = ramp(p, .43, .68);
      if (reduceMotion) { toText = p > .2 ? 1 : 0; toTree = p > .55 ? 1 : 0; }

      const key = reduceMotion ? `${p.toFixed(4)}|${W}|${H}` : "";
      if (reduceMotion && key === lastKey) return;
      lastKey = key;

      const set = (name, v) => stage.style.setProperty(name, v.toFixed(3));
      const hero = 1 - ramp(p, .015, .1);
      set("--hero", hero);
      stage.querySelector(".hero").style.pointerEvents = hero > .4 ? "" : "none";
      const o1 = Math.min(ramp(p, .2, .28), 1 - ramp(p, .4, .45));
      const o2 = Math.min(ramp(p, .56, .64), 1 - ramp(p, .77, .81));
      const o3 = ramp(p, .82, .88);
      [o1, o2, o3].forEach((o, k) => stepEls[k]?.style.setProperty("--o", o.toFixed(3)));
      set("--turns", Math.min(ramp(p, .27, .33), 1 - ramp(p, .4, .45)));
      set("--tree", ramp(p, .62, .7));
      set("--tags", ramp(p, .86, .93));

      // The travelling band of colour: it moves on its own and is pushed along by scrolling.
      const band = ((tau * 1.7 + p * 150) % (n + 14)) - 7;
      const STAGGER = .55;

      ctx.clearRect(0, 0, W, H);
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      for (let i = 0; i < n; i++) {
        const d = i / (n - 1);
        const e1 = ease(toText * (1 + STAGGER) - STAGGER * d);
        const e2 = ease(toTree * (1 + STAGGER) - STAGGER * d);
        const T = transcript[i], G = tree[i];

        const glow = Math.exp(-((i - band) ** 2) / 9);
        const alpha = lerp(lerp(.11 + .2 * d, .34, e1), .5, e2) + glow * .4;
        const mix = glow * .95;
        ctx.strokeStyle = `rgb(${INK.map((c, k) => Math.round(lerp(c, GREEN[k], mix))).join(" ")} / ${Math.min(1, alpha).toFixed(3)})`;
        ctx.lineWidth = 1 + glow * .55;

        ctx.beginPath();
        let px = 0, py = 0;
        for (let k = 0; k < POINTS; k++) {
          const u = k / (POINTS - 1);
          let x = T[k * 2], y = T[k * 2 + 1];
          if (e1 < 1) {
            x = lerp(-12 + (W + 24) * u, x, e1);
            y = lerp(waveY(i, u, d, tau), y, e1);
          }
          if (e2 > 0) { x = lerp(x, G[k * 2], e2); y = lerp(y, G[k * 2 + 1], e2); }
          if (k === 0) ctx.moveTo(x, y);
          else if (k === POINTS - 1) ctx.lineTo(x, y);
          else ctx.quadraticCurveTo(px, py, (px + x) / 2, (py + y) / 2);
          px = x; py = y;
        }
        ctx.stroke();
      }

      // Where each argument ends: a small dot the label hangs from.
      const dot = ramp(toTree, .9, 1);
      if (dot > 0) {
        ctx.fillStyle = `rgb(${GREEN.join(" ")} / ${dot.toFixed(3)})`;
        for (const [x, y] of dots) { ctx.beginPath(); ctx.arc(x, y, 3.4, 0, Math.PI * 2); ctx.fill(); }
      }
    }

    let running = false;
    function loop(now) {
      if (!running) return;
      draw(now);
      requestAnimationFrame(loop);
    }
    new IntersectionObserver(([entry]) => {
      const was = running;
      running = entry.isIntersecting;
      if (running && !was) requestAnimationFrame(loop);
    }).observe(scene);

    const rebuild = () => { build(); lastKey = ""; };
    new ResizeObserver(rebuild).observe(stage);
    document.fonts?.ready.then(rebuild);
    build();

    // "See how it works" scrolls to the first step of the scene.
    document.querySelector('a[href="#how"]')?.addEventListener("click", (event) => {
      event.preventDefault();
      const start = scene.getBoundingClientRect().top + scrollY;
      scrollTo({ top: start + (scene.offsetHeight - innerHeight) * .345, behavior: reduceMotion ? "auto" : "smooth" });
    });
  }

  /* ---- Demo player ---------------------------------------------------------------------------
     One file, two ways to watch it: the 30-second cut (the fact-check itself) or the full minute. */
  const CUT_START = 26.1;
  const CUT_END = 55.0;
  const player = document.querySelector(".player");
  const video = player?.querySelector("video");
  if (!video) return;
  let mode = "cut";

  function play(which) {
    mode = which;
    const from = which === "cut" ? CUT_START : 0;
    const go = () => {
      video.currentTime = from;
      video.controls = true;
      player.dataset.state = "playing";
      video.play().catch(() => { player.dataset.state = "idle"; video.controls = false; });
    };
    if (video.readyState >= 1) go();
    else { video.addEventListener("loadedmetadata", go, { once: true }); video.load(); }
  }

  function finish() {
    video.pause();
    video.controls = false;
    player.dataset.state = "ended";
  }

  video.addEventListener("timeupdate", () => {
    if (mode === "cut" && player.dataset.state === "playing" && video.currentTime >= CUT_END) finish();
  });
  video.addEventListener("ended", finish);

  document.querySelectorAll("[data-play]").forEach((el) => {
    el.addEventListener("click", (event) => {
      if (el.tagName === "A") {
        event.preventDefault();
        player.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "center" });
      }
      play(el.dataset.play);
    });
  });
})();
