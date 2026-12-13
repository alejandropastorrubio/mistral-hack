/* Thin client for the /live HTTP API used by the Desk (intake, jobs, archive, search) and the dashboard.
 *
 * Every method returns a Promise (or a URL string for the export helpers). JSON calls resolve to
 * `{ ok, status, data }` so callers can show the server's own error text without try/catch noise;
 * `listSessions()` resolves straight to `{ default, sessions }` because every screen needs it.
 *
 * Exposes window.DESPATCH_API (globalThis.DESPATCH_API in Node so tests can load this exact file in vm).
 */
(() => {
  "use strict";

  async function jsonOf(res) {
    if (!res) return null;
    try {
      const text = await res.text();
      return text ? JSON.parse(text) : null;
    } catch {
      return null; // empty or non-JSON body
    }
  }

  async function call(url, init) {
    const res = await fetch(url, init);
    return { ok: res.ok, status: res.status, data: await jsonOf(res) };
  }

  const get = (url, init = {}) => call(url, { ...init, method: "GET" });
  const sendJson = (method, url, payload, init = {}) => call(url, {
    ...init,
    method,
    headers: { "Content-Type": "application/json", ...(init.headers || {}) },
    body: JSON.stringify(payload ?? {}),
  });
  const postJson = (url, payload, init) => sendJson("POST", url, payload, init);

  const qs = (params) => {
    const out = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value === undefined || value === null || value === "" || value === false) continue;
      out.set(key, value === true ? "true" : String(value));
    }
    const text = out.toString();
    return text ? `?${text}` : "";
  };
  const enc = encodeURIComponent;
  function referenceUrl(sessionId, source) {
    // Imported dossiers must never select a different session through a source URL.
    const prefix = `https://docs.arco.local/${sessionId}/`;
    const id = source?.doc_id || (typeof source?.url === "string" && source.url.startsWith(prefix) && source.url.slice(prefix.length));
    if (!sessionId || !/^doc_(?:[a-f0-9]{12}|[a-f0-9]{64})$/.test(id || "")) return "";
    return `/live/sessions/${enc(sessionId)}/docs/${enc(id)}`;
  }

  function parseXhrBody(xhr) {
    try {
      return xhr.responseText ? JSON.parse(xhr.responseText) : null;
    } catch {
      return null;
    }
  }

  function uploadMedia(formData, { onProgress, signal } = {}) {
    if (typeof XMLHttpRequest !== "function") {
      // No XHR (Node vm tests): fetch gives no upload progress but keeps the same result shape.
      return call("/live/upload", { method: "POST", body: formData, signal });
    }
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      const abortError = () => {
        const err = new Error("Upload aborted");
        err.name = "AbortError";
        return err;
      };
      if (signal?.aborted) {
        reject(abortError());
        return;
      }
      xhr.open("POST", "/live/upload");
      xhr.upload.onprogress = (event) => {
        if (!onProgress) return;
        const total = event.lengthComputable ? event.total : 0;
        const pct = total ? Math.min(100, Math.round((event.loaded / total) * 100)) : null;
        onProgress({ loaded: event.loaded, total, pct });
      };
      xhr.onload = () => resolve({ ok: xhr.status >= 200 && xhr.status < 300, status: xhr.status, data: parseXhrBody(xhr) });
      xhr.onerror = () => reject(new Error("Network error during upload"));
      xhr.onabort = () => reject(abortError());
      signal?.addEventListener("abort", () => xhr.abort(), { once: true });
      xhr.send(formData);
    });
  }

  function isMultipart(value) {
    return (typeof File !== "undefined" && value instanceof File)
      || (typeof Blob !== "undefined" && value instanceof Blob)
      || (typeof FormData !== "undefined" && value instanceof FormData);
  }

  function importDossier(payloadOrFile) {
    if (isMultipart(payloadOrFile)) {
      let body = payloadOrFile;
      if (!(typeof FormData !== "undefined" && payloadOrFile instanceof FormData)) {
        body = new FormData();
        body.append("file", payloadOrFile, payloadOrFile.name || "dossier.json");
      }
      return call("/live/sessions/import-dossier", { method: "POST", body });
    }
    const json = typeof payloadOrFile === "string" ? payloadOrFile : JSON.stringify(payloadOrFile ?? {});
    return call("/live/sessions/import-dossier", { method: "POST", headers: { "Content-Type": "application/json" }, body: json });
  }

  function subscribeJobs(onEvent, onError) {
    if (typeof EventSource !== "function") return { close() {} };
    const es = new EventSource("/live/jobs/stream");
    es.onmessage = (message) => {
      let event;
      try {
        event = JSON.parse(message.data);
      } catch {
        return; // keep-alive or malformed frame
      }
      onEvent?.(event);
    };
    es.onerror = (err) => onError?.(err);
    return { close() { es.close(); } };
  }

  const api = {
    jsonOf,

    async listSessions() {
      const res = await fetch("/live/sessions");
      const data = (await jsonOf(res)) || {};
      return { default: data.default ?? null, sessions: Array.isArray(data.sessions) ? data.sessions : [] };
    },

    uploadMedia,
    createTab: (payload) => postJson("/live/tab", payload),
    createMic: (payload) => postJson("/live/mic", payload),
    importUrl: (payload) => postJson("/live/catalog/import-url", payload),

    highlights: (id) => get(`/live/sessions/${enc(id)}/highlights`),
    reviewIdentity: (id, turn, data) => postJson(`/live/sessions/${enc(id)}/turns/${enc(turn)}/identity`, data),

    catalogJob: (id) => get(`/live/catalog/job${qs({ id })}`),
    catalogRecent: () => get("/live/catalog/recent"),
    catalogSearch: (day) => get(`/live/catalog/search${qs({ day })}`),
    catalogAgenda: (eventId) => get(`/live/catalog/agenda${qs({ event: eventId })}`),
    catalogImport: (payload) => postJson("/live/catalog/import", payload),

    startBatchAnalysis: (sessionId, opts = {}) => postJson(`/live/sessions/${enc(sessionId)}/analyse`, opts),
    patchSession: (sessionId, patch) => sendJson("PATCH", `/live/sessions/${enc(sessionId)}`, patch),
    previewSessionRemoval: (sessionId) => get(`/live/sessions/${enc(sessionId)}/removal`),
    deleteSession: (sessionId) => call(`/live/sessions/${enc(sessionId)}`, { method: "DELETE" }),
    resetSession: (sessionId) => call(`/live/reset?session=${enc(sessionId)}`, { method: "POST" }),

    searchArchive: (q, { verdict, lang } = {}) => get(`/live/search${qs({ q, verdict, lang })}`),
    fetchState: (sessionId, lang) => get(`/live/state?session=${enc(sessionId)}&lang=${enc(lang)}`),
    briefingStatus: (sessionId) => get(`/live/briefing/status?session=${enc(sessionId)}`, { cache: "no-store" }),
    generateBriefing: (sessionId, lang, { force = false, existingOnly = false } = {}) =>
      call(`/live/briefing${qs({ session: sessionId, lang, force, existing_only: existingOnly })}`, { method: "POST" }),

    exportDossierUrl: (sessionId, format = "json") =>
      `/live/sessions/${enc(sessionId)}/export?format=${enc(format)}`,
    exportBriefingUrl: (sessionId, format = "docx", { preparedFor = "", preparedBy = "", version } = {}) =>
      `/live/briefing/export${qs({ session: sessionId, format, prepared_for: preparedFor, prepared_by: preparedBy, version })}`,
    exportTranscriptUrl: (sessionId, format, mode, lang) =>
      `/live/transcript/export${qs({ session: sessionId, format, mode, lang })}`,
    importDossier,
    verifyClaim: (sessionId, claimId) => postJson(`/live/claims/${enc(claimId)}/verify${qs({ session: sessionId })}`, {}),
    referenceUrl,
    listReferenceDocs: (sessionId) => get(`/live/sessions/${enc(sessionId)}/docs`),
    // The sitting's Bills at its cutoff: resolved prints, publications awaiting an upload (with choices), unresolved.
    sessionBills: (sessionId) => get(`/live/sessions/${enc(sessionId)}/bills`),
    // `bill` marks the upload as a Bill print ({title, bill_id, print_label, published_on, canonical_url, and optionally
    // house and publication_id: an explicit binding to one observed publication}): the same reference list, indexed
    // clause by clause by the server.
    uploadReferenceDoc: (sessionId, payloadOrFile, bill = null) => {
      if (isMultipart(payloadOrFile)) {
        let body = payloadOrFile;
        if (!(typeof FormData !== "undefined" && payloadOrFile instanceof FormData)) {
          body = new FormData();
          body.append("file", payloadOrFile, payloadOrFile.name || "reference.txt");
        }
        if (bill && typeof bill === "object") {
          body.append("kind", "bill");
          for (const key of ["jurisdiction", "bill_id", "title", "print_label", "published_on", "canonical_url", "house", "publication_id"]) {
            const value = String(bill[key] ?? "").trim();
            if (value) body.append(key, value);
          }
        }
        return call(`/live/sessions/${enc(sessionId)}/docs`, { method: "POST", body });
      }
      return postJson(`/live/sessions/${enc(sessionId)}/docs`, payloadOrFile);
    },
    deleteReferenceDoc: (sessionId, docId) => call(`/live/sessions/${enc(sessionId)}/docs/${enc(docId)}`, { method: "DELETE" }),

    listJobs: () => get("/live/jobs"),
    cancelJob: (jobId) => call(`/live/jobs/${enc(jobId)}/cancel`, { method: "POST" }),
    subscribeJobs,
  };

  globalThis.DESPATCH_API = api;
})();
