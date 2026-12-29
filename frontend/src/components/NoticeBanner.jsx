/**
 * NoticeBanner - a short message that stays visible until it is closed or
 * its timer runs out. Used when a save or delete fails, so the failure is
 * never silent.
 *
 * Props:
 *   t:           theme tokens
 *   text:        the message; nothing renders when it is empty
 *   tone:        "error" (default, red edge) or "ok" (green edge, for good news
 *                such as a restore that worked)
 *   onClose():   called by the close button and by the timer
 *   autoCloseMs: milliseconds before it closes itself (default 8000, 0 = never)
 */
import { useEffect } from "react";

export function NoticeBanner({ t, text, onClose, tone = "error", autoCloseMs = 8000 }) {
  useEffect(() => {
    if (!text || !autoCloseMs) return undefined;
    const id = setTimeout(() => onClose?.(), autoCloseMs);
    return () => clearTimeout(id);
  }, [text, autoCloseMs, onClose]);

  if (!text) return null;
  const edge = tone === "ok" ? t.ok : t.er;
  return (
    <div
      role="alert"
      style={{
        position: "fixed", left: "50%", bottom: 20, transform: "translateX(-50%)",
        zIndex: 9999, maxWidth: "min(560px, calc(100vw - 32px))",
        display: "flex", alignItems: "center", gap: 12,
        background: t.cd, color: t.tx,
        border: `1px solid ${edge}`, borderLeft: `4px solid ${edge}`,
        borderRadius: 8, padding: "10px 14px", fontSize: 14,
        boxShadow: t.sh,
      }}
    >
      <span style={{ flex: 1 }}>{text}</span>
      <button
        type="button"
        onClick={() => onClose?.()}
        aria-label="Close message"
        style={{
          background: "transparent", color: t.txM, border: "none",
          fontSize: 18, lineHeight: 1, cursor: "pointer", fontFamily: "inherit",
        }}
      >
        {"\u00d7"}
      </button>
    </div>
  );
}
