/* Cloudflare Pages: answer byte-range requests for the demo video.
   Pages serves the file whole and ignores Range, and Safari will not play a video from a server
   that does. _routes.json sends only /media/*.mp4 here; everything else is served as plain files. */
export default {
  async fetch(request, env) {
    const range = request.headers.get("Range");
    if (request.method !== "GET" || !range) return env.ASSETS.fetch(request);

    const whole = await env.ASSETS.fetch(new Request(request.url, { headers: { Accept: "*/*" } }));
    if (whole.status !== 200) return whole;
    const bytes = await whole.arrayBuffer();
    const size = bytes.byteLength;

    const match = /^bytes=(\d*)-(\d*)$/.exec(range.trim());
    let start, end;
    if (match && match[1] !== "") {
      start = Number(match[1]);
      end = match[2] === "" ? size - 1 : Math.min(Number(match[2]), size - 1);
    } else if (match && match[2] !== "") {        // "bytes=-500": the last 500 bytes
      start = Math.max(0, size - Number(match[2]));
      end = size - 1;
    }

    const headers = new Headers(whole.headers);
    headers.set("Accept-Ranges", "bytes");
    if (start === undefined || start > end || start >= size) {
      headers.set("Content-Range", `bytes */${size}`);
      return new Response(null, { status: 416, headers });
    }
    headers.set("Content-Range", `bytes ${start}-${end}/${size}`);
    headers.set("Content-Length", String(end - start + 1));
    return new Response(bytes.slice(start, end + 1), { status: 206, headers });
  },
};
