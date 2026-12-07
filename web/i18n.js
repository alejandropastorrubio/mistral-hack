/* Dashboard i18n, settings menu, translation accessors, and script-safe text helpers.
 *
 * Modelled on web/brand.js. Two languages:
 *   - content (I18N.lang): cards, checks and the briefing. Limited to the session's output_languages.
 *     Precedence: ?lang= in the URL, localStorage "lang", the session's source_language, then the first offered.
 *   - interface (I18N.uiLang): chrome and tours, any of UI_LANGS for every session. Precedence: ?lang=,
 *     localStorage "ui_lang", then the content language. Choosing an interface language also moves the
 *     content to it when the session offers it.
 * Storage reads and writes are wrapped in try/catch, so blocked storage only loses persistence.
 *
 * Exposes window.I18N (globalThis.I18N in Node so web/test_i18n.mjs tests this exact file).
 */
(() => {
  "use strict";

  const SUPPORTED = ["en", "es", "ru", "zh"];
  const UI_LANGS = ["en", "ru", "zh"];
  const KEY = "lang";
  const UI_KEY = "ui_lang";

  const LOCALES = {
    en: "en-GB",
    es: "es-ES",
    ru: "ru-RU",
    zh: "zh-CN",
  };

  const LANG_LABELS = {
    en: { short: "EN", name: "English" },
    es: { short: "ES", name: "Español" },
    ru: { short: "Рус", name: "Русский" },
    zh: { short: "中文", name: "中文" },
  };

  function normalizeLang(lang, fallback = "en") {
    if (!lang) return fallback;
    const code = String(lang).trim().toLowerCase().split(/[-_]/)[0];
    return code || fallback;
  }

  function supportedLang(lang) {
    const code = normalizeLang(lang, "");
    return SUPPORTED.includes(code) ? code : null;
  }

  // ------------------------------------------------------------------ string tables
  // English MUST reproduce the pre-Phase-4 dashboard UI text verbatim.
  const STRINGS = {
    en: {
      // Top bar
      "brand.group_aria": "Product name",
      "brand.group_title": "Show the dashboard as Marx or Arco",
      "lang.group_aria": "Language",
      "lang.group_title": "Switch display language",
      "top.change_sitting": "Change sitting",
      "top.loading": "Loading",
      "top.choose_sitting": "Choose a sitting",
      "top.could_not_load": "Could not load",
      "top.jump_parliament": "Back to Parliament",
      "top.jump_live_debate": "Our live debate",
      "top.live_debate_date": "Live debate, {date}",
      "top.clock_uk": "Time in the chamber (UK)",
      "top.clock_chamber_tz": "Time in the chamber ({tz})",
      "top.clock_local_tz": "Local time ({tz})",
      "top.clock_elapsed": "Elapsed video time",

      // Pipeline
      "pipe.aria": "Live pipeline",
      "pipe.asr": "Transcript",
      "pipe.asr_title": "Speech to text (Voxtral Realtime)",
      "pipe.asr_behind": "{s} s behind",
      "pipe.analysis": "Arguments",
      "pipe.analysis_title": "Time to find the arguments in a speech",
      "pipe.analysis_s": "{s} s",
      "pipe.checks": "Checks",
      "pipe.checks_title": "Fact-checks against official sources",
      "pipe.checks_running": { other: "{n} running" },
      "pipe.checks_done": { other: "{n} done" },

      // Mode pill
      "mode.ready": "Ready",
      "mode.connecting": "Connecting",
      "mode.live": "Live analysis",
      "mode.live_mic": "Live from the microphone",
      "mode.watching": "Watching",
      "mode.replaying": "Replaying analysed part",
      "mode.paused": "Paused",
      "mode.reconnecting": "Reconnecting",

      // Sidebar: chamber, player, transcript strip
      "side.aria": "The chamber",
      "player.start_live": "Start live analysis",
      "player.play": "Play",
      "player.pause": "Pause",
      "player.back_15_aria": "Back 15 seconds",
      "player.back_15_title": "Back 15 s (←)",
      "player.fwd_15_aria": "Forward 15 seconds",
      "player.fwd_15_title": "Forward 15 s (→)",
      "player.next_speaker": "Next speaker",
      "player.next_speaker_title": "Jump to the next speaker in the official log (N)",
      "player.scrub_aria": "Position in the sitting",
      "player.note_chrome": "Live analysis needs Chrome on this computer (localhost).",
      "player.note_unreachable": "Can't reach the live server. Is `python -m despatch.live` running?",
      "player.note_no_video": "This sitting's video is not downloaded yet. Choose another one from the sittings menu.",
      "player.note_rejected": "The transcription service rejected the API key. Check MISTRAL_API_KEY and restart the server.",
      "player.note_stopped": "The live connection stopped. Press play to reconnect.",
      "strip.label": "Transcript",
      "strip.empty": "Words appear here as they are spoken.",
      "strip.open": "Open",

      // Right now
      "rightnow.label": "Right now",
      "rightnow.idle_html": "Press <b>Start live analysis</b>. Speakers, arguments and fact-checks are worked out live from the audio.",
      "rightnow.idle_non_commons": "Press Start live analysis to transcribe the debate and follow the arguments.",
      "rightnow.division_voting": "The House is dividing: MPs are walking through the voting lobbies. The result follows when the tellers report.",
      "rightnow.division_result": "Result: {title}. Ayes {ayes}, Noes {noes}. {outcome}.",

      // Tabs & filter
      "tabs.aria": "Views",
      "tabs.timeline": "Timeline",
      "tabs.topics": "Topics",
      "tabs.checks": "Fact-checks",
      "tabs.transcript": "Transcript",
      "tabs.briefing": "Briefing",
      "filter.topic": "Topic:",
      "filter.show_all": "Show all",

      // Benches & timeline
      "benches.gov": "Government benches",
      "benches.opp": "Opposition benches",
      "benches.for": "For",
      "benches.against": "Against",
      "benches.opposition": "Opposition",
      "benches.government": "Government",
      "timeline.empty": "Each speech lands here when the speaker finishes: who they answered, the points they made, and what the sources say.",
      "timeline.play_from_here": "Play from here",
      "timeline.now": "now",
      "timeline.working_aria": "Working out what they said",
      "timeline.speaking_for": "Speaking for {clock}. Their points appear as soon as they finish.",
      "timeline.division_voting": "{time} Division: the House is voting",
      "timeline.division_result": "{time} Result: {title}. Ayes {ayes}, Noes {noes}",

      // Cards
      "card.continues": "continues",
      "card.answering": "Answering {who}:",
      "card.ans_direct": "answered the question.",
      "card.ans_partial": "partly answered.",
      "card.ans_none": "did not answer.",
      "card.replying": "Replying to {who}.",
      "card.more_points": { one: "Show {n} more point", other: "Show {n} more points" },
      "card.show_fewer": "Show fewer",
      "card.failed": "Could not analyse this speech.",
      "card.quiet": "Nothing to note (a tribute or procedure).",
      "card.read_speech": "Read the full speech",
      "card.hide_speech": "Hide the full speech",

      // Verdicts, proof panel, source badges
      "verdict.supported": "True",
      "verdict.contradicted": "False",
      "verdict.misleading": "Misleading",
      "verdict.context": "Needs context",
      "verdict.unverified": "Can't verify",
      "verdict.checking": "Checking",
      "verdict.supported_lower": "true",
      "verdict.contradicted_lower": "false",
      "verdict.misleading_lower": "misleading",
      "verdict.context_lower": "needs context",
      "verdict.unverified_lower": "can't verify",
      "verdict.checking_lower": "checking",
      "meaning.supported": "Official sources back this up.",
      "meaning.contradicted": "Official sources say otherwise.",
      "meaning.misleading": "Partly true, but leaves a false impression.",
      "meaning.context": "True as far as it goes, but the full picture is different.",
      "meaning.unverified": "No official source found that settles it yet.",
      "source.state": "State source",
      "source.snippet": "Search excerpt",
      "proof.took": {
        one: "Checked live in {s} s, against {n} official source.",
        other: "Checked live in {s} s, against {n} official sources.",
      },
      "proof.source": "Source",
      "proof.checking_head": "Checking against official sources…",
      "proof.checking_body": "Official documents and statistics are searched as soon as the point is made. The verdict appears here.",
      "proof.not_checkable": "An opinion, question or commitment, not a factual claim, so it is not fact-checked.",
      "proof.what_said": "What they said",
      "proof.explained": "Explained",
      "proof.topic": "Topic",

      // Speaker panel & votes
      "speaker.empty_commons": "The person speaking appears here, from Parliament's official speaker log.",
      "speaker.empty_mic": "Whoever is speaking appears here, recognised by their voice.",
      "speaker.empty_video": "The current speaker appears here as the debate plays.",
      "speaker.since": "Speaking since {time}",
      "speaker.unidentified": "Unidentified member",
      "speaker.unidentified_speaker": "Unidentified speaker",
      "role.candidate": "Candidate",
      "role.moderator": "Moderator",
      "speaker.unknown": "Unknown",
      "speaker.chair": "Speaker of the House",
      "speaker.chair_named": "Speaker of the House, {holder}",
      "speaker.backbench": "Backbench MP",
      "speaker.recognised_voice": "Recognised by voice",
      "speaker.mp_since": "MP since {year}",
      "speaker.dt_seat": "Seat",
      "speaker.dt_today": "Today",
      "speaker.dt_position": "Position",
      "speaker.dt_latest": "Latest",
      "speaker.dt_on": "On",
      "speaker.dt_also": "Also",
      "speaker.dt_committees": "Committees",
      "speaker.majority": "Majority {n}",
      "speaker.marginal": "marginal",
      "speaker.recent_votes": "Recent votes on this subject",
      "vote.aye": "Aye",
      "vote.no": "No",
      "vote.absent": "Did not vote",
      "recent_vote.aye": "Voted aye",
      "recent_vote.no": "Voted no",
      "recent_vote.absent": "Did not vote",

      // Plurals & counts
      "count.speeches": { one: "{n} speech", other: "{n} speeches" },
      "count.points": { one: "{n} point", other: "{n} points" },
      "count.dodged": { one: "{n} answer dodged", other: "{n} answers dodged" },

      // Question, stance, scorecard, division result
      "stance.leaning_label": "{label} (leaning)",
      "stance.leaning_tag": "leaning",
      "stance.undecided": "Undecided",
      "stance.asking": "Asking",
      "stance.tip_empty": "Has not said enough to tell yet",
      "stance.nobody": "Nobody yet",
      "stance.unclear": "Not clear yet",
      "stance.note": "Worked out live from what each speaker says, not from their party. Hover a name to see why.",
      "scorecard.title": "Scorecard",
      "scorecard.empty": "Who spoke, how they answered and whose facts held up appears here as the sitting goes on.",
      "scorecard.answers": "Answers:",
      "scorecard.direct": "{n} direct",
      "scorecard.partial": "{n} partial",
      "scorecard.dodged": "{n} dodged",
      "scorecard.checks": "Fact-checks:",
      "result.approved": "Approved",
      "result.rejected": "Rejected",
      "result.approved_by": { other: "Approved by {n} votes" },
      "result.rejected_by": { other: "Rejected by {n} votes" },
      "result.ayes": "Ayes {n}",
      "result.noes": "Noes {n}",
      "result.matched": "The live reading matched {matched} of {compared} speakers' votes.",
      "result.as_read": "as read live",
      "result.not_as_read": "not as read",
      "result.division_link": "Division {n} on Commons Votes",

      // Topics view
      "topics.empty": "Topics appear once people start arguing about them. Each one explains the issue, what is in dispute and who says what.",
      "topics.where_stands": "Where it stands:",
      "topics.show_timeline": "Show in timeline",
      "topics.pending": "The summary of this topic is written once a second point is made on it.",
      "topics.flagged_suffix": { other: ", {n} flagged by the fact-check" },

      // Fact-checks view
      "checks.empty": "Every factual claim is checked against official sources as soon as it is made. Results appear here.",
      "checks.searching": "Searching official sources…",
      "checks.source_prefix": "Source:",
      "checks.see_timeline": "See it in the timeline",

      // Transcript view
      "transcript.follow": "Follow live",
      "transcript.empty": "The transcript builds up here as people speak.",
      "transcript.side_by_side": "Side-by-side translation",
      "transcript.target_lang_aria": "Translation language",
      "transcript.export_mode_aria": "What to download",
      "transcript.export_format_aria": "File format",
      "transcript.mode_original": "Original",
      "transcript.mode_translated": "Translated",
      "transcript.mode_bilingual": "Bilingual",
      "transcript.download": "Download",
      "transcript.downloading": "Preparing the download…",
      "transcript.download_failed": "The download failed. Try again.",
      "transcript.translating": "Translating the transcript…",
      "transcript.unavailable": "Translation is not available right now.",
      "transcript.some_failed": "Some turns could not be translated.",
      "transcript.wait_turn": "The translation appears when this turn ends.",

      // Briefing view
      "brief.empty_initial_h": "End-of-sitting briefing",
      "brief.empty_initial_p": "Everything analysed so far, written up for a team that could not watch: what happened, each side's case, questions dodged, claims that did not stand up, promises made, lines to quote and what to follow up.",
      "brief.empty_h": "The briefing",
      "brief.empty_p": "One page for the team: what happened, each side's case, the facts that did not hold up and the lines worth quoting.",
      "brief.write_btn": "Write the briefing",
      "brief.not_enough": "Not enough has been said yet. Play more of the sitting first.",
      "brief.failed": "The briefing could not be written. Try again.",
      "setup.add_required": "Add at least one participant.",
      "brief.writing": "Writing the briefing from everything analysed so far…",
      "brief.closing": "Closing the last speech, then writing…",
      "brief.toast_writing_h": "Writing the end-of-sitting briefing",
      "brief.toast_writing_p": "Open the Briefing tab in a few seconds.",
      "brief.toast_ready_h": "Briefing ready",
      "brief.best_moment": "Best moment",
      "brief.weak_spot": "Weak spot",
      "brief.flagged_h": "Facts that did not hold up",
      "brief.quotes_h": "Lines of the day",
      "brief.more_summary": "More detail: key moments, questions dodged, commitments, follow-ups",
      "brief.unanswered_h": "Questions not answered",
      "brief.unanswered_line": "{asked_by} to {asked_to}: {question}",
      "brief.commitments_h": "Commitments",
      "brief.follow_up_h": "Follow up",
      "brief.copy_btn": "Copy as text",
      "brief.again_btn": "Write it again",
      "brief.written_meta": {
        other: "Written live in {s} s from {n} speeches.",
      },
      "brief.copied": "Copied.",
      "brief.copy_blocked": "Copy is blocked here; select the text instead.",
      "brief.md_moments": "Key moments",
      "brief.md_sides": "Each side's case",
      "brief.md_strongest": "Strongest:",
      "brief.md_weakest": "Weakest:",
      "brief.md_flagged": "Claims that did not stand up",
      "brief.md_quotes": "Lines to quote",

      // Mic panel & drawer mic setup
      "mic.cam_on": "Turn on the camera",
      "mic.cam_blocked": "Camera blocked: allow it and click again",
      "mic.cam_finding": "Finding {name}…",
      "mic.state_off": "Microphone off",
      "mic.state_live": "Live",
      "mic.state_paused": "Paused",
      "mic.start": "Start the debate",
      "mic.pause": "Pause",
      "mic.resume": "Resume",
      "mic.resume_debate": "Resume the debate",
      "mic.end_brief": "End and write the briefing",
      "mic.restart": "Restart the debate",
      "mic.restart_confirm": "Restart the debate? Everything analysed so far is cleared. Your recorded voices are kept.",
      "mic.blocked": "The browser did not allow the microphone. Allow it and try again.",
      "mic.note_stopped": "The live connection stopped. Press Resume to reconnect.",
      "mic.script_hint": "Speakers follow the rehearsed order. If one is missed, press N or click a name.",
      "mic.click_speaking": "Click when {name} starts speaking",
      "mic.arguing": "Arguing {label}",
      "mic.moderator": "Moderator",

      // Drawer (sittings + mic setup + reset; parliamentlive import stays English)
      "drawer.title": "Sittings",
      "drawer.close": "Close",
      "drawer.ready": "Ready to analyse",
      "drawer.no_video": ". Video not downloaded yet",
      "drawer.imported": ". Imported from parliamentlive.tv",
      "setup.title": "Run your own debate, live from the microphone",
      "setup.question": "Motion or question",
      "setup.question_placeholder": "Should the UK rejoin the EU single market?",
      "setup.side_for": "Side for",
      "setup.side_against": "Side against",
      "setup.language": "Language",
      "setup.country": "Country",
      "setup.lang_en": "English (en)",
      "setup.lang_es": "Spanish (es)",
      "setup.lang_ru": "Russian (ru)",
      "setup.lang_zh": "Chinese (zh)",
      "setup.country_uk": "United Kingdom (uk)",
      "setup.country_es": "Spain (es)",
      "setup.country_ru": "Russia (ru)",
      "setup.country_cn": "China (cn)",
      "setup.voice_hint": "Each person says one or two sentences while their voice is recorded (12 seconds), so the system knows who is speaking.",
      "setup.name_placeholder": "Name",
      "setup.side_aria": "Side",
      "setup.record_voice": "Record voice",
      "setup.remove": "Remove",
      "setup.speak_now": "Speak now… {left}",
      "setup.voice_recorded": "Voice recorded",
      "setup.mic_blocked": "Microphone blocked",
      "setup.script": "Speaking order, if rehearsed (names separated by commas)",
      "setup.preset_btn": "Load the tax debate",
      "setup.add_btn": "Add a participant",
      "setup.create_btn": "Create the debate",
      "setup.preset_loaded": "Loaded. Now each person presses Record voice and talks for 12 seconds, then Create the debate.",
      "setup.creating": "Creating the debate…",
      "setup.create_failed": "Could not create it.",
      "drawer.reset_btn": "Start this sitting from scratch",
      "drawer.reset_hint": "Clears everything analysed so far for the sitting that is open.",
      "drawer.reset_confirm": "Start this sitting from scratch? Everything analysed so far is cleared.",

      // Browser tab audio, file upload and media URL import
      "setup.country_intl": "International (intl)",
      "media.title_optional": "Title (optional)",
      "media.fact_sources": "Fact-check sources",
      "tab.setup_title": "Listen to a browser tab",
      "tab.setup_hint": "Analyse any tab live: a YouTube video, a stream, a call or a briefing. Your browser shares the tab’s sound as it plays, so nothing is downloaded on the server.",
      "tab.title_placeholder": "Live press briefing",
      "tab.create": "Create and open",
      "tab.creating": "Creating…",
      "tab.create_failed": "Could not create it.",
      "tab.state_off": "Tab audio off",
      "tab.start": "Share a tab",
      "tab.resume": "Share the tab again",
      "tab.hint": "Press Share a tab, choose the tab that is playing and turn on Share tab audio. Chrome and Edge on a computer can share a tab’s sound.",
      "tab.unsupported": "This browser cannot share a tab’s sound. Use Chrome or Edge on a computer.",
      "tab.no_audio": "No sound came with the shared tab. Share it again and turn on Share tab audio.",
      "tab.blocked": "Sharing was cancelled or blocked. Press Share a tab to try again.",
      "tab.ended": "The tab stopped sharing. Press Share the tab again to carry on.",
      "mode.live_tab": "Live from browser tab",
      "upload.setup_title": "Upload an audio or video file",
      "upload.setup_hint": "MP4, WebM, MP3, WAV, M4A, OGG and Opus files play as they are. MKV, MOV, M4V, FLAC and AAC files are converted first.",
      "upload.file": "File",
      "upload.btn": "Upload and open",
      "upload.uploading": "Uploading…",
      "upload.no_file": "Choose a file first.",
      "upload.too_large": "The file is too large.",
      "upload.failed": "Could not upload it.",
      "url_import.setup_title": "Import from a media URL",
      "url_import.setup_hint": "Paste the address of a public video or audio page. Some sites block downloads from servers: if that happens, listen to the tab or upload the file instead.",
      "url_import.url": "Page address",
      "url_import.btn": "Import",
      "url_import.starting": "Starting the download…",
      "url_import.no_url": "Paste an address first.",
      "url_import.failed": "Could not import it.",
      "url_import.ready": "Ready. Opening it…",
      "url_import.lost": "Lost contact with the import. It may still be running.",
      "url_import.blocked_fallback": "Listen to the browser tab instead (it captures the sound live in Chrome or Edge, with no server download), or download the file yourself and upload it.",
      "url_import.use_tab": "Use browser tab audio",
      "url_import.use_upload": "Upload a file",

      // Translation & quotes
      "tx.pending": "translating…",
      "tx.failed": "translation unavailable",
      "quote.translation": "Translation",
      "quote.wrap": "“{text}”",
      "settings.button": "Settings",
      "settings.button_state": "Settings. Language: {ui}",
      "settings.button_state_mixed": "Settings. Language: {ui}. Debate content: {content}",
      "settings.title": "Settings",
      "settings.language": "Language",
      "settings.content": "Debate content",
      "settings.content_only": "This sitting’s cards, checks and briefing are only available in {lang}.",
      "tour.start": "Tour",
      "tour.aria": "Guided tour",
      "tour.progress": "Guided tour  /  {n} of {total}",
      "tour.pause": "Pause tour",
      "tour.play": "Play tour",
      "tour.back": "Back",
      "tour.next": "Next",
      "tour.finish": "Finish",
      "tour.exit": "Exit",
      "tour.exit_aria": "Exit tour",
      "tour.meter_aria": "Tour progress",
      "tour.example_tag": "Recorded example · 15 January 2019",
      "tour.watch_commons_title": "Watch the Commons floor",
      "tour.watch_debate_title": "Watch the debate",
      "tour.watch_text": "Play the recording here. As you listen, the dashboard transcribes the debate and builds a record of each intervention.",
      "tour.speaker_title": "Meet the speaker",
      "tour.speaker_text": "Follow the handover as the speaker changes. Their profile brings together their role, party and contributions to this sitting.",
      "tour.transcript_title": "Hear it in their own words",
      "tour.transcript_text": "Read each turn in order. Select its timestamp to hear the original words in the recording.",
      "tour.argument_title": "Trace an argument",
      "tour.argument_text": "When a turn ends, its card breaks the speech into points. Open a point to inspect its wording and supporting detail.",
      "tour.topics_title": "Follow a topic across speakers",
      "tour.topics_text": "See how different speakers address the same issue. Choose Show in timeline to follow that topic through the debate.",
      "tour.stand_title": "See where speakers stand",
      "tour.stand_text": "The motion anchors the comparison. Speakers are grouped by the position expressed in their remarks, including those whose stance is still unclear.",
      "tour.compare_title": "Compare the speakers",
      "tour.compare_text": "The scorecard collects each speaker’s interventions, how directly they answered and their fact-check results.",
      "tour.checks_title": "Check the evidence",
      "tour.checks_text": "Compare the claim with the verdict, then open the cited source. A claim can remain unverified when the evidence is insufficient.",
      "tour.briefing_title": "Take away the briefing",
      "tour.briefing_text": "Choose Write the briefing to turn the analysed speeches into a report. Once ready, you can copy the key moments and follow-up questions.",
      "qtour.start": "Follow a quote",
      "qtour.start_title": "Follow a quote from speech to source",
      "qtour.unavailable_title": "Available once a checkable quote is extracted",
      "qtour.aria": "Follow a quote",
      "qtour.close_aria": "Close quote tour",
      "qtour.steps_aria": "Quote tour steps",
      "qtour.video_aria": "Tour speech excerpt",
      "qtour.play_excerpt": "Play excerpt",
      "qtour.open_brief": "Open briefing",
      "qtour.restart": "Restart with May’s recorded quote",
      "qtour.pause": "Pause",
      "qtour.play": "Play tour",
      "qtour.back": "Back",
      "qtour.next": "Next",
      "qtour.finish": "Finish",
      "qtour.saved_tag": "Recorded example · 15 Jan 2019",
      "qtour.live_tag": "From this session",
      "qtour.step_voice": "Voice",
      "qtour.step_words": "Words",
      "qtour.step_argument": "Argument",
      "qtour.step_verdict": "Verdict",
      "qtour.step_source": "Source",
      "qtour.copy_voice": "Listen to the original exchange.",
      "qtour.copy_words": "Read the words in the speaker’s own voice.",
      "qtour.copy_argument": "See the factual point extracted from the speech.",
      "qtour.copy_verdict": "See what the available evidence establishes.",
      "qtour.copy_source": "Compare the words with the passage used to check them.",
      "qtour.title_voice": "Hear {speaker}",
      "qtour.title_words": "Find the exact words",
      "qtour.title_argument": "Isolate the claim",
      "qtour.title_verdict": "Read the verdict",
      "qtour.title_source": "Read the evidence",
      "qtour.saved_source_copy": "Article 126 establishes the period. The expectation of business certainty is May’s political judgment.",
      "qtour.still_checking": "The check is still running. Continue to see its current evidence or return later.",
      "qtour.audio_unavailable": "Audio unavailable. Choose Next to read the quote.",
      "qtour.saved_verdict": "Supported",
      "qtour.saved_argument": "The draft Withdrawal Agreement provides for an implementation period.",
      "qtour.saved_summary": "Article 126 provides for a transition period. Business certainty is May’s assessment of its effect.",
      "qtour.searching": "Searching for a source for this claim.",
      "qtour.saved_source_title": "Withdrawal Agreement · Article 126",
      "qtour.saved_source_link": "Read Article 126 · page 197",
      "qtour.source_link": "Read the original document",
      "qtour.no_source": "A source passage is not available for this claim yet.",
    },

    es: {
      "brand.group_aria": "Nombre del producto",
      "brand.group_title": "Mostrar el panel como Marx o Arco",
      "lang.group_aria": "Idioma",
      "lang.group_title": "Cambiar el idioma de visualización",
      "top.change_sitting": "Cambiar sesión",
      "top.loading": "Cargando",
      "top.choose_sitting": "Elegir una sesión",
      "top.could_not_load": "No se pudo cargar",
      "top.jump_parliament": "Volver al Parlamento",
      "top.jump_live_debate": "Nuestro debate en directo",
      "top.live_debate_date": "Debate en directo, {date}",
      "top.clock_uk": "Hora en la cámara (Reino Unido)",
      "top.clock_chamber_tz": "Hora en la cámara ({tz})",
      "top.clock_local_tz": "Hora local ({tz})",
      "top.clock_elapsed": "Tiempo transcurrido",

      "pipe.aria": "Canal en directo",
      "pipe.asr": "Transcripción",
      "pipe.asr_title": "Voz a texto (Voxtral Realtime)",
      "pipe.asr_behind": "{s} s de retraso",
      "pipe.analysis": "Argumentos",
      "pipe.analysis_title": "Tiempo para extraer los argumentos de una intervención",
      "pipe.analysis_s": "{s} s",
      "pipe.checks": "Verificaciones",
      "pipe.checks_title": "Verificaciones frente a fuentes oficiales",
      "pipe.checks_running": { one: "{n} en curso", other: "{n} en curso" },
      "pipe.checks_done": { one: "{n} hecha", other: "{n} hechas" },

      "mode.ready": "Listo",
      "mode.connecting": "Conectando",
      "mode.live": "Análisis en directo",
      "mode.live_mic": "En directo desde el micrófono",
      "mode.watching": "Siguiendo",
      "mode.replaying": "Reproduciendo parte analizada",
      "mode.paused": "En pausa",
      "mode.reconnecting": "Reconectando",

      "side.aria": "La cámara",
      "player.start_live": "Iniciar análisis en directo",
      "player.play": "Reproducir",
      "player.pause": "Pausar",
      "player.back_15_aria": "Retroceder 15 segundos",
      "player.back_15_title": "Retroceder 15 s (←)",
      "player.fwd_15_aria": "Avanzar 15 segundos",
      "player.fwd_15_title": "Avanzar 15 s (→)",
      "player.next_speaker": "Siguiente orador",
      "player.next_speaker_title": "Ir al siguiente orador en el registro oficial (N)",
      "player.scrub_aria": "Posición en la sesión",
      "player.note_chrome": "El análisis en directo requiere Chrome en este equipo (localhost).",
      "player.note_unreachable": "No se puede conectar con el servidor en directo. ¿Está en marcha `python -m despatch.live`?",
      "player.note_no_video": "El vídeo de esta sesión aún no se ha descargado. Elige otra en el menú de sesiones.",
      "player.note_rejected": "El servicio de transcripción rechazó la clave de API. Revisa MISTRAL_API_KEY y reinicia el servidor.",
      "player.note_stopped": "La conexión en directo se interrumpió. Pulsa Reproducir para reconectar.",
      "strip.label": "Transcripción",
      "strip.empty": "Las palabras aparecen aquí a medida que se pronuncian.",
      "strip.open": "Abrir",

      "rightnow.label": "Ahora mismo",
      "rightnow.idle_html": "Pulsa <b>Iniciar análisis en directo</b>. Oradores, argumentos y verificaciones se obtienen en vivo a partir del audio.",
      "rightnow.idle_non_commons": "Pulsa Iniciar análisis en directo para transcribir el debate y seguir los argumentos.",
      "rightnow.division_voting": "La Cámara está votando. El resultado aparecerá cuando lo anuncien los escrutadores.",
      "rightnow.division_result": "Resultado: {title}. Síes {ayes}, Noes {noes}. {outcome}.",

      "tabs.aria": "Vistas",
      "tabs.timeline": "Cronología",
      "tabs.topics": "Temas",
      "tabs.checks": "Verificaciones",
      "tabs.transcript": "Transcripción",
      "tabs.briefing": "Resumen",
      "filter.topic": "Tema:",
      "filter.show_all": "Mostrar todo",

      "benches.gov": "Bancada del Gobierno",
      "benches.opp": "Bancada de la Oposición",
      "benches.for": "A favor",
      "benches.against": "En contra",
      "benches.opposition": "Oposición",
      "benches.government": "Gobierno",
      "timeline.empty": "Cada intervención aparece aquí al terminar el orador: a quién respondió, los puntos expuestos y qué dicen las fuentes.",
      "timeline.play_from_here": "Reproducir desde aquí",
      "timeline.now": "ahora",
      "timeline.working_aria": "Analizando lo que ha dicho",
      "timeline.speaking_for": "Hablando desde hace {clock}. Sus puntos aparecerán al terminar.",
      "timeline.division_voting": "{time} Votación: la Cámara está votando",
      "timeline.division_result": "{time} Resultado: {title}. Síes {ayes}, Noes {noes}",

      "card.continues": "continúa",
      "card.answering": "Respondiendo a {who}:",
      "card.ans_direct": "respondió a la pregunta.",
      "card.ans_partial": "respondió parcialmente.",
      "card.ans_none": "no respondió.",
      "card.replying": "Replicando a {who}.",
      "card.more_points": { one: "Mostrar {n} punto más", other: "Mostrar {n} puntos más" },
      "card.show_fewer": "Mostrar menos",
      "card.failed": "No se pudo analizar esta intervención.",
      "card.quiet": "Nada que reseñar (saludo o trámite).",
      "card.read_speech": "Leer la intervención completa",
      "card.hide_speech": "Ocultar la intervención completa",

      "verdict.supported": "Verdadero",
      "verdict.contradicted": "Falso",
      "verdict.misleading": "Engañoso",
      "verdict.context": "Falta contexto",
      "verdict.unverified": "Sin verificar",
      "verdict.checking": "Verificando",
      "verdict.supported_lower": "verdadero",
      "verdict.contradicted_lower": "falso",
      "verdict.misleading_lower": "engañoso",
      "verdict.context_lower": "falta contexto",
      "verdict.unverified_lower": "sin verificar",
      "verdict.checking_lower": "verificando",
      "meaning.supported": "Las fuentes oficiales respaldan esta afirmación.",
      "meaning.contradicted": "Las fuentes oficiales dicen lo contrario.",
      "meaning.misleading": "Parcialmente cierto, pero induce a error.",
      "meaning.context": "Cierto en parte, pero el panorama completo es distinto.",
      "meaning.unverified": "Aún no se ha encontrado una fuente oficial concluyente.",
      "source.state": "Fuente estatal",
      "source.snippet": "Extracto de búsqueda",
      "proof.took": {
        one: "Verificado en directo en {s} s con {n} fuente oficial.",
        other: "Verificado en directo en {s} s con {n} fuentes oficiales.",
      },
      "proof.source": "Fuente",
      "proof.checking_head": "Verificando con fuentes oficiales…",
      "proof.checking_body": "Se consultan documentos y estadísticas oficiales en cuanto se formula la afirmación. El veredicto aparecerá aquí.",
      "proof.not_checkable": "Es una opinión, pregunta o compromiso, no una afirmación factual, por lo que no se verifica.",
      "proof.what_said": "Lo que dijo",
      "proof.explained": "Explicación",
      "proof.topic": "Tema",

      "speaker.empty_commons": "Quien tiene la palabra aparece aquí según el registro oficial del Parlamento.",
      "speaker.empty_mic": "Quien esté hablando aparece aquí, identificado por su voz.",
      "speaker.empty_video": "El orador actual aparece aquí mientras avanza el debate.",
      "speaker.since": "Habla desde las {time}",
      "speaker.unidentified": "Interviniente sin identificar",
      "speaker.unidentified_speaker": "Orador sin identificar",
      "role.candidate": "Candidato",
      "role.moderator": "Moderador",
      "speaker.unknown": "Desconocido",
      "speaker.chair": "Presidencia de la Cámara",
      "speaker.chair_named": "Presidencia de la Cámara, {holder}",
      "speaker.backbench": "Diputado",
      "speaker.recognised_voice": "Reconocido por voz",
      "speaker.mp_since": "Diputado desde {year}",
      "speaker.dt_seat": "Escaño",
      "speaker.dt_today": "Hoy",
      "speaker.dt_position": "Postura",
      "speaker.dt_latest": "Último",
      "speaker.dt_on": "Sobre",
      "speaker.dt_also": "También",
      "speaker.dt_committees": "Comisiones",
      "speaker.majority": "Mayoría de {n}",
      "speaker.marginal": "ajustado",
      "speaker.recent_votes": "Votaciones recientes sobre este asunto",
      "vote.aye": "Sí",
      "vote.no": "No",
      "vote.absent": "No votó",
      "recent_vote.aye": "Votó sí",
      "recent_vote.no": "Votó no",
      "recent_vote.absent": "No votó",

      "count.speeches": { one: "{n} intervención", other: "{n} intervenciones" },
      "count.points": { one: "{n} punto", other: "{n} puntos" },
      "count.dodged": { one: "{n} respuesta eludida", other: "{n} respuestas eludidas" },

      "stance.leaning_label": "{label} (inclinado)",
      "stance.leaning_tag": "inclinado",
      "stance.undecided": "Indeciso",
      "stance.asking": "Pregunta",
      "stance.tip_empty": "Todavía no ha dicho lo suficiente",
      "stance.nobody": "Nadie aún",
      "stance.unclear": "Sin definir aún",
      "stance.note": "Calculado en directo a partir de lo que dice cada orador, no de su partido. Pasa el cursor sobre un nombre para ver el motivo.",
      "scorecard.title": "Marcador",
      "scorecard.empty": "Quién habló, cómo respondió y qué datos se sostuvieron aparece aquí conforme avanza la sesión.",
      "scorecard.answers": "Respuestas:",
      "scorecard.direct": "{n} directas",
      "scorecard.partial": "{n} parciales",
      "scorecard.dodged": "{n} eludidas",
      "scorecard.checks": "Verificaciones:",
      "result.approved": "Aprobado",
      "result.rejected": "Rechazado",
      "result.approved_by": { one: "Aprobado por {n} voto", other: "Aprobado por {n} votos" },
      "result.rejected_by": { one: "Rechazado por {n} voto", other: "Rechazado por {n} votos" },
      "result.ayes": "Síes {n}",
      "result.noes": "Noes {n}",
      "result.matched": "La lectura en directo coincidió con el voto de {matched} de {compared} oradores.",
      "result.as_read": "como se leyó",
      "result.not_as_read": "distinto",
      "result.division_link": "Votación {n} en Commons Votes",

      "topics.empty": "Los temas aparecen en cuanto empiezan a debatirse. Cada tarjeta explica el asunto, la disputa y qué dice cada parte.",
      "topics.where_stands": "En qué punto está:",
      "topics.show_timeline": "Ver en la cronología",
      "topics.pending": "El resumen de este tema se redacta en cuanto se formula un segundo punto al respecto.",
      "topics.flagged_suffix": { one: ", {n} señalado por la verificación", other: ", {n} señalados por la verificación" },

      "checks.empty": "Cada afirmación factual se verifica frente a fuentes oficiales en cuanto se pronuncia. Los resultados aparecen aquí.",
      "checks.searching": "Buscando fuentes oficiales…",
      "checks.source_prefix": "Fuente:",
      "checks.see_timeline": "Verlo en la cronología",

      "transcript.follow": "Seguir en directo",
      "transcript.empty": "La transcripción se construye aquí a medida que hablan los participantes.",
      "transcript.side_by_side": "Traducción en paralelo",
      "transcript.target_lang_aria": "Idioma de la traducción",
      "transcript.export_mode_aria": "Qué descargar",
      "transcript.export_format_aria": "Formato de archivo",
      "transcript.mode_original": "Original",
      "transcript.mode_translated": "Traducido",
      "transcript.mode_bilingual": "Bilingüe",
      "transcript.download": "Descargar",
      "transcript.downloading": "Preparando la descarga…",
      "transcript.download_failed": "La descarga ha fallado. Inténtalo de nuevo.",
      "transcript.translating": "Traduciendo la transcripción…",
      "transcript.unavailable": "La traducción no está disponible ahora mismo.",
      "transcript.some_failed": "Algunas intervenciones no se pudieron traducir.",
      "transcript.wait_turn": "La traducción aparecerá cuando termine esta intervención.",

      "brief.empty_initial_h": "Resumen de fin de sesión",
      "brief.empty_initial_p": "Todo lo analizado hasta ahora, redactado para un equipo que no pudo verlo: qué ocurrió, los argumentos de cada parte, preguntas eludidas, afirmaciones refutadas, compromisos, citas y próximos pasos.",
      "brief.empty_h": "El resumen",
      "brief.empty_p": "Una página para el equipo: qué ocurrió, los argumentos de cada parte, los datos que no se sostuvieron y las citas destacadas.",
      "brief.write_btn": "Redactar el resumen",
      "brief.not_enough": "Todavía se ha dicho muy poco. Reproduce un tramo más de la sesión.",
      "brief.failed": "No se pudo escribir el informe. Inténtalo de nuevo.",
      "setup.add_required": "Añade al menos un participante.",
      "brief.writing": "Redactando el resumen a partir de todo lo analizado…",
      "brief.closing": "Cerrando la última intervención y redactando…",
      "brief.toast_writing_h": "Redactando el resumen de fin de sesión",
      "brief.toast_writing_p": "Abre la pestaña Resumen en unos segundos.",
      "brief.toast_ready_h": "Resumen listo",
      "brief.best_moment": "Mejor momento",
      "brief.weak_spot": "Punto débil",
      "brief.flagged_h": "Datos que no se sostuvieron",
      "brief.quotes_h": "Frases del día",
      "brief.more_summary": "Más detalle: momentos clave, preguntas eludidas, compromisos, seguimiento",
      "brief.unanswered_h": "Preguntas sin respuesta",
      "brief.unanswered_line": "{asked_by} a {asked_to}: {question}",
      "brief.commitments_h": "Compromisos",
      "brief.follow_up_h": "Seguimiento",
      "brief.copy_btn": "Copiar texto",
      "brief.again_btn": "Volver a redactar",
      "brief.written_meta": {
        one: "Redactado en directo en {s} s a partir de {n} intervención.",
        other: "Redactado en directo en {s} s a partir de {n} intervenciones.",
      },
      "brief.copied": "Copiado.",
      "brief.copy_blocked": "La copia está bloqueada aquí; selecciona el texto manualmente.",
      "brief.md_moments": "Momentos clave",
      "brief.md_sides": "Argumentos de cada parte",
      "brief.md_strongest": "Más sólido:",
      "brief.md_weakest": "Más débil:",
      "brief.md_flagged": "Afirmaciones que no se sostuvieron",
      "brief.md_quotes": "Frases para citar",

      "mic.cam_on": "Activar la cámara",
      "mic.cam_blocked": "Cámara bloqueada: permítela y vuelve a pulsar",
      "mic.cam_finding": "Localizando a {name}…",
      "mic.state_off": "Micrófono apagado",
      "mic.state_live": "En directo",
      "mic.state_paused": "En pausa",
      "mic.start": "Iniciar el debate",
      "mic.pause": "Pausar",
      "mic.resume": "Reanudar",
      "mic.resume_debate": "Reanudar el debate",
      "mic.end_brief": "Finalizar y redactar el resumen",
      "mic.restart": "Reiniciar el debate",
      "mic.restart_confirm": "¿Reiniciar el debate? Se borrará todo lo analizado hasta ahora. Se conservarán las voces grabadas.",
      "mic.blocked": "El navegador no permitió usar el micrófono. Concédele permiso e inténtalo de nuevo.",
      "mic.note_stopped": "La conexión en directo se interrumpió. Pulsa Reanudar para reconectar.",
      "mic.script_hint": "Los oradores siguen el orden ensayado. Si se omite alguno, pulsa N o haz clic en un nombre.",
      "mic.click_speaking": "Pulsa cuando empiece a hablar {name}",
      "mic.arguing": "Defiende: {label}",
      "mic.moderator": "Moderador",

      "drawer.title": "Sesiones",
      "drawer.close": "Cerrar",
      "drawer.ready": "Listas para analizar",
      "drawer.no_video": ". Vídeo aún no descargado",
      "drawer.imported": ". Importado de parliamentlive.tv",
      "setup.title": "Dirige tu propio debate en directo con micrófono",
      "setup.question": "Moción o pregunta",
      "setup.question_placeholder": "¿Debería el Reino Unido volver al mercado único de la UE?",
      "setup.side_for": "A favor",
      "setup.side_against": "En contra",
      "setup.language": "Idioma",
      "setup.country": "País",
      "setup.lang_en": "Inglés (en)",
      "setup.lang_es": "Español (es)",
      "setup.lang_ru": "Ruso (ru)",
      "setup.lang_zh": "Chino (zh)",
      "setup.country_uk": "Reino Unido (uk)",
      "setup.country_es": "España (es)",
      "setup.country_ru": "Rusia (ru)",
      "setup.country_cn": "China (cn)",
      "setup.voice_hint": "Cada participante dice una o dos frases mientras se graba su voz (12 segundos) para que el sistema reconozca quién habla.",
      "setup.name_placeholder": "Nombre",
      "setup.side_aria": "Postura",
      "setup.record_voice": "Grabar voz",
      "setup.remove": "Eliminar",
      "setup.speak_now": "Habla ahora… {left}",
      "setup.voice_recorded": "Voz grabada",
      "setup.mic_blocked": "Micrófono bloqueado",
      "setup.script": "Orden de intervención, si está ensayado (nombres separados por comas)",
      "setup.preset_btn": "Cargar el debate fiscal",
      "setup.add_btn": "Añadir participante",
      "setup.create_btn": "Crear el debate",
      "setup.preset_loaded": "Cargado. Ahora cada persona pulsa Grabar voz y habla 12 segundos; después pulsa Crear el debate.",
      "setup.creating": "Creando el debate…",
      "setup.create_failed": "No se pudo crear.",
      "drawer.reset_btn": "Empezar esta sesión de cero",
      "drawer.reset_hint": "Borra todo lo analizado hasta ahora en la sesión abierta.",
      "drawer.reset_confirm": "¿Empezar esta sesión de cero? Se borrará todo lo analizado hasta ahora.",

      // Browser tab audio, file upload and media URL import
      "setup.country_intl": "Internacional (intl)",
      "media.title_optional": "Título (opcional)",
      "media.fact_sources": "Fuentes para verificar",
      "tab.setup_title": "Escuchar una pestaña del navegador",
      "tab.setup_hint": "Analiza en directo cualquier pestaña: un vídeo de YouTube, una emisión, una llamada o una rueda de prensa. El navegador comparte el sonido de la pestaña mientras suena, así que el servidor no descarga nada.",
      "tab.title_placeholder": "Rueda de prensa en directo",
      "tab.create": "Crear y abrir",
      "tab.creating": "Creando…",
      "tab.create_failed": "No se ha podido crear.",
      "tab.state_off": "Audio de la pestaña apagado",
      "tab.start": "Compartir una pestaña",
      "tab.resume": "Volver a compartir la pestaña",
      "tab.hint": "Pulsa Compartir una pestaña, elige la pestaña que se está reproduciendo y activa Compartir audio de la pestaña. Chrome y Edge en un ordenador pueden compartir el sonido de una pestaña.",
      "tab.unsupported": "Este navegador no puede compartir el sonido de una pestaña. Usa Chrome o Edge en un ordenador.",
      "tab.no_audio": "La pestaña compartida no tiene sonido. Vuelve a compartirla y activa Compartir audio de la pestaña.",
      "tab.blocked": "Se canceló o bloqueó el uso compartido. Pulsa Compartir una pestaña para intentarlo de nuevo.",
      "tab.ended": "La pestaña dejó de compartirse. Pulsa Volver a compartir la pestaña para seguir.",
      "mode.live_tab": "En directo desde una pestaña",
      "upload.setup_title": "Subir un archivo de audio o vídeo",
      "upload.setup_hint": "Los archivos MP4, WebM, MP3, WAV, M4A, OGG y Opus se reproducen tal cual. Los MKV, MOV, M4V, FLAC y AAC se convierten antes.",
      "upload.file": "Archivo",
      "upload.btn": "Subir y abrir",
      "upload.uploading": "Subiendo…",
      "upload.no_file": "Elige un archivo primero.",
      "upload.too_large": "El archivo es demasiado grande.",
      "upload.failed": "No se ha podido subir.",
      "url_import.setup_title": "Importar desde una URL de vídeo o audio",
      "url_import.setup_hint": "Pega la dirección de una página pública de vídeo o audio. Algunos sitios bloquean las descargas desde servidores: si pasa, escucha la pestaña o sube el archivo.",
      "url_import.url": "Dirección de la página",
      "url_import.btn": "Importar",
      "url_import.starting": "Iniciando la descarga…",
      "url_import.no_url": "Pega una dirección primero.",
      "url_import.failed": "No se ha podido importar.",
      "url_import.ready": "Listo. Abriéndolo…",
      "url_import.lost": "Se perdió el contacto con la importación. Puede que siga en marcha.",
      "url_import.blocked_fallback": "Escucha la pestaña del navegador (capta el sonido en directo en Chrome o Edge, sin descargas en el servidor) o descarga el archivo tú mismo y súbelo.",
      "url_import.use_tab": "Usar el audio de una pestaña",
      "url_import.use_upload": "Subir un archivo",

      "tx.pending": "traduciendo…",
      "tx.failed": "traducción no disponible",
      "quote.translation": "Traducción",
      "quote.wrap": "“{text}”",
      "settings.button": "Ajustes",
      "settings.button_state": "Ajustes. Idioma: {ui}",
      "settings.button_state_mixed": "Ajustes. Idioma: {ui}. Contenido del debate: {content}",
      "settings.title": "Ajustes",
      "settings.language": "Idioma",
      "settings.content": "Contenido del debate",
      "settings.content_only": "Las tarjetas, las verificaciones y el resumen de esta sesión solo están disponibles en {lang}.",
      "tour.start": "Recorrido",
      "tour.aria": "Recorrido guiado",
      "tour.progress": "Recorrido guiado  /  {n} de {total}",
      "tour.pause": "Pausar el recorrido",
      "tour.play": "Reanudar el recorrido",
      "tour.back": "Atrás",
      "tour.next": "Siguiente",
      "tour.finish": "Terminar",
      "tour.exit": "Salir",
      "tour.exit_aria": "Salir del recorrido",
      "tour.meter_aria": "Progreso del recorrido",
      "tour.example_tag": "Ejemplo grabado · 15 de enero de 2019",
      "tour.watch_commons_title": "Observa la Cámara de los Comunes",
      "tour.watch_debate_title": "Observa el debate",
      "tour.watch_text": "Reproduce aquí la grabación. Mientras escuchas, el panel transcribe el debate y registra cada intervención.",
      "tour.speaker_title": "Conoce a quien interviene",
      "tour.speaker_text": "Sigue el relevo cuando cambia quien habla. Su perfil reúne su cargo, su partido y sus intervenciones en esta sesión.",
      "tour.transcript_title": "Escúchalo con sus propias palabras",
      "tour.transcript_text": "Lee cada turno en orden. Selecciona su marca de tiempo para oír las palabras originales en la grabación.",
      "tour.argument_title": "Sigue un argumento",
      "tour.argument_text": "Cuando termina un turno, su tarjeta divide el discurso en puntos. Abre un punto para ver su redacción y los detalles que lo respaldan.",
      "tour.topics_title": "Sigue un tema entre oradores",
      "tour.topics_text": "Mira cómo distintos oradores abordan el mismo asunto. Elige «Ver en la cronología» para seguir ese tema a lo largo del debate.",
      "tour.stand_title": "Mira la postura de cada orador",
      "tour.stand_text": "La moción sirve de referencia para comparar. Los oradores se agrupan según la postura que expresan, incluidos aquellos cuya postura aún no está clara.",
      "tour.compare_title": "Compara a los oradores",
      "tour.compare_text": "La tabla reúne las intervenciones de cada orador, lo directamente que respondió y los resultados de sus verificaciones.",
      "tour.checks_title": "Revisa las pruebas",
      "tour.checks_text": "Compara la afirmación con el veredicto y abre la fuente citada. Una afirmación puede quedar sin verificar si las pruebas no bastan.",
      "tour.briefing_title": "Llévate el resumen",
      "tour.briefing_text": "Elige «Redactar el resumen» para convertir los discursos analizados en un informe. Cuando esté listo, podrás copiar los momentos clave y las preguntas de seguimiento.",
      "qtour.start": "Sigue una cita",
      "qtour.start_title": "Sigue una cita desde el discurso hasta la fuente",
      "qtour.unavailable_title": "Disponible cuando se extraiga una cita verificable",
      "qtour.aria": "Sigue una cita",
      "qtour.close_aria": "Cerrar el recorrido de la cita",
      "qtour.steps_aria": "Pasos del recorrido de la cita",
      "qtour.video_aria": "Fragmento del discurso del recorrido",
      "qtour.play_excerpt": "Reproducir el fragmento",
      "qtour.open_brief": "Abrir el resumen",
      "qtour.restart": "Reiniciar con la cita grabada de May",
      "qtour.pause": "Pausa",
      "qtour.play": "Reanudar el recorrido",
      "qtour.back": "Atrás",
      "qtour.next": "Siguiente",
      "qtour.finish": "Terminar",
      "qtour.saved_tag": "Ejemplo grabado · 15 ene 2019",
      "qtour.live_tag": "De esta sesión",
      "qtour.step_voice": "Voz",
      "qtour.step_words": "Palabras",
      "qtour.step_argument": "Argumento",
      "qtour.step_verdict": "Veredicto",
      "qtour.step_source": "Fuente",
      "qtour.copy_voice": "Escucha el intercambio original.",
      "qtour.copy_words": "Lee las palabras tal como las dijo el orador.",
      "qtour.copy_argument": "Mira el punto factual extraído del discurso.",
      "qtour.copy_verdict": "Mira lo que establecen las pruebas disponibles.",
      "qtour.copy_source": "Compara las palabras con el pasaje usado para verificarlas.",
      "qtour.title_voice": "Escucha a {speaker}",
      "qtour.title_words": "Encuentra las palabras exactas",
      "qtour.title_argument": "Aísla la afirmación",
      "qtour.title_verdict": "Lee el veredicto",
      "qtour.title_source": "Lee las pruebas",
      "qtour.saved_source_copy": "El artículo 126 establece el periodo. La expectativa de certidumbre para las empresas es el juicio político de May.",
      "qtour.still_checking": "La verificación sigue en curso. Continúa para ver las pruebas actuales o vuelve más tarde.",
      "qtour.audio_unavailable": "Audio no disponible. Elige «Siguiente» para leer la cita.",
      "qtour.saved_verdict": "Respaldada",
      "qtour.saved_argument": "El borrador del Acuerdo de Retirada prevé un periodo de implementación.",
      "qtour.saved_summary": "El artículo 126 prevé un periodo de transición. La certidumbre para las empresas es la valoración de May sobre su efecto.",
      "qtour.searching": "Buscando una fuente para esta afirmación.",
      "qtour.saved_source_title": "Acuerdo de Retirada · Artículo 126",
      "qtour.saved_source_link": "Leer el artículo 126 · página 197",
      "qtour.source_link": "Leer el documento original",
      "qtour.no_source": "Todavía no hay un pasaje de la fuente para esta afirmación.",
    },

    ru: {
      "brand.group_aria": "Название продукта",
      "brand.group_title": "Показать панель как Marx или Arco",
      "lang.group_aria": "Язык",
      "lang.group_title": "Переключить язык интерфейса",
      "top.change_sitting": "Сменить заседание",
      "top.loading": "Загрузка",
      "top.choose_sitting": "Выберите заседание",
      "top.could_not_load": "Не удалось загрузить",
      "top.jump_parliament": "Назад в парламент",
      "top.jump_live_debate": "Наши живые дебаты",
      "top.live_debate_date": "Живые дебаты, {date}",
      "top.clock_uk": "Время в зале (Великобритания)",
      "top.clock_chamber_tz": "Время в зале ({tz})",
      "top.clock_local_tz": "Местное время ({tz})",
      "top.clock_elapsed": "Время записи",

      "pipe.aria": "Живой конвейер",
      "pipe.asr": "Стенограмма",
      "pipe.asr_title": "Распознавание речи (Voxtral Realtime)",
      "pipe.asr_behind": "отставание {s} с",
      "pipe.analysis": "Аргументы",
      "pipe.analysis_title": "Время выделения аргументов в выступлении",
      "pipe.analysis_s": "{s} с",
      "pipe.checks": "Проверки",
      "pipe.checks_title": "Проверка фактов по официальным источникам",
      "pipe.checks_running": {
        one: "{n} выполняется",
        few: "{n} выполняются",
        many: "{n} выполняется",
        other: "{n} выполняются",
      },
      "pipe.checks_done": {
        one: "{n} готова",
        few: "{n} готовы",
        many: "{n} готово",
        other: "{n} готовы",
      },

      "mode.ready": "Готово",
      "mode.connecting": "Подключение",
      "mode.live": "Анализ в эфире",
      "mode.live_mic": "В эфире с микрофона",
      "mode.watching": "Просмотр",
      "mode.replaying": "Повтор разобранного фрагмента",
      "mode.paused": "Пауза",
      "mode.reconnecting": "Переподключение",

      "side.aria": "Зал заседаний",
      "player.start_live": "Начать анализ в эфире",
      "player.play": "Воспроизвести",
      "player.pause": "Пауза",
      "player.back_15_aria": "Назад на 15 секунд",
      "player.back_15_title": "Назад на 15 с (←)",
      "player.fwd_15_aria": "Вперёд на 15 секунд",
      "player.fwd_15_title": "Вперёд на 15 с (→)",
      "player.next_speaker": "Следующий оратор",
      "player.next_speaker_title": "Перейти к следующему оратору по официальному протоколу (N)",
      "player.scrub_aria": "Позиция в заседании",
      "player.note_chrome": "Для анализа в эфире нужен Chrome на этом компьютере (localhost).",
      "player.note_unreachable": "Нет связи с сервером. Запущен ли `python -m despatch.live`?",
      "player.note_no_video": "Видео этого заседания ещё не загружено. Выберите другое в меню заседаний.",
      "player.note_rejected": "Сервис транскрипции отклонил ключ API. Проверьте MISTRAL_API_KEY и перезапустите сервер.",
      "player.note_stopped": "Соединение для анализа в эфире прервалось. Нажмите «Воспроизвести», чтобы подключиться снова.",
      "strip.label": "Стенограмма",
      "strip.empty": "Слова появляются здесь по мере произнесения.",
      "strip.open": "Открыть",

      "rightnow.label": "Сейчас",
      "rightnow.idle_html": "Нажмите <b>Начать анализ в эфире</b>. Ораторы, аргументы и проверки фактов определяются в реальном времени по звуку.",
      "rightnow.idle_non_commons": "Нажмите «Начать анализ в эфире», чтобы расшифровывать дебаты и отслеживать аргументы.",
      "rightnow.division_voting": "Идёт голосование в палате. Итоги появятся после подсчёта голосов.",
      "rightnow.division_result": "Итог: {title}. За — {ayes}, против — {noes}. {outcome}.",

      "tabs.aria": "Разделы",
      "tabs.timeline": "Лента",
      "tabs.topics": "Темы",
      "tabs.checks": "Фактчек",
      "tabs.transcript": "Стенограмма",
      "tabs.briefing": "Сводка",
      "filter.topic": "Тема:",
      "filter.show_all": "Показать все",

      "benches.gov": "Правительственные скамьи",
      "benches.opp": "Скамьи оппозиции",
      "benches.for": "За",
      "benches.against": "Против",
      "benches.opposition": "Оппозиция",
      "benches.government": "Правительство",
      "timeline.empty": "Каждое выступление появляется здесь после завершения: кому ответили, какие тезисы выдвинули и что говорят источники.",
      "timeline.play_from_here": "Воспроизвести с этого момента",
      "timeline.now": "сейчас",
      "timeline.working_aria": "Разбираем выступление",
      "timeline.speaking_for": "Говорит {clock}. Тезисы появятся сразу после завершения речи.",
      "timeline.division_voting": "{time} Голосование: палата голосует",
      "timeline.division_result": "{time} Итог: {title}. За {ayes}, против {noes}",

      "card.continues": "продолжает",
      "card.answering": "Ответ {who}:",
      "card.ans_direct": "ответил на вопрос.",
      "card.ans_partial": "ответил частично.",
      "card.ans_none": "не ответил на вопрос.",
      "card.replying": "Реплика в адрес {who}.",
      "card.more_points": {
        one: "Показать ещё {n} тезис",
        few: "Показать ещё {n} тезиса",
        many: "Показать ещё {n} тезисов",
        other: "Показать ещё {n} тезиса",
      },
      "card.show_fewer": "Свернуть",
      "card.failed": "Не удалось разобрать это выступление.",
      "card.quiet": "Без существенных тезисов (приветствие или регламент).",
      "card.read_speech": "Читать выступление полностью",
      "card.hide_speech": "Скрыть полный текст",

      "verdict.supported": "Верно",
      "verdict.contradicted": "Неверно",
      "verdict.misleading": "Вводит в заблуждение",
      "verdict.context": "Нужен контекст",
      "verdict.unverified": "Не удалось проверить",
      "verdict.checking": "Проверяется",
      "verdict.supported_lower": "верно",
      "verdict.contradicted_lower": "неверно",
      "verdict.misleading_lower": "вводит в заблуждение",
      "verdict.context_lower": "нужен контекст",
      "verdict.unverified_lower": "не проверено",
      "verdict.checking_lower": "проверяется",
      "meaning.supported": "Официальные источники это подтверждают.",
      "meaning.contradicted": "Официальные источники говорят об обратном.",
      "meaning.misleading": "Частично верно, но создаёт неверное впечатление.",
      "meaning.context": "Формально верно, но полная картина иная.",
      "meaning.unverified": "Официальный источник, подтверждающий или опровергающий это, пока не найден.",
      "source.state": "Госисточник",
      "source.snippet": "Фрагмент поиска",
      "proof.took": {
        one: "Проверено в эфире за {s} с по {n} официальному источнику.",
        few: "Проверено в эфире за {s} с по {n} официальным источникам.",
        many: "Проверено в эфире за {s} с по {n} официальным источникам.",
        other: "Проверено в эфире за {s} с по {n} официальным источникам.",
      },
      "proof.source": "Источник",
      "proof.checking_head": "Проверка по официальным источникам…",
      "proof.checking_body": "Поиск по официальным документам и статистике запускается сразу после заявления. Вердикт появится здесь.",
      "proof.not_checkable": "Это мнение, вопрос или обещание, а не проверяемый факт.",
      "proof.what_said": "Дословно",
      "proof.explained": "Пояснение",
      "proof.topic": "Тема",

      "speaker.empty_commons": "Выступающий отображается здесь по официальному протоколу парламента.",
      "speaker.empty_mic": "Выступающий отображается здесь по распознаванию голоса.",
      "speaker.empty_video": "Текущий выступающий отображается здесь по ходу дебатов.",
      "speaker.since": "Выступает с {time}",
      "speaker.unidentified": "Неопознанный участник",
      "speaker.unidentified_speaker": "Неопознанный выступающий",
      "role.candidate": "Кандидат",
      "role.moderator": "Модератор",
      "speaker.unknown": "Неизвестно",
      "speaker.chair": "Председательствующий",
      "speaker.chair_named": "Председательствующий, {holder}",
      "speaker.backbench": "Депутат",
      "speaker.recognised_voice": "Распознан по голосу",
      "speaker.mp_since": "Депутат с {year} г.",
      "speaker.dt_seat": "Округ",
      "speaker.dt_today": "Сегодня",
      "speaker.dt_position": "Позиция",
      "speaker.dt_latest": "Последнее",
      "speaker.dt_on": "Темы",
      "speaker.dt_also": "Также",
      "speaker.dt_committees": "Комитеты",
      "speaker.majority": "Перевес {n}",
      "speaker.marginal": "спорный",
      "speaker.recent_votes": "Недавние голосования по теме",
      "vote.aye": "За",
      "vote.no": "Против",
      "vote.absent": "Не голосовал",
      "recent_vote.aye": "Голосовал за",
      "recent_vote.no": "Голосовал против",
      "recent_vote.absent": "Не голосовал",

      "count.speeches": {
        one: "{n} выступление",
        few: "{n} выступления",
        many: "{n} выступлений",
        other: "{n} выступления",
      },
      "count.points": {
        one: "{n} тезис",
        few: "{n} тезиса",
        many: "{n} тезисов",
        other: "{n} тезиса",
      },
      "count.dodged": {
        one: "{n} уход от ответа",
        few: "{n} ухода от ответа",
        many: "{n} уходов от ответа",
        other: "{n} ухода от ответа",
      },

      "stance.leaning_label": "{label} (склоняется)",
      "stance.leaning_tag": "склоняется",
      "stance.undecided": "Не определился",
      "stance.asking": "Вопрос",
      "stance.tip_empty": "Пока недостаточно реплик для вывода",
      "stance.nobody": "Пока никого",
      "stance.unclear": "Пока неясно",
      "stance.note": "Определяется в эфире по словам оратора, а не по его партии. Наведите на имя, чтобы увидеть обоснование.",
      "scorecard.title": "Итоги по ораторам",
      "scorecard.empty": "Кто выступал, как отвечал и чьи факты подтвердились — всё появится здесь по ходу заседания.",
      "scorecard.answers": "Ответы:",
      "scorecard.direct": "{n} прямых",
      "scorecard.partial": "{n} частичных",
      "scorecard.dodged": "{n} уклонений",
      "scorecard.checks": "Фактчек:",
      "result.approved": "Одобрено",
      "result.rejected": "Отклонено",
      "result.approved_by": {
        one: "Одобрено с перевесом в {n} голос",
        few: "Одобрено с перевесом в {n} голоса",
        many: "Одобрено с перевесом в {n} голосов",
        other: "Одобрено с перевесом в {n} голоса",
      },
      "result.rejected_by": {
        one: "Отклонено с перевесом в {n} голос",
        few: "Отклонено с перевесом в {n} голоса",
        many: "Отклонено с перевесом в {n} голосов",
        other: "Отклонено с перевесом в {n} голоса",
      },
      "result.ayes": "За {n}",
      "result.noes": "Против {n}",
      "result.matched": "Прогноз совпал с голосованием {matched} из {compared} ораторов.",
      "result.as_read": "как в прогнозе",
      "result.not_as_read": "расхождение",
      "result.division_link": "Голосование {n} в Commons Votes",

      "topics.empty": "Темы появляются, как только участники начинают их обсуждать. В каждой карточке — суть вопроса, предмет спора и позиции сторон.",
      "topics.where_stands": "Текущий итог:",
      "topics.show_timeline": "Показать в ленте",
      "topics.pending": "Сводка по этой теме составляется, как только появится второй тезис.",
      "topics.flagged_suffix": {
        one: ", {n} отмечен фактчеком",
        few: ", {n} отмечены фактчеком",
        many: ", {n} отмечено фактчеком",
        other: ", {n} отмечены фактчеком",
      },

      "checks.empty": "Каждое фактическое заявление проверяется по официальным источникам сразу после произнесения. Результаты появятся здесь.",
      "checks.searching": "Поиск официальных источников…",
      "checks.source_prefix": "Источник:",
      "checks.see_timeline": "Показать в ленте",

      "transcript.follow": "Следить за эфиром",
      "transcript.empty": "Стенограмма формируется здесь по мере выступлений.",
      "transcript.side_by_side": "Параллельный перевод",
      "transcript.target_lang_aria": "Язык перевода",
      "transcript.export_mode_aria": "Что скачать",
      "transcript.export_format_aria": "Формат файла",
      "transcript.mode_original": "Оригинал",
      "transcript.mode_translated": "Перевод",
      "transcript.mode_bilingual": "Двуязычный",
      "transcript.download": "Скачать",
      "transcript.downloading": "Готовим файл…",
      "transcript.download_failed": "Не удалось скачать. Попробуйте ещё раз.",
      "transcript.translating": "Переводим стенограмму…",
      "transcript.unavailable": "Перевод сейчас недоступен.",
      "transcript.some_failed": "Некоторые выступления не удалось перевести.",
      "transcript.wait_turn": "Перевод появится, когда выступление закончится.",

      "brief.empty_initial_h": "Итоговая сводка заседания",
      "brief.empty_initial_p": "Всё разобранное к этому моменту для редакции, которая не смотрела эфир: ход событий, аргументы сторон, вопросы без ответа, спорные заявления, обещания, цитаты и темы для продолжения.",
      "brief.empty_h": "Сводка",
      "brief.empty_p": "Одна страница для команды: что произошло, позиция каждой стороны, неподтверждённые факты и главные цитаты.",
      "brief.write_btn": "Составить сводку",
      "brief.not_enough": "Пока сказано слишком мало. Воспроизведите ещё часть заседания.",
      "brief.failed": "Не удалось составить сводку. Повторите попытку.",
      "setup.add_required": "Добавьте хотя бы одного участника.",
      "brief.writing": "Составляем сводку по всему разобранному материалу…",
      "brief.closing": "Завершаем последнее выступление и составляем сводку…",
      "brief.toast_writing_h": "Составляется итоговая сводка",
      "brief.toast_writing_p": "Откройте вкладку «Сводка» через несколько секунд.",
      "brief.toast_ready_h": "Сводка готова",
      "brief.best_moment": "Сильный момент",
      "brief.weak_spot": "Слабое место",
      "brief.flagged_h": "Факты, вызвавшие вопросы",
      "brief.quotes_h": "Цитаты дня",
      "brief.more_summary": "Подробнее: ключевые моменты, вопросы без ответа, обязательства, за чем следить",
      "brief.unanswered_h": "Вопросы без ответа",
      "brief.unanswered_line": "{asked_by} — {asked_to}: {question}",
      "brief.commitments_h": "Обязательства",
      "brief.follow_up_h": "За чем следить",
      "brief.copy_btn": "Копировать текст",
      "brief.again_btn": "Обновить сводку",
      "brief.written_meta": {
        one: "Составлено в эфире за {s} с по {n} выступлению.",
        few: "Составлено в эфире за {s} с по {n} выступлениям.",
        many: "Составлено в эфире за {s} с по {n} выступлениям.",
        other: "Составлено в эфире за {s} с по {n} выступлениям.",
      },
      "brief.copied": "Скопировано.",
      "brief.copy_blocked": "Копирование заблокировано; выделите текст вручную.",
      "brief.md_moments": "Ключевые моменты",
      "brief.md_sides": "Позиции сторон",
      "brief.md_strongest": "Сильнее всего:",
      "brief.md_weakest": "Слабее всего:",
      "brief.md_flagged": "Неподтверждённые заявления",
      "brief.md_quotes": "Главные цитаты",

      "mic.cam_on": "Включить камеру",
      "mic.cam_blocked": "Камера заблокирована: разрешите доступ и нажмите снова",
      "mic.cam_finding": "Поиск {name}…",
      "mic.state_off": "Микрофон выкл.",
      "mic.state_live": "В эфире",
      "mic.state_paused": "Пауза",
      "mic.start": "Начать дебаты",
      "mic.pause": "Пауза",
      "mic.resume": "Продолжить",
      "mic.resume_debate": "Продолжить дебаты",
      "mic.end_brief": "Завершить и составить сводку",
      "mic.restart": "Начать дебаты заново",
      "mic.restart_confirm": "Начать дебаты заново? Весь текущий разбор будет очищен. Записи голосов сохранятся.",
      "mic.blocked": "Браузер заблокировал микрофон. Разрешите доступ и попробуйте снова.",
      "mic.note_stopped": "Соединение для анализа в эфире прервалось. Нажмите «Продолжить», чтобы подключиться снова.",
      "mic.script_hint": "Участники выступают по заранее заданному порядку. Если кто-то пропущен, нажмите N или выберите имя.",
      "mic.click_speaking": "Нажмите, когда начнёт говорить {name}",
      "mic.arguing": "Позиция: {label}",
      "mic.moderator": "Модератор",

      "drawer.title": "Заседания",
      "drawer.close": "Закрыть",
      "drawer.ready": "Готовы к разбору",
      "drawer.no_video": ". Видео ещё не загружено",
      "drawer.imported": ". Импортировано с parliamentlive.tv",
      "setup.title": "Проведите собственные дебаты с микрофона",
      "setup.question": "Тема или вопрос",
      "setup.question_placeholder": "Стоит ли повышать налоги для финансирования госуслуг?",
      "setup.side_for": "Сторона «За»",
      "setup.side_against": "Сторона «Против»",
      "setup.language": "Язык",
      "setup.country": "Страна",
      "setup.lang_en": "Английский (en)",
      "setup.lang_es": "Испанский (es)",
      "setup.lang_ru": "Русский (ru)",
      "setup.lang_zh": "Китайский (zh)",
      "setup.country_uk": "Великобритания (uk)",
      "setup.country_es": "Испания (es)",
      "setup.country_ru": "Россия (ru)",
      "setup.country_cn": "Китай (cn)",
      "setup.voice_hint": "Каждый участник произносит 1–2 предложения во время записи голоса (12 секунд), чтобы система узнавала говорящего.",
      "setup.name_placeholder": "Имя",
      "setup.side_aria": "Сторона",
      "setup.record_voice": "Записать голос",
      "setup.remove": "Удалить",
      "setup.speak_now": "Говорите… {left}",
      "setup.voice_recorded": "Голос записан",
      "setup.mic_blocked": "Микрофон заблокирован",
      "setup.script": "Порядок выступлений, если есть сценарий (имена через запятую)",
      "setup.preset_btn": "Загрузить дебаты о налогах",
      "setup.add_btn": "Добавить участника",
      "setup.create_btn": "Создать дебаты",
      "setup.preset_loaded": "Загружено. Теперь каждый нажимает «Записать голос» и говорит 12 секунд, затем нажмите «Создать дебаты».",
      "setup.creating": "Создаём дебаты…",
      "setup.create_failed": "Не удалось создать.",
      "drawer.reset_btn": "Сбросить это заседание",
      "drawer.reset_hint": "Очищает всё разобранное в текущем заседании.",
      "drawer.reset_confirm": "Начать это заседание с чистого листа? Весь текущий разбор будет удалён.",

      // Browser tab audio, file upload and media URL import
      "setup.country_intl": "Международные (intl)",
      "media.title_optional": "Название (необязательно)",
      "media.fact_sources": "Источники для проверки",
      "tab.setup_title": "Слушать вкладку браузера",
      "tab.setup_hint": "Анализируйте любую вкладку в реальном времени: видео на YouTube, трансляцию, звонок или брифинг. Браузер передаёт звук вкладки во время воспроизведения, поэтому сервер ничего не скачивает.",
      "tab.title_placeholder": "Брифинг в прямом эфире",
      "tab.create": "Создать и открыть",
      "tab.creating": "Создаём…",
      "tab.create_failed": "Не удалось создать.",
      "tab.state_off": "Звук вкладки выкл.",
      "tab.start": "Показать вкладку",
      "tab.resume": "Снова показать вкладку",
      "tab.hint": "Нажмите «Показать вкладку», выберите вкладку, где идёт воспроизведение, и включите «Поделиться звуком вкладки». Передавать звук вкладки умеют Chrome и Edge на компьютере.",
      "tab.unsupported": "Этот браузер не умеет передавать звук вкладки. Откройте Chrome или Edge на компьютере.",
      "tab.no_audio": "Вкладка передана без звука. Покажите её снова и включите «Поделиться звуком вкладки».",
      "tab.blocked": "Показ вкладки отменён или заблокирован. Нажмите «Показать вкладку», чтобы попробовать снова.",
      "tab.ended": "Вкладка больше не передаётся. Нажмите «Снова показать вкладку», чтобы продолжить.",
      "mode.live_tab": "В эфире из вкладки браузера",
      "upload.setup_title": "Загрузить аудио- или видеофайл",
      "upload.setup_hint": "Файлы MP4, WebM, MP3, WAV, M4A, OGG и Opus воспроизводятся как есть. MKV, MOV, M4V, FLAC и AAC сначала конвертируются.",
      "upload.file": "Файл",
      "upload.btn": "Загрузить и открыть",
      "upload.uploading": "Загружаем…",
      "upload.no_file": "Сначала выберите файл.",
      "upload.too_large": "Файл слишком большой.",
      "upload.failed": "Не удалось загрузить.",
      "url_import.setup_title": "Импорт по ссылке на медиа",
      "url_import.setup_hint": "Вставьте адрес публичной страницы с видео или аудио. Некоторые сайты блокируют скачивание на серверы: в таком случае слушайте вкладку или загрузите файл.",
      "url_import.url": "Адрес страницы",
      "url_import.btn": "Импортировать",
      "url_import.starting": "Начинаем скачивание…",
      "url_import.no_url": "Сначала вставьте адрес.",
      "url_import.failed": "Не удалось импортировать.",
      "url_import.ready": "Готово. Открываем…",
      "url_import.lost": "Связь с импортом потеряна. Возможно, он ещё идёт.",
      "url_import.blocked_fallback": "Слушайте вкладку браузера (звук записывается в реальном времени в Chrome или Edge, без скачивания на сервер) или скачайте файл сами и загрузите его.",
      "url_import.use_tab": "Звук вкладки браузера",
      "url_import.use_upload": "Загрузить файл",

      "tx.pending": "переводится…",
      "tx.failed": "перевод недоступен",
      "quote.translation": "Перевод",
      "quote.wrap": "«{text}»",
      "settings.button": "Настройки",
      "settings.button_state": "Настройки. Язык: {ui}",
      "settings.button_state_mixed": "Настройки. Язык: {ui}. Материалы дебатов: {content}",
      "settings.title": "Настройки",
      "settings.language": "Язык",
      "settings.content": "Материалы дебатов",
      "settings.content_only": "Карточки, проверки и сводка этого заседания доступны только на одном языке: {lang}.",
      "tour.start": "Обзор",
      "tour.aria": "Обзор интерфейса",
      "tour.progress": "Обзор интерфейса  /  {n} из {total}",
      "tour.pause": "Приостановить обзор",
      "tour.play": "Продолжить обзор",
      "tour.back": "Назад",
      "tour.next": "Далее",
      "tour.finish": "Готово",
      "tour.exit": "Выйти",
      "tour.exit_aria": "Выйти из обзора",
      "tour.meter_aria": "Ход обзора",
      "tour.example_tag": "Записанный пример · 15 января 2019 г.",
      "tour.watch_commons_title": "Заседание Палаты общин",
      "tour.watch_debate_title": "Смотрите дебаты",
      "tour.watch_text": "Запустите запись здесь. Пока вы слушаете, панель расшифровывает дебаты и фиксирует каждое выступление.",
      "tour.speaker_title": "Кто выступает",
      "tour.speaker_text": "Следите за сменой выступающих. В профиле собраны должность, партия и выступления на этом заседании.",
      "tour.transcript_title": "Их собственными словами",
      "tour.transcript_text": "Читайте реплики по порядку. Нажмите на отметку времени, чтобы услышать исходные слова в записи.",
      "tour.argument_title": "Проследите аргумент",
      "tour.argument_text": "Когда реплика заканчивается, её карточка разбивает выступление на тезисы. Откройте тезис, чтобы увидеть формулировку и подробности.",
      "tour.topics_title": "Одна тема — разные выступающие",
      "tour.topics_text": "Посмотрите, как разные выступающие говорят об одном и том же вопросе. Нажмите «Показать в ленте», чтобы проследить тему на протяжении дебатов.",
      "tour.stand_title": "Позиции выступающих",
      "tour.stand_text": "Сравнение строится вокруг темы обсуждения. Выступающие сгруппированы по позиции, выраженной в их словах, включая тех, чья позиция пока неясна.",
      "tour.compare_title": "Сравните выступающих",
      "tour.compare_text": "В сводной таблице собраны выступления каждого участника, то, насколько прямо он отвечал, и результаты проверки фактов.",
      "tour.checks_title": "Проверьте доказательства",
      "tour.checks_text": "Сравните утверждение с вердиктом, затем откройте указанный источник. Утверждение может остаться непроверенным, если данных недостаточно.",
      "tour.briefing_title": "Получите сводку",
      "tour.briefing_text": "Нажмите «Составить сводку», чтобы превратить проанализированные выступления в отчёт. Когда он будет готов, можно скопировать ключевые моменты и вопросы на будущее.",
      "qtour.start": "Путь цитаты",
      "qtour.start_title": "Проследите путь цитаты от выступления до источника",
      "qtour.unavailable_title": "Станет доступно, когда будет найдена проверяемая цитата",
      "qtour.aria": "Проследить цитату",
      "qtour.close_aria": "Закрыть обзор цитаты",
      "qtour.steps_aria": "Шаги обзора цитаты",
      "qtour.video_aria": "Фрагмент выступления для обзора",
      "qtour.play_excerpt": "Воспроизвести фрагмент",
      "qtour.open_brief": "Открыть сводку",
      "qtour.restart": "Начать заново с записанной цитатой Мэй",
      "qtour.pause": "Пауза",
      "qtour.play": "Продолжить обзор",
      "qtour.back": "Назад",
      "qtour.next": "Далее",
      "qtour.finish": "Готово",
      "qtour.saved_tag": "Записанный пример · 15 янв. 2019 г.",
      "qtour.live_tag": "Из этого заседания",
      "qtour.step_voice": "Голос",
      "qtour.step_words": "Слова",
      "qtour.step_argument": "Аргумент",
      "qtour.step_verdict": "Вердикт",
      "qtour.step_source": "Источник",
      "qtour.copy_voice": "Послушайте исходный фрагмент.",
      "qtour.copy_words": "Прочитайте слова выступающего в оригинале.",
      "qtour.copy_argument": "Посмотрите, какое утверждение о фактах извлечено из выступления.",
      "qtour.copy_verdict": "Посмотрите, что подтверждают имеющиеся данные.",
      "qtour.copy_source": "Сравните слова с фрагментом, по которому их проверяли.",
      "qtour.title_voice": "Послушайте: {speaker}",
      "qtour.title_words": "Найдите точные слова",
      "qtour.title_argument": "Выделите утверждение",
      "qtour.title_verdict": "Прочитайте вердикт",
      "qtour.title_source": "Изучите доказательства",
      "qtour.saved_source_copy": "Статья 126 устанавливает этот период. Ожидание определённости для бизнеса — политическая оценка Мэй.",
      "qtour.still_checking": "Проверка ещё идёт. Перейдите дальше, чтобы увидеть уже найденные данные, или вернитесь позже.",
      "qtour.audio_unavailable": "Звук недоступен. Нажмите «Далее», чтобы прочитать цитату.",
      "qtour.saved_verdict": "Подтверждено",
      "qtour.saved_argument": "Проект соглашения о выходе предусматривает переходный период.",
      "qtour.saved_summary": "Статья 126 предусматривает переходный период. Определённость для бизнеса — оценка Мэй его последствий.",
      "qtour.searching": "Ищем источник для этого утверждения.",
      "qtour.saved_source_title": "Соглашение о выходе · Статья 126",
      "qtour.saved_source_link": "Читать статью 126 · с. 197",
      "qtour.source_link": "Открыть исходный документ",
      "qtour.no_source": "Фрагмент источника для этого утверждения пока недоступен.",
    },

    zh: {
      "brand.group_aria": "产品名称",
      "brand.group_title": "在 Marx 与 Arco 之间切换显示名称",
      "lang.group_aria": "语言",
      "lang.group_title": "切换显示语言",
      "top.change_sitting": "切换会议",
      "top.loading": "加载中",
      "top.choose_sitting": "选择一场会议",
      "top.could_not_load": "加载失败",
      "top.jump_parliament": "返回议会",
      "top.jump_live_debate": "进入现场辩论",
      "top.live_debate_date": "现场辩论，{date}",
      "top.clock_uk": "议场时间（英国）",
      "top.clock_chamber_tz": "会场时间（{tz}）",
      "top.clock_local_tz": "当地时间（{tz}）",
      "top.clock_elapsed": "已播放时长",

      "pipe.aria": "实时流水线",
      "pipe.asr": "逐字稿",
      "pipe.asr_title": "语音转文字（Voxtral Realtime）",
      "pipe.asr_behind": "延迟 {s} 秒",
      "pipe.analysis": "论点",
      "pipe.analysis_title": "从发言中提炼论点的耗时",
      "pipe.analysis_s": "{s} 秒",
      "pipe.checks": "核查",
      "pipe.checks_title": "对照官方来源进行事实核查",
      "pipe.checks_running": { other: "{n} 项核查中" },
      "pipe.checks_done": { other: "{n} 项已完成" },

      "mode.ready": "就绪",
      "mode.connecting": "连接中",
      "mode.live": "实时分析中",
      "mode.live_mic": "麦克风实时收音",
      "mode.watching": "观看中",
      "mode.replaying": "回放已分析片段",
      "mode.paused": "已暂停",
      "mode.reconnecting": "重新连接中",

      "side.aria": "会场",
      "player.start_live": "开始实时分析",
      "player.play": "播放",
      "player.pause": "暂停",
      "player.back_15_aria": "后退 15 秒",
      "player.back_15_title": "后退 15 秒 (←)",
      "player.fwd_15_aria": "前进 15 秒",
      "player.fwd_15_title": "前进 15 秒 (→)",
      "player.next_speaker": "下一位发言人",
      "player.next_speaker_title": "跳至官方记录中的下一位发言人 (N)",
      "player.scrub_aria": "会议进度",
      "player.note_chrome": "实时分析需要在本机 Chrome（localhost）下运行。",
      "player.note_unreachable": "无法连接实时服务。请确认 `python -m despatch.live` 正在运行。",
      "player.note_no_video": "本场会议的视频尚未下载，请从会议菜单中选择其他场次。",
      "player.note_rejected": "转写服务拒绝了 API 密钥。请检查 MISTRAL_API_KEY 并重启服务器。",
      "player.note_stopped": "实时连接已中断。请点击「播放」重新连接。",
      "strip.label": "逐字稿",
      "strip.empty": "发言内容将随语音实时显示在此处。",
      "strip.open": "展开",

      "rightnow.label": "此刻动态",
      "rightnow.idle_html": "点击<b>开始实时分析</b>。系统将根据音频实时识别发言人、提炼论点并核查事实。",
      "rightnow.idle_non_commons": "点击「开始实时分析」，即可实时转写辩论并追踪各方论点。",
      "rightnow.division_voting": "议会正在表决，结果将在计票后公布。",
      "rightnow.division_result": "表决结果：{title}。赞成 {ayes} 票，反对 {noes} 票。{outcome}。",

      "tabs.aria": "视图",
      "tabs.timeline": "时间线",
      "tabs.topics": "议题",
      "tabs.checks": "事实核查",
      "tabs.transcript": "逐字稿",
      "tabs.briefing": "简报",
      "filter.topic": "议题：",
      "filter.show_all": "显示全部",

      "benches.gov": "执政方",
      "benches.opp": "反对派",
      "benches.for": "正方",
      "benches.against": "反方",
      "benches.opposition": "反对派",
      "benches.government": "执政方",
      "timeline.empty": "每位发言人讲完后，其卡片将出现在此处：回应了谁、提出了哪些论点，以及官方来源怎么说。",
      "timeline.play_from_here": "从此处播放",
      "timeline.now": "实时",
      "timeline.working_aria": "正在整理发言内容",
      "timeline.speaking_for": "已发言 {clock}，发言结束后将立即呈现要点。",
      "timeline.division_voting": "{time} 表决：议会正在投票",
      "timeline.division_result": "{time} 表决结果：{title}。赞成 {ayes}，反对 {noes}",

      "card.continues": "继续发言",
      "card.answering": "回应 {who}：",
      "card.ans_direct": "正面回应了问题。",
      "card.ans_partial": "部分回应了问题。",
      "card.ans_none": "未回应问题。",
      "card.replying": "回应 {who}。",
      "card.more_points": { other: "展开其余 {n} 个论点" },
      "card.show_fewer": "收起",
      "card.failed": "无法分析这段发言。",
      "card.quiet": "无实质论点（礼节性致辞或程序性发言）。",
      "card.read_speech": "阅读完整发言",
      "card.hide_speech": "收起完整发言",

      "verdict.supported": "属实",
      "verdict.contradicted": "不实",
      "verdict.misleading": "存在误导",
      "verdict.context": "缺少背景",
      "verdict.unverified": "无法核实",
      "verdict.checking": "核查中",
      "verdict.supported_lower": "属实",
      "verdict.contradicted_lower": "不实",
      "verdict.misleading_lower": "存在误导",
      "verdict.context_lower": "缺少背景",
      "verdict.unverified_lower": "无法核实",
      "verdict.checking_lower": "核查中",
      "meaning.supported": "官方来源支持该说法。",
      "meaning.contradicted": "官方来源与该说法相矛盾。",
      "meaning.misleading": "部分属实，但容易造成误解。",
      "meaning.context": "单看本身无误，但完整情况并非如此。",
      "meaning.unverified": "暂未找到足以定论的官方来源。",
      "source.state": "官方媒体/政府来源",
      "source.snippet": "搜索摘要",
      "proof.took": { other: "实时核查耗时 {s} 秒，对照 {n} 个官方来源。" },
      "proof.source": "来源",
      "proof.checking_head": "正在对照官方来源核查…",
      "proof.checking_body": "发言一经提出即检索官方文件与统计数据，结论将显示在此处。",
      "proof.not_checkable": "该表述属于观点、提问或承诺，并非事实陈述，因此不进行事实核查。",
      "proof.what_said": "原话",
      "proof.explained": "背景说明",
      "proof.topic": "议题",

      "speaker.empty_commons": "当前发言人将根据议会官方记录显示在此处。",
      "speaker.empty_mic": "当前发言人将通过声纹识别显示在此处。",
      "speaker.empty_video": "当前发言人将随辩论播放显示在此处。",
      "speaker.since": "自 {time} 起发言",
      "speaker.unidentified": "未识别发言人",
      "speaker.unidentified_speaker": "未识别发言人",
      "role.candidate": "候选人",
      "role.moderator": "主持人",
      "speaker.unknown": "未知",
      "speaker.chair": "主持人/议长",
      "speaker.chair_named": "议长，{holder}",
      "speaker.backbench": "后座议员",
      "speaker.recognised_voice": "声纹识别",
      "speaker.mp_since": "自 {year} 年任议员",
      "speaker.dt_seat": "选区",
      "speaker.dt_today": "本场",
      "speaker.dt_position": "立场",
      "speaker.dt_latest": "最新",
      "speaker.dt_on": "关注",
      "speaker.dt_also": "兼任",
      "speaker.dt_committees": "委员会",
      "speaker.majority": "领先 {n} 票",
      "speaker.marginal": "胶着",
      "speaker.recent_votes": "相关议题近期表决记录",
      "vote.aye": "赞成",
      "vote.no": "反对",
      "vote.absent": "未投票",
      "recent_vote.aye": "投赞成票",
      "recent_vote.no": "投反对票",
      "recent_vote.absent": "未投票",

      "count.speeches": { other: "{n} 次发言" },
      "count.points": { other: "{n} 个论点" },
      "count.dodged": { other: "{n} 次回避回答" },

      "stance.leaning_label": "{label}（倾向）",
      "stance.leaning_tag": "倾向",
      "stance.undecided": "未定",
      "stance.asking": "提问",
      "stance.tip_empty": "发言尚不足以判断立场",
      "stance.nobody": "暂无",
      "stance.unclear": "尚不明确",
      "stance.note": "根据各位发言人的实时发言内容判定，而非党派归属。将鼠标悬停在姓名上可查看理由。",
      "scorecard.title": "发言统计",
      "scorecard.empty": "随着会议进行，此处将汇总谁发了言、回应情况以及事实核查结果。",
      "scorecard.answers": "回应：",
      "scorecard.direct": "{n} 次直接",
      "scorecard.partial": "{n} 次部分",
      "scorecard.dodged": "{n} 次回避",
      "scorecard.checks": "事实核查：",
      "result.approved": "通过",
      "result.rejected": "否决",
      "result.approved_by": { other: "以 {n} 票优势通过" },
      "result.rejected_by": { other: "以 {n} 票差距否决" },
      "result.ayes": "赞成 {n}",
      "result.noes": "反对 {n}",
      "result.matched": "实时研判与 {compared} 位发言人中 {matched} 位的实际投票一致。",
      "result.as_read": "与研判一致",
      "result.not_as_read": "与研判不符",
      "result.division_link": "Commons Votes 第 {n} 次表决",

      "topics.empty": "当各方开始围绕同一议题展开交锋时，议题卡片将出现在此处，说明核心分歧与各方观点。",
      "topics.where_stands": "目前进展：",
      "topics.show_timeline": "在时间线中查看",
      "topics.pending": "该议题出现第二个论点后，系统将自动生成摘要。",
      "topics.flagged_suffix": { other: "，其中 {n} 个经事实核查标记" },

      "checks.empty": "每一条事实性陈述提出后都会立即对照官方来源核查，结果将显示在此处。",
      "checks.searching": "正在检索官方来源…",
      "checks.source_prefix": "来源：",
      "checks.see_timeline": "在时间线中查看",

      "transcript.follow": "实时跟随",
      "transcript.empty": "逐字稿将随发言实时生成在此处。",
      "transcript.side_by_side": "对照翻译",
      "transcript.target_lang_aria": "翻译语言",
      "transcript.export_mode_aria": "下载内容",
      "transcript.export_format_aria": "文件格式",
      "transcript.mode_original": "原文",
      "transcript.mode_translated": "译文",
      "transcript.mode_bilingual": "双语对照",
      "transcript.download": "下载",
      "transcript.downloading": "正在准备下载…",
      "transcript.download_failed": "下载失败，请重试。",
      "transcript.translating": "正在翻译逐字稿…",
      "transcript.unavailable": "翻译服务暂不可用。",
      "transcript.some_failed": "部分发言未能翻译。",
      "transcript.wait_turn": "本段发言结束后显示译文。",

      "brief.empty_initial_h": "会后简报",
      "brief.empty_initial_p": "将目前为止的全部实时分析整理成简报，便于未观看直播的团队快速掌握：核心进展、各方论点、被回避的问题、站不住脚的说法、承诺事项、精选原话与后续关注。",
      "brief.empty_h": "会后简报",
      "brief.empty_p": "一页纵览全场：发生了什么、各方立场、未能成立的事实陈述以及值得引用的原话。",
      "brief.write_btn": "生成简报",
      "brief.not_enough": "目前发言太少，请先继续播放会议。",
      "brief.failed": "无法撰写简报，请重试。",
      "setup.add_required": "请至少添加一名参与者。",
      "brief.writing": "正在根据已分析的全部内容撰写简报…",
      "brief.closing": "正在整理最后一段发言并生成简报…",
      "brief.toast_writing_h": "正在生成会后简报",
      "brief.toast_writing_p": "请稍候几秒后打开「简报」标签页。",
      "brief.toast_ready_h": "简报已就绪",
      "brief.best_moment": "亮点时刻",
      "brief.weak_spot": "薄弱环节",
      "brief.flagged_h": "未能成立的说法",
      "brief.quotes_h": "当日金句",
      "brief.more_summary": "更多细节：关键时刻、未回答的问题、承诺事项、后续关注",
      "brief.unanswered_h": "未回答的问题",
      "brief.unanswered_line": "{asked_by} 问 {asked_to}：{question}",
      "brief.commitments_h": "承诺事项",
      "brief.follow_up_h": "后续关注",
      "brief.copy_btn": "复制文本",
      "brief.again_btn": "重新生成",
      "brief.written_meta": { other: "基于 {n} 次发言实时生成，耗时 {s} 秒。" },
      "brief.copied": "已复制。",
      "brief.copy_blocked": "当前环境禁止自动复制，请手动选择文本。",
      "brief.md_moments": "关键时刻",
      "brief.md_sides": "各方立场",
      "brief.md_strongest": "最有力的论据：",
      "brief.md_weakest": "最薄弱的环节：",
      "brief.md_flagged": "未能成立的说法",
      "brief.md_quotes": "精选引语",

      "mic.cam_on": "打开摄像头",
      "mic.cam_blocked": "摄像头权限受限：允许访问后再点击",
      "mic.cam_finding": "正在定位 {name}…",
      "mic.state_off": "麦克风已关闭",
      "mic.state_live": "收音中",
      "mic.state_paused": "已暂停",
      "mic.start": "开始辩论",
      "mic.pause": "暂停",
      "mic.resume": "继续",
      "mic.resume_debate": "继续辩论",
      "mic.end_brief": "结束并生成简报",
      "mic.restart": "重新开始辩论",
      "mic.restart_confirm": "确定要重新开始辩论吗？目前已分析的内容将被清空，已录制的声纹将保留。",
      "mic.blocked": "浏览器未允许访问麦克风，请授予权限后重试。",
      "mic.note_stopped": "实时连接已中断。请点击「继续」重新连接。",
      "mic.script_hint": "系统按预设顺序切换发言人。如识别遗漏，可按 N 键或点击姓名切换。",
      "mic.click_speaking": "在 {name} 开始发言时点击",
      "mic.arguing": "立场：{label}",
      "mic.moderator": "主持人",

      "drawer.title": "会议列表",
      "drawer.close": "关闭",
      "drawer.ready": "可立即分析",
      "drawer.no_video": "。视频尚未下载",
      "drawer.imported": "。导入自 parliamentlive.tv",
      "setup.title": "用麦克风发起现场辩论",
      "setup.question": "辩题或议案",
      "setup.question_placeholder": "是否应当提高税收以增加公共服务投入？",
      "setup.side_for": "正方标签",
      "setup.side_against": "反方标签",
      "setup.language": "语言",
      "setup.country": "国家/地区",
      "setup.lang_en": "英语 (en)",
      "setup.lang_es": "西班牙语 (es)",
      "setup.lang_ru": "俄语 (ru)",
      "setup.lang_zh": "中文 (zh)",
      "setup.country_uk": "英国 (uk)",
      "setup.country_es": "西班牙 (es)",
      "setup.country_ru": "俄罗斯 (ru)",
      "setup.country_cn": "中国 (cn)",
      "setup.voice_hint": "每位参与者朗读一两句话录制 12 秒声音样本，以便系统识别是谁在发言。",
      "setup.name_placeholder": "姓名",
      "setup.side_aria": "立场",
      "setup.record_voice": "录制声纹",
      "setup.remove": "移除",
      "setup.speak_now": "请开始说话… {left}",
      "setup.voice_recorded": "已录制",
      "setup.mic_blocked": "麦克风被阻止",
      "setup.script": "预设发言顺序（如有，用逗号分隔姓名）",
      "setup.preset_btn": "载入税收辩论示例",
      "setup.add_btn": "添加参与者",
      "setup.create_btn": "创建辩论",
      "setup.preset_loaded": "已载入。请每位参与者点击「录制声纹」发言 12 秒，然后点击「创建辩论」。",
      "setup.creating": "正在创建辩论…",
      "setup.create_failed": "创建失败。",
      "drawer.reset_btn": "从头重置本场会议",
      "drawer.reset_hint": "清空当前打开会议至今的所有分析结果。",
      "drawer.reset_confirm": "确定从头重置本场会议吗？目前已分析的全部内容将被清除。",

      // Browser tab audio, file upload and media URL import
      "setup.country_intl": "国际 (intl)",
      "media.title_optional": "标题（可选）",
      "media.fact_sources": "核查来源",
      "tab.setup_title": "收听浏览器标签页",
      "tab.setup_hint": "实时分析任意标签页：YouTube 视频、直播、通话或发布会。浏览器在播放时共享标签页的声音，服务器不下载任何内容。",
      "tab.title_placeholder": "新闻发布会直播",
      "tab.create": "创建并打开",
      "tab.creating": "正在创建…",
      "tab.create_failed": "无法创建。",
      "tab.state_off": "标签页音频已关闭",
      "tab.start": "共享标签页",
      "tab.resume": "重新共享标签页",
      "tab.hint": "点击“共享标签页”，选择正在播放的标签页，并打开“共享标签页音频”。电脑上的 Chrome 和 Edge 可以共享标签页的声音。",
      "tab.unsupported": "此浏览器无法共享标签页的声音。请在电脑上使用 Chrome 或 Edge。",
      "tab.no_audio": "共享的标签页没有声音。请重新共享并打开“共享标签页音频”。",
      "tab.blocked": "共享已取消或被阻止。点击“共享标签页”重试。",
      "tab.ended": "标签页已停止共享。点击“重新共享标签页”继续。",
      "mode.live_tab": "浏览器标签页实时收音",
      "upload.setup_title": "上传音频或视频文件",
      "upload.setup_hint": "MP4、WebM、MP3、WAV、M4A、OGG 和 Opus 文件可直接播放。MKV、MOV、M4V、FLAC 和 AAC 文件会先转换。",
      "upload.file": "文件",
      "upload.btn": "上传并打开",
      "upload.uploading": "正在上传…",
      "upload.no_file": "请先选择文件。",
      "upload.too_large": "文件太大。",
      "upload.failed": "无法上传。",
      "url_import.setup_title": "从媒体链接导入",
      "url_import.setup_hint": "粘贴公开视频或音频页面的地址。有些网站会阻止服务器下载；遇到这种情况，请改为收听标签页或上传文件。",
      "url_import.url": "页面地址",
      "url_import.btn": "导入",
      "url_import.starting": "正在开始下载…",
      "url_import.no_url": "请先粘贴地址。",
      "url_import.failed": "无法导入。",
      "url_import.ready": "已就绪，正在打开…",
      "url_import.lost": "与导入任务失去联系。它可能仍在运行。",
      "url_import.blocked_fallback": "请改为收听浏览器标签页（在 Chrome 或 Edge 中实时采集声音，服务器无需下载），或自行下载文件后上传。",
      "url_import.use_tab": "使用浏览器标签页音频",
      "url_import.use_upload": "上传文件",

      "tx.pending": "翻译中…",
      "tx.failed": "翻译暂不可用",
      "quote.translation": "译文",
      "quote.wrap": "「{text}」",
      "settings.button": "设置",
      "settings.button_state": "设置。语言：{ui}",
      "settings.button_state_mixed": "设置。语言：{ui}。辩论内容：{content}",
      "settings.title": "设置",
      "settings.language": "语言",
      "settings.content": "辩论内容",
      "settings.content_only": "本次会议的卡片、核查和简报仅提供{lang}版本。",
      "tour.start": "导览",
      "tour.aria": "功能导览",
      "tour.progress": "功能导览  /  第 {n} 步，共 {total} 步",
      "tour.pause": "暂停导览",
      "tour.play": "继续导览",
      "tour.back": "上一步",
      "tour.next": "下一步",
      "tour.finish": "完成",
      "tour.exit": "退出",
      "tour.exit_aria": "退出导览",
      "tour.meter_aria": "导览进度",
      "tour.example_tag": "录制示例 · 2019年1月15日",
      "tour.watch_commons_title": "观看下议院辩论",
      "tour.watch_debate_title": "观看辩论",
      "tour.watch_text": "在这里播放录像。你收听的同时，面板会转写辩论，并记录每一次发言。",
      "tour.speaker_title": "认识发言人",
      "tour.speaker_text": "发言人更替时，这里会随之切换。个人资料汇集了其职务、党派以及在本次会议中的发言。",
      "tour.transcript_title": "听听原话",
      "tour.transcript_text": "按顺序阅读每段发言。点击时间戳，即可在录像中收听原话。",
      "tour.argument_title": "追踪论点",
      "tour.argument_text": "每段发言结束后，卡片会把讲话拆分为若干论点。展开论点即可查看其措辞和佐证细节。",
      "tour.topics_title": "跨发言人追踪议题",
      "tour.topics_text": "看看不同发言人如何谈论同一议题。点击「在时间线中查看」，即可在整场辩论中追踪该议题。",
      "tour.stand_title": "了解发言人的立场",
      "tour.stand_text": "比较以辩题为基准。发言人按其发言中表达的立场分组，立场尚不明确者也包括在内。",
      "tour.compare_title": "比较发言人",
      "tour.compare_text": "计分卡汇总每位发言人的发言、回答的直接程度及其事实核查结果。",
      "tour.checks_title": "核对证据",
      "tour.checks_text": "将说法与核查结论对照，然后打开引用的来源。证据不足时，说法可能仍无法核实。",
      "tour.briefing_title": "带走简报",
      "tour.briefing_text": "点击「生成简报」，将已分析的发言整理成报告。生成后，可以复制关键时刻和后续问题。",
      "qtour.start": "追踪引语",
      "qtour.start_title": "从发言到来源，追踪一句引语",
      "qtour.unavailable_title": "提取出可核查的引语后即可使用",
      "qtour.aria": "追踪引语",
      "qtour.close_aria": "关闭引语导览",
      "qtour.steps_aria": "引语导览步骤",
      "qtour.video_aria": "导览发言片段",
      "qtour.play_excerpt": "播放片段",
      "qtour.open_brief": "打开简报",
      "qtour.restart": "用梅的录制引语重新开始",
      "qtour.pause": "暂停",
      "qtour.play": "继续导览",
      "qtour.back": "上一步",
      "qtour.next": "下一步",
      "qtour.finish": "完成",
      "qtour.saved_tag": "录制示例 · 2019年1月15日",
      "qtour.live_tag": "来自本次会议",
      "qtour.step_voice": "声音",
      "qtour.step_words": "原话",
      "qtour.step_argument": "论点",
      "qtour.step_verdict": "结论",
      "qtour.step_source": "来源",
      "qtour.copy_voice": "收听原始发言。",
      "qtour.copy_words": "阅读发言人的原话。",
      "qtour.copy_argument": "查看从发言中提取的事实性论点。",
      "qtour.copy_verdict": "查看现有证据能够证明什么。",
      "qtour.copy_source": "将原话与用于核查的来源段落进行对照。",
      "qtour.title_voice": "收听{speaker}的发言",
      "qtour.title_words": "找到原话",
      "qtour.title_argument": "提炼说法",
      "qtour.title_verdict": "查看核查结论",
      "qtour.title_source": "查看证据",
      "qtour.saved_source_copy": "第126条确立了这一过渡期。认为企业将获得确定性，则是梅的政治判断。",
      "qtour.still_checking": "核查仍在进行。可以继续查看目前的证据，或稍后再来。",
      "qtour.audio_unavailable": "音频不可用。点击「下一步」阅读引语。",
      "qtour.saved_verdict": "有据支持",
      "qtour.saved_argument": "脱欧协议草案规定了一个过渡期。",
      "qtour.saved_summary": "第126条规定了过渡期。企业确定性是梅对其效果的判断。",
      "qtour.searching": "正在为该说法查找来源。",
      "qtour.saved_source_title": "脱欧协议 · 第126条",
      "qtour.saved_source_link": "阅读第126条 · 第197页",
      "qtour.source_link": "阅读原始文件",
      "qtour.no_source": "该说法暂无可用的来源段落。",
    },
  };

  // ------------------------------------------------------------------ Intl caches
  const PLURAL_RULES = new Map();
  function pluralRules(lang) {
    const l = supportedLang(lang) || "en";
    if (!PLURAL_RULES.has(l)) PLURAL_RULES.set(l, new Intl.PluralRules(l));
    return PLURAL_RULES.get(l);
  }

  const TIME_FORMATTERS = new Map();
  function timeFormatter(tz, lang) {
    const l = LOCALES[supportedLang(lang) || "en"] || "en-GB";
    const zone = tz || "UTC";
    const key = `${l}|${zone}`;
    if (!TIME_FORMATTERS.has(key)) {
      try {
        TIME_FORMATTERS.set(key, new Intl.DateTimeFormat(l, {
          timeZone: zone,
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hourCycle: "h23",
        }));
      } catch {
        TIME_FORMATTERS.set(key, new Intl.DateTimeFormat(l, {
          timeZone: "UTC",
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hourCycle: "h23",
        }));
      }
    }
    return TIME_FORMATTERS.get(key);
  }

  // ------------------------------------------------------------------ state
  let urlLang = null;
  if (typeof location !== "undefined" && location?.search) {
    urlLang = supportedLang(new URLSearchParams(location.search).get("lang"));
  }
  function readStored(key) {
    if (typeof location === "undefined") return null;
    try { return supportedLang(globalThis.localStorage?.getItem(key)); } catch { return null; /* storage blocked */ }
  }
  function writeStored(key, value) {
    if (typeof location === "undefined") return;
    try { globalThis.localStorage?.setItem(key, value); } catch { /* storage blocked */ }
  }
  let storedLang = readStored(KEY);
  let uiChoice = urlLang || readStored(UI_KEY);

  let current = urlLang || storedLang || "en";
  let sessionSourceLang = "en";
  let sessionOutputLangs = ["en"];
  let sessionTimezone = "Europe/London";
  const listeners = new Set();

  function uiLangs() {
    return [...new Set([...UI_LANGS, ...sessionOutputLangs])];
  }

  function uiLang() {
    return uiChoice && uiLangs().includes(uiChoice) ? uiChoice : current;
  }

  function t(key, vars = null, langOverride = null) {
    const lang = supportedLang(langOverride) || uiLang();
    const table = STRINGS[lang] || STRINGS.en;
    const entry = Object.hasOwn(table, key) ? table[key] : undefined;
    if (entry == null) return key;
    let template = entry;
    if (typeof entry === "object") {
      const rawCount = vars ? (vars.count ?? vars.n ?? 0) : 0;
      const count = Number.isFinite(Number(rawCount)) ? Number(rawCount) : 0;
      const form = pluralRules(lang).select(count);
      template = entry[form] ?? entry.other ?? entry.one ?? Object.values(entry)[0] ?? "";
    }
    if (!vars) return template;
    return template.replace(/\{(\w+)\}/g, (_, k) => {
      const value = vars[k];
      return typeof value === "number" ? fmtNumber(value, { maximumFractionDigits: 20 }, lang) : String(value ?? "");
    });
  }

  function fmtTime(dateOrMs, tz = sessionTimezone, langOverride = null) {
    const d = dateOrMs instanceof Date ? dateOrMs : new Date(dateOrMs);
    return timeFormatter(tz || sessionTimezone || "UTC", langOverride || uiLang()).format(d);
  }

  function fmtDate(dateOrIso, opts = {}, langOverride = null) {
    const lang = supportedLang(langOverride) || uiLang();
    const locale = LOCALES[lang] || "en-GB";
    const d = dateOrIso instanceof Date ? dateOrIso : new Date(dateOrIso);
    const options = { timeZone: sessionTimezone, ...opts };
    if (!Number.isFinite(d.valueOf())) return "";
    try {
      return new Intl.DateTimeFormat(locale, options).format(d);
    } catch {
      return new Intl.DateTimeFormat(locale, { ...options, timeZone: "UTC" }).format(d);
    }
  }

  function fmtNumber(value, opts = {}, langOverride = null) {
    const lang = supportedLang(langOverride) || uiLang();
    const locale = LOCALES[lang] || "en-GB";
    try {
      return new Intl.NumberFormat(locale, opts).format(Number(value));
    } catch {
      return String(value);
    }
  }

  // ------------------------------------------------------------------ translation matching & accessors
  // Mirrors despatch.translate.schema.translation_matches.
  function translationMatches(item, txObj, lang = null) {
    if (!item || !txObj) return false;
    if (item.revision == null || !item.source_hash) return false;
    if (lang != null && normalizeLang(txObj.lang, "") !== normalizeLang(lang, "")) return false;
    return txObj.revision === item.revision && txObj.source_hash === item.source_hash;
  }

  function attachTranslation(item, companion, lang = current) {
    if (!translationMatches(item, companion, lang)) return false;
    item.translation_failed = companion.status === "failed";
    item.translation = item.translation_failed ? null : companion;
    item.translation_pending = false;
    return true;
  }

  function tx(obj, field) {
    const path = Array.isArray(field) ? field : [field];
    const read = (item, keys) => keys.reduce((value, key) => value?.[key], item);
    const native = read(obj, path) ?? "";
    const lang = normalizeLang(obj?.source_lang || sessionSourceLang);
    const key = path.at(-1);
    const quote = ["quote", "position_quote"].includes(key);
    const code = ["status", "verdict", "vote", "stance", "position", "answer"].includes(key);
    if (quote && path[0] === "sources" && (lang === "ru" || lang === "zh")) {
      const letters = String(native).match(/\p{Letter}/gu) || [];
      const latin = letters.filter((letter) => /\p{Script=Latin}/u.test(letter));
      if (latin.length > letters.length / 2) return { text: native, lang: "en", pending: false };
    }
    if (current === lang || quote || code) return { text: native, lang, pending: false };
    if (native && obj?.translation_failed) return { text: native, lang, pending: false, failed: true };

    const companion = obj?.translation;
    if (translationMatches(obj, companion, current)) {
      // Evidence quote companions may skip untranslated sources. Join by URL.
      const translated = path[0] === "sources"
        ? companion.fields?.sources?.find((s) => s.url === obj.sources?.[path[1]]?.url)?.[key]
        : read(companion.fields, path);
      if (typeof translated === "string" && translated) {
        return { text: translated, lang: current, pending: false };
      }
    }
    return { text: native, lang, pending: Boolean(native && obj?.translation_pending) };
  }

  function quoteParts(obj, field = "quote") {
    const path = Array.isArray(field) ? field : [field];
    const original = tx(obj, path);
    if (original.lang === current) return { original, companion: { text: "" } };
    const companion = tx(obj, [...path.slice(0, -1), `${path.at(-1)}_${current}`]);
    if (String(companion.text).trim() === String(original.text).trim()) companion.text = "";
    return { original, companion };
  }

  // ------------------------------------------------------------------ script-safe text helpers
  const CJK_RE = /[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u{20000}-\u{2ebef}]/u;
  const COUNT_RUN_RE = /([\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u{20000}-\u{2ebef}])|((?:(?![\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u{20000}-\u{2ebef}])\S)+)/gu;

  function isCjk(text) {
    return Boolean(text && CJK_RE.test(text));
  }

  function trim(s, n) {
    const str = String(s || "").trim();
    if (!isCjk(str)) return str.length > n ? str.slice(0, n - 1).replace(/\s+\S*$/, "") + "…" : str;
    const chars = Array.from(str);
    if (chars.length <= n) return str;
    let end = Math.max(0, n - 1);
    const latinWord = (c) => c && !CJK_RE.test(c) && /[\p{L}\p{N}]/u.test(c);
    if (latinWord(chars[end])) {
      const original = end;
      while (end > 0 && latinWord(chars[end - 1])) end--;
      if (!end) end = original;
    }
    return chars.slice(0, end).join("").replace(/[\s,;:，；：、]+$/, "") + "…";
  }

  function tokenCount(text) {
    const s = String(text || "").trim();
    if (!s) return 0;
    if (!isCjk(s)) return s.split(/\s+/).length;
    let count = 0;
    for (const m of s.matchAll(COUNT_RUN_RE)) {
      if (m[1] !== undefined) count++;
      else if (/[\p{L}\p{N}]/u.test(m[2])) count++;
    }
    return count;
  }

  function joinCaptions(parts, lang = sessionSourceLang) {
    const list = (parts || []).filter(Boolean);
    if (!list.length) return "";
    if (normalizeLang(lang) === "zh") return list.join("");
    return list.join(" ");
  }

  // ------------------------------------------------------------------ DOM wiring
  function langName(code, inLang = uiLang()) {
    try {
      const name = new Intl.DisplayNames([LOCALES[inLang] || "en-GB"], { type: "language" }).of(code);
      if (name && name !== code) return name;
    } catch { /* no Intl.DisplayNames */ }
    return LANG_LABELS[code]?.name || code;
  }

  function languageOptions(name, codes, checked) {
    return codes.map((code) => `<label class="settings-option"><input type="radio" name="${name}" value="${code}"${code === checked ? " checked" : ""}> <span lang="${code}">${LANG_LABELS[code].name}</span></label>`).join("");
  }

  function renderSettings() {
    if (typeof document === "undefined") return;
    const button = document.getElementById("settings-btn");
    const panel = document.getElementById("settings-panel");
    if (!button || !panel) return;
    const ui = uiLang();
    const mixed = ui !== current;
    const label = t(mixed ? "settings.button_state_mixed" : "settings.button_state", { ui: langName(ui), content: langName(current) });
    button.setAttribute("aria-label", label);
    button.title = label;
    const chip = button.querySelector(".settings-chip");
    if (chip) {
      chip.innerHTML = `<span lang="${ui}">${LANG_LABELS[ui].short}</span>`
        + (mixed ? `<span class="settings-content" lang="${current}">${LANG_LABELS[current].short}</span>` : "");
    }
    const active = document.activeElement;
    const refocus = panel.contains(active) && active.name ? `input[name="${active.name}"][value="${active.value}"]` : null;
    const choices = sessionOutputLangs;
    panel.innerHTML = `<h2 id="settings-title">${t("settings.title")}</h2>`
      + `<fieldset><legend>${t("settings.language")}</legend>${languageOptions("ui-lang", uiLangs(), ui)}</fieldset>`
      + (choices.length > 1 ? `<fieldset><legend>${t("settings.content")}</legend>${languageOptions("content-lang", choices, current)}</fieldset>` : "")
      + (choices.length === 1 && mixed ? `<p class="hint">${t("settings.content_only", { lang: langName(current) })}</p>` : "");
    if (refocus) panel.querySelector(refocus)?.focus();
  }

  function applyDom(root = typeof document !== "undefined" ? document : null) {
    if (!root) return;
    if (root === document && document.documentElement) {
      document.documentElement.lang = uiLang();
    }
    root.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = t(el.dataset.i18n);
    });
    root.querySelectorAll("[data-i18n-title]").forEach((el) => {
      el.title = t(el.dataset.i18nTitle);
    });
    root.querySelectorAll("[data-i18n-aria]").forEach((el) => {
      el.setAttribute("aria-label", t(el.dataset.i18nAria));
    });
    root.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      el.placeholder = t(el.dataset.i18nPlaceholder);
    });
    renderSettings();
  }

  function notify(previousUi, previousContent) {
    const changed = { ui: uiLang() !== previousUi, content: current !== previousContent };
    if (!changed.ui && !changed.content) return;
    applyDom();
    for (const fn of listeners) fn(current, changed);
  }

  // Interface language. The content follows when the session offers it.
  function set(lang) {
    const next = supportedLang(lang);
    if (!next || !uiLangs().includes(next)) return;
    const previousUi = uiLang(), previousContent = current;
    uiChoice = next;
    writeStored(UI_KEY, next);
    if (sessionOutputLangs.includes(next)) {
      current = storedLang = next;
      writeStored(KEY, next);
    }
    if (urlLang) {
      const url = new URL(location.href);
      url.searchParams.set("lang", next);
      history.replaceState(null, "", url);
      urlLang = next;
    }
    notify(previousUi, previousContent);
  }

  // Content language only. The interface stays where it is.
  function setContent(lang) {
    const next = supportedLang(lang);
    if (!next || !sessionOutputLangs.includes(next)) return;
    const previousUi = uiLang(), previousContent = current;
    uiChoice = previousUi;
    writeStored(UI_KEY, previousUi);
    current = storedLang = next;
    writeStored(KEY, next);
    if (urlLang) {
      // ?lang= would override both choices on reload; storage now holds them.
      const url = new URL(location.href);
      url.searchParams.delete("lang");
      history.replaceState(null, "", url);
      urlLang = null;
    }
    notify(previousUi, previousContent);
  }

  function setSession(cfg) {
    sessionSourceLang = supportedLang(cfg?.source_language) || "en";
    sessionTimezone = cfg?.timezone || "Europe/London";
    const configured = cfg?.output_languages;
    const offered = Array.isArray(configured) && configured.length
      ? configured.map(supportedLang) : ["en", sessionSourceLang];
    sessionOutputLangs = [...new Set(["en", sessionSourceLang])].filter((lang) => offered.includes(lang));
    if (!sessionOutputLangs.length) sessionOutputLangs = ["en"];
    current = [urlLang, storedLang, sessionSourceLang, ...sessionOutputLangs]
      .find((lang) => sessionOutputLangs.includes(lang));
    applyDom();
  }

  function onChange(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  }

  const api = {
    SUPPORTED,
    UI_LANGS,
    LANG_LABELS,
    STRINGS,
    normalizeLang,
    supportedLang,
    get lang() { return current; },
    get uiLang() { return uiLang(); },
    get uiLangs() { return uiLangs(); },
    get sourceLang() { return sessionSourceLang; },
    get outputLangs() { return sessionOutputLangs; },
    get timezone() { return sessionTimezone; },
    set,
    setContent,
    setSession,
    langName,
    onChange,
    applyDom,
    t,
    fmtTime,
    fmtDate,
    fmtNumber,
    translationMatches,
    attachTranslation,
    tx,
    quoteParts,
    isCjk,
    trim,
    tokenCount,
    joinCaptions,
  };

  globalThis.I18N = api;

  function wireSettings() {
    const root = document.getElementById("settings");
    const button = document.getElementById("settings-btn");
    const panel = document.getElementById("settings-panel");
    if (!root || !button || !panel) return;
    const close = (returnFocus) => {
      if (panel.hidden) return;
      panel.hidden = true;
      button.setAttribute("aria-expanded", "false");
      if (returnFocus) button.focus();
    };
    button.addEventListener("click", () => {
      if (!panel.hidden) { close(false); return; }
      panel.hidden = false;
      button.setAttribute("aria-expanded", "true");
      panel.querySelector("input:checked")?.focus();
    });
    panel.addEventListener("change", (e) => {
      const input = e.target.closest("input[type=radio]");
      if (input?.name === "ui-lang") set(input.value);
      else if (input?.name === "content-lang") setContent(input.value);
    });
    root.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || panel.hidden) return;
      e.preventDefault();
      e.stopPropagation();
      close(true);
    });
    root.addEventListener("focusout", (e) => {
      if (e.relatedTarget && !root.contains(e.relatedTarget)) close(false);
    });
    document.addEventListener("pointerdown", (e) => {
      if (!root.contains(e.target)) close(false);
    });
  }

  if (typeof document !== "undefined") {
    if (document.documentElement) document.documentElement.lang = uiLang();
    document.addEventListener("DOMContentLoaded", () => {
      applyDom();
      wireSettings();
    });
  }
})();
