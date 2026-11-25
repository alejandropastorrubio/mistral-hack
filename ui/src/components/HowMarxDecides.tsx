// "How Marx decides" (E9): the rules behind every verdict, in plain English, in a modal dialog.
import { useId, useRef } from "react";
import type { Verdict } from "../types";
import { LABEL, MEANING } from "../lib/format";
import "./verify.css";

const VERDICTS: Verdict[] = ["supported", "contradicted", "misleading", "context", "unverified"];
const RULE: Record<Verdict, string> = {
  supported: "A source states the same figure, scope and time as the claim.",
  contradicted: "A source states something that cannot be true at the same time as the claim.",
  misleading: "The words can be defended, but they leave out or bend something the source shows matters.",
  context: "Used for opinions, predictions and descriptions that the sources only partly inform.",
  unverified: "The sources we found do not settle it. This is not the same as false.",
};

export function HowMarxDecides({ titleId }: { titleId?: string }) {
  return (
    <div className="how">
      <h2 id={titleId}>How Marx decides</h2>
      <p>Marx checks factual claims made in the chamber against official sources, live. A person should read the source before using a verdict.</p>

      <h3>Sources, in order of weight</h3>
      <ol>
        <li>Primary records published before the debate: the text of a law, treaty or bill, an official statistic, a recorded vote.</li>
        <li>Official analysis: government departments, the Office for Budget Responsibility, the Office for National Statistics, Parliament.</li>
        <li>Independent expert bodies, such as the Institute for Fiscal Studies and the Institute for Government.</li>
      </ol>
      <p>Hansard only proves that words were said, not that they are true. Nothing published after the debate is used.</p>

      <h3>What each verdict means</h3>
      <dl>
        {VERDICTS.map((v) => (
          <div key={v}><dt className={`v-${v}`}>{LABEL[v]}</dt><dd>{MEANING[v]} {RULE[v]}</dd></div>
        ))}
      </dl>

      <h3>Same rules for everyone</h3>
      <p>Every claim goes through the same searches, the same sources and the same rules, whoever makes it and whichever party they belong to.</p>

      <h3>What is not checked</h3>
      <p>Questions, opinions, promises and statements about the future are not fact-checked. Claims about motives or what people want get "{LABEL.context}" at most.</p>

      <h3>Confidence and disagreements</h3>
      <p>Two checkers read the same sources separately, usually within a minute or two of the claim. One of them looks first for evidence against the claim.</p>
      <ul>
        <li>If they agree, the verdict is published with higher confidence.</li>
        <li>If they disagree, a third model, the judge, reads both arguments and decides. Both verdicts and the judge's reason are shown, and confidence is lower.</li>
        <li>Every quoted passage is matched against the source text. "Quote found in the source" means the exact words are there. A quote that is not found is never shown, and lowers confidence.</li>
      </ul>
      <p>High confidence means 75% or more, medium 50% to 74%, low under 50%.</p>

      <h3>Corrections</h3>
      <p>If a final verdict changes, the earlier one stays visible, struck through, with the time and the reason for the change.</p>
    </div>
  );
}

/** A link-style button that opens "How Marx decides" in a modal dialog. */
export default function HowMarxDecidesLink({ label = "How Marx decides" }: { label?: string }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  return <>
    <button type="button" className="how-link" onClick={() => dialog.current?.showModal()}>{label}</button>
    <dialog ref={dialog} className="how-dialog" aria-labelledby={titleId}
      onClick={(e) => { if (e.target === dialog.current) dialog.current?.close(); }}>
      <button type="button" className="how-close" aria-label="Close" onClick={() => dialog.current?.close()}>×</button>
      <HowMarxDecides titleId={titleId} />
    </dialog>
  </>;
}
