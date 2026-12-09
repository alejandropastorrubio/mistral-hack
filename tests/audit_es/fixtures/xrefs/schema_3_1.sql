-- Verbatim copy of the §3.1 DDL in docs/spain-ai-law-review-plan.md (the documented column names).
-- Used by tests/audit_es/test_xrefs.py and test_detectors.py so detector tests do not depend on store.py.
-- Stage 1: inventory (S1 fields, verbatim names)
CREATE TABLE norma (
  identificador TEXT PRIMARY KEY,               -- BOE-A-YYYY-NNNNN
  fecha_actualizacion TEXT,                     -- raw, as served (YYYYMMDDTHHMMSSZ in S1/S2)
  fecha_actualizacion_ymd TEXT,                 -- normalised YYYYMMDD (R5)
  fecha_disposicion TEXT, fecha_publicacion TEXT, fecha_vigencia TEXT,
  numero_oficial TEXT,                          -- may be NULL (Código Civil) and collides across CCAA (R6)
  titulo TEXT, diario TEXT, diario_numero TEXT,
  ambito_codigo TEXT, ambito_texto TEXT,
  departamento_codigo TEXT, departamento_texto TEXT,   -- R5, resolved live
  rango_codigo TEXT, rango_texto TEXT,                 -- R5, resolved live
  vigencia_agotada TEXT CHECK (vigencia_agotada IN ('S','N')),
  estado_consolidacion_codigo TEXT, estado_consolidacion_texto TEXT,
  url_eli TEXT, url_html_consolidada TEXT,
  -- from /metadatos (S2) only:
  estatus_derogacion TEXT CHECK (estatus_derogacion IN ('S','N')),
  estatus_anulacion  TEXT CHECK (estatus_anulacion  IN ('S','N')),
  list_json TEXT NOT NULL, metadatos_json TEXT, fetched_at TEXT NOT NULL
);
CREATE TABLE materia   (identificador TEXT, materia_json TEXT);
CREATE TABLE relacion  (                         -- /analisis referencias (after as_list, R8)
  identificador TEXT NOT NULL, direction TEXT CHECK (direction IN ('anterior','posterior')),
  id_norma TEXT NOT NULL,                        -- may be BOE-T-… (not in norma)
  relacion_codigo TEXT NOT NULL, relacion_texto TEXT, texto TEXT,
  scope_json TEXT,                               -- articles parsed from texto by xrefs.py; [] = whole norm
  por_resolucion INT                             -- 1 when texto matches ", por Resolución de …" (GRAPH-RDL)
);
CREATE TABLE bloque (                            -- /texto/indice, plus fecha_caducidad from /texto XML
  identificador TEXT, id_bloque TEXT, ordinal INTEGER, titulo TEXT,
  titulo_norm TEXT,                              -- whitespace-trimmed, casefolded (R6: "Artículo 249 quater ")
  parent_heading TEXT,                           -- enclosing da/dt/dd/df/título heading, for resolution (§3.2)
  fecha_actualizacion TEXT,                      -- YYYYMMDD in S4 (R5)
  fecha_caducidad TEXT,                          -- NULL unless <bloque fecha_caducidad> is set (R7)
  url TEXT, PRIMARY KEY (identificador, id_bloque)
);
CREATE TABLE version (                           -- every <version> inside <bloque>
  identificador TEXT, id_bloque TEXT,
  seq INTEGER NOT NULL,                          -- 0-based document order inside <bloque>
  id_norma TEXT, fecha_publicacion TEXT,
  fecha_vigencia TEXT,                           -- NULL when served as "": never in force (R7)
  tipo TEXT,
  raw_xml TEXT NOT NULL,                         -- verbatim <version> XML; keeps <strong> semantics (R7)
  text TEXT NOT NULL,                            -- normative text, all nota* classes removed
  notas TEXT,                                    -- every nota* / noDesde99999999 element, kept apart
  text_sha256 TEXT NOT NULL,                     -- hash of normalised text (REF-STALE compares these)
  PRIMARY KEY (identificador, id_bloque, seq)
);
CREATE VIEW version_en_vigor_hoy AS              -- template; the code binds D instead of date('now')
  SELECT v.* FROM version v JOIN bloque b USING (identificador, id_bloque)
  WHERE v.fecha_vigencia IS NOT NULL AND v.fecha_vigencia <= strftime('%Y%m%d','now')
    AND (b.fecha_caducidad IS NULL OR b.fecha_caducidad > strftime('%Y%m%d','now'))
    AND NOT EXISTS (SELECT 1 FROM version w
                    WHERE w.identificador = v.identificador AND w.id_bloque = v.id_bloque
                      AND w.fecha_vigencia IS NOT NULL AND w.fecha_vigencia <= strftime('%Y%m%d','now')
                      AND (w.fecha_vigencia, w.fecha_publicacion, w.seq)
                        > (v.fecha_vigencia, v.fecha_publicacion, v.seq));
CREATE VIRTUAL TABLE version_fts USING fts5(
  identificador UNINDEXED, id_bloque UNINDEXED, seq UNINDEXED, text,
  tokenize = 'unicode61 remove_diacritics 2');
CREATE TABLE xref (                              -- deterministic cross-references
  src_identificador TEXT, src_bloque TEXT, src_seq INT, span TEXT, char_start INT, char_end INT,
  tgt_identificador TEXT, tgt_bloque TEXT, tgt_apartado TEXT,
  resolution TEXT  -- ok|null|derogado|caducado|external|ambiguous
);
CREATE TABLE external_doc (                      -- AEAT (MVP); DOGC, BOPV, DOG, BOCG (Week 2)
  doc_id TEXT PRIMARY KEY, lane TEXT, source TEXT, url TEXT, lang TEXT, fetched_at TEXT,
  segment_id TEXT, text TEXT, attribution TEXT, escape_depth INT);
CREATE TABLE flag    (flag_id TEXT PRIMARY KEY, lane TEXT, detector TEXT, tier TEXT, payload_json TEXT);
CREATE TABLE finding (finding_id TEXT PRIMARY KEY, lane TEXT, stage INT, status TEXT, finding_json TEXT);
CREATE TABLE stage_event (                       -- the funnel ledger, including human review
  run_id TEXT NOT NULL,
  attempt INT NOT NULL DEFAULT 1,                -- reruns (e.g. Stage 5 after a fecha_actualizacion change) add attempts
  lane TEXT NOT NULL CHECK (lane IN ('statute','detector','bill')),
  stage INT NOT NULL CHECK (stage BETWEEN 2 AND 7),   -- 7 = human review
  item_id TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK (outcome IN ('survived','discarded','confirmed','rejected','possibly_fixed')),
  reason TEXT, reviewer TEXT,                    -- reviewer initials for stage 7
  model TEXT, input_tokens INT, output_tokens INT, cost_usd REAL, at TEXT,
  CHECK ((stage = 7) = (outcome IN ('confirmed','rejected'))),
  PRIMARY KEY (run_id, attempt, lane, stage, item_id));
CREATE TABLE snapshot (run_id TEXT PRIMARY KEY, started_at TEXT, corpus_count INT, list_sha256 TEXT,
  flagship_blocks INT, flagship_expired_blocks INT);   -- 10,578 and 167 on 2026-12-08
