# Live dashboard (`despatch.live` & `web/`)

Operational & domain notes not captured by code/tests:

- **Brand switch (`Marx | Arco`):** default is `BRAND_LEVER` in `web/brand.js` (`0` = Marx, `1` = Arco). Override via `?brand=marx` / `?brand=arco` or top-bar toggle (stored per-origin in `localStorage`). Presentation only.
- **URL flags:** `?session=<id>&fresh` resets analysed state once; `?watch` opens a passive viewer that streams no audio; `?tour=record` launches the Theresa May Article 126 guided tour.
- **Local session videos (`_local/video/`):** pull LFS clips and copy to:
  - `cameron_2016-02-22.mp4` (`hansard-uk/european-council-2016-02-22/cameron-eu-referendum.mp4`, default)
  - `brexit_2019-01-15.mp4` (`hansard-uk/viewer-brexit/brexit_vote.mp4`)
  - `sanchez-feijoo-2026-11-19.mp4` (`demo/media/sanchez-feijoo-2026-11-19.mp4`)
- **Feed limitations:** Parliament Now (`now-api.parliament.uk`) tracks current business only and does not update per speaker, so turn attribution relies on `parliamentlive.tv/Event/Logs/{event}` plus enrolled voice clips.
