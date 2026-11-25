import { useUi } from "../lib/ui";

export default function Toasts() {
  const { toasts, dismiss } = useUi();
  return (
    <div className="toasts" id="toasts" aria-live="polite">
      {toasts.map((t) => (
        <div key={t.id} className={`toast toast-${t.kind}${t.onClick ? " clickable" : ""}${t.out ? " out" : ""}`}
          onClick={t.onClick ? () => { t.onClick!(); dismiss(t.id); } : undefined}>{t.content}</div>
      ))}
    </div>
  );
}
